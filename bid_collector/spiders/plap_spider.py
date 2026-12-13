"""军队采购网 (plap.mil.cn) 采集器

技术档案:
  - API: GET /freecms/rest/v1/notice/selectInfoMoreChannel.do
  - 分页: currPage + pageSize (默认 20/页)
  - RSA 加密: 不需要 (服务器未校验 nsssjss 头)
  - 总量: total=49087 (全分类, 20 条/页 → 2455 页)
  - 列表字段: title/noticeTime/regionName/noticeType/purchaseManner/purchaseNature/pageurl/openTenderCode
  - 详情页: /freecms/site/juncai/{channelPagemark}/info/{year}/{hash}.html
  - 反爬: 弱 (公开 API, 无频控, 1s 延迟足够)
"""
import re, time, json, hashlib, logging
from datetime import datetime, timedelta

import requests, urllib3
urllib3.disable_warnings()

from ..db.mysql_helper import MySQLManager
from .base import BaseSpider

logger = logging.getLogger(__name__)


PLAP_BASE = "https://www.plap.mil.cn"
PLAP_API = "/freecms/rest/v1/notice/selectInfoMoreChannel.do"
DETAIL_API = "/freecms/rest/v1/notice/getNotice.do"  # 可能? 详情也可能有 API

# noticeType 分类映射 (JS 代码里的 hardcode)
NOTICE_TYPE_MAP = {
    "00101": "政府采购",
    "00102": "采购公告",
    "00103": "公开招标",
    "001024": "中标结果公示",  # 从实际 API 里看到
    "206011": "装备采购",
    "201023": "地方采购",
}

# purchaseManner 映射
PURCHASE_MANNER = {
    "1": "公开招标", "2": "邀请招标", "3": "竞争性谈判",
    "4": "询价", "5": "单一来源", "6": "竞争性磋商", "9": "其他",
}

# purchaseNature 映射
PURCHASE_NATURE = {"1": "货物", "2": "工程", "3": "服务"}


