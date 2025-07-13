# --- 1. ライブラリのインポート ---
import os
import sys
import time
import pytz
import json
import requests
from datetime import datetime, timedelta
from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException
from azure.core.credentials import AzureKeyCredential
from azure.ai.translation.text import TextTranslationClient

# --- 2. 秘密情報の読み込みとクライアントのセットアップ ---
# GitHub ActionsのSecretsから環境変数として読み込む
AZURE_KEY = os.getenv('AZURE_TRANSLATOR_KEY')
AZURE_REGION = os.getenv('AZURE_TRANSLATOR_REGION')
AZURE_ENDPOINT = os.getenv('AZURE_TRANSLATOR_ENDPOINT')
DISCORD_WEBHOOK_URL = os.getenv('DISCORD_WEBHOOK_URL')

# プロキシ情報も環境変数から取得
PROXY_HOST = os.getenv('PROXY_HOST')
PROXY_PORT = os.getenv('PROXY_PORT')

def setup_translator():
    """Azure Translatorのクライアントを初期化・テストする関数"""
    print("🔑 Azure Translatorの認証情報を読み込んでいます...")
    if not all([AZURE_KEY, AZURE_REGION, AZURE_ENDPOINT]):
        print("🚨 Azureのシークレット情報（KEY, REGION, ENDPOINT）が設定されていません。")
        return None

    try:
        text_translator = TextTranslationClient(
            endpoint=AZURE_ENDPOINT,
            credential=AzureKeyCredential(AZURE_KEY)
        )
        # API疎通テスト
        test_response = text_translator.translate(
            body=[{'text': 'Hello, world!'}], to_language=['ja']
        )
        if test_response and test_response[0].translations:
            print(f"✅ 認証テスト成功！ (テスト翻訳結果: '{test_response[0].translations[0].text}')")
            return text_translator
        else:
            print("🚨 認証テストに失敗しました。レスポンスが不正です。")
            return None
    except Exception as e:
        print(f"🚨 Azureセットアップ中にエラーが発生しました: {e}")
        return None

def send_to_discord(webhook_url, articles, target_date_str):
    """取得した記事リストを整形してDiscordに送信する関数"""
    if not webhook_url:
        print("ℹ️ Discord Webhook URLが設定されていないため、通知はスキップします。")
        return
    if not articles:
        print("💡 通知する記事がないため、Discordへの送信をスキップします。")
        return

    header = f"📰 **{target_date_str} の工商時報 半導体ニュース** 📰\n" + "-"*40 + "\n\n"
    messages_to_send = []
    current_message = header

    for article in articles:
        title = article.get('translated_title', article['original_title'])
        url = article['url']
        entry_text = f"**{title}**\n<{url}>\n\n"
        if len(current_message) + len(entry_text) > 1950:
            messages_to_send.append(current_message)
            current_message = header
        current_message += entry_text
    messages_to_send.append(current_message)

    print(f"\n🚀 {len(messages_to_send)}個のメッセージに分割してDiscordへ通知します...")
    for i, message_chunk in enumerate(messages_to_send):
        payload = {
            "content": message_chunk,
            "username": "半導体ニュースBOT",
            "avatar_url": "https://i.imgur.com/3Zbemw0.png"
        }
        try:
            response = requests.post(webhook_url, data=json.dumps(payload), headers={'Content-Type': 'application/json'})
            response.raise_for_status()
            print(f"✅ Discordへの通知を送信しました。({i+1}/{len(messages_to_send)})")
        except requests.exceptions.RequestException as e:
            print(f"🚨 Discordへの通知送信に失敗しました ({i+1}/{len(messages_to_send)}): {e}")
        time.sleep(1)

