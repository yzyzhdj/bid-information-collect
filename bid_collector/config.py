import os

# ========== 加载 .env ==========
# 优先级: 真实环境变量 > 项目根 .env
# 必须在读取任何 os.getenv 之前执行, 否则 main.py / start_web.py 拿不到 .env 里的配置
_ENV_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
if os.path.exists(_ENV_FILE):
    with open(_ENV_FILE, "r", encoding="utf-8") as _f:
        for _line in _f:
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _k, _, _v = _line.partition("=")
                os.environ.setdefault(_k.strip(), _v.strip())

MYSQL_HOST = os.getenv("MYSQL_HOST", "localhost")
MYSQL_PORT = int(os.getenv("MYSQL_PORT", 3306))
MYSQL_USER = os.getenv("MYSQL_USER", "bid_data")
MYSQL_PASSWORD = os.getenv("MYSQL_PASSWORD", "")
MYSQL_DATABASE = os.getenv("MYSQL_DATABASE", "bid_data")
MYSQL_CHARSET = "utf8mb4"

REQUEST_DELAY = 3
REQUEST_TIMEOUT = 30
MAX_RETRIES = 3
PAGE_SIZE = 20

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Sec-Ch-Ua": '"Chromium";v="125", "Not.A/Brand";v="24"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"Windows"',
}

# 域名 -> Referer 映射
REFERERS = {
    "www.ggzy.gov.cn": "https://www.ggzy.gov.cn/",
    "ggzyfw.fujian.gov.cn": "https://ggzyfw.fujian.gov.cn/",
    "www.ccgp.gov.cn": "https://www.ccgp.gov.cn/",
    "download.ccgp.gov.cn": "http://www.ccgp.gov.cn/",
    "www.lzaee.cn": "https://www.lzaee.cn/",
    "www.jxsggzy.cn": "https://www.jxsggzy.cn/",
    "www.chinapsp.cn": "https://www.chinapsp.cn/",
    "www.plap.mil.cn": "https://www.plap.mil.cn/freecms-glht/site/juncai/cggg/index.html",
    "www.hbggzyfwpt.cn": "https://www.hbggzyfwpt.cn/jyxx/jsgcXmxx?businessTypeValue=2",
    "ggzyjy.sc.gov.cn": "https://ggzyjy.sc.gov.cn/jyxx/002001/transactionInfo.html",
    "ggzyjy.shandong.gov.cn": "https://ggzyjy.shandong.gov.cn/",
    "www.sxggzyjy.cn": "https://www.sxggzyjy.cn/jydt/001001/trading.html",
}

# 限流/被封后, 等待多久再重试 (秒)
RATE_LIMIT_RETRY_DELAYS = [30, 60, 120]  # 第一次 30s, 第二次 60s, 第三次 120s

SCHEDULE_INTERVAL_HOURS = 4

ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "bid_admin_2026_secure_token")

LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bid_collector.log")

ATTACHMENT_DIR = os.getenv("ATTACHMENT_DIR", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "attachments"))
os.makedirs(ATTACHMENT_DIR, exist_ok=True)

ATTACHMENT_EXTENSIONS = {
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".zip", ".rar", ".7z", ".tar", ".gz",
    ".txt", ".csv", ".xml", ".json",
    ".jpg", ".jpeg", ".png", ".gif", ".bmp",
    ".wps", ".et", ".dps",
}

# 仅预下载指定域名的附件，避免采集全站附件导致耗时和存储量激增
ATTACHMENT_DOWNLOAD_ENABLED = os.getenv("ATTACHMENT_DOWNLOAD_ENABLED", "1") == "1"
ATTACHMENT_DOWNLOAD_DOMAINS = {
    s.strip().lower() for s in os.getenv(
        "ATTACHMENT_DOWNLOAD_DOMAINS", "download.ccgp.gov.cn"
    ).split(",") if s.strip()
}
ATTACHMENT_DOWNLOAD_MAX_BYTES = int(os.getenv("ATTACHMENT_DOWNLOAD_MAX_BYTES", str(50 * 1024 * 1024)))

# ========== 代理IP配置 (动态IP池, 避免服务器IP被目标网站拦截) ==========
# PROXY_TOKEN 必须从环境变量 (生产: .env / systemd EnvironmentFile) 读取, 禁止写死默认值
# 不设则启动直接报错, 避免被默认过期 token 坑到
PROXY_ENABLED = os.getenv("PROXY_ENABLED", "0") == "1"
PROXY_API_URL = os.getenv(
    "PROXY_API_URL",
    "http://proxy.siyetian.com/apis_get.html"
)
_PROXY_TOKEN_RAW = os.getenv("PROXY_TOKEN")
if not _PROXY_TOKEN_RAW:
    raise RuntimeError(
        "PROXY_TOKEN 未设置! 请在 .env 文件里配置 PROXY_TOKEN=你的token\n"
        "  - 开发环境: 在项目根 .env 加 PROXY_TOKEN=xxx\n"
        "  - 生产环境: 在 systemd EnvironmentFile (.env) 里配 PROXY_TOKEN=xxx\n"
        "  - 临时测试: PROXY_TOKEN=xxx python start_web.py"
    )
PROXY_TOKEN = _PROXY_TOKEN_RAW
PROXY_TYPE = os.getenv("PROXY_TYPE", "0")  # 0=http/https, 1=socks5/https, 1=socks5
PROXY_POOL_SIZE = int(os.getenv("PROXY_POOL_SIZE", "20"))  # 池大小 (容量上限)
PROXY_FETCH_COUNT = int(os.getenv("PROXY_FETCH_COUNT", "1"))  # 每次从API拉取的IP数量
PROXY_REFRESH_INTERVAL = int(os.getenv("PROXY_REFRESH_INTERVAL", "300"))  # 秒
PROXY_ROTATE_STRATEGY = os.getenv("PROXY_ROTATE_STRATEGY", "per_session")  # per_request/per_page/per_session, 默认失败才换(最省IP)
PROXY_TEST_URL = os.getenv("PROXY_TEST_URL", "https://www.baidu.com/")
PROXY_TIMEOUT = int(os.getenv("PROXY_TIMEOUT", "10"))
# 哪些采集器启用代理 (逗号分隔, 与 main.py SPIDERS 的 key 一致; 留空=全部)
# guangdong 使用 Playwright 浏览器自动化, 不走 requests 代理池, 故不在列表内
PROXY_SPIDERS = os.getenv(
    "PROXY_SPIDERS",
    "ccgp,ccgp_zcfg,ggzy,lanzhou,jiangxi,qhggzy,gansu,gansu_nh,anhui,fujian,jilin,plap,hubei,sichuan,shaanxi,shandong,china_tower,china_post,shudao,tobacco,industry_news",
)

# ========== DeepSeek 配置 (用于补全采购单位/中标单位概况) ==========
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
DEEPSEEK_TIMEOUT = int(os.getenv("DEEPSEEK_TIMEOUT", "60"))
DEEPSEEK_CACHE_DIR = os.getenv(
    "DEEPSEEK_CACHE_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "deepseek_cache")
)
# 是否启用 DeepSeek 补全
DEEPSEEK_ENABLED = os.getenv("DEEPSEEK_ENABLED", "1") == "1"
# 每次爬虫入库后是否触发异步补全
DEEPSEEK_AUTO_ENRICH = os.getenv("DEEPSEEK_AUTO_ENRICH", "1") == "1"