class PlapSpider(BaseSpider):
    """军队采购网爬虫."""

    name = "军队采购网"
    source = "军队采购网"
    source_url = "https://www.plap.mil.cn/"

    def __init__(self):
        super().__init__("军队采购网")
        self.source = "军队采购网"
        self.source_url = "https://www.plap.mil.cn/"
        # 军队采购网用自己的 session (不用 base 的代理池, 因为不走 PROXY_ENABLED 逻辑)
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 Chrome/125.0.0.0 Safari/537.36"),
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Referer": f"{PLAP_BASE}/freecms-glht/site/juncai/cggg/index.html",
        })
        self.page_size = 20

    # ---------- 列表 API ----------

    def fetch_list(self, page=1, notice_type="", max_retries=3, **kwargs):
        """调列表 API, 返回 JSON dict 或 None."""
        params = {
            "siteId": "", "channel": "",
            "currPage": page, "pageSize": self.page_size,
            "noticeType": notice_type,
            "regionCode": "", "purchaseManner": "",
            "title": "", "openTenderCode": "",
            "operationStartTime": "", "operationEndTime": "",
            "selectTimeName": "", "cityOrArea": "",
            "productCategoryName": "", "purchaseNature": "",
            "punishType": "",
        }
        url = PLAP_BASE + PLAP_API
        for attempt in range(1, max_retries + 1):
            try:
                r = self.session.get(
                    url, params=params, verify=False, timeout=15
                )
                if r.status_code == 200:
                    j = r.json()
                    # 结构: {total, code, msg, data: [...]}
                    items = j.get("data") or []
                    return j  # 整个 dict 让调用方判断
                logger.warning(f"[军队采购网] page={curr_page} HTTP {r.status_code}, retry {attempt}")
            except Exception as e:
                logger.warning(f"[军队采购网] page={curr_page} 请求异常 {e}, retry {attempt}")
            time.sleep(2 * attempt)
        return None

    # ---------- 抽象方法 (基类要求, plap 自己的 run() 不走基类流程) ----------

    def parse_list(self, html_or_dict):
        """基类要求: plap 返回 JSON dict, 直接复用 parse_list_items."""
        if isinstance(html_or_dict, dict):
            return self.parse_list_items(html_or_dict)
        return []

    def parse_detail(self, html, url):
        """基类要求: plap 自己的 run() 已内嵌正文抓取, 这里返回空 dict."""
        return {}

    # ---------- 详情页 ----------

    def fetch_detail(self, pageurl):
        """用列表页返回的 pageurl 抓详情 HTML, 抽正文."""
        if not pageurl:
            return {}
        url = pageurl if pageurl.startswith("http") else PLAP_BASE + pageurl
        try:
            r = self.session.get(url, verify=False, timeout=15)
            if r.status_code != 200:
                return {}
            html = r.text
            # 抽正文 - plap 详情页的 content div 可能有不同 class
            content = ""
            for cls in ["notice_content", "article_content", "content", "main_text"]:
                m = re.search(
                    rf'class="[^"]*{cls}[^"]*"[^>]*>(.*?)</(?:div|section)',
                    html, re.S
                )
                if m:
                    content = re.sub(r'<[^>]+>', '\n', m.group(1))
                    content = re.sub(r'\n\s*\n', '\n', content).strip()
                    break
            if not content:
                # fallback: 所有 <p> 合并
                p_texts = re.findall(r'<p[^>]*>(.*?)</p>', html, re.S)
                content = '\n'.join(
                    re.sub(r'<[^>]+>', '', p).strip()
                    for p in p_texts if p.strip()
                )
            return {"content": content[:50000]}
        except Exception as e:
            logger.debug(f"[军队采购网] 详情页异常 {pageurl}: {e}")
            return {}

    # ---------- 解析 ----------

    def _parse_date(self, s):
        """noticeTime '2026-12-13 12:13:02' → '2026-12-13'."""
        if not s:
            return None
        m = re.match(r'(\d{4}-\d{2}-\d{2})', s)
        return m.group(1) if m else None

    def parse_list_items(self, api_dict):
        """把 API 返回的 data[] 转成 save_bid 可接受的 dict 列表."""
        items = api_dict.get("data") or []
        parsed = []
        for it in items:
            title = (it.get("title") or "").strip()
            pageurl = it.get("pageurl") or ""
            if not title or not pageurl:
                continue

            publish_date = self._parse_date(it.get("noticeTime"))
            notice_type_code = it.get("noticeType") or ""
            notice_type = NOTICE_TYPE_MAP.get(notice_type_code, notice_type_code)
            purchase_manner_code = it.get("purchaseManner") or ""
            purchase_manner = PURCHASE_MANNER.get(purchase_manner_code, purchase_manner_code)
            purchase_nature_code = it.get("purchaseNature") or ""
            purchase_nature = PURCHASE_NATURE.get(purchase_nature_code, purchase_nature_code)

            item = {
                "source": self.source,
                "title": title,
                "url": pageurl if pageurl.startswith("http") else PLAP_BASE + pageurl,
                "province": it.get("regionName") or "",
                "project_number": it.get("openTenderCode") or "",
                "publish_date": publish_date,
                "bid_type": notice_type,        # 公告类型
                "bidding_method": purchase_manner,  # 招标方式
                "category": purchase_nature,     # 采购分类 (货物/工程/服务)
                "budget": it.get("budget") or it.get("successfulMoney") or "",
                # 详情页回来再填 content
                "_detail_pageurl": pageurl,
            }
            parsed.append(item)
        return parsed

    # ---------- 主流程 ----------

    def run(self, max_pages=None, start_date=None, **kwargs):
        """
        军队采购网: noticeType 留空拿全部分类, 翻到 max_pages.
        服务器 IP 无反爬, 1s 间隔足够.
        """
        if max_pages is None:
            max_pages = 30  # 30 × 20 = 600 条/轮 (总量 49087, 跑不完, 但够积极)
        if max_pages > 100:
            max_pages = 100  # 翻太多容易触发风控 (虽然目前没看到)

        saved_total = 0
        page = 1
        seen_urls = set()

        logger.info(
            f"[军队采购网] 开始采集, max_pages={max_pages}, "
            f"起始日期={start_date or '(不过滤)'}"
        )

        while page <= max_pages:
            j = self.fetch_list(curr_page=page)
            if not j:
                logger.error(f"[军队采购网] page={page} API 无响应, 终止")
                break

            items = j.get("data") or []
            total = j.get("total") or 0
            logger.info(
                f"[军队采购网] 第 {page}/{max_pages} 页, "
                f"total={total}, 返回 {len(items)} 条"
            )

            if not items:
                logger.info("[军队采购网] 本页无数据, 结束")
                break

            # 解析 + 去重
            parsed = self.parse_list_items(j)
            new_items = []
            for it in parsed:
                url = it["url"]
                url_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()
                if url_hash in seen_urls:
                    continue
                seen_urls.add(url_hash)
                # 可选: 详情页正文 (API 没给 content)
                detail = self.fetch_detail(it.pop("_detail_pageurl"))
                it["content"] = detail.get("content", "")
                new_items.append(it)

            if not new_items:
                logger.info(f"[军队采购网] page={page} 全部已存在, 继续翻页")
                page += 1
                time.sleep(1)
                continue

            # 入库
            for it in new_items:
                try:
                    n = self.save_bid(it)
                    if n > 0:
                        saved_total += 1
                        logger.debug(f"[军队采购网] ✓ {it['title'][:40]}")
                except Exception as e:
                    logger.error(f"[军队采购网] 入库异常: {e}")

            page += 1
            time.sleep(1)  # 1s 翻页间隔

        logger.info(
            f"[军队采购网] 采集完成, 共保存 {saved_total} 条 (翻 {page-1} 页)"
        )
        return saved_total


# 模块级自检
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    spider = PlapSpider()
    count = spider.run(max_pages=2)
    print(f"\nDone: saved {count} records")