def run_selenium_scraper_and_translator(translator):
    """Seleniumを使ってニュースをスクレイピングし、翻訳するメイン関数"""
    print("🖥️ Selenium用の仮想ブラウザ（Chrome）を準備しています...")
    chrome_options = Options()
    chrome_options.binary_location = "/usr/bin/chromium-browser"
    if PROXY_HOST and PROXY_PORT:
        proxy = f"{PROXY_HOST}:{PROXY_PORT}"
        chrome_options.add_argument(f'--proxy-server=http://{proxy}')
        print(f"✅ プロキシサーバー ({proxy}) を経由してアクセスします。")
    else:
        print("⚠️ プロキシが設定されていません。国外アクセスがブロックされる可能性が高いです。")

    chrome_options.add_argument('--headless')
    chrome_options.add_argument('--no-sandbox')
    chrome_options.add_argument('--disable-dev-shm-usage')
    chrome_options.add_argument('--window-size=1280,1024')
    chrome_options.add_argument('user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36')
    
    driver = None
    try:
        driver = webdriver.Chrome(options=chrome_options)
        print("✅ 仮想ブラウザの準備が完了しました。")

        taiwan_tz = pytz.timezone('Asia/Taipei')
        target_date = datetime.now(taiwan_tz) - timedelta(days=1)
        target_date_str = target_date.strftime('%Y.%m.%d')
        print(f"🔍 ターゲット日付: {target_date_str} の記事を探します...")

        TARGET_URL = 'https://www.ctee.com.tw/industry/semi'
        print(f"🌍 仮想ブラウザで {TARGET_URL} にアクセスしています...")
        driver.get(TARGET_URL)
        print("⏳ ページの読み込みを待っています（最大30秒）...")
        # time.sleep()の代わりに、特定の要素が表示されるまで待つ方が確実
        WebDriverWait(driver, 30).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "div.newslist__card"))
        )

        html = driver.page_source
        print("✅ ページのHTML取得に成功しました！")

        soup = BeautifulSoup(html, 'lxml')
        article_cards = soup.find_all('div', class_='newslist__card')
        
        yesterday_articles = []
        processed_urls = set()
        base_url = "https://www.ctee.com.tw"
        for card in article_cards:
            time_tag = card.find('time', class_='news-time')
            if time_tag and time_tag.text.strip() == target_date_str:
                title_tag = card.find('h3', class_='news-title')
                if title_tag and (link_tag := title_tag.find('a', href=True)) and link_tag['href']:
                    full_url = link_tag['href'] if link_tag['href'].startswith('http') else base_url + link_tag['href']
                    if full_url not in processed_urls:
                        original_title = title_tag.text.strip()
                        yesterday_articles.append({'url': full_url, 'original_title': original_title})
                        processed_urls.add(full_url)
        
        if not yesterday_articles:
            print(f"💨 {target_date_str} 付の記事は見つかりませんでした。")
            return []
        
        print(f"✅ {len(yesterday_articles)} 件の記事が見つかりました。翻訳を開始します。")

        original_titles_for_api = [{'text': article['original_title']} for article in yesterday_articles]
        title_translation_result = translator.translate(body=original_titles_for_api, to_language=["ja"], from_language="zh-Hant")
        
        for i, translation_item in enumerate(title_translation_result):
            if translation_item.translations:
                yesterday_articles[i]['translated_title'] = translation_item.translations[0].text
            else:
                yesterday_articles[i]['translated_title'] = yesterday_articles[i]['original_title'] + " (翻訳失敗)"
        print("...タイトルの翻訳が完了しました！")
        return yesterday_articles

    except Exception as e:
        print(f"🚨 メイン処理中にエラーが発生しました: {e}")
        # エラー発生時にスクリーンショットを撮るとデバッグに役立つ
        if driver:
            driver.save_screenshot("error_screenshot.png")
            print("📸 エラー発生時のスクリーンショットを'error_screenshot.png'に保存しました。")
        return None
    finally:
        if driver:
            driver.quit()
            print("\n👍 全ての処理が完了し、ブラウザを閉じました。")


# --- 3. メイン実行ブロック ---
if __name__ == "__main__":
    print("--- ニューススクレイパーを開始します ---")
    
    # 1. 翻訳クライアントのセットアップ
    translator = setup_translator()
    
    # 2. スクレイピングと翻訳の実行
    all_translated_news = None
    if translator:
        all_translated_news = run_selenium_scraper_and_translator(translator)
    else:
        print("🚨 翻訳クライアントの初期化に失敗したため、処理を中止します。")

    # 3. 結果のサマリー表示
    if all_translated_news:
        print(f"\n--- 処理完了: {len(all_translated_news)}件の記事を取得しました ---")
    elif all_translated_news == []:
        print("\n--- 処理は完了しましたが、翻訳対象の記事はありませんでした ---")
    else:
        print("\n--- 処理が失敗したか、記事が取得できませんでした ---")

    # 4. Discordへの通知実行
    if all_translated_news:
        taiwan_tz = pytz.timezone('Asia/Taipei')
        target_date = datetime.now(taiwan_tz) - timedelta(days=1)
        target_date_str_for_discord = target_date.strftime('%Y年%m月%d日')
        send_to_discord(DISCORD_WEBHOOK_URL, all_translated_news, target_date_str_for_discord)
    
    print("\n--- 全てのプロセスが終了しました ---")
