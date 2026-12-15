"""
中国烟草电子采购平台爬虫
https://cgjy.tobacco.com.cn/

技术链路:
  列表: 分类列表页 SSR, 详情链接模式 /{分类}/数字.jhtml
    /zbNotice/index.jhtml          → 公开招标 (17266 条)
    /competition/index.jhtml       → 非公开招标 (6438 条)
    /zgysgg/index.jhtml            → 资格预审 (3 条)
  详情: requests 直连 SSR, <h2> 即公告标题, 发布时间/招标人/正文结构完整
  翻页: ?page=N (JSP 模式, 首页 10 条)
"""
import re
import time
from datetime import datetime
from urllib.parse import urljoin
from bs4 import BeautifulSoup
from loguru import logger

from bid_collector.spiders.base import BaseSpider, clean_content
from bid_collector.config import HEADERS


CATEGORY_CONFIGS = [
    # (路径, 中文分类名, 公告类型)
    ("/zbNotice/index.jhtml", "公开招标", "招标公告"),
    ("/competition/index.jhtml", "非公开招标", "中标公告"),
    ("/zgysgg/index.jhtml", "资格预审", "招标公告"),
]

# 详情 URL 前缀 → 中文分类
URL_CATEGORY_MAP = {
    "/zchwzb/": ("公开招标", "货物类-公开招标"),
    "/zcfwzb/": ("公开招标", "服务类-公开招标"),
    "/zjhwzb/": ("公开招标", "工程类-公开招标"),
    "/jzhwzb/": ("非公开招标", "货物类-竞争谈判"),
    "/jzfwzb/": ("非公开招标", "服务类-竞争谈判"),
    "/zjhwzb/": ("非公开招标", "工程类-竞争谈判"),
    "/zbhwzb/": ("资格预审", "货物类-预审"),
    "/zbfwzb/": ("资格预审", "服务类-预审"),
    "/zbgcg/": ("资格预审", "工程类-预审"),
}


class TobaccoSpider(BaseSpider):
    SOURCE = "中国烟草电子采购"
    BASE_URL = "https://cgjy.tobacco.com.cn"

    def __init__(self):
        super().__init__(self.SOURCE)

    def parse_list(self, html_or_dict): return []
    def parse_detail(self, html, url): return {}

    def fetch_list(self, page=1, **kwargs):
        results = []
        seen_urls = set()
        max_pages_per_cat = min(page, 3)  # 默认每分类翻 3 页

        for cat_path, cat_name, bid_type in CATEGORY_CONFIGS:
            for p in range(1, max_pages_per_cat + 1):
                list_url = f"{self.BASE_URL}{cat_path}?page={p}"
                try:
                    r = self.session.get(list_url, headers=HEADERS, timeout=12)
                    if r.status_code != 200:
                        continue
                    soup = BeautifulSoup(r.text, "lxml")
                    for a in soup.find_all("a", href=True):
                        href = a["href"]
                        if not href.endswith(".jhtml"):
                            continue
                        if any(sep in href for sep in ["/zbNotice/", "/competition/", "/zgysgg/"]):
                            continue  # 跳过分类入口
                        # 详情链接必须含数字.jhtml
                        if not re.search(r"\d+\.jhtml$", href):
                            continue
                        full_url = urljoin(self.BASE_URL, href)
                        if full_url in seen_urls:
                            continue
                        seen_urls.add(full_url)

                        # 清理链接文本: 去掉 "货物/服务" 前缀 + "发布日期:..." 后缀
                        raw_title = a.get_text("\n", strip=True)
                        title_lines = [l.strip() for l in raw_title.split("\n") if l.strip()]
                        title = ""
                        for line in title_lines:
                            if "发布日期" in line or "发布时间" in line:
                                continue
                            # 跳过货物/服务标签 (但要和标题连起来)
                            if line in ("货物", "服务", "工程"):
                                continue
                            if len(line) > 6:
                                title = line
                                break
                        if not title or len(title) < 8:
                            continue

                        # 从 URL 判断细分分类
                        sub_cat, sub_type = cat_name, bid_type
                        for url_pat, (sc, st) in URL_CATEGORY_MAP.items():
                            if url_pat in href:
                                sub_cat, sub_type = sc, st
                                break

                        results.append({
                            "url": full_url, "title": title,
                            "category_name": sub_cat, "bid_type": sub_type,
                        })
                except Exception as e:
                    logger.debug(f"[{self.name}] 列表页 {list_url} 失败: {e}")
                time.sleep(0.5)

        logger.info(f"[{self.name}] 共发现 {len(results)} 条详情链接")
        return results

    def fetch_detail(self, url):
        resp = self.session.get(url, headers=HEADERS, timeout=15)
        if resp.status_code != 200:
            return None
        return resp.text

    def _parse_detail_html(self, html, url, title_from_list=None):
        soup = BeautifulSoup(html, "lxml")

        # Title: 详情页 <h2> 就是干净公告标题
        title = title_from_list or ""
        if not title:
            for tag in ["h2", "h1", "h3"]:
                for el in soup.find_all(tag):
                    t = el.get_text(strip=True)
                    if t and len(t) > 8 and "招标项目" not in t:
                        title = t
                        break
                if title:
                    break

        # 发布时间 (烟草特有的"发布时间：YYYY-MM-DD HH:MM:SS"格式)
        publish_date = None
        text = soup.get_text("\n", strip=True)
        m = re.search(r"发布时间[：:]\s*(\d{4}[-/年]\d{1,2}[-/月]\d{1,2})", text)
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
                    ".TRS_Editor", "article", ".notice-content"]:
            el = soup.select_one(sel)
            if el:
                c = clean_content(el)
                if c and len(c) > 100:
                    content = c
                    break

        # 招标人
        buyer = None
        for kw in ["招标人", "采购人", "发包人", "建设单位"]:
            m = re.search(rf"{kw}[：:]\s*([^\s<、，,；;（(]{{2,50}})", text)
            if m:
                buyer = m.group(1).strip()
                break

        return {
            "title": title, "content": content, "publish_date": publish_date,
            "buyer": buyer, "buyer_contact": None, "agent": None,
            "category": "烟草类",
        }

    def run(self, max_pages=30, start_date=None, **kwargs):
        list_items = self.fetch_list(page=max_pages or 3)
        if not list_items:
            logger.warning(f"[{self.name}] 没有列表项")
            return 0

        logger.info(f"[{self.name}] 开始采集 {len(list_items)} 条详情")
        saved = 0
        for idx, item in enumerate(list_items, 1):
            try:
                html = self.fetch_detail(item["url"])
                if not html:
                    continue
                detail = self._parse_detail_html(html, item["url"], title_from_list=item["title"])
                if not detail or not detail.get("title"):
                    logger.debug(f"[{self.name}] [{idx}] 无 title, 跳过")
                    continue

                bid_data = {
                    "url": item["url"],
                    "title": detail["title"],
                    "content": detail.get("content", ""),
                    "publish_date": detail.get("publish_date"),
                    "category": detail.get("category"),
                    "notice_nature": item.get("bid_type", "招标公告"),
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
                logger.warning(f"[{self.name}] [{idx}] 异常: {e}")
            time.sleep(0.4)

        logger.info(f"[{self.name}] ========== 完成 ==========\n  处理: {len(list_items)} 条, 保存: {saved} 条")
        return saved
