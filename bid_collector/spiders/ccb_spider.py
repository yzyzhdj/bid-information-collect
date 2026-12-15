# -*- coding: utf-8 -*-
"""
中国建设银行 - 龙集采 IBUY 平台
URL: https://ibuy.ccb.com/

技术链路:
  首页 SSR 空壳 JS 渲染 → Playwright 首页渲染
  所有公告 a 的 href = javascript:;  → click 开新 tab (popup)
  popup URL: #/content?pId=xxx&id=xxx (详情 hash 路由)
  详情页 Playwright 渲染 body 有完整公告内容

反爬: 无 (建行龙集采是内部平台, 无外部 IP 限制)
"""

import re
import time
import logging
from typing import List, Dict, Optional

from .base import BaseSpider, clean_content

logger = logging.getLogger(__name__)

CCB_BASE = "https://ibuy.ccb.com"


class CcbSpider(BaseSpider):
    """建设银行 - 龙集采爬虫"""

    name = "中国建设银行龙集采"
    source = "中国建设银行龙集采"

    # 公告关键词 (匹配 a.innerText)
    KW_PATTERN = re.compile(
        r'(公告|中标|采购|变更|结果|公示|招标|征集|资格|公开|入围|谈判|询价|竞争性谈判|单一来源|磋商|流标|废标|终止|答疑|澄清|更正)',
        re.IGNORECASE
    )

    # 标题黑名单 (详情页可能抽到的非标题文字)
    TITLE_BLACKLIST = [
        '龙集采', '中国建设银行', '搜索', '首页', '采购动态', '招标专区',
        '供应商征集', '登录', '注册', '帮助中心', '联系我们',
        'Copyright', '版权所有', 'China Construction Bank',
    ]

    def __init__(self):
        super().__init__(self.source)
        self._pw = None
        self._browser = None
        self._ctx = None

    # ---------- BaseSpider 抽象方法占位 (自定义 run() 不走这些) ----------
    def parse_list(self, html): return []
    def parse_detail(self, html, url): return {}
    def fetch_detail(self, url): return None

    # ---------- Playwright 上下文 ----------
    def _ensure_browser(self):
        """确保 Playwright 浏览器已启动"""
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

    # ---------- 列表获取 ----------
    def fetch_list(self, max_pages: int = 30) -> List[Dict]:
        """
        Playwright 渲染首页 → 扫所有 a → 过滤关键词公告 → 返回列表
        href 全是 javascript:; , 只拿 a.innerText 做 title
        """
        self._ensure_browser()
        page = self._ctx.new_page()

        try:
            page.goto(CCB_BASE, wait_until="domcontentloaded", timeout=20000)
            time.sleep(4)

            items = page.evaluate("""function() {
                var as = document.querySelectorAll('a');
                var out = [];
                var seen = new Set();
                for (var i = 0; i < as.length; i++) {
                    var a = as[i];
                    var t = (a.innerText || '').trim();
                    var h = a.getAttribute('href') || '';
                    if (t.length > 15 && h === 'javascript:;') {
                        // 去掉末尾日期部分 (如 "2026-12-15")
                        var cleanT = t.replace(/\\d{4}-\\d{2}-\\d{2}.*$/, '').trim();
                        if (cleanT.length > 10 && !seen.has(cleanT)) {
                            seen.add(cleanT);
                            out.push({t: cleanT.substring(0, 80), origT: t.substring(0, 120)});
                        }
                    }
                }
                return out;
            }""")

            logger.info(f"[{self.name}] Playwright list got {len(items)} javascript links")
            return items[:max_pages]

        except Exception as e:
            logger.error(f"[{self.name}] fetch_list 失败: {e}")
            return []
        finally:
            try: page.close()
            except Exception: pass

    # ---------- 详情获取 (popup click 模式) ----------
    def fetch_detail_via_click(self, title_hint: str) -> Optional[Dict]:
        """
        回到首页 → Playwright 找匹配 title 的 a → click → 等 popup → 从 popup 抽详情
        返回: {"src": "pw", "html": "...", "url": "..."} 或 None
        """
        page = self._ctx.new_page()

        try:
            page.goto(CCB_BASE, wait_until="domcontentloaded", timeout=20000)
            time.sleep(4)

            popup = None
            with self._ctx.expect_page(timeout=15000) as popup_info:
                payload = {"titleHint": title_hint}
                js_result = page.evaluate("""(payload) => {
                    var hint = payload.titleHint || '';
                    var as = document.querySelectorAll('a');
                    for (var i = 0; i < as.length; i++) {
                        var a = as[i];
                        var t = (a.innerText || '').trim();
                        var h = a.getAttribute('href') || '';
                        if (h !== 'javascript:;') continue;
                        var cleanT = t.replace(/\\d{4}-\\d{2}-\\d{2}.*$/, '').trim();
                        if (!hint || cleanT.includes(hint.substring(0, 10)) || hint.includes(cleanT.substring(0, 10))) {
                            a.click();
                            return {clicked: true, text: cleanT.substring(0, 60)};
                        }
                    }
                    return {clicked: false};
                }""", payload)

                if not js_result or not js_result.get("clicked"):
                    logger.debug(f"[{self.name}] 没找到匹配 a, title={title_hint[:30]}")
                    page.close()
                    return None

            popup = popup_info.value
            popup.wait_for_load_state("domcontentloaded", timeout=15000)
            time.sleep(2)

            real_url = popup.url
            html = popup.content()

            result = {"src": "pw", "html": html, "url": real_url}

            popup.close()
            page.close()
            return result

        except Exception as e:
            logger.warning(f"[{self.name}] click 失败 ({title_hint[:30]}): {str(e)[:80]}")
            try:
                if popup: popup.close()
                page.close()
            except Exception:
                pass
            return None

    # ---------- 详情解析 ----------
    def _parse_detail_html(self, html: str, url: str, title_from_list: str = "") -> Dict:
        """
        建行 popup 详情页解析
        无 h1, 用 body innerText 第一行做标题
        """
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "lxml")

        # 标题: h1/h2 > body text 第一行 > list title
        title = ""
        for selector in ["h1", "h2", ".content h1", ".content h2", ".detail-title", ".notice-title", "[class*='title']"]:
            el = soup.select_one(selector)
            if el:
                t = el.get_text(strip=True)
                if t and len(t) > 5 and not any(b in t for b in self.TITLE_BLACKLIST):
                    title = t
                    break

        if not title:
            body_text = soup.get_text("\n")
            for line in body_text.split("\n"):
                line = line.strip()
                if line and len(line) > 10 and not any(b in line for b in self.TITLE_BLACKLIST) \
                        and not re.match(r'^\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?$', line):
                    title = line
                    break

        if not title:
            title = title_from_list

        # 日期
        pub_date = ""
        dm = re.search(r'发布时间[:：]\s*(\d{4}-\d{1,2}-\d{1,2})', html)
        if not dm:
            dm = re.search(r'(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?)', soup.get_text())
        if dm:
            pub_date = dm.group(1).replace("年", "-").replace("月", "-").replace("日", "").replace("/", "-")
            if len(pub_date) == 7: pub_date += "-01"

        # 采购人 (body text 里搜)
        buyer = ""
        body_text = soup.get_text("\n")
        for line in body_text.split("\n"):
            line = line.strip()
            if "采购人" in line or "招标人" in line or "建设单位" in line or "发包人" in line:
                m = re.search(r'(?:采购人|招标人|建设单位|发包人)[:：]\s*(.+?)(?:\s|$|\(|【|\[)', line)
                if m:
                    buyer = m.group(1).strip()[:50]
                    break

        # 正文 (去掉导航/页脚) —— clean_content 需 BeautifulSoup 对象, 不能传 str
        content = clean_content(soup)

        return {
            "title": title,
            "publish_date": pub_date,
            "buyer": buyer,
            "content": content,
            "source_url": url,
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
            list_title = item.get("t", "")
            logger.info(f"[{self.name}] ====== 处理进度 {idx}/{len(list_items)} =====")

            detail_result = self.fetch_detail_via_click(list_title)

            if not detail_result:
                logger.debug(f"[{self.name}] [{idx}] 详情获取失败: {list_title[:40]}")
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
                    "source_url": detail["source_url"],
                    "content": detail["content"],
                    "publish_date": detail.get("publish_date"),
                    "buyer": detail.get("buyer"),
                    "source_platform": self.source,
                }

                ok = self.save_bid(bid_data)
                if ok:
                    saved += 1
                    logger.info(f"[{self.name}] ✓ [{idx}/{len(list_items)}] {list_title[:50]}")
                else:
                    logger.debug(f"[{self.name}] 跳过重复 [{idx}] {list_title[:50]}")

            except Exception as e:
                logger.warning(f"[{self.name}] [{idx}] ❌ 解析失败: {str(e)[:80]}")
                failed += 1

        self._close_browser()

        logger.info(f"[{self.name}] ========== 完成 ==========")
        logger.info(f"  处理: {len(list_items)} 条, 保存: {saved} 条, 失败: {failed} 条")
        return {"total": len(list_items), "saved": saved, "failed": failed}
