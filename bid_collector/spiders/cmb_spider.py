# -*- coding: utf-8 -*-
"""
招商银行 - 供应商门户
URL: https://xcg-nginx.paas.cmbchina.com/portal/page/platEnter.html

技术链路:
  列表: Playwright 渲染首页 → Vue SPA 扫所有公告 <a> 元素
        → 两种格式: notice/noticeContent.html?id=xxx, platContent.html?id=xxx&type=N
  详情: Playwright 新开 page goto 详情 URL → 直接 SSR 渲染 → content() 拿 HTML
  解析: body 第一行是标题, 发布时间: YYYY-MM-DD 正则, 正文 clean_content()

反爬: 无 (内部平台)
"""

import re
import time
import logging
from typing import List, Dict, Optional

from .base import BaseSpider, clean_content

logger = logging.getLogger(__name__)

CMB_BASE = "https://xcg-nginx.paas.cmbchina.com"
CMB_LIST_URL = CMB_BASE + "/portal/page/platEnter.html"


class CmbSpider(BaseSpider):
    """招商银行 - 供应商门户爬虫"""

    name = "招商银行供应商门户"
    source = "招商银行供应商门户"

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

    # ---------- 列表获取 (Playwright 扫 <a>) ----------
    def fetch_list(self, max_pages: int = 30) -> List[Dict]:
        """
        Playwright 渲染首页 → Vue SPA 扫所有公告 <a>
        返回: [{"title": ..., "href": "相对路径", "full_url": "完整URL"}]
        """
        self._ensure_browser()
        page = self._ctx.new_page()

        try:
            page.goto(CMB_LIST_URL, wait_until="networkidle", timeout=25000)
            page.wait_for_timeout(3000)

            items = page.evaluate("""() => {
                var as = document.querySelectorAll('a');
                var out = [];
                for (var i = 0; i < as.length; i++) {
                    var a = as[i];
                    var t = (a.innerText || '').trim();
                    var h = a.getAttribute('href') || '';
                    // 只认公告相关 href
                    if (h && (h.includes('noticeContent') || h.includes('platContent'))) {
                        out.push({title: t, href: h});
                    }
                }
                return out;
            }""")

            # 去重 + 构造完整 URL
            seen = set()
            unique = []
            for item in items:
                h = item.get("href", "")
                if h in seen or not h:
                    continue
                seen.add(h)
                full_url = h if h.startswith("http") else CMB_BASE + "/portal/page/" + h
                unique.append({
                    "title": item.get("title", "").strip(),
                    "href": h,
                    "full_url": full_url,
                })

            logger.info(f"[{self.name}] 列表获取: {len(items)} → 去重后 {len(unique)} 条")
            return unique[:max_pages]

        except Exception as e:
            logger.error(f"[{self.name}] 列表获取失败: {e}")
            return []
        finally:
            try: page.close()
            except Exception: pass

    # ---------- 详情获取 (Playwright goto SSR) ----------
    def fetch_detail_via_goto(self, full_url: str) -> Optional[Dict]:
        """新开 page → goto 详情 URL → content() 拿 HTML"""
        self._ensure_browser()
        page = self._ctx.new_page()

        try:
            page.goto(full_url, wait_until="domcontentloaded", timeout=20000)
            page.wait_for_timeout(3000)

            html = page.content()
            real_url = page.url

            if not html or len(html) < 500:
                logger.debug(f"[{self.name}] 详情太窄 url={full_url}, size={len(html) if html else 0}")
                return None

            return {"html": html, "url": real_url}

        except Exception as e:
            logger.warning(f"[{self.name}] 详情获取失败 ({full_url[:60]}): {str(e)[:80]}")
            return None
        finally:
            try: page.close()
            except Exception: pass

    # ---------- 详情解析 ----------
    def _parse_detail_html(self, html: str, url: str, title_from_list: str = "") -> Dict:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "lxml")

        # 标题: h1/h2 > body text 第一行 > list title
        title = ""
        for selector in ["h1", "h2", "h3", ".title", "[class*='title']"]:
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
                if line and len(line) > 10 and not re.match(
                    r'^(登录|注册|首页|当前位置|帮助|下载|联系|Copyright|http)', line
                ):
                    title = line
                    break

        if not title:
            title = title_from_list

        # 日期
        pub_date = ""
        body_text = soup.get_text("\n")
        dm = re.search(r'发布时间[：:]\s*(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?)', body_text)
        if not dm:
            dm = re.search(r'(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})', body_text)
            if dm:
                pub_date = "%s-%02d-%02d" % (dm.group(1), int(dm.group(2)), int(dm.group(3)))
        if dm and not pub_date:
            pub_date = dm.group(1).replace("年", "-").replace("月", "-").replace("日", "").replace("/", "-")

        # 采购人
        buyer = ""
        for line in body_text.split("\n"):
            line = line.strip()
            for kw in ["招标人", "采购人", "采购人名称", "招标机构", "采购代理"]:
                if kw in line:
                    m = re.search(r'(?:%s)[:：]\s*(.+?)(?:\s|$|\(|【|\[|，|。)' % re.escape(kw), line)
                    if m:
                        buyer = m.group(1).strip()[:60]
                        break
            if buyer:
                break

        # 公告类型 (从 title 里猜)
        bid_type = None
        notice_nature = None
        if title:
            if "中标" in title and "公示" in title:
                bid_type = "中标结果公示"
            elif "中标" in title and "结果" in title:
                bid_type = "中标结果公告"
            elif "采购结果" in title or "信息披露" in title:
                bid_type = "采购结果公告"
            elif "变更" in title or "更正" in title:
                bid_type = "招标公告"
                notice_nature = "变更公告"
            elif "征集" in title or "资格预审" in title:
                bid_type = "资格预审公告"
            elif "处罚" in title:
                bid_type = "其他"
            elif "招标" in title:
                bid_type = "招标公告"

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

        list_items = self.fetch_list(max_pages=max_pages)
        if not list_items:
            logger.warning(f"[{self.name}] fetch_list 返回空")
            return {"total": 0, "saved": 0, "failed": 0}

        saved = 0
        failed = 0

        for idx, item in enumerate(list_items, 1):
            list_title = item.get("title", "")
            full_url = item.get("full_url", "")
            logger.info(f"[{self.name}] ====== 处理进度 {idx}/{len(list_items)}: {list_title[:50]} =====")

            detail_result = self.fetch_detail_via_goto(full_url)
            if not detail_result:
                failed += 1
                continue

            try:
                detail = self._parse_detail_html(
                    detail_result["html"],
                    detail_result["url"],
                    title_from_list=list_title,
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
                logger.warning(f"[{self.name}] [{idx}] ❌ 解析失败: {str(e)[:80]}")
                failed += 1

            time.sleep(0.5)

        self._close_browser()

        logger.info(f"[{self.name}] ========== 完成 ==========")
        logger.info(f"  处理: {len(list_items)} 条, 保存: {saved} 条, 失败: {failed} 条")
        return {"total": len(list_items), "saved": saved, "failed": failed}
