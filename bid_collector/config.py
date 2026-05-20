import os

MYSQL_HOST = os.getenv("MYSQL_HOST", "localhost")
MYSQL_PORT = int(os.getenv("MYSQL_PORT", 3306))
MYSQL_USER = os.getenv("MYSQL_USER", "root")
MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD", "xiujun")
MYSQL_DATABASE = os.getenv("MYSQL_DATABASE", "bid_data")
MYSQL_CHARSET = "utf8mb4"

REQUEST_DELAY = 3
REQUEST_TIMEOUT = 30
MAX_RETRIES = 3
PAGE_SIZE = 20

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

SCHEDULE_INTERVAL_HOURS = 4

ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "bid_admin_2026_secure_token")

LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bid_collector.log")

ATTACHMENT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "attachments")

ATTACHMENT_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".zip", ".rar", ".7z", ".tar", ".gz",
    ".txt", ".csv", ".xml", ".json",
    ".jpg", ".jpeg", ".png", ".gif", ".bmp",
    ".wps", ".et", ".dps",
}
