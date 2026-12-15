"""山东省公共资源交易电子服务平台 ggzyjy.shandong.gov.cn 采集器

技术档案 (实测 2026-12-13):

  - 网站: 纯 SSR 首页 (requests 裸发拿 169 条业务链接)
  - 分类前缀 (15 个, URL 格式 /{prefix}/{随机字符串}.jhtml):
      jsgczbgg    工程建设招标公告 (type=1)
      jsgcpbjggs  工程建设中标公示 (type=2)
      zfcgzbgg    政府采购招标公告 (type=1)
      zfcgpbjggs  政府采购中标公示 (type=2)
      jyxxqtgg    交易信息其他公告 (type=1)
      jyxxqtgs    交易信息其他公示 (type=2)
      gqcggzgg    国企采购更正公告
      gqcgcggg    国企采购终止公告
      gqcghxrgs   国企采购候选人公示 (type=2)
      kyqzbgg     矿权出让公告 (type=1)
      kyqfbgs     矿权挂牌公示 (type=2)
      kyqzgysgg   矿权转让结果公示 (type=2)
      yxzbgg      药品招标公告
      yxzgysgg    药品交易公告 (type=1)
      zyxw        重要新闻/平台维护公告

  - ⚠️ 详情页对 curl 全 TLS 层 close_notify 断开!
      实测: curl -v /xxx.jhtml → server close_notify (直接 TCP 掐断)
      实测: Playwright page.goto /xxx.jhtml → ERR_EMPTY_RESPONSE
      实测: Playwright 里 a.click() → popup 打开真实 URL ✅
      → 必须在 Playwright 首页里 JS click 触发, 让前端 JS 把假 href 里的
        数字 ID 换成真实随机字符串 ID 后才放行 (例: 14534793 → P6WnwG5ObFkgc16ln2SHhg)
      → 详情页 URL 不是首页 SSR 写的数字 ID, 是 JS 运行时拼出来的随机 ID

  - 详情页渲染: 打开后等 5s 让 SSR 内容稳定, 直接读 .content 里的正文
  - 正文格式: 首页 > 新闻资讯 > 通知公告 / 标题 / 发布时间 / 来源 / 浏览次数 / 正文
  - 首页 URL: https://ggzyjy.shandong.gov.cn/ (注意不要带 :80, 首页内部 href 写了 :80 要替换)
  - 列表页 /{prefix}/index.jhtml 是 JS 动态填充, 需要 Playwright 才能拿全量

  - 反爬强度: 中等偏强 (详情页 TLS 层 IP 级拦截, 但首页 SSR 裸发可拿)
  - 采集策略: 两阶段 —— (1) requests 首页 SSR 拿列表 (2) Playwright JS click 逐个拿详情
"""
import hashlib
import re
import time
from collections import Counter
from datetime import datetime
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright
from bid_collector.spiders.base import BaseSpider, clean_content, logger

SD_BASE = "https://ggzyjy.shandong.gov.cn"

# URL 前缀 → 中文分类名
CATEGORY_MAP = {
    "jsgczbgg": "工程建设-招标公告",
    "jsgcpbjggs": "工程建设-中标公示",
    "zfcgzbgg": "政府采购-招标公告",
    "zfcgpbjggs": "政府采购-中标公示",
    "jyxxqtgg": "交易信息-其他公告",
    "jyxxqtgs": "交易信息-其他公示",
    "gqcggzgg": "国企采购-更正公告",
    "gqcgcggg": "国企采购-终止公告",
    "gqcghxrgs": "国企采购-候选人公示",
    "kyqzbgg": "矿权出让-出让公告",
    "kyqfbgs": "矿权出让-挂牌公示",
    "kyqzgysgg": "矿权出让-转让公示",
    "yxzbgg": "药品招标-公告",
    "yxzgysgg": "药品集中采购-交易公告",
    "zyxw": "重要新闻/平台公告",
}

# 按前缀分组统计产能价值的优先级 (公告 > 公示 > 新闻)
CATEGORY_PRIORITY = {
    "jsgczbgg": 1, "zfcgzbgg": 1,  # 招标公告优先级最高
    "jyxxqtgg": 1,
    "gqcggzgg": 2, "gqcgcggg": 2,  # 国企采购
    "jsgcpbjggs": 3, "zfcgpbjggs": 3,  # 中标公示
    "jyxxqtgs": 3,
    "kyqzbgg": 2, "kyqfbgs": 3, "kyqzgysgg": 3,
    "gqcghxrgs": 3,
    "yxzbgg": 2, "yxzgysgg": 2,
    "zyxw": 5,  # 新闻最低
}


