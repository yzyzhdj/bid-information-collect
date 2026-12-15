# -*- coding: utf-8 -*-
"""
中国农业银行 - 农银e采平台
URL: https://jc.abchina.com.cn/

技术链路:
  列表: Playwright 打开首页 → 拦截 gateway/puc/portalMessage/query*MessageForEie 三个 API 响应
        → 三个 API: queryPurchaseMessageForEie(采购公告) + queryInviteMessageForEie(招标公告) + querySupportMessageForEie(通知公告)
        → records: messageId(UUID) + messageTitle + startTime + messageType
  详情: Playwright goto puc/#/noticeDetail?messageId={uuid} → SPA hash 路由秒渲染 → content() 拿 HTML
  解析: h1/h2 优先 + body 第一行兜底 + 日期正则

反爬: 无 (内部平台, Playwright 会话 cookies 即可)
"""

import re
import json
import time
import logging
from typing import List, Dict, Optional

from .base import BaseSpider, clean_content

logger = logging.getLogger(__name__)

ABCHINA_BASE = "https://jc.abchina.com.cn"
ABCHINA_HOME = ABCHINA_BASE + "/"

# 三个公告 API 路径后缀
LIST_API_SUFFIXES = [
    ("采购公告", "queryPurchaseMessageForEie"),
    ("招标公告", "queryInviteMessageForEie"),
    ("通知公告", "querySupportMessageForEie"),
]


def _parse_start_time(start_time: str) -> str:
    """'2026-12-15 00:00:00' → '2026-12-15'"""
    if not start_time:
        return ""
    try:
        return str(start_time)[:10]
    except Exception:
        return ""


def _message_type_to_label(msg_type) -> str:
    """messageType 数字 → 中文标签"""
    mapping = {
        1: "通知公告",
        2: "招标公告",
        3: "中标公告",
        4: "变更公告",
        5: "采购结果",
        6: "招募公告",
        7: "采购公告",
    }
    return mapping.get(int(msg_type) if isinstance(msg_type, (int, float)) else msg_type, "公告")


