"""
中国邮政电子采购与供应平台爬虫
首页: https://cg.11185.cn/

技术链路:
  列表:
    1. 首页 SSR 直接吐所有分类的最新详情链接
       /biddingBulletin/YYYY-MM-DD/数字.html        → 采购信息
       /candidateBulletin/YYYY-MM-DD/数字.html       → 候选人公示
    2. 列表页 ?page=N&categoryId=N 分页翻页
       categoryId=88 采购信息  categoryId=90 候选公示  categoryId=91 成交结果
  详情: requests 直连 SSR, .topTitle 即公告标题, 有发布时间, 正文标准结构
"""
import re
import time
from datetime import datetime
from urllib.parse import urljoin
from bs4 import BeautifulSoup
from loguru import logger

from bid_collector.spiders.base import BaseSpider, clean_content
from bid_collector.config import HEADERS


CATEGORY_MAP = {
    "/biddingBulletin/": ("采购信息", "招标公告"),
    "/candidateBulletin/": ("候选人公示", "中标公告"),
    "/resultBulletin/": ("成交结果", "中标公告"),
    "/changeBulletin/": ("变更公告", "变更公告"),
    "/stopBulletin/": ("废标公告", "废标公告"),
}

# categoryId → 中文 (用于列表页翻页)
LIST_CATEGORIES = [
    (88, "采购信息"),
    (90, "候选人公示"),
    (91, "成交结果"),
    (93, "废标公告"),
]


