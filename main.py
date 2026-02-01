import requests, logging, os
import hashlib 
from datetime import datetime
from bs4 import BeautifulSoup
from model import ActivityModel  
from utils import (
    get_badges_by_label, 
    download_image, 
    generate_content_hash, 
    get_redis_client,          
    extract_content_for_hash   
)
from db import upsert_activities, soft_delete_removed_activities # 資料庫寫入功能

# ==========================================
# 設定日誌 (Logging Config)
# ==========================================
# 同時把 Log 寫到檔案 crawler.log 和 螢幕上
if not os.path.exists("logs"):
    os.makedirs("logs")

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler("logs/crawler.log", encoding='utf-8'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# Redis Key 的名稱
REDIS_KEY_GLOBAL_HASH = "ncu_activity_list_hash"

# 單一卡片解析方法
def extract_activity_data(card):
    """
    從雜亂的 HTML card中把資訊過濾出來。
    """
    # 1. 挖掘 ID 與 標題
    activity_id = card.get("data-activity-id")
    title_el = card.select_one(".card-title")
    title = title_el.get_text(strip=True) if title_el else "無標題"

    # 2. 挖掘連結與狀態
    link_el = card.select_one("a")
    link = link_el["href"] if link_el else None
    
    # 補全網址：如果抓到的是相對路徑，要補上學校網域
    if link and not link.startswith("http"):
        link = f"https://cis.ncu.edu.tw{link}"

    status_el = card.select_one(".badge") 
    status = status_el.get_text(strip=True) if status_el else "未知"

    # 3. 挖掘圖片網址
    img_el = card.select_one("img.card-img")
    img_url = img_el["src"] if img_el else None
    
    # 圖片網址通常也是相對路徑，建議一併補全 (雖然 Pydantic 的 Optional 允許 None，但下載器需要完整網址)
    if img_url and not img_url.startswith("http"):
        img_url = f"https://cis.ncu.edu.tw{img_url}"

    # 4. 使用 utils.py 的工具抓取各種標籤 (參與對象、時數、SDG)
    target_audience = get_badges_by_label(card, "參與對象")
    hour_labels = get_badges_by_label(card, "時數標籤")
    sdg_labels = get_badges_by_label(card, "SDGs標籤")

    # 5. 處理人數與次數 (拿到的是原始文字，例如 "瀏覽次數：99 / 報名人數：0")
    stats_text = ""
    stats_pill = card.select_one(".rounded-pill")
    if stats_pill:
        stats_text = stats_pill.get_text(strip=True)
    
    # 初始化變數
    views, joined = "0", "0"
    if "/" in stats_text:
        parts = stats_text.split("/")
        views = parts[0]
        joined = parts[1]

    # 回傳一個「初步整理好」的字典
    return {
        "activity_id": activity_id,
        "title": title,
        "link": link,
        "status": status,
        "img_url": img_url,
        "target_audience": target_audience,
        "hour_labels": hour_labels,
        "sdg_labels": sdg_labels,
        "views": views,
        "joined": joined
    }

def start_crawler():
    """
    【用途：主程式】
    包含全域雜湊檢查(決定是否執行爬蟲)與資料處理流程。
    """
    url = "https://cis.ncu.edu.tw/iNCU/publicService/activityQuery"
    
    # 偽裝成一般使用者的瀏覽器，避免被網站阻擋
    headers = { "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0" }

    try:
        print("🚀 啟動爬蟲任務...")

        # 1. 取得 Redis 連線
        redis_client = get_redis_client()
        if not redis_client:
            logger.warning("無法連線 Redis，過快取檢查強制執行爬取。")

        response = requests.get(url, headers=headers, timeout=15)
        response.raise_for_status() # 如果網頁打不開，就直接跳到錯誤處理
        
        # --- [Step 1] 全域雜湊檢查  ---
        
        # A. 只抓取 #activityList 的內容
        target_content = extract_content_for_hash(response.text)
        
        # B. 計算雜湊
        current_global_hash = hashlib.md5(target_content.encode('utf-8')).hexdigest()
        
        # C. 比對 Redis
        if redis_client:
            last_hash = redis_client.get(REDIS_KEY_GLOBAL_HASH)
            logger.info(f"雜湊比對: 新[{current_global_hash}] vs 舊[{last_hash}]")
            
            if last_hash == current_global_hash:
                logger.info("網頁內容(activityList)沒變，略過本次任務。")
                return []
        
        logger.info("網頁內容變動 (或重開機後初次執行)，開始解析...")

        # --- [Step 2] 開始解析 HTML ---
        soup = BeautifulSoup(response.text, 'html.parser')
        
        # 找到畫面上所有的活動方格
        activity_cards = soup.select(".row.card-deck > div")
        
        final_results = [] # 準備要把成功建立的 Model 物件與它的內容雜湊一起存起來

        for card in activity_cards:
            try:
                # A. 先挖出初步資料
                raw_data = extract_activity_data(card)
                
                # B. 指派工具去下載圖片，並拿回圖片在電腦裡的路徑(todo : 這裡可能會有 I/O，視情況可以改成非同步，但目前先這樣)
                local_path = download_image(raw_data['img_url'], raw_data['activity_id'])
                raw_data['local_img_path'] = local_path # 把路徑存進資料裡

                # C. 讓 Pydantic 進行最終檢查
                activity_object = ActivityModel(**raw_data)
                
                # D. 呼叫 utils 計算內容指紋
                # 還沒存進 DB，但先算出來看看是否正常
                content_hash = generate_content_hash(activity_object)
                
                # 把 Model 跟 Hash 打包在一起讓 db.py 好做事
                final_results.append({
                    "model": activity_object,
                    "hash": content_hash
                })
                
                logger.debug(f"已解析: {activity_object.title}")
                
            except Exception as e:
                logger.error(f"單筆處理失敗: {e}", exc_info=True)

        # --- [Step 3] 寫入 DB 與 更新 Redis ---
        if final_results:
            logger.info(f"準備寫入 {len(final_results)} 筆資料到資料庫...")

            upsert_activities(final_results)
            # 處理下架活動
            # - 取出本次所有抓到的 ID
            current_active_ids = [item['model'].activity_id for item in final_results]
            # - 呼叫 DB 進行反向排除刪除
            logger.info("正在檢查並清理已下架活動...")
            soft_delete_removed_activities(current_active_ids)
            
            # 資料庫寫入成功後才更新 Redis 的雜湊值
            if redis_client:
                redis_client.set(REDIS_KEY_GLOBAL_HASH, current_global_hash)
                logger.info("全域雜湊已更新至 Redis")
        
        # 邊界情況：
        # 如果 response 200 OK，但 final_results 是空的 (例如網頁改版導致選擇器抓不到，或者真的沒活動)
        # 也要執行刪除檢查， DB 會先把舊活動清掉
        elif not final_results and response.status_code == 200:
            logger.info("本次未抓到任何活動 : 通知管理員確認活動網頁狀態。")
            # 更新 Redis，因為沒資料也是一種狀態
            if redis_client:
                redis_client.set(REDIS_KEY_GLOBAL_HASH, current_global_hash)


        return final_results
    except Exception as e:
        logger.error(f"爬蟲執行失敗: {e}", exc_info=True)
        return []

if __name__ == "__main__":
    # 執行主程式
    results = start_crawler()
    
    if results:
        logging.info(f"爬蟲任務結束，現在時間：{datetime.now()}")
    else:
        logging.info(f"爬蟲任務結束，無資料寫入，現在時間：{datetime.now()}")