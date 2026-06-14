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

ATTACHMENT_DIR = os.getenv("ATTACHMENT_DIR", "/data/tender_attachments")

ATTACHMENT_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".zip", ".rar", ".7z", ".tar", ".gz",
    ".txt", ".csv", ".xml", ".json",
    ".jpg", ".jpeg", ".png", ".gif", ".bmp",
    ".wps", ".et", ".dps",
}

# ========== 代理IP配置 (动态IP池, 避免服务器IP被目标网站拦截) ==========
PROXY_ENABLED = os.getenv("PROXY_ENABLED", "0") == "1"
PROXY_API_URL = os.getenv(
    "PROXY_API_URL",
    "http://proxy.siyetian.com/apis_get.html"
)
PROXY_TOKEN = os.getenv("PROXY_TOKEN", "gHbi1ST6lVMNRVR04ERJFzTB1STqFUeNpWQ10ERVJjTqlENNpXTz8EVVVjT6VEN.QM3YTMxQTM4cTM")
PROXY_TYPE = os.getenv("PROXY_TYPE", "0")  # 0=http/https, 1=socks5
PROXY_POOL_SIZE = int(os.getenv("PROXY_POOL_SIZE", "20"))  # 池大小
PROXY_REFRESH_INTERVAL = int(os.getenv("PROXY_REFRESH_INTERVAL", "300"))  # 秒
PROXY_ROTATE_STRATEGY = os.getenv("PROXY_ROTATE_STRATEGY", "per_request")  # per_request/per_page/per_session
PROXY_TEST_URL = os.getenv("PROXY_TEST_URL", "https://www.baidu.com/")
PROXY_TIMEOUT = int(os.getenv("PROXY_TIMEOUT", "10"))
# 哪些采集器默认启用代理 (逗号分隔, 留空=全部)
PROXY_SPIDERS = os.getenv("PROXY_SPIDERS", "ggzy,ccgp,ceb,lanzhou,jiangxi")
