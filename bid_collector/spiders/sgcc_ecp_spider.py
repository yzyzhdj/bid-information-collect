"""
国家电网新一代电子商务平台 ECP2.0
https://ecp.sgcc.com.cn/

技术链路 (服务器端验证):
  列表: Playwright 渲染, kw_links=67, h1=True (标题正确)
  详情: 待 SSR 探测, 当前先用 PW 兜底, requests 成功则自动切换
  反爬: 无明显拦截
"""
import re
import time
from datetime import datetime
from urllib.parse import urljoin
from bs4 import BeautifulSoup
from loguru import logger

from bid_collector.spiders.base import BaseSpider, clean_content
from bid_collector.config import HEADERS


class SgccEcpSpider(BaseSpider):
    SOURCE = "国家电网电子商务平台"
    BASE_URL = "https://ecp.sgcc.com.cn/"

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

    _TABS = ["招标公告及投标邀请书", "采购公告", "竞价公告", "资格预审公告",
             "推荐中标候选人公示", "中标（成交）结果公告", "年度采购计划预安排"]

    def fetch_list(self, page=1, **kwargs):
        """Playwright 渲染首页公告区, 多 tab 逐个扫."""
        self._ensure_browser()
        results = []
        seen = set()
        try:
            page_obj = self._ctx.new_page()
            page_obj.goto(self.BASE_URL, wait_until="domcontentloaded", timeout=20000)
            page_obj.wait_for_timeout(5000)

            def _scan_links():
                return page_obj.evaluate("""() => {
                    const as = document.querySelectorAll('a');
                    const res = [];
                    for (let a of as) {
                        const t = (a.innerText || '').trim();
                        // 必须用 getAttribute('href') - a.href 返回浏览器计算后的完整 URL
                        // 而我们要的是 DOM 原始属性值 '#/doc/doci-win/...'
                        const h = a.getAttribute('href') || '';
                        if (t.length > 10 && /(公告|招标|中标|采购|变更|结果|资格预审|候选人)/.test(t)) {
                            res.push({t: t.substring(0, 100), h: h});
                        }
                    }
                    return res;
                }""")

            # 先扫默认 tab (首页"重要通知"区的详情链接)
            for l in _scan_links():
                self._collect_link(l, seen, results)

            # 逐个点 tab 扫
            for tab in self._TABS:
                try:
                    page_obj.evaluate("""(tabName) => {
                        const tabs = document.querySelectorAll('a, li, span, div');
                        for (let t of tabs) {
                            if ((t.innerText || '').trim() === tabName) {
                                t.click(); break;
                            }
                        }
                    }""", tab)
                    page_obj.wait_for_timeout(1500)
                    for l in _scan_links():
                        self._collect_link(l, seen, results, tab_name=tab)
                except Exception:
                    continue

            page_obj.close()

        except Exception as e:
            logger.warning("[%s] Playwright list fail: %s" % (self.name, e))

        logger.info("[%s] Playwright list got %d links" % (self.name, len(results)))
        return results

    def _collect_link(self, l, seen, results, tab_name=""):
        """校验 + 收集单条链接 (去重 + list hash 过滤 + 分类)."""
        url = l["h"]
        if not url or "javascript:" in url or url.startswith("mailto:"):
            return
        # getAttribute('href') 返回的是相对 hash 路径 '#/doc/...' 或 '#/list/...'
        # 过滤 list hash (列表路由, 不能渲染详情)
        if url.startswith("#") and (url.startswith("#/list/") or url.startswith("#/list-")):
            return
        # 只保留详情 hash 路由
        if url.startswith("#") and not (url.startswith("#/doc/") or url.startswith("#/notice/")):
            return
        # 补全完整 URL
        if url.startswith("#"):
            url = self.BASE_URL.rstrip("/") + "/portal/" + url
        elif not url.startswith("http"):
            url = urljoin(self.BASE_URL, url)
        if url in seen:
            return
        seen.add(url)
        if "sgcc.com.cn/" not in url:
            return

        title = l["t"]
        # 「年度采购计划预安排」tab 下的公告统一归入招标预告(招标计划)
        bid_type = "招标预告" if tab_name == "年度采购计划预安排" else "招标公告"
        if "变更" in title or "更正" in title:
            bid_type = "变更公告"
        elif "中标" in title or "成交" in title or "候选人" in title or "结果" in title:
            bid_type = "中标公告"
        elif "资格预审" in title:
            bid_type = "资格预审"

        results.append({
            "url": url, "title": title,
            "category_name": "国网" + bid_type, "bid_type": bid_type,
        })

    def fetch_detail(self, url):
        """Hash 路由 SPA 直接 Playwright, 普通 URL 先试 requests SSR."""
        # 国网 URL 全是 hash 路由 (/#/list/list-com/...), requests 拿 SPA 空壳没用
        is_hash_route = "#" in url and not url.endswith("#")
        if not is_hash_route:
            try:
                r = self.session.get(url, headers=HEADERS, timeout=12, allow_redirects=True)
                if r.status_code == 200 and len(r.text) > 3000:
                    return ("requests", r.text)
            except Exception:
                pass
        try:
            self._ensure_browser()
            page_obj = self._ctx.new_page()
            page_obj.goto(url, wait_until="domcontentloaded", timeout=15000)
            page_obj.wait_for_timeout(3000)  # SPA 渲染等一下
            html = page_obj.content()
            page_obj.close()
            return ("pw", html)
        except Exception as e:
            logger.debug("[%s] detail fail %s: %s" % (self.name, url[:50], e))
            return None

    _BAD_TITLES = {
        "单一来源采购事前公示", "年度采购计划预安排", "招标公告及投标邀请书",
        "推荐中标候选人公示", "中标(成交)结果公告", "中标（成交）结果公告",
        "物资主数据修订公告", "招标公告", "变更公告", "中标公告",
        "资格预审", "采购公告", "公告", "通知",
    }

    def _parse_detail_html(self, html, url, title_from_list=None):
        soup = BeautifulSoup(html, "lxml")

        # 始终优先从详情页 h1/h2 取标题 (列表页 a.text 可能是 tab 名)
        title = ""
        for tag in ["h1", "h2"]:
            el = soup.find(tag)
            if el:
                t = el.get_text(strip=True)
                if t and len(t) > 8 and t not in self._BAD_TITLES:
                    title = t
                    break

        # h1 取不到才回退列表页 title
        if not title and title_from_list:
            if title_from_list not in self._BAD_TITLES:
                title = title_from_list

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

        content = ""
        for sel in [".content", ".article", ".detail", "#content", ".news-content", ".TRS_Editor", ".notice-content", ".margin-t-15"]:
            el = soup.select_one(sel)
            if el:
                c = clean_content(el)
                if c and len(c) > 100:
                    content = c
                    break

        buyer = None
        for kw in ["招标人", "采购人", "发包人", "建设单位", "招标代理机构"]:
            m = re.search(r"%s[：:]\s*([^\s<、，,；;（(]{2,50})" % kw, text)
            if m:
                buyer = m.group(1).strip()
                break

        return {
            "title": title, "content": content, "publish_date": publish_date,
            "buyer": buyer, "category": "电力能源",
        }

    def run(self, max_pages=50, start_date=None, **kwargs):
        list_items = self.fetch_list()
        if not list_items:
            self._close_browser()
            logger.warning("[%s] no list" % self.name)
            return 0

        # 去重 + 截断
        seen_urls = set()
        unique = []
        for it in list_items:
            if it["url"] not in seen_urls:
                seen_urls.add(it["url"])
                unique.append(it)
        list_items = unique[:max_pages]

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
                    "bid_type": item.get("bid_type", "招标公告"),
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
