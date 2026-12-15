# -*- coding: utf-8 -*-
"""
交通银行 - 智采平台供应商门户
URL: https://bocom-gys.bankcomm.com/espuser/login

技术链路 (模板 G - Playwright 列表+cookie + requests POST 详情 API):
  列表: Playwright 渲染入口页 → 拦截 GET /espddw/api/news/login/index
        → espNewsList01 (普通公告) + espNewsList02 (招标/采购/结果公告)
        → newsId (SHA256), title, publishTime (ms), newsTypeCn, purchaser
  详情: 用 Playwright session cookie (JSESSIONID + sid) → requests POST
        /espddw/api/news/notice/index/details + {"newsId": "SHA256..."}
        → data.espNews.description = <p>HTML正文</p> (直接抽)
  解析: description 就是完整公告 HTML, BeautifulSoup clean_content 抽正文
        title/date 从列表 API 拿

SPA 路由点 <a> 会被后端 403 拦截, 必须走 API 直连!

反爬: 无
"""

import re
import json
import time
import logging
from datetime import datetime
from typing import List, Dict, Optional

import requests

from .base import BaseSpider, clean_content

logger = logging.getLogger(__name__)

BOCOM_BASE = "https://bocom-gys.bankcomm.com"
BOCOM_LIST_URL = BOCOM_BASE + "/espuser/login"
BOCOM_DETAIL_API = BOCOM_BASE + "/espddw/api/news/notice/index/details"


def _parse_ms_timestamp(ts_ms) -> str:
    if not ts_ms:
        return ""
    try:
        ts = int(ts_ms) / 1000
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    except Exception:
        return ""


# newsTypeCn → bid_type
TYPE_MAP = {
    "01": ("其他", None),          # 普通公告
    "02": ("招标公告", None),       # 采购公告
    "03": ("中标结果公告", None),    # 结果公告
}


def _guess_bid_type(title: str, news_type: str = "") -> tuple:
    t = title or ""
    if any(k in t for k in ["结果公告", "中标公告", "成交公告"]):
        return ("中标结果公告", None)
    if any(k in t for k in ["变更公告", "更正公告", "答疑公告", "澄清公告"]):
        return ("招标公告", "变更公告")
    if any(k in t for k in ["终止公告", "废标公告"]):
        return ("招标公告", "终止公告")
    if any(k in t for k in ["处罚", "告知函", "声明", "公示"]):
        return ("其他", None)
    mapped = TYPE_MAP.get(news_type, None)
    if mapped:
        return mapped
    return ("招标公告", None)


