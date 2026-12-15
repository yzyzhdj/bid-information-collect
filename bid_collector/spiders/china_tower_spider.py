"""
中国铁塔电子采购平台爬虫
首页: https://ebid.chinatowercom.cn/

技术链路:
  列表: 首页 SSR 直接给 5 分类 × 各 5 条详情链接 (003001~003005)
  详情: requests 直连 SSR, <h1> 即干净公告标题, 含发布时间, 正文容器 .content

分类 code → 公告类型:
  003001 采购公告     → 招标公告
  003002 变更公告     → 变更公告
  003003 候选人公示   → 中标公告
  003004 采购结果公示 → 中标公告
  003005 预公示       → 招标公告
"""
import re
import time
from datetime import datetime
from urllib.parse import urljoin
from bs4 import BeautifulSoup
from loguru import logger

from bid_collector.spiders.base import BaseSpider, clean_content
from bid_collector.config import HEADERS


CATEGORY_CODE_MAP = {
    "003001": "采购公告",
    "003002": "变更公告",
    "003003": "候选人公示",
    "003004": "采购结果公示",
    "003005": "采购项目预公示",
}

CATEGORY_TO_BID_TYPE = {
    "003001": "招标公告",
    "003002": "变更公告",
    "003003": "中标公告",
    "003004": "中标公告",
    "003005": "招标公告",
}


class ChinaTowerSpider(BaseSpider):
    SOURCE = "中国铁塔"
    BASE_URL = "https://ebid.chinatowercom.cn/"

    def __init__(self):
        super().__init__(self.SOURCE)

    # ---- BaseSpider 抽象方法空实现 (run() 里自己写完整流程) ----
    def parse_list(self, html_or_dict): return []
    def parse_detail(self, html, url): return {}

    def fetch_list(self, page=1, **kwargs):
        """首页 SSR 直接吐所有分类的最新详情链接 (无需翻页)."""
        resp = self.session.get(self.BASE_URL, headers=HEADERS, timeout=15)
        if resp.status_code != 200:
            logger.warning(f"[{self.name}] 首页请求失败: {resp.status_code}")
            return []

        soup = BeautifulSoup(resp.text, "lxml")
        results = []
        seen_urls = set()

        for a in soup.find_all("a", href=True):
            href = a["href"]
            # 详情链接特征: /zgtt/gggs/{003001~003005}/日期/xxx.html
            m = re.match(r"^(/zgtt/gggs/(\d{6})/\d{8}/[^/]+\.html)$", href)
            if not m:
                continue
            cat_code = m.group(2)
            if cat_code not in CATEGORY_CODE_MAP:
                continue
            title = a.get_text(strip=True)
            if not title or len(title) < 6:
                continue
            full_url = urljoin(self.BASE_URL, href)
            if full_url in seen_urls:
                continue
            seen_urls.add(full_url)

            results.append({
                "url": full_url,
                "title": title,
                "category_code": cat_code,
                "category_name": CATEGORY_CODE_MAP.get(cat_code, "其他"),
                "bid_type": CATEGORY_TO_BID_TYPE.get(cat_code, "其他"),
                "publish_date_hint": None,
            })

        logger.info(f"[{self.name}] 首页解析到 {len(results)} 条详情链接")
        return results

    def fetch_detail(self, url):
        resp = self.session.get(url, headers=HEADERS, timeout=15)
        if resp.status_code != 200:
            return None
        return resp.text

    def _parse_detail_html(self, html, url):
        soup = BeautifulSoup(html, "lxml")

        # Title: .ewb-trade-title 优先 (铁塔详情页专用), 再其他选择器
        title = ""
        for sel in [".ewb-trade-title", ".detail-title", ".content-title", ".notice-title",
                    ".title", "h1", "h2", "h3"]:
            el = soup.select_one(sel)
            if el:
                t = el.get_text(strip=True)
                if t and len(t) > 6 and "铁塔电子采购平台" not in t:
                    title = t
                    break
        if not title:
            mt = soup.find("title")
            if mt:
                title = mt.get_text(strip=True).split("-")[0].strip()
        if "铁塔电子采购平台" in title:
            title = ""  # 站点标题 → 清掉

        # 发布时间 (铁塔特有的【信息时间：YYYY-MM-DD】格式)
        publish_date = None
        text = soup.get_text("\n", strip=True)
        m = re.search(r"信息时间[：:]\s*(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?)", text)
        if not m:
            m = re.search(r"(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?)", text)
        if m:
            ds = m.group(1).replace("年", "-").replace("月", "-").replace("日", "").replace("/", "-")
            try:
                publish_date = datetime.strptime(ds, "%Y-%m-%d").strftime("%Y-%m-%d")
            except ValueError:
                pass

        # 正文
        content = ""
        for sel in [".content", ".article-content", ".detail-content", "#content",
                    ".TRS_Editor", "article", ".news-content", ".ewb-trade-content"]:
            el = soup.select_one(sel)
            if el:
                c = clean_content(el)
                if c and len(c) > 100:
                    content = c
                    break

        # 采购人/招标人
        buyer = None
        for kw in ["采购人", "招标人", "发包人", "建设单位"]:
            m = re.search(rf"{kw}[::]\s*([^\s<、，,；;（(]{{2,50}})", text)
            if m:
                buyer = m.group(1).strip()
                break

        return {
            "title": title,
            "content": content,
            "publish_date": publish_date,
            "buyer": buyer,
            "buyer_contact": None,
            "agent": None,
            "category": "通信服务类",
        }

    def run(self, max_pages=50, start_date=None, **kwargs):
        """
        max_pages 参数保持兼容, 但铁塔首页 SSR 只有约 25 条,
        所以实际上每次采集一轮就覆盖了. max_pages 没用但保留接口签名.
        """
        list_items = self.fetch_list()
        if not list_items:
            logger.warning(f"[{self.name}] 没有采集到列表项")
            return 0

        logger.info(f"[{self.name}] 开始采集详情, 共 {len(list_items)} 条")
        saved = 0
        import time
        for idx, item in enumerate(list_items, 1):
            try:
                html = self.fetch_detail(item["url"])
                if not html:
                    logger.debug(f"[{self.name}] [{idx}/{len(list_items)}] fetch 为空")
                    continue
                detail = self._parse_detail_html(html, item["url"])
                if not detail or not detail.get("title"):
                    logger.debug(f"[{self.name}] [{idx}/{len(list_items)}] 详情为空, 跳过")
                    continue

                bid_data = {
                    "url": item["url"],
                    "title": detail["title"],
                    "content": detail.get("content", ""),
                    "publish_date": detail.get("publish_date"),
                    "category": detail.get("category", item.get("category_name")),
                    "notice_nature": item.get("bid_type", "其他"),
                    "buyer": detail.get("buyer"),
                    "buyer_contact": detail.get("buyer_contact"),
                    "agent": detail.get("agent"),
                }
                if self.save_bid(bid_data):
                    saved += 1
                    logger.info(f"[{self.name}] ✓ [{idx}/{len(list_items)}] [{item.get('category_name','')}] {detail['title'][:50]}")
                else:
                    logger.debug(f"[{self.name}] 跳过重复 [{idx}] {detail['title'][:30]}")
            except Exception as e:
                logger.warning(f"[{self.name}] [{idx}/{len(list_items)}] 采集异常: {e}")
            finally:
                import time
                time.sleep(0.5)

        logger.info(f"[{self.name}] ========== 采集完成 ==========\n  处理: {len(list_items)} 条, 保存: {saved} 条")
        return saved