class ChinaPostSpider(BaseSpider):
    SOURCE = "中国邮政电子采购"
    BASE_URL = "https://cg.11185.cn/"

    def __init__(self):
        super().__init__(self.SOURCE)

    # ---- BaseSpider 抽象方法空实现 ----
    def parse_list(self, html_or_dict): return []
    def parse_detail(self, html, url): return {}

    def fetch_list(self, page=1, **kwargs):
        """首页 SSR + 列表页翻页, 汇总所有分类详情链接."""
        results = []
        seen_urls = set()

        # 1. 首页 SSR
        try:
            r = self.session.get(self.BASE_URL, headers=HEADERS, timeout=15)
            if r.status_code == 200:
                soup = BeautifulSoup(r.text, "lxml")
                for a in soup.find_all("a", href=True):
                    href = a["href"]
                    if not href.endswith(".html"):
                        continue
                    cat = None
                    for pat, (cn_name, bid_type) in CATEGORY_MAP.items():
                        if pat in href:
                            cat = (cn_name, bid_type)
                            break
                    if not cat:
                        continue
                    title = a.get_text(strip=True)
                    if not title or len(title) < 8:
                        continue
                    full_url = urljoin(self.BASE_URL, href)
                    if full_url in seen_urls:
                        continue
                    seen_urls.add(full_url)
                    results.append({
                        "url": full_url, "title": title,
                        "category_name": cat[0], "bid_type": cat[1],
                    })
        except Exception as e:
            logger.warning(f"[{self.name}] 首页 SSR 失败: {e}")

        # 2. 列表页翻页 (前 N 页, 每页约 20 条)
        max_list_pages = min(page, 5)  # 默认最多翻 5 页列表
        for cat_id, cat_name in LIST_CATEGORIES:
            for p in range(1, max_list_pages + 1):
                list_url = (
                    f"https://cg.11185.cn/zgyzcms/category/"
                    f"bulletinList.html?dates=300&categoryId={cat_id}&page={p}"
                )
                try:
                    r = self.session.get(list_url, headers=HEADERS, timeout=12)
                    if r.status_code != 200:
                        continue
                    soup = BeautifulSoup(r.text, "lxml")
                    # 列表页详情链接: href 含 /biddingBulletin/ 或直接 .html
                    for a in soup.find_all("a", href=True):
                        href = a["href"]
                        if not href.endswith(".html"):
                            continue
                        if "/biddingBulletin/" not in href and "/candidateBulletin/" not in href \
                                and "/resultBulletin/" not in href and "/changeBulletin/" not in href:
                            continue
                        full_url = urljoin(self.BASE_URL, href)
                        if full_url in seen_urls:
                            continue
                        seen_urls.add(full_url)
                        title = a.get_text(strip=True)
                        if not title or len(title) < 8:
                            # 列表页 h1 直接就是公告标题!
                            # (这个 fallback 偶尔没值, 忽略)
                            continue
                        # 从 URL 路径判断公告类型
                        bid_type = "招标公告"
                        for pat, (cn, bt) in CATEGORY_MAP.items():
                            if pat in href:
                                cat_name = cn
                                bid_type = bt
                                break
                        results.append({
                            "url": full_url, "title": title,
                            "category_name": cat_name, "bid_type": bid_type,
                        })
                except Exception as e:
                    logger.debug(f"[{self.name}] 列表页 {list_url} 失败: {e}")
                time.sleep(0.4)

        logger.info(f"[{self.name}] 共发现 {len(results)} 条详情链接")
        return results

    def fetch_detail(self, url):
        resp = self.session.get(url, headers=HEADERS, timeout=15)
        if resp.status_code != 200:
            return None
        return resp.text

    def _parse_detail_html(self, html, url):
        soup = BeautifulSoup(html, "lxml")

        # Title 黑名单 (站点名 / 面包屑导航)
        SITE_TITLE_BLACKLIST = [
            "中国邮政电子采购与供应平台",
            "中国邮政集团", "中国邮政", "公告内容",
        ]

        # Title: .topTitle 优先 (中国邮政详情页专用), 再 h1/h2/h3
        title = ""
        for sel in [".topTitle", ".notice-title", ".article-title"]:
            el = soup.select_one(sel)
            if el:
                t = el.get_text(strip=True)
                if t and len(t) > 8 and not any(b in t for b in SITE_TITLE_BLACKLIST):
                    title = t
                    break
        if not title:
            for tag in ["h1", "h2", "h3"]:
                for el in soup.find_all(tag):
                    t = el.get_text(strip=True)
                    if t and len(t) > 8 and not any(b in t for b in SITE_TITLE_BLACKLIST):
                        title = t
                        break
                if title:
                    break
        if not title:
            mt = soup.find("title")
            if mt:
                t = mt.get_text(strip=True).split("-")[0].strip()
                if t and not any(b in t for b in SITE_TITLE_BLACKLIST):
                    title = t

        # 发布时间
        publish_date = None
        text = soup.get_text("\n", strip=True)
        m = re.search(r"发布时间[：:]\s*(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?)", text)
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
                    ".TRS_Editor", "article", ".news-content", ".notice-content"]:
            el = soup.select_one(sel)
            if el:
                c = clean_content(el)
                if c and len(c) > 100:
                    content = c
                    break

        # 采购人/招标人
        buyer = None
        for kw in ["采购人", "招标人", "发包人", "建设单位", "采购单位"]:
            m = re.search(rf"{kw}[::]\s*([^\s<、，,；;（(]{{2,50}})", text)
            if m:
                buyer = m.group(1).strip()
                break

        return {
            "title": title, "content": content, "publish_date": publish_date,
            "buyer": buyer, "buyer_contact": None, "agent": None,
            "category": "邮政服务类",
        }

    def run(self, max_pages=50, start_date=None, **kwargs):
        list_items = self.fetch_list(page=max_pages or 3)
        if not list_items:
            logger.warning(f"[{self.name}] 没有采集到列表项")
            return 0

        logger.info(f"[{self.name}] 开始采集详情, 共 {len(list_items)} 条")
        saved = 0
        for idx, item in enumerate(list_items, 1):
            try:
                html = self.fetch_detail(item["url"])
                if not html:
                    continue
                detail = self._parse_detail_html(html, item["url"])
                if not detail or not detail.get("title"):
                    logger.debug(f"[{self.name}] [{idx}/{len(list_items)}] 无 title, 跳过")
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
                logger.warning(f"[{self.name}] [{idx}/{len(list_items)}] 异常: {e}")
            time.sleep(0.4)

        logger.info(f"[{self.name}] ========== 采集完成 ==========\n  处理: {len(list_items)} 条, 保存: {saved} 条")
        return saved