def _detect_category(url):
    """从 URL 提取分类前缀并映射中文名."""
    m = re.search(r'/([a-z]+)/[A-Za-z0-9]+\.jhtml', url)
    if m:
        prefix = m.group(1)
        return CATEGORY_MAP.get(prefix, prefix)
    return "其他"


class ShandongSpider(BaseSpider):
    """山东省公共资源交易电子服务平台爬虫."""

    name = "山东公共资源交易"
    source = "山东省公共资源交易电子服务平台"
    source_url = "https://ggzyjy.shandong.gov.cn/"

    def __init__(self):
        super().__init__("山东公共资源交易")
        self.source = "山东省公共资源交易电子服务平台"
        self.source_url = "https://ggzyjy.shandong.gov.cn/"
        self._pw = None
        self._browser = None
        self._ctx = None
        self._page = None

    # ---------- 抽象方法 (不使用默认流程, 自定义 run) ----------
    def parse_list(self, html_or_dict): return []
    def parse_detail(self, html, url): return {}
    def fetch_detail(self, url): return {}
    def fetch_list(self, page=1, **kwargs): return None

    # ---------- 第一阶段: requests 首页拿 SSR 列表 ----------
    def _fetch_homepage_list(self):
        """用 requests 裸发首页, 拿 SSR 渲染的业务链接列表.

        基类 request() 已自动加正确的 User-Agent 和 Referer (从 config.REFERERS 查),
        不需要再手动传 headers. 直接用就行.
        """
        from bid_collector.spiders.base import logger

        text = self.request(SD_BASE + "/", verify=False)
        if not text:
            logger.error(f"[{self.name}] 首页请求失败")
            return []

        soup = BeautifulSoup(text, "lxml")
        biz_items = []

        for a in soup.find_all("a", href=True):
            href = a["href"]
            title = a.get_text(strip=True)

            # 过滤条件:
            # 1. 必须是 .jhtml 链接
            # 2. 必须有实质业务标题 (>8 字, 排除"首页"、"更多"等导航)
            # 3. 必须包含业务关键词
            if ".jhtml" not in href:
                continue
            if len(title) < 8:
                continue
            if any(skip in title for skip in ["首页", "更多", "上一页", "下一页", "末页", "尾页"]):
                continue
            if "/index" in href:  # 排除导航链接 (xxx/index.jhtml)
                continue

            # URL 规范化: http://ggzyjy.shandong.gov.cn:80/xxx → https://ggzyjy.shandong.gov.cn/xxx
            clean_href = href.replace("http://ggzyjy.shandong.gov.cn:80/", SD_BASE + "/")
            clean_href = clean_href.replace("http://ggzyjy.shandong.gov.cn/", SD_BASE + "/")
            if clean_href.startswith("/"):
                clean_href = SD_BASE + clean_href

            biz_items.append({"fake_url": clean_href, "title": title})

        # 去重
        seen_urls = set()
        seen_titles = set()
        deduped = []
        for item in biz_items:
            if item["fake_url"] in seen_urls:
                continue
            seen_urls.add(item["fake_url"])
            deduped.append(item)

        # 统计分类分布
        cat_counts = Counter()
        for item in deduped:
            cat_counts[_detect_category(item["fake_url"])] += 1

        logger.info(f"[{self.name}] 首页 SSR 拿到 {len(deduped)} 条业务链接")
        logger.info(f"  分类分布: {dict(cat_counts)}")

        return deduped

    # ---------- 第二阶段: Playwright 逐个 JS click 拿详情 ----------
    def _ensure_browser(self):
        """lazy init Playwright."""
        if self._page is not None:
            return
        if self._pw is None:
            from playwright.sync_api import sync_playwright
            self._pw = sync_playwright().start()

        # 启动浏览器 (优先系统 chrome, 失败回落 playwright 自带 chromium)
        try:
            browser = self._pw.chromium.launch(
                headless=True,
                channel="chrome",
                args=["--disable-blink-features=AutomationControlled",
                      "--no-sandbox",
                      "--disable-dev-shm-usage",
                      "--disable-gpu"],
            )
            logger.info(f"[{self.name}] 使用系统 Chrome")
        except Exception as e:
            logger.info(f"[{self.name}] 系统 Chrome 不可用, 改用 playwright chromium ({str(e)[:80]})")
            browser = self._pw.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled",
                      "--no-sandbox",
                      "--disable-dev-shm-usage",
                      "--disable-gpu"],
            )

        self._browser = browser
        major_version = "110"  # 服务器 Chromium 110
        try:
            ver = browser.version or ""
            m = re.match(r"(\d+)", ver)
            if m:
                major_version = m.group(1)
        except Exception:
            pass

        ua = (f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              f"(KHTML, like Gecko) Chrome/{major_version}.0.0.0 Safari/537.36")

        self._ctx = browser.new_context(
            user_agent=ua,
            viewport={"width": 1366, "height": 900},
            locale="zh-CN",
        )
        # 反检测
        self._ctx.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
            window.chrome = {runtime: {}};
            Object.defineProperty(navigator, 'languages', {get: () => ['zh-CN','zh','en']});
            Object.defineProperty(navigator, 'plugins', {get: () => [1,2,3,4,5]});
        """)
        self._page = self._ctx.new_page()

    def _close_browser(self):
        """回收浏览器资源."""
        try:
            if self._page: self._page.close()
            if self._ctx: self._ctx.close()
            if self._browser: self._browser.close()
        except Exception:
            pass
        self._page = None
        self._ctx = None
        self._browser = None

    def _extract_detail(self, page):
        """从已渲染的详情页提取结构化数据.

        详情页 HTML 结构 (实测):
          .content 区域含:
            首页 > 新闻资讯 > 通知公告 (面包屑)
            标题 (h1/大字号)
            发布时间：2026-07-08 17:35:27
            来源：山东省公共资源交易网
            浏览次数 N
            --- 分隔线 ---
            正文段落
        """
        # 标题 (实测详情页结构: 面包屑 → 标题 → 发布时间 → 来源 → 浏览次数 → 正文)
        title = ""
        # 优先级 1: .content 里第一个 h1/h2 (跳过 strong, 那是面包屑大字号)
        for sel in ["h1", ".content h1", ".content h2", ".main h1", ".main .title",
                     ".article-title", ".detail-title", ".news-title",
                     ".title", ".content-title", "[class*='title']",
                     "[class*='head']", "section h1"]:
            try:
                el = page.query_selector(sel)
                if el:
                    t = el.inner_text().strip()
                    if t and 5 < len(t) < 200 and "公共资源交易" not in t:
                        # 排除面包屑/导航污染
                        bad_keywords = ["关键词", ">", "首页", "网站地图", "欢迎进入"]
                        if not any(bk in t for bk in bad_keywords):
                            title = t
                            break
            except Exception:
                continue

        # 优先级 2 (兜底): 从 body.innerText 精确定位标题
        if not title:
            try:
                body_text = page.evaluate("() => document.body.innerText")
                pub_idx = body_text.find("发布时间")
                if pub_idx > 0:
                    before = body_text[:pub_idx].strip()
                    lines = [l.strip() for l in before.split('\n') if l.strip()]
                    META_STOPWORDS = ["来源", "网站", "项目编号", "公告发布日期",
                                      "浏览次数", "信息来源", "联系方式",
                                      "招标条件", "项目概况", "一、", "二、",
                                      "1．", "2．", "3．", "1.", "2.", "3.",
                                      "关键词", "网站地图", "欢迎进入"]
                    for line in reversed(lines):
                        if ">" in line or "首页" in line and len(line) < 30:
                            continue
                        if any(m in line for m in META_STOPWORDS):
                            continue
                        if re.match(r'^[\d一二三四五六七八九十]+[．、.\s]', line):
                            continue
                        if "|" in line:  # 导航栏分隔符
                            continue
                        if 6 < len(line) < 120 and "山东省公共资源交易网" not in line:
                            title = line
                            break
            except Exception:
                pass

        # 最后一道防线: 如果 title 明显是导航/面包屑/正文行/日期, 清空
        if title:
            bad_patterns = [r'^关键词[：:]', r'[|｜].*[|｜]',
                            r'^1[．、.]\s*招标', r'^[\d一二]、\s*项目',
                            r'^欢迎进入', r'^网站地图',
                            r'包含\s*[一-十]', r'^首页\s*[>→]',
                            r'^\d{4}[-年./]\d{1,2}[-月./]\d{1,2}',  # 日期格式
                            r'^星期[一二三四五六日]$',
                            r'^https?://',  # URL 本身
                            ]
            if any(re.search(p, title) for p in bad_patterns):
                title = ""
            elif title.count(">") >= 1 and len(title) < 80:
                title = ""
            # 纯路径/目录
            elif title.startswith('/') and '/' in title:
                title = ""
        if not title:
            try:
                t = page.title()
                if t and t != "山东省公共资源交易网":
                    title = t
            except Exception:
                pass

        # 终极兜底: title 还空但 content 有正文 → 从 content 里取第一行非 meta 行
        META_LINES_STOPWORDS = ["项目编号", "来源", "发布时间", "公告发布日期",
                                "招标条件", "项目概况", "一、", "1．"]
        if not title:
            try:
                # content 变量稍后才赋值, 这里从 .content 直接读
                content_el = page.query_selector(".content, .article-content, .detail-content, .TRS_Editor, article")
                if content_el:
                    ct = content_el.inner_text().strip()
                    for line in ct.split('\n'):
                        line = line.strip()
                        if 8 < len(line) < 120 and not any(s in line for s in META_LINES_STOPWORDS):
                            if not re.match(r'^[\d一二三四五六七八九十]+[．、.\s]', line):
                                title = line
                                break
            except Exception:
                pass

        # 正文
        content = ""
        content_selector_used = None
        for sel in [".article-content", ".detail-content", ".news-content",
                     ".content", "#content", ".TRS_Editor", "article",
                     ".main-content"]:
            try:
                el = page.query_selector(sel)
                if el:
                    t = el.inner_text().strip()
                    if t and len(t) > 50:
                        content = t
                        content_selector_used = sel
                        break
            except Exception:
                continue
        if not content:
            # 兜底: body.innerText (去掉头部导航)
            try:
                bt = page.evaluate("() => document.body.innerText")
                # 面包屑后的文字才是正文
                idx = max(bt.find("发布时间"), bt.find("文章来源"), bt.find("浏览次数"))
                if idx > 0:
                    content = bt[idx:]
                else:
                    content = bt
            except Exception:
                pass

        # 日期: 从页面全量文本里抽
        page_html = ""
        try:
            page_html = page.content()
        except Exception:
            pass
        dates = re.findall(r"(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}[日]?)", page_html or "")
        publish_date = None
        if dates:
            # 格式统一成 YYYY-MM-DD
            raw = dates[0]
            m = re.match(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", raw)
            if m:
                publish_date = f"{m.group(1)}-{m.group(2).zfill(2)}-{m.group(3).zfill(2)}"

        # 也从面包屑/info 区域抽时间
        if not publish_date:
            try:
                info_text = page.evaluate("""() => {
                    const els = document.querySelectorAll('.info, [class*="date"], [class*="time"], li, span');
                    for (const el of els) {
                        const t = el.innerText || '';
                        const m = t.match(/(\\d{4}[-/年]\\d{1,2}[-/月]\\d{1,2})/);
                        if (m && m[1].length < 15) return m[1];
                    }
                    return '';
                }""")
                info_text = str(info_text or "")
                if info_text:
                    m = re.match(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", info_text)
                    if m:
                        publish_date = f"{m.group(1)}-{m.group(2).zfill(2)}-{m.group(3).zfill(2)}"
            except Exception:
                pass

        # 来源/采购人 (页面里的 "来源：xxx")
        source_org = ""
        source_match = re.search(r"来源[：:]\s*([^\s，,。;；]{3,50})", page_html or "")
        if source_match:
            source_org = source_match.group(1).strip()

        return {
            "title": title,
            "content": content[:50000],
            "content_selector": content_selector_used,
            "publish_date": publish_date,
            "source_org": source_org,
        }

    def _open_detail_via_click(self, fake_href, title_hint, wait_seconds=5):
        """在首页上 JS click 触发 popup, 等待详情页渲染后提取数据.

        注意:
        1. Playwright 首页 DOM 里的 href 是原样 SSR 输出的
           `http://ggzyjy.shandong.gov.cn:80/xxx/yyy.jhtml?type=1`
        2. 但 fake_href 被我们替换成了 `https://ggzyjy.shandong.gov.cn/xxx/yyy.jhtml`
           (无 query string) —— 所以 path 匹配时要去掉 query 再比
        3. Python `for w in title_hint` 是按字符遍历不是按词 ——
           直接把完整 title 传给 JS 做 includes 匹配更稳
        """
        # 先确保在首页 (如果当前是别的页面就重新打开)
        current_url = ""
        try:
            current_url = self._page.url
        except Exception:
            pass

        if SD_BASE not in current_url or "jhtml" in current_url.split("?")[0].lower():
            self._page.goto(SD_BASE + "/", wait_until="domcontentloaded", timeout=30000)
            time.sleep(3)

        # 从 fake_href 提取 path 部分 (去 query, 如 /zyxw/14534793.jhtml)
        path_match = re.search(r"(/[a-z]+/[0-9]+\.jhtml)", fake_href)
        target_path = path_match.group(1) if path_match else ""

        try:
            popup = None
            with self._ctx.expect_page(timeout=15000) as popup_info:
                # evaluate() 只接受 1 个 Python 位置参数
                payload = {"targetPath": target_path, "titleHint": title_hint}
                js_result = self._page.evaluate("""(payload) => {
                    const targetPath = payload.targetPath;
                    const titleHint = payload.titleHint;
                    const links = document.querySelectorAll('a[href*="jhtml"]');
                    for (const a of links) {
                        const h = a.getAttribute('href') || '';
                        const t = (a.innerText || '').trim();
                        if (!h || h.includes('index') || !t || t.length < 8) continue;
                        // path 匹配 (去掉 query string 再比)
                        const pathIdx = h.indexOf('/', h.indexOf('//') + 2);
                        const rawPath = pathIdx >= 0 ? h.substring(pathIdx) : h;
                        const cleanPath = rawPath.split('?')[0];
                        const matchPath = targetPath && cleanPath === targetPath;
                        // title 直接 includes (简单粗暴最稳)
                        const matchTitle = titleHint && t.includes(titleHint.substring(0, 8));
                        if (matchPath || matchTitle) {
                            a.click();
                            return {clicked: true, href: h};
                        }
                    }
                    return {clicked: false};
                }""", payload)

                if not js_result or not js_result.get("clicked"):
                    logger.debug(f"[{self.name}] DOM 里没找到匹配链接, title={title_hint[:30]}, path={target_path}")
                    return None, None

            popup = popup_info.value
            popup.wait_for_load_state("domcontentloaded", timeout=15000)
            time.sleep(wait_seconds)

            real_url = popup.url if popup else ""

            # URL 验证: 详情页 URL 末段应该是 /{category}/{数字或随机串}.jhtml
            # 不是 /index.jhtml (列表页) 或 /{category}/ (分类根路径)
            if real_url:
                tail = real_url.split('?')[0].rstrip('/')
                if tail.endswith('/index.jhtml') or tail.endswith('/index.html'):
                    logger.debug(f"[{self.name}] popup 是列表页 ({tail}), 跳过 title={title_hint[:30]}")
                    if popup: popup.close()
                    return None, None
                # URL 末段必须包含 .jhtml, 且最后 path segment 不是纯目录
                last_seg = tail.split('/')[-1]
                if '.jhtml' not in last_seg or len(last_seg) < 10:
                    logger.debug(f"[{self.name}] popup URL 不像详情页 ({last_seg}), 跳过")
                    if popup: popup.close()
                    return None, None

            detail = self._extract_detail(popup) if popup else {}
            if popup:
                popup.close()

            return detail, real_url

        except Exception as e:
            logger.warning(f"[{self.name}] click 失败 ({title_hint[:30]}): {str(e)[:80]}")
            try:
                if popup is not None: popup.close()
            except Exception: pass
            return None, None

    # ---------- 主流程 ----------
    def run(self, max_pages=None, start_date=None, **kwargs):
        """两阶段采集: (1) requests 首页 SSR 拿列表 (2) Playwright 逐详情 click 解析.

        max_pages 在山东这里是"最多处理多少条" (不是页面数, 因为首页没有分页).
        """
        if max_pages is None:
            max_pages = 200  # 首页一般 169 条, 留余量
        if max_pages > 500:
            max_pages = 500

        logger.info(f"[{self.name}] ========== 开始采集 ==========")
        saved_total = 0

        # 阶段 1: requests 首页拿 SSR 列表
        logger.info(f"[{self.name}] 阶段 1: requests 首页 SSR 拿列表...")
        items = self._fetch_homepage_list()
        if not items:
            logger.error(f"[{self.name}] 首页没拿到任何业务链接, 结束")
            return 0

        # 按优先级排序 (招标公告优先处理, 新闻最后)
        def sort_key(item):
            prefix_match = re.search(r'/([a-z]+)/', item["fake_url"])
            prefix = prefix_match.group(1) if prefix_match else "zyxw"
            priority = CATEGORY_PRIORITY.get(prefix, 9)
            return (priority, item["fake_url"])  # 同分类按 URL 序保证稳定

        items.sort(key=sort_key)
        items = items[:max_pages]
        logger.info(f"[{self.name}] 去重后待处理: {len(items)} 条 (max_pages={max_pages})")

        # 阶段 2: Playwright 逐个 click 拿详情
        logger.info(f"[{self.name}] 阶段 2: Playwright JS click 逐个拿详情...")
        logger.info(f"[{self.name}] ⚠️ 详情页对 curl 全 TLS close_notify 断开, 必须走 Playwright")

        try:
            self._ensure_browser()
            # 先在 Playwright 里打开首页建立 cookie 链
            self._page.goto(SD_BASE + "/", wait_until="domcontentloaded", timeout=30000)
            time.sleep(3)
            logger.info(f"[{self.name}] Playwright 浏览器就绪, title={self._page.title()}")
        except Exception as e:
            logger.error(f"[{self.name}] 浏览器启动失败: {e}")
            return 0

        seen_hashes = set()
        failed = 0

        for idx, item in enumerate(items, 1):
            fake_url = item["fake_url"]
            title_hint = item["title"]

            # 从 fake URL 提取 hash
            url_hash = hashlib.sha256(fake_url.encode()).hexdigest()
            if url_hash in seen_hashes:
                continue
            seen_hashes.add(url_hash)

            if idx % 10 == 1:
                logger.info(f"[{self.name}] ====== 处理进度 {idx}/{len(items)} =====")

            # JS click 拿详情
            detail, real_url = self._open_detail_via_click(fake_url, title_hint)
            if not detail or not detail.get("title"):
                # 加 debug: 看 detail 和 real_url 具体是什么
                logger.warning(f"[{self.name}] [{idx}] detail={bool(detail)}, real_url={real_url[:80] if real_url else None}")
                if detail:
                    logger.warning(f"  detail keys: {list(detail.keys())}, title={detail.get('title','')[:50]!r}, content_len={len(detail.get('content',''))}")
                failed += 1
                if failed <= 5 or idx % 50 == 0:
                    logger.warning(f"[{self.name}] [{idx}] ❌ 详情获取失败: {title_hint[:40]}")
                time.sleep(0.5)
                continue

            # 用 real_url 替代 fake_url 计算 hash
            final_url = real_url or fake_url
            final_hash = hashlib.sha256(final_url.encode()).hexdigest()
            if final_hash in seen_hashes:
                continue
            seen_hashes.add(final_hash)

            # 分类
            category = _detect_category(final_url)

            # 构建 bid_data
            bid_data = {
                "source": self.source,
                "title": detail["title"],
                "url": final_url,
                "province": "山东",
                "publish_date": detail.get("publish_date"),
                "content": detail.get("content", "")[:50000],
                "bid_type": category,
                "source_org": detail.get("source_org", ""),
            }

            try:
                n = self.save_bid(bid_data)
                if n > 0:
                    saved_total += 1
                    logger.info(
                        f"[{self.name}] ✓ [{idx}/{len(items)}] "
                        f"[{category[:10]}] {detail['title'][:40]}"
                    )
                else:
                    logger.debug(
                        f"[{self.name}] 跳过重复 [{idx}] "
                        f"[{category[:10]}] {detail['title'][:40]}"
                    )
            except Exception as e:
                logger.error(f"[{self.name}] 入库异常: {e}")

            # 节流 (避免短时间内太多 click)
            time.sleep(0.3)

        # 收尾
        self._close_browser()

        logger.info(
            f"[{self.name}] ========== 采集完成 ==========\n"
            f"  处理: {len(items)} 条, 保存: {saved_total} 条, 失败: {failed} 条"
        )
        return saved_total


if __name__ == "__main__":
    spider = ShandongSpider()
    result = spider.run(max_pages=5)  # 本地验证先跑 5 条
    print(f"\n山东爬虫本地验证: 保存 {result} 条")
