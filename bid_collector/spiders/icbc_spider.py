# -*- coding: utf-8 -*-
"""
中国工商银行 - 工银集采平台
URL: https://jc.icbc.com.cn/

技术链路:
  列表: requests POST JSON /app/api/homepage/data (Content-Type: application/json;charset=UTF-8)
        → biddingNotice (招标公告) + procurementNotice (采购结果) + providerRecruitNotice (招募公告) + recommentNotice (推荐公告)
        → noticeId + noticeTitle + issueDate (YYYYMMDDHHmm) + issueStru (发布机构)
  详情: Playwright goto #/notice_detailInfo/{noticeId} → SPA hash 路由秒渲染 → content() 拿 HTML
  解析: h1/h2 优先 + body 第一行兜底 + 日期正则 + 公告关键词分类 (menuType)

反爬: 无 (工银集采是内部平台, 正确 headers 即可)
"""

import re
import json
import time
import logging
from typing import List, Dict, Optional

from .base import BaseSpider, clean_content

logger = logging.getLogger(__name__)

ICBC_BASE = "https://jc.icbc.com.cn"
ICBC_LIST_API = ICBC_BASE + "/app/api/homepage/data"

LIST_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json;charset=UTF-8",
    "Origin": ICBC_BASE,
    "Referer": ICBC_BASE + "/",
}

# menuType → bid_type / notice_nature 映射
MENU_TYPE_MAP = {
    "招标公告": ("招标公告", None),
    "中标公告": ("中标结果公示", None),
    "采购结果": ("采购结果公告", None),
    "招募公告": ("资格预审公告", None),
    "变更公告": ("变更公告", "变更公告"),
}


def _parse_issue_date(issue_date_str: str) -> str:
    """工行 issueDate 格式 '202612151801' → '2026-12-15'"""
    if not issue_date_str or len(issue_date_str) < 8:
        return ""
    try:
        s = str(issue_date_str)
        return "%s-%s-%s" % (s[:4], s[4:6], s[6:8])
    except Exception:
        return ""