class AbchinaSpider(BaseSpider):
    """中国农业银行 - 农银e采爬虫"""

    name = "中国农业银行农银e采"
    source = "中国农业银行农银e采"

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

    # ---------- 列表获取 (Playwright 拦截 API 响应) ----------
    def fetch_list(self, max_pages: int = 30) -> List[Dict]:
        """
        Playwright 打开首页 → 拦截三个 portalMessage API 响应 → 合并 records
        """
        self._ensure_browser()
        page = self._ctx.new_page()

        # 收集 API 响应体
        api_bodies = {}

        def on_resp(resp):
            url = resp.url
            for label, suffix in LIST_API_SUFFIXES:
                if suffix in url and suffix not in api_bodies:
                    try:
                        api_bodies[suffix] = resp.text()
                        logger.debug(f"[{self.name}] 拦截到 {label} API -> {len(resp.text())}B")
                    except Exception as e:
                        logger.debug(f"[{self.name}] 读取 {label} API 响应失败: {e}")

        page.on("response", on_resp)

        try:
            page.goto(ABCHINA_HOME, wait_until="networkidle", timeout=30000)
            # 等所有 API 响应
            for _ in range(15):
                page.wait_for_timeout(1000)
                if len(api_bodies) >= len(LIST_API_SUFFIXES):
                    break

            # 合并所有 records
            all_records = []
            for suffix, body in api_bodies.items():
                try:
                    data = json.loads(body)
                    records = (data.get("value") or {}).get("records", []) or []
                    all_records.extend(records)
                except Exception as e:
                    logger.warning(f"[{self.name}] 解析 API 响应失败 ({suffix}): {e}")

            # 按 messageId 去重
            seen_ids = set()
            unique_items = []
            for rec in all_records:
                mid = rec.get("messageId", "")
                title = rec.get("messageTitle", "").strip()
                if mid and mid not in seen_ids and title:
                    seen_ids.add(mid)
                    unique_items.append({
                        "messageId": mid,
                        "title": title,
                        "publish_date": _parse_start_time(rec.get("startTime", "")),
                        "message_type": rec.get("messageType", ""),
                        "place_top": rec.get("placeTop", 0),
                    })

            # 置顶的排前面
            unique_items.sort(key=lambda x: (-(x.get("place_top") or 0), x.get("publish_date", "")), reverse=True)

            logger.info(f"[{self.name}] 列表获取: {len(all_records)} 条, 去重后 {len(unique_items)} 条")
            return unique_items[:max_pages]

        except Exception as e:
            logger.error(f"[{self.name}] fetch_list 失败: {e}")
            return []
        finally:
            try: page.close()
            except Exception: pass

    # ---------- 详情获取 (Playwright goto hash 路由) ----------
    def fetch_detail_via_goto(self, message_id: str) -> Optional[Dict]:
        """
        新开 page → goto puc/#/noticeDetail?messageId={uuid} → 等渲染 → content() 拿 HTML
        """
        self._ensure_browser()
        page = self._ctx.new_page()
        detail_url = f"{ABCHINA_BASE}/puc/#/noticeDetail?messageId={message_id}"

        try:
            page.goto(detail_url, wait_until="domcontentloaded", timeout=20000)
            page.wait_for_timeout(3000)

            html = page.content()
            real_url = page.url

            if not html or len(html) < 500:
                logger.debug(f"[{self.name}] 详情页面太窄 messageId={message_id}, size={len(html) if html else 0}")
                return None

            return {"html": html, "url": real_url}

        except Exception as e:
            logger.warning(f"[{self.name}] 详情获取失败 ({message_id}): {str(e)[:80]}")
            return None
        finally:
            try: page.close()
            except Exception: pass

    # ---------- 详情解析 ----------
    def _parse_detail_html(self, html: str, url: str, title_from_list: str = "",
                           publish_date_from_list: str = "", message_type: str = "") -> Dict:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "lxml")

        # 标题
        title = ""
        for selector in ["h1", "h2", "h3", ".detail-title", ".notice-title", "[class*='title']"]:
            el = soup.select_one(selector)
            if el:
                t = el.get_text(strip=True)
                if t and len(t) > 5 and "农银e采" not in t and "登录" not in t:
                    title = t
                    break

        if not title:
            body_text = soup.get_text("\n")
            for line in body_text.split("\n"):
                line = line.strip()
                if line and len(line) > 10 and not re.match(r'^(农银e采|首页|招标专区|采购专区|通知公告|登录|注册)', line):
                    title = line
                    break

        if not title:
            title = title_from_list

        # 日期
        pub_date = ""
        dm = re.search(r'发布时间[：:]\s*(\d{4}-\d{1,2}-\d{1,2})', html)
        if not dm:
            dm = re.search(r'发布时间[：:]\s*(\d{4}[-年]\d{1,2}[-月]\d{1,2}日?)', soup.get_text())
        if dm:
            pub_date = dm.group(1).replace("年", "-").replace("月", "-").replace("日", "").replace("/", "-")
            if len(pub_date) == 7: pub_date += "-01"
        if not pub_date:
            pub_date = publish_date_from_list

        # 公告类型
        bid_type = None
        label = _message_type_to_label(message_type)
        if label in ("招标公告", "中标公告", "采购公告", "变更公告", "采购结果", "招募公告", "通知公告"):
            type_map = {
                "招标公告": "招标公告",
                "中标公告": "中标结果公示",
                "采购公告": "采购公告",
                "变更公告": "变更公告",
                "采购结果": "采购结果公告",
                "招募公告": "资格预审公告",
                "通知公告": None,
            }
            bid_type = type_map.get(label)

        # 采购人 (body text 里搜)
        buyer = ""
        body_text = soup.get_text("\n")
        for line in body_text.split("\n"):
            line = line.strip()
            if "项目名称" in line:
                # 项目名称行可能包含采购单位在后面
                continue
            if "招标人" in line or "采购人" in line or "建设单位" in line:
                m = re.search(r'(?:招标人|采购人|建设单位)[名称]*[：:]\s*(.+?)(?:\s|$|\(|【|\[)', line)
                if m:
                    buyer = m.group(1).strip()[:50]
                    break

        # 正文
        content = clean_content(soup)

        return {
            "title": title,
            "publish_date": pub_date,
            "buyer": buyer,
            "content": content,
            "source_url": url,
            "bid_type": bid_type,
        }

    # ---------- 主流程 ----------
    def run(self, max_pages: int = 30, **kwargs) -> Dict:
        logger.info(f"[{self.name}] ====== 开始采集 (max_pages={max_pages}) =====")

        try:
            self._ensure_browser()
        except Exception:
            return {"total": 0, "saved": 0, "failed": 0}

        list_items = self.fetch_list(max_pages=max_pages)
        if not list_items:
            logger.warning(f"[{self.name}] fetch_list 返回空")
            self._close_browser()
            return {"total": 0, "saved": 0, "failed": 0}

        saved = 0
        failed = 0

        for idx, item in enumerate(list_items, 1):
            mid = item.get("messageId", "")
            list_title = item.get("title", "")
            logger.info(f"[{self.name}] ====== 处理进度 {idx}/{len(list_items)}: {list_title[:50]} =====")

            detail_result = self.fetch_detail_via_goto(mid)
            if not detail_result:
                failed += 1
                continue

            try:
                detail = self._parse_detail_html(
                    detail_result["html"],
                    detail_result["url"],
                    title_from_list=list_title,
                    publish_date_from_list=item.get("publish_date", ""),
                    message_type=item.get("message_type", ""),
                )

                bid_data = {
                    "title": detail["title"],
                    "source_url": detail["source_url"],
                    "content": detail["content"],
                    "publish_date": detail.get("publish_date"),
                    "buyer": detail.get("buyer"),
                    "source_platform": self.source,
                    "bid_type": detail.get("bid_type"),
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

            time.sleep(0.5)

        self._close_browser()

        logger.info(f"[{self.name}] ========== 完成 ==========")
        logger.info(f"  处理: {len(list_items)} 条, 保存: {saved} 条, 失败: {failed} 条")
        return {"total": len(list_items), "saved": saved, "failed": failed}
