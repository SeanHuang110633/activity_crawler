from pydantic import BaseModel, HttpUrl, Field, field_validator
from typing import List, Optional

# ==========================================
# 檔案名稱：models.py
# 用途：定義「活動資料」的規格 (Data Transfer Object)
# ==========================================

class ActivityModel(BaseModel):
    """
    這是一個「活動資料模型」。
    它只負責一件事：確保從網路抓下來的資料「看起來是正確的」。
    """

    # --- 1. 識別與連結 ---
    # 這裡的名稱建議與資料庫欄位對齊，或者在串接時轉換
    activity_id: str = Field(..., description="iNCU 系統的活動ID")
    title: str = Field(..., description="活動標題")
    link: HttpUrl = Field(..., description="詳細資訊連結")

    # --- 2. 狀態與分類標籤 ---
    status: str = Field(..., description="報名狀態")
    target_audience: List[str] = Field(default_factory=list, description="參與對象")
    hour_labels: List[str] = Field(default_factory=list, description="時數標籤")
    sdg_labels: List[str] = Field(default_factory=list, description="SDGs標籤")

    # --- 3. 圖片處理 ---
    img_url: Optional[HttpUrl] = Field(None, description="原始圖片網址")
    local_img_path: Optional[str] = Field(None, description="本地圖片存放路徑")

    # --- 4. 統計數據 (整數型別) ---
    views: int = 0 # 瀏覽次數
    joined: int = 0 # 報名人數

    # --- 5. 系統後設資料 ---
    source: str = "crawler" # 預設標記為爬蟲抓取

    # ---------------------------------------------------------
    # 數據清洗：負責在資料存入前，把文字變成乾淨的數字
    # ---------------------------------------------------------
    @field_validator('views', 'joined', mode='before')
    @classmethod
    def parse_int(cls, v):
        """
        用途：把像 "瀏覽次數：99" 這樣的亂文字，過濾出數字 99。
        """
        # 如果拿到的是字串才處理；如果已經是數字，就直接過關
        if isinstance(v, str):
            # filter(str.isdigit, v) 會從字串中只取出數字部分
            digits = "".join(filter(str.isdigit, v))
            
            # 如果裡面有數字就轉成 int，沒有的話就給 0 (避免報錯)
            return int(digits) if digits else 0
        
        return v