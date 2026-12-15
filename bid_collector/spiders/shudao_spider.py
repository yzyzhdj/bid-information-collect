"""
蜀道集团集中招标采购平台爬虫
https://ztb.shudaolink.com/zbgg/zhaobiao.html

技术链路:
  列表: 列表页 SSR, 详情链接模式 /zbgg/YYYYMMDD/UUID.html, 翻页需额外探测
  详情: requests 直连 SSR, h3 混了项目编号 + 标题 → 用列表页 a.text 作 title 更干净
  特点: 前几条的 a.text 开头混了纯字母数字的项目编号 (CJYSJZHXM...), 跳过首字符是字母+数字的
"""
import re
import time
from datetime import datetime
from urllib.parse import urljoin
from bs4 import BeautifulSoup
from loguru import logger

from bid_collector.spiders.base import BaseSpider, clean_content
from bid_collector.config import HEADERS


LIST_URL = "https://ztb.shudaolink.com/zbgg/zhaobiao.html"


class ShudaoSpider(BaseSpider):
    SOURCE = "蜀道集团招标"
    BASE_URL = "https://ztb.shudaolink.com/"

    def __init__(self):
        super().__init__(self.SOURCE)

    def parse_list(self, html_or_dict): return []
    def parse_detail(self, html, url): return {}

    def fetch_list(self, page=1, **kwargs):
        results = []
        seen_urls = set()

        r = self.session.get(LIST_URL, headers=HEADERS, timeout=15)
        if r.status_code != 200:
            logger.warning(f"[{self.name}] 列表请求失败: {r.status_code}")
            return results

        soup = BeautifulSoup(r.text, "lxml")
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if "/zbgg/" not in href or ".html" not in href:
                continue
            if href.endswith("zhaobiao.html") or href == "/zbgg/":
                continue
            full_url = urljoin(self.BASE_URL, href)
            if full_url in seen_urls:
                continue
            seen_urls.add(full_url)

            title = a.get_text(strip=True)
            # 蜀道坑: 部分 a.text 开头是项目编号 CJYSJZHXM... + 标题,
            # 去掉前导的纯字母数字串 (至少 10 个字母数字混排, 不含中文)
            m = re.match(r"^([A-Z0-9]{10,})", title)
            if m:
                title = title[m.end():].strip()
                # 去掉后续紧跟的 UUID 片段
                title = re.sub(r"^[A-Fa-f0-9-]{8,}\s*", "", title).strip()
            if not title or len(title) < 8:
                continue

            results.append({
                "url": full_url, "title": title,
                "category_name": "招标公告", "bid_type": "招标公告",
            })

        logger.info(f"[{self.name}] 列表解析到 {len(results)} 条")
        return results

    def fetch_detail(self, url):
        resp = self.session.get(url, headers=HEADERS, timeout=15)
        if resp.status_code != 200:
            return None
        return resp.text

    def _parse_detail_html(self, html, url, title_from_list=None):
        soup = BeautifulSoup(html, "lxml")

        # title: 优先用列表页传来的 (蜀道详情页 h3 混项目编号)
        title = title_from_list or ""
        if not title:
            for tag in ["h1", "h2", "h3"]:
                for el in soup.find_all(tag):
                    t = el.get_text(strip=True)
                    # 蜀道 h3 可能开头还是项目编号
                    m = re.match(r"^([A-Z0-9]{10,})", t)
                    if m:
                        t = t[m.end():].strip()
                    t = re.sub(r"^[A-Fa-f0-9-]{8,}\s*", "", t).strip()
                    if t and len(t) > 8 and "项目概况" not in t:
                        title = t
                        break
                if title:
                    break

        # 发布时间
        publish_date = None
        text = soup.get_text("\n", strip=True)
        m = re.search(r"发布时间[：:]\s*(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?)", text)
        if not m:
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
        for sel in [".detail", ".content", ".article-content", ".detail-content",
                    "#content", ".TRS_Editor", "article"]:
            el = soup.select_one(sel)
            if el:
                c = clean_content(el)
                if c and len(c) > 100:
                    content = c
                    break

        # 招标人
        buyer = None
        for kw in ["招标人", "采购人", "发包人", "建设单位", "招标代理"]:
            m = re.search(rf"{kw}[：:]\s*([^\s<、，,；;（(]{{2,50}})", text)
            if m:
                buyer = m.group(1).strip()
                break

        return {
            "title": title, "content": content, "publish_date": publish_date,
            "buyer": buyer, "buyer_contact": None, "agent": None,
            "category": "公路建设类",
        }

    def run(self, max_pages=30, start_date=None, **kwargs):
        list_items = self.fetch_list()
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
                    logger.info(f"[{self.name}] ✓ [{idx}/{len(list_items)}] {detail['title'][:50]}")
                else:
                    logger.debug(f"[{self.name}] 跳过重复 [{idx}] {detail['title'][:30]}")
            except Exception as e:
                logger.warning(f"[{self.name}] [{idx}] 异常: {e}")
            time.sleep(0.5)

        logger.info(f"[{self.name}] ========== 完成 ==========\n  处理: {len(list_items)} 条, 保存: {saved} 条")
        return saved
