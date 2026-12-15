
# -*- coding: utf-8 -*-
"""
交通银行 - 智采平台供应商门户
URL: https://bocom-gys.bankcomm.com/espuser/login

技术链路:
  列表: Playwright 渲染 → 拦截 GET /espddw/api/news/login/index
        → espNewsList01 (普通公告) + espNewsList02 (招标/采购/结果公告)
        → newsId (SHA256), title, publishTime (ms), newsTypeCn
  详情: Playwright 点击公告 → SPA 同页路由渲染 → body 直接有完整内容
  解析: body 里公告详情块抽 title + date + 正文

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
BOCOM_LIST_URL = BOCOM_BASE + "/espuser/ogin"  # 登录页 (入口)
BOCOM_LIST_API = BOCOM_BASE + "/espddw/api/news/login/index"

def _parse_ms_timestamp(ts_ms) -> str:
    """交行 publishTime 是毫秒时间戳 → YYYY-MM-DD"""
    if not ts_ms:
        return ""
    try:
        ts = int(ts_ms) / 1000
        dt = datetime.fromtimestamp(ts)
        return dt.strftime("%Y-%m-%d")
    except Exception:
        return ""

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

    # ---------- 列表获取 (Playwright 拦截 API) ----------
    def fetch_list(self, max_pages: int = 30) -> List[Dict]:
        self._ensure_browser()
        page = self._ctx.new_page()

        api_bodies = []
        def on_resp(resp):
            if 'espddw/api/news/login/index' in resp.url:
                try:
                    body = resp.text()
                    if body:
                        api_bodies.append(body)
                except Exception:
                    pass
        self._ctx.on('response', on_resp)

        try:
            page.goto(BOCOM_LIST_URL, wait_until='networkidle', timeout=25000)
            page.wait_for_timeout(2000)

            if not api_bodies:
                logger.warning(f"[{self.name}] 未拦截到列表 API")
                return []

            # 解析 API 响应
            all_items = []
            for body in api_bodies:
                try:
                    j = json.loads(body)
                    data = j.get("data", {})
                    if isinstance(data, dict):
                        # espNewsList01 普通公告, espNewsList02 招标/采购/结果
                        for list_key in ["espNewsList01", "espNewsList02"]:
                            items = data.get(list_key) or []
                            if isinstance(items, list):
                                for item in items:
                                    all_items.append({
                                        "newsId": item.get("newsId", ""),
                                        "title": item.get("title", "").strip(),
                                        "publish_date": _parse_ms_timestamp(item.get("publishTime")),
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

            logger.info(f"[{self.name}] 列表获取: {len(all_items)} → 去重后 {len(unique)} 条")
            return unique[:max_pages]

        except Exception as e:
            logger.error(f"[{self.name}] 列表获取失败: {e}")
            return []
        finally:
            try: page.close()
            except Exception: pass

    # ---------- 详情获取 (Playwright SPA 同页点击渲染) ----------
    def fetch_detail_via_click(self, title_contains: str) -> Optional[Dict]:
        """
        新开 page → 回到列表页 → 用标题匹配找 <a> 点 → 等 SPA 渲染 → content() 拿 HTML
        """
        self._ensure_browser()
        page = self._ctx.new_page()

        try:
            page.goto(BOCOM_LIST_URL, wait_until='networkidle', timeout=25000)
            page.wait_for_timeout(2000)

            # 用 JS 在页面上找含指定标题的公告 <a>
            result = page.evaluate("""(targetTitle) => {
                var as = document.querySelectorAll('a');
                for (var a of as) {
                    var t = (a.innerText || '').trim();
                    // 模糊匹配 (标题可能有下划线/括号差异)
                    if (targetTitle.includes(t.substring(0, 20)) || t.includes(targetTitle.substring(0, 20))) {
                        try { a.click(); return {clicked: true, t: t}; } catch(e) {}
                    }
                }
                // 兜底: 第一和第二个 <a> 不是公告, 试前 8 个
                var count = 0;
                for (var a of as) {
                    var t = (a.innerText || '').trim();
                    if (t.length > 15 && /(公告|招标|中标|采购|结果|公示)/.test(t)) {
                        try { a.click(); return {clicked: true, t: t}; } catch(e) {}
                        count++;
                        if (count >= 3) break;
                    }
                }
                return {clicked: false};
            }""", title_contains)

            if not result.get("clicked"):
                logger.debug(f"[{self.name}] 找不到可点击公告 title={title_contains[:30]}")
                return None

            # 等 SPA 渲染详情
            page.wait_for_timeout(3000)

            # 拿 body 文本和 HTML
            html = page.content()
            body_text = page.evaluate("() => document.body.innerText.substring(0, 2000)")
            real_url = page.url

            if not html or len(html) < 500:
                return None

            return {"html": html, "body_text": body_text, "url": real_url}

        except Exception as e:
            logger.warning(f"[{self.name}] 详情获取失败: {str(e)[:80]}")
            return None
        finally:
            try: page.close()
            except Exception: pass

    # ---------- 详情解析 ----------
    def _parse_detail_html(self, html: str, body_text: str, url: str,
                           title_from_list: str = "", publish_date_from_list: str = "",
                           news_type_cn: str = "", purchaser_from_list: str = "") -> Dict:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "lxml")

        # 标题: body 文本里 "公告详情" 之后第一行非空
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
                if line and len(line) > 10 and line != title_from_list:
                    title = line
                    break

        if not title:
            title = title_from_list

        # 日期: body 文本里的 YYYY-MM-DD 或 YYYY/MM/DD
        pub_date = ""
        dm = re.search(r'(20\d{2}[-/年]\d{1,2}[-/月]\d{1,2}日?)', body_text)
        if dm:
            pub_date = dm.group(1).replace("年", "-").replace("月", "-").replace("日", "").replace("/", "-")
        if not pub_date:
            pub_date = publish_date_from_list

        # 公告类型映射
        bid_type = None
        notice_nature = None
        tc = (news_type_cn or "") + title
        if "结果公告" in tc or "中标" in tc and "公示" in tc:
            bid_type = "中标结果公告"
        elif "结果" in tc:
            bid_type = "采购结果公告"
        elif "变更" in tc:
            bid_type = "招标公告"
            notice_nature = "变更公告"
        elif "采购公告" in tc or "招标" in tc:
            bid_type = "招标公告"
        elif "征集" in tc:
            bid_type = "资格预审公告"
        elif "处罚" in tc or "普通公告" in tc:
            bid_type = "其他"

        # 采购人
        buyer = purchaser_from_list
        if not buyer:
            for line in body_text.split("\n"):
                line = line.strip()
                for kw in ["招标人名称", "采购人", "建设单位", "招标人"]:
                    if kw in line:
                        m = re.search(r'(?:%s)[:：]\s*(.+?)(?:\s|$|\(|【|，)' % re.escape(kw), line)
                        if m:
                            buyer = m.group(1).strip()[:50]
                            break
                if buyer:
                    break

        # 正文: 详情块里的内容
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

        list_items = self.fetch_list(max_pages=max_pages)
        if not list_items:
            logger.warning(f"[{self.name}] fetch_list 返回空")
            return {"total": 0, "saved": 0, "failed": 0}

        saved = 0
        failed = 0

        for idx, item in enumerate(list_items, 1):
            list_title = item.get("title", "")
            logger.info(f"[{self.name}] ====== 处理进度 {idx}/{len(list_items)}: {list_title[:50]} =====")

            detail_result = self.fetch_detail_via_click(list_title)
            if not detail_result:
                failed += 1
                continue

            try:
                detail = self._parse_detail_html(
                    detail_result["html"],
                    detail_result.get("body_text", ""),
                    detail_result["url"],
                    title_from_list=list_title,
                    publish_date_from_list=item.get("publish_date", ""),
                    news_type_cn=item.get("newsTypeCn", ""),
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
                logger.warning(f"[{self.name}] [{idx}] detail parse failed: {str(e)[:80]}")
                failed += 1

            time.sleep(0.5)

        self._close_browser()

        logger.info(f"[{self.name}] done: total={len(list_items)} saved={saved} failed={failed}")
        return {"total": len(list_items), "saved": saved, "failed": failed}
