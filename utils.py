import os
import requests
import hashlib
import json
import redis
import logging
from bs4 import BeautifulSoup
from typing import List, Any

# ==========================================
# 檔案名稱：utils.py
# 用途：通用工具箱 (Helper Functions)
# 包含：HTML 解析、圖片下載、雜湊計算
# ==========================================


# 設定日誌 (Logging Config)
# 同時把 Log 寫到檔案 logs/utils.log 和 螢幕上
if not os.path.exists("logs"):
    os.makedirs("logs")

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler("logs/utils.log", encoding='utf-8'),
        logging.StreamHandler()
    ]
)

# ====================
# Redis 設定
# ====================
# 開發階段先連 localhost，正式環境再改成學務處的 Redis 伺服器
REDIS_CONFIG = {
    'host': 'localhost',
    'port': 6379,
    'db': 0,
    # 'password': '如果你有設密碼要在這填'
}

def get_redis_client():
    """取得 Redis 連線"""
    try:
        r = redis.Redis(**REDIS_CONFIG, decode_responses=True)
        # 測試連線
        r.ping()
        return r
    except Exception as e:
        logging.error(f"get_redis_client : Redis 連線失敗: {e}")
        return None

# ====================
# 優化後的 HTML 解析
# ====================

def extract_content_for_hash(html_text: str) -> str:
    """
    【精準雜湊提取器】
    只抓取關注重點 #activityList 的內容來做雜湊，
    """
    soup = BeautifulSoup(html_text, 'html.parser')
    container = soup.select_one("#activityList")
    
    if container:
        logging.info("extract_content_for_hash : 成功提取 #activityList 內容，用於雜湊計算。")
        # 回傳這個 div 內部的純文字或 HTML 結構
        # 使用 decode_contents() 可以保留內部 HTML 結構，比 get_text() 更準確
        return container.decode_contents()
    
    # fallback : 萬一網頁結構改了找不到 #activityList，只好回傳全部
    return html_text


# ---------------------------------------------------------
# HTML 解析區 (Parsing Helpers)
# ---------------------------------------------------------

def get_badges_by_label(card, label_name: str) -> List[str]:
    """
    【標籤提取器】
    用途：從雜亂的 HTML 卡片中，找出特定標題（如：參與對象）後面的所有標籤文字。
    """
    # 找到這張卡片裡所有叫做 'card-text' 的段落
    paragraphs = card.select("p.card-text")
    if not paragraphs:
        logging.info("get_badges_by_label : 該卡片沒有任何 'card-text' 段落，回傳空清單。")
        return []

    for p in paragraphs:
        # 檢查這段文字是不是我們要找的標題
        if label_name in p.get_text():
            # 找到標題後，抓取裡面所有的 <span> (圓形標籤)
            spans = p.select("span")
            # 提取文字並去除前後空白
            return [span.get_text(strip=True) for span in spans]
            
    # 如果都沒找到，回傳空清單，避免程式報錯
    logging.info(f"get_badges_by_label : 未找到標題為 '{label_name}' 的標籤，回傳空清單。")
    return []


# ---------------------------------------------------------
# 網路 I/O 區 (Network & File System)
# ---------------------------------------------------------

def download_image(url: str, activity_id: str, folder="assets/images") -> str | None:
    """
    【圖片下載員】
    用途：將網路圖片下載並儲存至本地資料夾，回傳相對路徑。
    """
    # 安全檢查：如果網址是空的 (None 或空字串)，直接結束
    if not url: 
        logging.info(f"download_image : 圖片下載失敗，因為網址為空 (ID: {activity_id})。")
        return None
    
    # 確保資料夾存在，沒有就自動建立 (防呆機制)
    if not os.path.exists(folder):
        os.makedirs(folder)
    
    # 設定存檔路徑：assets/images/1448.jpg
    file_path = os.path.join(folder, f"{activity_id}.jpg")
    
    try:
        # 發送請求，設定 10 秒超時 (Timeout)，避免卡死
        response = requests.get(url, timeout=10)
        
        # 狀態碼 200 代表成功
        if response.status_code == 200:
            # 使用二進制寫入模式 (wb) 儲存圖片
            with open(file_path, "wb") as f:
                f.write(response.content)
            # 回傳路徑，讓主程式可以存進資料庫
            logging.info(f"download_image : 圖片下載成功 (ID: {activity_id})，儲存路徑: {file_path}")
            return file_path
            
    except Exception as e:
        logging.error(f"download_image : 圖片下載失敗 (ID: {activity_id}): {e}")
    
    return None


# ---------------------------------------------------------
# 資料運算區 (Data Processing & Hashing)
# ---------------------------------------------------------

def generate_content_hash(activity_model: Any) -> str:
    """
    【內容指紋產生器】
    用途：計算活動核心內容的 MD5。
    
    因為不希望每次爬蟲跑的時候，明明資料沒變，卻還是去更新資料庫。
    所以算出一個「指紋(MD5)」，只要指紋一樣，就代表內容沒變。
    """
    try:
        # 1. 挑選「核心欄位」
        # 注意：不放 views (瀏覽數) 和 joined (報名人數)
        # 因為那這些數字經常變動，會導致指紋一直變，失去「偵測內容修改」的意義。
        fingerprint_data = {
            "title": activity_model.title,
            "status": activity_model.status,
            "link": str(activity_model.link), # Pydantic 的 Url 物件要轉成字串
            
            # 【關鍵細節】：List 必須排序
            # 如果不排序，['A', 'B'] 跟 ['B', 'A'] 會算出不同的雜湊
            "target_audience": sorted(activity_model.target_audience),
            "sdg_labels": sorted(activity_model.sdg_labels),
            "hour_labels": sorted(activity_model.hour_labels)
        }
        
        # 2. 轉成 JSON 字串
        # sort_keys=True: 確保字典的 key 順序固定 (title 在前還是 status 在前必須固定)
        # ensure_ascii=False: 讓中文字能正常顯示，不要變成 \uXXXX
        json_str = json.dumps(fingerprint_data, sort_keys=True, ensure_ascii=False)
        
        # 3. 計算 MD5
        return hashlib.md5(json_str.encode('utf-8')).hexdigest()
    except Exception as e:
        logging.error(f"generate_content_hash : 計算內容指紋失敗: {e}")
        return "get_hash_error"  # 回傳一個固定字串，避免程式報錯