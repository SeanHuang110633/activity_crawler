import mysql.connector
from mysql.connector import Error
import json
import os
import logging
from dotenv import load_dotenv
from typing import List, Dict, Any

# ==========================================
# 檔案名稱：db.py
# 用途：負責所有與 MySQL 資料庫的連線與寫入操作
# ==========================================

# 設定日誌 (Logging Config)
# 同時把 Log 寫到檔案 crawler.log 和 螢幕上
if not os.path.exists("logs"):
    os.makedirs("logs")

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler("logs/db.log", encoding='utf-8'),
        logging.StreamHandler()
    ]
)

# 資料庫連線設定
load_dotenv()
password = os.getenv('DB_PASSWORD')
user = os.getenv('DB_USER', 'root')
host = os.getenv('DB_HOST', 'localhost')
database = os.getenv('DB_NAME', 'osa_newdb_test')   
loadenv = os.getenv("ENVIRONMENT", "development")

DB_CONFIG = {
    'host': host,      # 請確認你的 MySQL Host
    'user': user,           # 請確認你的使用者名稱
    'password': password,           # 請確認你的密碼
    'database': database, # 指定資料庫
    'charset': 'utf8mb4'      # 支援 Emoji 必備
}

def get_connection():
    """建立資料庫連線的 Helper Function"""
    try:
        connection = mysql.connector.connect(**DB_CONFIG)
        return connection
    except Error as e:
        logging.error(f" 資料庫連線失敗: {e}")
        return None

def upsert_activities(processed_data: List[Dict[str, Any]]):
    """
    【核心功能：批次更新或寫入 (Upsert)】
    接收 main.py 整理好的清單，格式為：
    [
        {"model": ActivityModel物件, "hash": "md5字串"},
        ...
    ]
    """
    if not processed_data:
        logging.info("沒有資料需要寫入資料庫。")
        return

    conn = get_connection()
    if not conn:
        logging.error("無法取得資料庫連線，終止寫入操作。")
        return

    try:
        logging.info("開始寫入/更新資料到資料庫...")
        cursor = conn.cursor()

        # 1. 準備 SQL 語句
        # 我們使用 INSERT ... ON DUPLICATE KEY UPDATE 語法
        # 只要 external_id 重複，就執行 UPDATE 更新後面的欄位
        sql = """
        INSERT INTO activities (
            external_id, title, link, status, 
            img_url, local_img_path, 
            views, joined, 
            target_audience, hour_labels, sdg_labels, 
            source, content_hash, updated_at
        ) VALUES (
            %s, %s, %s, %s, 
            %s, %s, 
            %s, %s, 
            %s, %s, %s, 
            %s, %s, NOW()
        )
        ON DUPLICATE KEY UPDATE
            title = VALUES(title),
            link = VALUES(link),
            status = VALUES(status),
            img_url = VALUES(img_url),
            local_img_path = VALUES(local_img_path),
            
            -- 【需求重點】只要執行到這，代表這筆資料被爬到了
            -- 我們無條件更新 views, joined 和 updated_at
            views = VALUES(views),
            joined = VALUES(joined),
            
            -- 標籤類也進行更新
            target_audience = VALUES(target_audience),
            hour_labels = VALUES(hour_labels),
            sdg_labels = VALUES(sdg_labels),
            
            -- 更新內容指紋
            content_hash = VALUES(content_hash),
            
            -- 強制更新時間
            updated_at = NOW();
        """

        # 2. 資料轉換 (Data Transformation)
        # 我們必須把 Pydantic 物件拆解成 Tuple，才能餵給 MySQL driver
        values_to_insert = []
        
        for item in processed_data:
            model = item['model'] # 取出 ActivityModel
            content_hash = item['hash'] # 取出雜湊值

            values_to_insert.append((
                model.activity_id,          # external_id
                model.title,                # title
                str(model.link),            # link (轉字串)
                model.status,               # status
                str(model.img_url) if model.img_url else None, # img_url
                model.local_img_path,       # local_img_path
                model.views,                # views
                model.joined,               # joined
                
                # 【關鍵】List 必須轉成 JSON 字串才能存入 JSON 欄位
                json.dumps(model.target_audience, ensure_ascii=False),
                json.dumps(model.hour_labels, ensure_ascii=False),
                json.dumps(model.sdg_labels, ensure_ascii=False),
                
                model.source,               # source
                content_hash                # content_hash
            ))

        # 3. 執行批次寫入
        # executemany 比 execute 快非常多，因為它減少了網路來回次數
        cursor.executemany(sql, values_to_insert)
        
        # 4. 提交變更 (Commit)
        conn.commit()
        logging.info(f"成功寫入/更新 {cursor.rowcount} 筆資料到資料庫。")

    except Error as e:
        logging.error(f"資料庫寫入發生錯誤: {e}", exc_info=True)
        if conn:
            conn.rollback() # 發生錯誤要回滾，避免髒資料
    finally:
        # 5. 確保關閉連線
        if conn and conn.is_connected():
            cursor.close()
            conn.close()
            logging.info("資料庫連線已關閉。")
        

# 軟刪除不在本次爬取清單中的活動(以下架的活動)

def soft_delete_removed_activities(current_ids: List[str]):
    """
    【軟刪除處理邏輯】
    將「不在」本次爬取清單中的活動，標記為已刪除 (寫入 deleted_at)。
    
    Args:
        current_ids: 本次爬蟲抓到的所有 activity_id 列表 (即 database 的 external_id)
    """
    conn = get_connection()
    if not conn:
        return

    try:
        cursor = conn.cursor()
        
        # 情境 A: 如果這次完全沒抓到任何活動 (current_ids 為空)
        # 代表網頁上所有活動都下架了 (或者爬蟲抓取邏輯雖然成功但沒資料)
        if not current_ids:
            logging.warning("本次爬蟲未取得任何 ID，將把所有「爬蟲來源」且「未刪除」的活動標記為刪除！")
            sql = """
            UPDATE activities 
            SET deleted_at = NOW() 
            WHERE source = 'crawler' AND deleted_at IS NULL
            """
            cursor.execute(sql)
            
        # 情境 B: 有抓到 ID，則保留這些 ID，其餘刪除
        else:
            # 建立動態的 placeholders, 例如: %s, %s, %s
            format_strings = ','.join(['%s'] * len(current_ids))
            
            sql = f"""
            UPDATE activities 
            SET deleted_at = NOW() 
            WHERE external_id NOT IN ({format_strings}) 
              AND source = 'crawler' 
              AND deleted_at IS NULL
            """
            
            # 執行 SQL，傳入 current_ids
            cursor.execute(sql, tuple(current_ids))

        conn.commit()
        
        if cursor.rowcount > 0:
            logging.info(f"偵測到下架活動，已軟刪除 {cursor.rowcount} 筆資料。")
        else:
            logging.info("沒有活動需要刪除 (資料庫與網頁同步)。")

    except Error as e:
        logging.error(f"執行軟刪除時發生錯誤: {e}", exc_info=True)
        if conn:
            conn.rollback()
    finally:
        if conn and conn.is_connected():
            cursor.close()
            conn.close()