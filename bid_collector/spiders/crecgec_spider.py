"""
中铁鲁班商务网爬虫 (中国中铁)
https://www.crecgec.com/

技术链路 (服务器端验证):
  列表: Playwright 渲染 SSR, 39 条 kw_links, 详情链接 .html 结尾
  详情: requests 直连 SSR ✅ (已验: 26KB 有 h1), 0.5s/条
  反爬: 无
  特点: 公告类型分 notice/zbgg (招标公告)/zhongbiao (中标结果) 等路径前缀
"""
import re
import time
from datetime import datetime
from urllib.parse import urljoin
from bs4 import BeautifulSoup
from loguru import logger

from bid_collector.spiders.base import BaseSpider, clean_content
from bid_collector.config import HEADERS


class CrecGecSpider(BaseSpider):
    SOURCE = "中铁鲁班商务网"
    BASE_URL = "https://www.crecgec.com/"

    def __init__(self):
        super().__init__(self.SOURCE)
        self._pw = None
        self._browser = None
        self._ctx = None

    def parse_list(self, html_or_dict): return []
    def parse_detail(self, html, url): return {}

    def _ensure_browser(self):
        if self._browser:
            return
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=True)
        self._ctx = self._browser.new_context(
            user_agent=HEADERS["User-Agent"],
            viewport={"width": 1280, "height": 800},
        )

    def _close_browser(self):
        try:
            if self._browser:
                self._browser.close()
            if self._pw:
                self._pw.stop()
        except Exception:
            pass
        self._browser = None
        self._pw = None
        self._ctx = None

    def fetch_list(self, page=1, **kwargs):
        """Playwright 渲染首页, 提取公告详情链接."""
        self._ensure_browser()
        results = []
        seen = set()
        try:
            page_obj = self._ctx.new_page()
            page_obj.goto(self.BASE_URL, wait_until="domcontentloaded", timeout=20000)
            page_obj.wait_for_timeout(4000)

            links = page_obj.evaluate("""() => {
                const as = document.querySelectorAll('a');
                const res = [];
                for (let a of as) {
                    const t = (a.innerText || '').trim();
                    const h = (a.href || '');
                    if (t.length > 10 && /(公告|招标|中标|采购|询价|谈判|通知)/.test(t)) {
                        res.push({t: t.substring(0, 100), h: h});
                    }
                }
                return res;
            }""")
            page_obj.close()

            for l in links:
                url = l["h"]
                if not url or "javascript:" in url or "#" == url:
                    continue
                if not url.startswith("http"):
                    url = urljoin(self.BASE_URL, url)
                if url in seen:
                    continue
                seen.add(url)
                # 只保留 .html 详情页 (跳过列表页)
                if "/list" in url or "/index" in url or url.endswith(".com/"):
                    continue

                title = l["t"]
                # 分类判断
                bid_type = "招标公告"
                cat_name = "招标公告"
                if "/zbgg/" in url:
                    cat_name, bid_type = "招标公告", "招标公告"
                elif "/zhongbiao" in url or "/result" in url:
                    cat_name, bid_type = "中标结果", "中标公告"
                elif "/notice" in url:
                    cat_name, bid_type = "通知公告", "其他"

                results.append({
                    "url": url, "title": title,
                    "category_name": cat_name, "bid_type": bid_type,
                })

        except Exception as e:
            logger.warning("[%s] Playwright list fail: %s" % (self.name, e))

        logger.info("[%s] Playwright list got %d detail links" % (self.name, len(results)))
        return results

    def fetch_detail(self, url):
        """先尝试 requests SSR, 失败回退 Playwright."""
        try:
            r = self.session.get(url, headers=HEADERS, timeout=12, allow_redirects=True)
            if r.status_code == 200 and len(r.text) > 3000:
                return ("requests", r.text)
        except Exception:
            pass
        # fallback: Playwright
        try:
            self._ensure_browser()
            page_obj = self._ctx.new_page()
            page_obj.goto(url, wait_until="domcontentloaded", timeout=15000)
            page_obj.wait_for_timeout(2000)
            html = page_obj.content()
            page_obj.close()
            return ("pw", html)
        except Exception as e:
            logger.debug("[%s] detail fetch fail %s: %s" % (self.name, url[:50], e))
            return None

    def _parse_detail_html(self, html, url, title_from_list=None):
        soup = BeautifulSoup(html, "lxml")

        # 始终优先从详情页 h1/h2 取标题 (列表页 a.text 可能是 tab 名/分类名)
        title = ""
        for tag in ["h1", "h2", "h3"]:
            el = soup.find(tag)
            if el:
                t = el.get_text(strip=True)
                if t and len(t) > 8:
                    title = t
                    break

        # h1 取不到才回退列表页 title
        if not title and title_from_list:
            title = title_from_list

        # 日期
        publish_date = None
        text = soup.get_text("\n", strip=True)
        m = re.search(r"(?:发布|信息|公告)时间[：:]\s*(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?)", text)
        if not m:
            m = re.search(r"(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?)", text[:1500])
        if m:
            ds = m.group(1).replace("年", "-").replace("月", "-").replace("日", "").replace("/", "-")
            try:
                publish_date = datetime.strptime(ds, "%Y-%m-%d").strftime("%Y-%m-%d")
            except ValueError:
                pass

        # 正文
        content = ""
        for sel in [".content", ".article", ".detail", "#content", ".news-content", ".TRS_Editor", "article"]:
            el = soup.select_one(sel)
            if el:
                c = clean_content(el)
                if c and len(c) > 100:
                    content = c
                    break

        # 招标人
        buyer = None
        for kw in ["招标人", "采购人", "发包人", "建设单位"]:
            m = re.search(r"%s[：:]\s*([^\s<、，,；;（(]{2,50})" % kw, text)
            if m:
                buyer = m.group(1).strip()
                break

        return {
            "title": title, "content": content, "publish_date": publish_date,
            "buyer": buyer, "category": "铁路工程类",
        }

    def run(self, max_pages=30, start_date=None, **kwargs):
        list_items = self.fetch_list()
        if not list_items:
            self._close_browser()
            logger.warning("[%s] no list" % self.name)
            return 0

        logger.info("[%s] collecting %d details" % (self.name, len(list_items)))
        saved = 0
        for idx, item in enumerate(list_items, 1):
            try:
                res = self.fetch_detail(item["url"])
                if not res:
                    continue
                source, html = res
                detail = self._parse_detail_html(html, item["url"], title_from_list=item["title"])
                if not detail or not detail.get("title"):
                    continue

                bid_data = {
                    "url": item["url"],
                    "title": detail["title"],
                    "content": detail.get("content", ""),
                    "publish_date": detail.get("publish_date"),
                    "category": detail.get("category"),
                    "notice_nature": item.get("bid_type", "招标公告"),
                    "buyer": detail.get("buyer"),
                }
                if self.save_bid(bid_data):
                    saved += 1
                    src_tag = "[PW]" if source == "pw" else "[RQ]"
                    logger.info("[%s] ✓ %s [%d/%d] %s %s" % (
                        self.name, src_tag, idx, len(list_items), item.get("category_name", ""), detail["title"][:50]))
            except Exception as e:
                logger.warning("[%s] [%d] err: %s" % (self.name, idx, e))
            time.sleep(0.5)

        self._close_browser()
        logger.info("[%s] ========== DONE ==========\n  total: %d, saved: %d" % (self.name, len(list_items), saved))
        return saved