class BocomSpider(BaseSpider):
    """交通银行 - 智采平台供应商门户爬虫"""

    name = "交通银行智采平台"
    source = "交通银行智采平台"

    def __init__(self):
        super().__init__(self.source)
        self._pw = None
        self._browser = None
        self._ctx = None
        self._session = None
        self._list_items = []

    # ---------- BaseSpider 抽象方法占位 ----------
    def fetch_list(self, page=1, **kwargs): return []
    def parse_list(self, html): return []
    def fetch_detail(self, url): return None
    def parse_detail(self, html, url): return {}

    # ---------- Playwright 上下文 ----------
    def _ensure_browser(self):
        if self._browser is not None:
            return
        try:
            from playwright.sync_api import sync_playwright
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(headless=True)
            self._ctx = self._browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
                viewport={"width": 1280, "height": 800},
            )
        except Exception as e:
            logger.error(f"[{self.name}] Playwright 启动失败: {e}")
            raise

    def _close_browser(self):
        try:
            if self._ctx: self._ctx.close()
            if self._browser: self._browser.close()
            if self._pw: self._pw.stop()
        except Exception:
            pass
        self._ctx = self._browser = self._pw = None

    # ---------- 初始化: 拿列表 + cookie ----------
    def _bootstrap(self):
        """Playwright 打开入口页 → 拦截列表 API + 拿 cookie → 返回 (list_items, requests_session)"""
        self._ensure_browser()

        api_bodies = []
        def on_resp(resp):
            if 'espddw/api/news/login/index' in resp.url:
                try: api_bodies.append(resp.text())
                except: pass
        self._ctx.on('response', on_resp)

        page = self._ctx.new_page()
        page.goto(BOCOM_LIST_URL, wait_until='networkidle', timeout=25000)
        page.wait_for_timeout(2000)

        # 拿 cookie
        cookies_list = self._ctx.cookies()
        page.close()

        # 解析列表
        all_items = []
        seen = set()
        for body in api_bodies:
            try:
                j = json.loads(body)
                data = j.get("data", {})
                if isinstance(data, dict):
                    for list_key in ["espNewsList01", "espNewsList02"]:
                        for item in (data.get(list_key) or []):
                            nid = item.get("newsId", "")
                            if nid and nid not in seen:
                                seen.add(nid)
                                all_items.append({
                                    "newsId": nid,
                                    "title": (item.get("title") or "").strip(),
                                    "publish_date": _parse_ms_timestamp(item.get("publishTime")),
                                    "newsType": item.get("newsType", ""),
                                    "newsTypeCn": item.get("newsTypeCn", ""),
                                    "purchaser": item.get("purchaser", ""),
                                })
            except Exception as e:
                logger.warning(f"[{self.name}] 列表 API 解析失败: {str(e)[:60]}")

        logger.info(f"[{self.name}] 列表去重: {len(all_items)} 条")

        # 建 requests session
        sess = requests.Session()
        for c in cookies_list:
            sess.cookies.set(c['name'], c['value'], domain=c.get('domain', ''))

        self._session = sess
        self._list_items = all_items
        return all_items, sess

    # ---------- 单条详情 (requests POST API) ----------
    def _fetch_detail_api(self, news_id: str) -> Optional[Dict]:
        """POST 详情 API → 返回 espNews dict"""
        headers = {
            'User-Agent': 'Mozilla/5.0 Chrome/120',
            'Content-Type': 'application/json;charset=UTF-8',
            'Referer': BOCOM_BASE + '/espuser/',
            'Origin': BOCOM_BASE,
            'Accept': 'application/json, text/plain, */*',
        }
        try:
            r = self._session.post(
                BOCOM_DETAIL_API,
                json={"newsId": news_id},
                headers=headers,
                timeout=15,
            )
            if r.status_code != 200:
                logger.warning(f"[{self.name}] 详情 API HTTP {r.status_code}")
                return None
            j = r.json()
            data = j.get("data", {})
            esp_news = data.get("espNews", {})
            if not esp_news:
                logger.debug(f"[{self.name}] 详情 API 返回空")
                return None
            return esp_news
        except Exception as e:
            logger.warning(f"[{self.name}] 详情 API 请求失败: {str(e)[:60]}")
            return None

    # ---------- 主流程 ----------
    def run(self, max_pages: int = 30, **kwargs) -> Dict:
        logger.info(f"[{self.name}] ====== 开始采集 (max_pages={max_pages}) =====")

        try:
            # 1. 初始化 (Playwright 拿列表 + cookie)
            list_items, sess = self._bootstrap()
            if not list_items:
                logger.warning(f"[{self.name}] 列表为空")
                return {"total": 0, "saved": 0, "failed": 0}

            list_items = list_items[:max_pages]
            saved = 0
            failed = 0

            for idx, item in enumerate(list_items, 1):
                title = item.get("title", "")
                news_id = item.get("newsId", "")
                logger.info(f"[{self.name}] ====== [{idx}/{len(list_items)}] {title[:50]} =====")

                # 2. API 直连详情
                esp_news = self._fetch_detail_api(news_id)
                if not esp_news:
                    failed += 1
                    continue

                try:
                    description_html = esp_news.get("description", "") or ""  # HTML 正文
                    pub_date_ms = esp_news.get("publishTime") or esp_news.get("createTime")
                    pub_date = _parse_ms_timestamp(pub_date_ms) or item.get("publish_date", "")

                    # 采购人
                    buyer = item.get("purchaser", "")
                    if not buyer:
                        buyer = esp_news.get("purchaser", "") or esp_news.get("companyName", "")

                    # bid_type
                    bid_type, notice_nature = _guess_bid_type(title, item.get("newsType", ""))

                    # 正文
                    content = ""
                    if description_html:
                        from bs4 import BeautifulSoup
                        soup = BeautifulSoup(description_html, "lxml")
                        content = clean_content(soup)

                    # 拼一个伪 URL (SPA hash 路径)
                    detail_url = f"{BOCOM_BASE}/espuser/login#/news/detail?newsId={news_id}"

                    bid_data = {
                        "title": title,
                        "url": detail_url,
                        "content": content,
                        "publish_date": pub_date,
                        "buyer": buyer,
                        "source_platform": self.source,
                        "bid_type": bid_type,
                        "notice_nature": notice_nature,
                    }

                    ok = self.save_bid(bid_data)
                    if ok:
                        saved += 1
                        logger.info(f"[{self.name}] ✓ [{idx}/{len(list_items)}] {title[:50]}")
                    else:
                        logger.debug(f"[{self.name}] 跳过重复 [{idx}]")

                except Exception as e:
                    logger.warning(f"[{self.name}] [{idx}] 解析失败: {str(e)[:80]}")
                    failed += 1

                time.sleep(0.5)

            logger.info(f"[{self.name}] done: total={len(list_items)} saved={saved} failed={failed}")
            return {"total": len(list_items), "saved": saved, "failed": failed}

        except Exception as e:
            logger.error(f"[{self.name}] 运行异常: {e}")
            return {"total": 0, "saved": 0, "failed": 0}
        finally:
            self._close_browser()
