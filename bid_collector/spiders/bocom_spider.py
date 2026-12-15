# -*- coding: utf-8 -*-
"""
交通银行 - 智采平台供应商门户
URL: https://bocom-gys.bankcomm.com/espuser/login

技术链路:
  列表: Playwright 渲染入口页 → 拦截 GET /espddw/api/news/login/index
        → espNewsList01 (普通公告) + espNewsList02 (招标/采购/结果公告)
        → newsId (SHA256), title, publishTime (ms), newsTypeCn, purchaser
  详情: 同一个 page 里循环点击公告 → SPA 同页路由渲染 → body 直接有完整内容
        → 点 "返回" 或重新 goto 入口页回到列表, 继续下一条
  解析: body 里 "公告详情" 标题块抽 title + date + 正文

反爬: 无
"""

import re
import json
import time
import logging
from datetime import datetime
from typing import List, Dict, Optional

from .base import BaseSpider, clean_content

logger = logging.getLogger(__name__)

BOCOM_BASE = "https://bocom-gys.bankcomm.com"
BOCOM_LIST_URL = BOCOM_BASE + "/espuser/ogin"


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


class BocomSpider(BaseSpider):
    """交通银行 - 智采平台供应商门户爬虫"""

    name = "交通银行智采平台"
    source = "交通银行智采平台"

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

    # ---------- 在同一个 page 里: 加载列表 + 循环点详情 ----------
    def _load_list_page(self, page) -> List[Dict]:
        """goto 入口页 → 拦截列表 API → 返回公告列表"""
        api_bodies = []
        def on_resp(resp):
            if 'espddw/api/news/login/index' in resp.url:
                try: api_bodies.append(resp.text())
                except: pass
        self._ctx.on('response', on_resp)

        page.goto(BOCOM_LIST_URL, wait_until='networkidle', timeout=25000)
        page.wait_for_timeout(2000)

        all_items = []
        for body in api_bodies:
            try:
                j = json.loads(body)
                data = j.get("data", {})
                if isinstance(data, dict):
                    for list_key in ["espNewsList01", "espNewsList02"]:
                        for item in (data.get(list_key) or []):
                            all_items.append({
                                "newsId": item.get("newsId", ""),
                                "title": item.get("title", "").strip(),
                                "publish_date": _parse_ms_timestamp(item.get("publishTime")),
                                "newsType": item.get("newsType", ""),
                                "newsTypeCn": item.get("newsTypeCn", ""),
                                "purchaser": item.get("purchaser", ""),
                            })
            except Exception as e:
                logger.warning(f"[{self.name}] API 解析失败: {str(e)[:60]}")

        # 去重
        seen = set()
        unique = []
        for item in all_items:
            nid = item.get("newsId", "")
            if nid and nid not in seen and item.get("title"):
                seen.add(nid)
                unique.append(item)

        logger.info(f"[{self.name}] 列表: {len(all_items)} → 去重 {len(unique)}")
        return unique

    def _click_announcement(self, page, target_title: str) -> Optional[Dict]:
        """在当前 page 里点公告 → 等 SPA 渲染 → 返回 html+url+body_text"""
        result = page.evaluate("""(targetTitle) => {
            var as = document.querySelectorAll('a');
            // 精确匹配
            for (var a of as) {
                var t = (a.innerText || '').trim();
                if (t === targetTitle) {
                    try { a.click(); return {ok: true, t: t}; } catch(e) {}
                }
            }
            // 模糊匹配 (前 20 字符)
            var prefix = targetTitle.substring(0, 20);
            for (var a of as) {
                var t = (a.innerText || '').trim();
                if (t.includes(prefix) || prefix.includes(t.substring(0, 15))) {
                    try { a.click(); return {ok: true, t: t}; } catch(e) {}
                }
            }
            return {ok: false};
        }""", target_title)

        if not result.get("ok"):
            return None

        page.wait_for_timeout(2500)

        html = page.content()
        body_text = page.evaluate("() => document.body.innerText.substring(0, 2000)")
        real_url = page.url

        if not html or len(html) < 500:
            return None

        return {"html": html, "body_text": body_text, "url": real_url}

    def _back_to_list(self, page):
        """点返回按钮或重新加载列表页"""
        # 先试点 "返回" 按钮
        back_ok = page.evaluate("""() => {
            var as = document.querySelectorAll('a,button,span,div');
            for (var el of as) {
                var t = (el.innerText || '').trim();
                if (t === '返回' || t === '返回列表' || t === '← 返回') {
                    try { el.click(); return true; } catch(e) {}
                }
            }
            return false;
        }""")
        if back_ok:
            page.wait_for_timeout(1500)
            return True

        # 兜底: 直接刷新入口页
        page.goto(BOCOM_LIST_URL, wait_until='networkidle', timeout=25000)
        page.wait_for_timeout(2000)
        return True

    # ---------- 详情解析 ----------
    def _parse_detail_html(self, html: str, body_text: str, url: str,
                           title_from_list: str = "", publish_date_from_list: str = "",
                           news_type: str = "", purchaser_from_list: str = "") -> Dict:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "lxml")

        # 标题
        title = ""
        lines = body_text.split("\n")
        in_detail = False
        for line in lines:
            line = line.strip()
            if not line:
                continue
            if "公告详情" in line:
                in_detail = True
                continue
            if in_detail and not title:
                title = line
                break
        if not title:
            for line in lines:
                line = line.strip()
                if line and len(line) > 10 and "公告详情" not in line:
                    title = line
                    break
        if not title:
            title = title_from_list

        # 日期
        pub_date = ""
        dm = re.search(r'(20\d{2}[-/年]\d{1,2}[-/月]\d{1,2}日?)', body_text)
        if dm:
            pub_date = dm.group(1).replace("年", "-").replace("月", "-").replace("日", "").replace("/", "-")
        if not pub_date:
            pub_date = publish_date_from_list

        # 公告类型
        bid_type, notice_nature = TYPE_MAP.get(news_type, (None, None))
        if not bid_type:
            if "变更" in title or "更正" in title:
                bid_type = "招标公告"
                notice_nature = "变更公告"
            elif "处罚" in title or "告知函" in title:
                bid_type = "其他"

        # 采购人
        buyer = purchaser_from_list
        if not buyer:
            for line in body_text.split("\n"):
                line = line.strip()
                for kw in ["招标人名称", "采购人", "建设单位", "招标人"]:
                    if kw in line:
                        m = re.search(r'(?:%s)[:：]\s*(.+?)(?:\s|$|\(|【|，|；)' % re.escape(kw), line)
                        if m:
                            buyer = m.group(1).strip()[:50]
                            break
                if buyer:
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
            "notice_nature": notice_nature,
        }

    # ---------- 主流程 ----------
    def run(self, max_pages: int = 30, **kwargs) -> Dict:
        logger.info(f"[{self.name}] ====== 开始采集 (max_pages={max_pages}) =====")

        self._ensure_browser()
        page = self._ctx.new_page()

        try:
            # 1. 加载列表 + 拦截 API
            list_items = self._load_list_page(page)
            if not list_items:
                logger.warning(f"[{self.name}] fetch_list 返回空")
                return {"total": 0, "saved": 0, "failed": 0}

            list_items = list_items[:max_pages]
            saved = 0
            failed = 0

            for idx, item in enumerate(list_items, 1):
                list_title = item.get("title", "")
                logger.info(f"[{self.name}] ====== [{idx}/{len(list_items)}] {list_title[:50]} =====")

                # 2. 在同一个 page 里点详情
                detail_result = self._click_announcement(page, list_title)
                if not detail_result:
                    logger.debug(f"[{self.name}] 点不到详情")
                    failed += 1
                    # 确保回到列表页
                    self._back_to_list(page)
                    continue

                # 检查 body 有没有 "无权访问" (SPA 状态丢失)
                body_check = detail_result.get("body_text", "")
                if "无权访问" in body_check or "抱歉" in body_check[:30]:
                    logger.warning(f"[{self.name}] SPA 状态丢失, 刷新列表重试")
                    # 强制刷新页面 (重新拦截列表 API)
                    self._back_to_list(page)
                    failed += 1
                    continue

                try:
                    detail = self._parse_detail_html(
                        detail_result["html"],
                        body_check,
                        detail_result["url"],
                        title_from_list=list_title,
                        publish_date_from_list=item.get("publish_date", ""),
                        news_type=item.get("newsType", ""),
                        purchaser_from_list=item.get("purchaser", ""),
                    )

                    bid_data = {
                        "title": detail["title"],
                        "url": detail["source_url"],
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
                    logger.warning(f"[{self.name}] [{idx}] 解析失败: {str(e)[:80]}")
                    failed += 1

                # 3. 回到列表页
                self._back_to_list(page)
                time.sleep(0.5)

            logger.info(f"[{self.name}] done: total={len(list_items)} saved={saved} failed={failed}")
            return {"total": len(list_items), "saved": saved, "failed": failed}

        except Exception as e:
            logger.error(f"[{self.name}] 运行异常: {e}")
            return {"total": 0, "saved": 0, "failed": 0}
        finally:
            try: page.close()
            except Exception: pass
            self._close_browser()