class IcbcSpider(BaseSpider):
    """中国工商银行 - 工银集采爬虫"""

    name = "中国工商银行工银集采"
    source = "中国工商银行工银集采"

    def __init__(self):
        super().__init__(self.source)
        self._pw = None
        self._browser = None
        self._ctx = None

    # ---------- BaseSpider 抽象方法占位 ----------
    def parse_list(self, html): return []
    def parse_detail(self, html, url): return {}
    def fetch_detail(self, url): return None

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
            logger.info(f"[{self.name}] Playwright 浏览器就绪")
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

    # ---------- 列表获取 (requests POST JSON) ----------
    def fetch_list(self, max_pages: int = 30) -> List[Dict]:
        """
        requests POST JSON /app/api/homepage/data → 合并所有公告列表
        返回: [{"noticeId": ..., "title": ..., "publish_date": ..., "issueStru": ..., "menuType": ..., "noticeUrl": ...}]
        """
        try:
            r = self.session.post(ICBC_LIST_API, headers=LIST_HEADERS, json={}, timeout=15)
            r.raise_for_status()
            data = r.json()
        except Exception as e:
            logger.error(f"[{self.name}] 列表 API 失败: {e}")
            return []

        result = data.get("result", {})
        if not isinstance(result, dict):
            logger.error(f"[{self.name}] result 不是 dict: {type(result)}")
            return []

        # 合并所有公告列表
        all_items = []
        list_keys = ["biddingNotice", "procurementNotice", "providerRecruitNotice", "recommentNotice"]
        for key in list_keys:
            items = result.get(key) or []
            if not isinstance(items, list):
                continue
            for item in items:
                all_items.append({
                    "noticeId": item.get("noticeId", ""),
                    "title": item.get("noticeTitle", "").strip(),
                    "publish_date": _parse_issue_date(item.get("issueDate", "")),
                    "issueStru": item.get("issueStru", ""),
                    "menuType": item.get("menuType", ""),
                    "noticeUrl": item.get("noticeUrl", ""),
                })

        # 按 noticeId 去重 (不同 list 可能有重叠)
        seen_ids = set()
        unique_items = []
        for item in all_items:
            nid = item["noticeId"]
            if nid and nid not in seen_ids and item["title"]:
                seen_ids.add(nid)
                unique_items.append(item)

        logger.info(f"[{self.name}] 列表获取: {len(all_items)} → 去重后 {len(unique_items)} 条")
        return unique_items[:max_pages]

    # ---------- 详情获取 (Playwright goto hash 路由) ----------
    def fetch_detail_via_goto(self, notice_id: str) -> Optional[Dict]:
        """
        新开 page → goto #/notice_detailInfo/{noticeId} → 等渲染 → content() 拿 HTML
        """
        self._ensure_browser()
        page = self._ctx.new_page()
        detail_url = f"{ICBC_BASE}/#/notice_detailInfo/{notice_id}"

        try:
            page.goto(detail_url, wait_until="domcontentloaded", timeout=20000)
            page.wait_for_timeout(3000)

            html = page.content()
            real_url = page.url

            if not html or len(html) < 500:
                logger.debug(f"[{self.name}] 详情页面太窄 noticeId={notice_id}, size={len(html) if html else 0}")
                return None

            return {"html": html, "url": real_url}

        except Exception as e:
            logger.warning(f"[{self.name}] 详情获取失败 ({notice_id}): {str(e)[:80]}")
            return None
        finally:
            try: page.close()
            except Exception: pass

    # ---------- 详情解析 ----------
    def _parse_detail_html(self, html: str, url: str, title_from_list: str = "",
                           publish_date_from_list: str = "", issue_structure: str = "",
                           menu_type: str = "") -> Dict:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "lxml")

        # 标题: h1/h2/h3 > body text 第一行 > list title
        title = ""
        for selector in ["h1", "h2", "h3", ".detail-title", ".notice-title", "[class*='title']"]:
            el = soup.select_one(selector)
            if el:
                t = el.get_text(strip=True)
                if t and len(t) > 5:
                    title = t
                    break

        if not title:
            body_text = soup.get_text("\n")
            for line in body_text.split("\n"):
                line = line.strip()
                if line and len(line) > 10 and not re.match(r'^(登录|注册|当前位置|首页)', line):
                    title = line
                    break

        if not title:
            title = title_from_list

        # 日期
        pub_date = ""
        dm = re.search(r'发布时间[:：]\s*(\d{4}-\d{1,2}-\d{1,2})', html)
        if not dm:
            dm = re.search(r'发布时间[:：]\s*(\d{4}[-年]\d{1,2}[-月]\d{1,2}日?)', soup.get_text())
        if dm:
            pub_date = dm.group(1).replace("年", "-").replace("月", "-").replace("日", "").replace("/", "-")
            if len(pub_date) == 7: pub_date += "-01"
        if not pub_date:
            pub_date = publish_date_from_list

        # 采购人 (body text 里搜)
        buyer = ""
        body_text = soup.get_text("\n")
        for line in body_text.split("\n"):
            line = line.strip()
            if "招标人名称" in line or "采购人" in line or "建设单位" in line:
                m = re.search(r'(?:招标人名称|采购人|建设单位)[:：]\s*(.+?)(?:\s|$|\(|【|\[)', line)
                if m:
                    buyer = m.group(1).strip()[:50]
                    break
        if not buyer and issue_structure:
            buyer = issue_structure

        # 公告类型
        bid_type, notice_nature = MENU_TYPE_MAP.get(menu_type, (None, None))

        # 正文
        content = clean_content(soup)

        return {
            "title": title,
            "publish_date": pub_date,
            "buyer": buyer,
            "content": content,
            "source_url": url,
            "bid_type": bid_type,
            "notice_nature": notice_nature,
        }

    # ---------- 主流程 ----------
    def run(self, max_pages: int = 30, **kwargs) -> Dict:
        logger.info(f"[{self.name}] ====== 开始采集 (max_pages={max_pages}) =====")

        # 列表 (纯 requests, 不需要 Playwright)
        list_items = self.fetch_list(max_pages=max_pages)
        if not list_items:
            logger.warning(f"[{self.name}] fetch_list 返回空")
            return {"total": 0, "saved": 0, "failed": 0}

        # 先开浏览器 (详情需要 Playwright)
        try:
            self._ensure_browser()
        except Exception:
            self._close_browser()
            return {"total": len(list_items), "saved": 0, "failed": len(list_items)}

        saved = 0
        failed = 0

        for idx, item in enumerate(list_items, 1):
            nid = item.get("noticeId", "")
            list_title = item.get("title", "")
            logger.info(f"[{self.name}] ====== 处理进度 {idx}/{len(list_items)}: {list_title[:50]} =====")

            detail_result = self.fetch_detail_via_goto(nid)
            if not detail_result:
                failed += 1
                continue

            try:
                detail = self._parse_detail_html(
                    detail_result["html"],
                    detail_result["url"],
                    title_from_list=list_title,
                    publish_date_from_list=item.get("publish_date", ""),
                    issue_structure=item.get("issueStru", ""),
                    menu_type=item.get("menuType", ""),
                )

                bid_data = {
                    "title": detail["title"],
                    "source_url": detail["source_url"],
                    "content": detail["content"],
                    "publish_date": detail.get("publish_date"),
                    "buyer": detail.get("buyer"),
                    "source_platform": self.source,
                    "bid_type": detail.get("bid_type"),
                    "notice_nature": detail.get("notice_nature"),
                }

                ok = self.save_bid(bid_data)
                if ok:
                    saved += 1
                    logger.info(f"[{self.name}] ✓ [{idx}/{len(list_items)}] {list_title[:50]}")
                else:
                    logger.debug(f"[{self.name}] 跳过重复 [{idx}]")

            except Exception as e:
                logger.warning(f"[{self.name}] [{idx}] ❌ 解析失败: {str(e)[:80]}")
                failed += 1

            # 每次详情之间稍微停一下, 避免 SPA 加载竞争
            time.sleep(0.5)

        self._close_browser()

        logger.info(f"[{self.name}] ========== 完成 ==========")
        logger.info(f"  处理: {len(list_items)} 条, 保存: {saved} 条, 失败: {failed} 条")
        return {"total": len(list_items), "saved": saved, "failed": failed}
