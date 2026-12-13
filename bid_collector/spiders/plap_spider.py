"""军队采购网 (plap.mil.cn) 采集器

技术档案:
  - API: GET /freecms/rest/v1/notice/selectInfoMoreChannel.do
  - 分页: currPage + pageSize (默认 20/页)
  - RSA 加密: 不需要 (服务器未校验 nsssjss 头)
  - 总量: total=49087 (全分类, 20 条/页 → 2455 页)
  - 列表字段: title/noticeTime/regionName/noticeType/purchaseManner/purchaseNature/pageurl/openTenderCode
  - 详情页: /freecms/site/juncai/{channelPagemark}/info/{year}/{hash}.html
  - 反爬: 弱 (公开 API, 无频控), 但走代理池防封 + 自动换IP重试
"""
import re, time, json, hashlib
from datetime import datetime, timedelta

from .base import BaseSpider, logger  # 复用 base.py 的 loguru logger

PLAP_BASE = "https://www.plap.mil.cn"
PLAP_API = "/freecms/rest/v1/notice/selectInfoMoreChannel.do"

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
    """军队采购网爬虫 (走基类 request() → 代理池 + 自动换IP + 限流检测)."""

    name = "军队采购网"
    source = "军队采购网"
    source_url = "https://www.plap.mil.cn/"

    def __init__(self):
        super().__init__("军队采购网")
        self.source = "军队采购网"
        self.source_url = "https://www.plap.mil.cn/"
        self.page_size = 20

    # ---------- 列表 API ----------

    def fetch_list(self, page=1, notice_type="", **kwargs):
        """调列表 API, 返回 JSON dict 或 None.

        走基类 self.request(): 自动代理池 + MAX_RETRIES 重试 + Referer + 限流检测.
        """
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
        text = self.request(url, params=params, verify=False)
        if not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            logger.warning(f"[{self.name}] 列表页 JSON 解析失败, page={page}")
            return None

    # ---------- 详情页 ----------

    def fetch_detail(self, pageurl):
        """用列表页返回的 pageurl 抓详情 HTML, 抽正文.

        走基类 self.request(): 自动代理池 + 重试.
        返回 {"content": str} 或 {}."""
        if not pageurl:
            return {}
        url = pageurl if pageurl.startswith("http") else PLAP_BASE + pageurl
        html = self.request(url, verify=False)
        if not html:
            return {}
        content = self._extract_content(html)
        return {"content": content[:50000]}

    @staticmethod
    def _extract_content(html):
        """从详情 HTML 抽正文文本."""
        # 优先匹配常见正文容器
        for cls in ["notice_content", "article_content", "content", "news_content", "main_text"]:
            m = re.search(
                rf'class="[^"]*{cls}[^"]*"[^>]*>(.*?)</(?:div|section|article)',
                html, re.S
            )
            if m:
                text = re.sub(r'<[^>]+>', '\n', m.group(1))
                text = re.sub(r'\n\s*\n', '\n', text).strip()
                if len(text) > 50:
                    return text
        # fallback: 所有 <p> 合并
        p_texts = re.findall(r'<p[^>]*>(.*?)</p>', html, re.S)
        text = '\n'.join(
            re.sub(r'<[^>]+>', '', p).strip()
            for p in p_texts if p.strip()
        )
        return re.sub(r'\n\s*\n', '\n', text).strip()

    # ---------- 抽象方法 (基类要求, plap 自己的 run() 不走基类流程) ----------

    def parse_list(self, html_or_dict):
        """基类要求: plap 返回 JSON dict, 直接复用 parse_list_items."""
        if isinstance(html_or_dict, dict):
            return self.parse_list_items(html_or_dict)
        return []

    def parse_detail(self, html, url):
        """基类要求: plap 自己的 run() 已内嵌正文抓取, 这里返回空 dict."""
        return {}

    # ---------- 解析 ----------

    @staticmethod
    def _parse_date(s):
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
        请求走基类 self.request() → 自动代理池 + 换IP + 限流检测.
        """
        if max_pages is None:
            max_pages = 30  # 30 × 20 = 600 条/轮
        if max_pages > 100:
            max_pages = 100

        saved_total = 0
        page = 1
        seen_urls = set()

        logger.info(
            f"[{self.name}] 开始采集, max_pages={max_pages}, "
            f"代理={'启用' if self._use_proxy else '未启用'}"
        )

        while page <= max_pages:
            j = self.fetch_list(page=page)
            if not j:
                logger.error(f"[{self.name}] page={page} API 无响应, 终止")
                break

            items = j.get("data") or []
            total = j.get("total") or 0
            logger.info(
                f"[{self.name}] 第 {page}/{max_pages} 页, "
                f"total={total}, 返回 {len(items)} 条"
            )

            if not items:
                logger.info(f"[{self.name}] 本页无数据, 结束")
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
                # 详情页正文 (API 没给 content, 需进详情页抓)
                detail = self.fetch_detail(it.pop("_detail_pageurl"))
                it["content"] = detail.get("content", "")
                new_items.append(it)

            if not new_items:
                logger.info(f"[{self.name}] page={page} 全部已存在, 继续翻页")
                page += 1
                time.sleep(1)
                continue

            # 入库
            for it in new_items:
                try:
                    n = self.save_bid(it)
                    if n > 0:
                        saved_total += 1
                        logger.debug(f"[{self.name}] ✓ {it['title'][:40]}")
                except Exception as e:
                    logger.error(f"[{self.name}] 入库异常: {e}")

            page += 1
            time.sleep(1)  # 1s 翻页间隔

        logger.info(
            f"[{self.name}] 采集完成, 共保存 {saved_total} 条 (翻 {page - 1} 页)"
        )
        return saved_total


# 模块级自检
if __name__ == "__main__":
    spider = PlapSpider()
    count = spider.run(max_pages=2)
    print(f"\nDone: saved {count} records")
