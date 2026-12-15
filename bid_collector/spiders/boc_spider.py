# -*- coding: utf-8 -*-
"""
中国银行 - 集中采购平台
URL: https://ctpch.fmscop.bankofchina.com/pcm/

技术链路 (模板 F - Playwright 拦截 SPA API + goto hash 详情):
  列表: Playwright 渲染 → 拦截 /c-pcm-web/.../getNotice / getNoticeByType
        → list[].pkNotice(NOTIxxx/TRESxxx) + ancmHdlnCntnt(标题) + ancmAncDt(日期)
          + noticeType + purchaseType
  详情: Playwright goto #/first-page/detail?noticeType=X&pkNotice=XXX&purchaseType=Y
        → 拦截 getNoticeDetail → data.ancmCntnt 直接是 HTML 正文!
  解析: ancmCntnt 就是完整公告 HTML, BeautifulSoup clean_content 直接抽正文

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

BOC_BASE = "https://ctpch.fmscop.bankofchina.com/pcm/"
# 这两个 API 都返回列表, URL 是固定的 (Vue 部署在 nginx 反代下)
BOC_API_NOTICE = "/c-pcm-web/C08411SUP000/v1/SupplierEnroll/client/getNotice"
BOC_API_BY_TYPE = "/c-pcm-web/C08411SUP000/v1/SupplierEnroll/client/getNoticeByType"
BOC_API_DETAIL = "/c-pcm-web/C08411SUP000/v1/SupplierEnroll/client/getNoticeDetail"


def _parse_dt(s: str) -> str:
    """'2026-12-15 17:33:35' → '2026-12-15'"""
    if not s:
        return ""
    m = re.match(r'(\d{4}-\d{2}-\d{2})', s)
    return m.group(1) if m else s[:10]


def _guess_bid_type(title: str, notice_type: int = 0) -> tuple:
    """返回 (bid_type, notice_nature)"""
    t = title or ""
    if any(k in t for k in ["结果公告", "中标公告", "成交公告", "入围公告"]):
        return ("中标结果公告", None)
    if any(k in t for k in ["变更公告", "更正公告", "答疑公告", "澄清公告"]):
        return ("招标公告", "变更公告")
    if any(k in t for k in ["终止公告", "废标公告"]):
        return ("招标公告", "终止公告")
    if any(k in t for k in ["处罚", "告知函", "声明", "公示"]):
        return ("其他", None)
    if any(k in t for k in ["单一来源", "竞争性谈判", "竞争性磋商", "询价"]):
        return ("招标公告", None)
    # noticeType 映射 (探测到 noticeType=3 是结果)
    if notice_type == 3:
        return ("中标结果公告", None)
    return ("招标公告", None)


class BocSpider(BaseSpider):
    """中国银行 - 集中采购平台爬虫"""

    name = "中国银行集中采购平台"
    source = "中国银行集中采购平台"

    def __init__(self):
        super().__init__(self.source)
        self._pw = None
        self._browser = None
        self._ctx = None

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

    # ---------- 拦截 SPA API → 解析列表 ----------
    def _collect_list_via_pw(self) -> List[Dict]:
        """Playwright 打开首页 + 点更多 → 拦截列表 API → 返回公告列表"""
        page = self._ctx.new_page()

        # page 级别拦截 (比 context 更可靠)
        list_bodies = []
        all_resp_urls = []
        def on_resp(resp):
            u = resp.url
            all_resp_urls.append(u)
            if BOC_API_NOTICE in u or BOC_API_BY_TYPE in u:
                try:
                    body = resp.text()
                    if len(body) > 200:
                        list_bodies.append(body)
                except Exception:
                    pass
        page.on('response', on_resp)

        page.goto(BOC_BASE, wait_until='networkidle', timeout=30000)
        page.wait_for_timeout(3000)
        logger.info(f"[{self.name}] 首页加载完, 已拦截 {len(list_bodies)} 个列表 API")

        # 点"更多"进列表页 (purchase1)
        more_clicked = page.evaluate("""() => {
            var els = document.querySelectorAll('*');
            for (var el of els) {
                if ((el.innerText || '').trim() === '更多') {
                    try { el.click(); return true; } catch(e) {}
                }
            }
            return false;
        }""")
        if more_clicked:
            logger.info(f"[{self.name}] 点了'更多', 等待列表页 API...")
            page.wait_for_timeout(4000)

        # 再等一会儿确保所有 API 都返回
        page.wait_for_timeout(2000)
        logger.info(f"[{self.name}] 最终拦截列表 API: {len(list_bodies)} 个, 总响应: {len(all_resp_urls)}")
        if list_bodies:
            try:
                preview = json.loads(list_bodies[0])
                data = preview.get("data", {})
                cnt = len(data) if isinstance(data, list) else (len(data.get("list", data.get("records", []))) if isinstance(data, dict) else 0)
                logger.info(f"[{self.name}] 第 1 个 API 返回 {cnt} 条")
            except Exception:
                pass

        all_items = []
        seen_pks = set()
        for body in list_bodies:
            try:
                j = json.loads(body)
                # 中行定制 JSON: respBody.data 才是列表 (不是顶层 data)
                # 兼容 respBody.data(list) 和 respBody.{list_key}(dict 嵌套) 两种
                resp_body = j.get("respBody") or {}
                if not isinstance(resp_body, dict):
                    resp_body = j  # 兜底: 如果 respBody 不存在, 退回顶层兼容
                items = []
                raw_data = resp_body.get("data")
                if isinstance(raw_data, list):
                    items = raw_data
                elif isinstance(raw_data, dict):
                    for k, v in raw_data.items():
                        if isinstance(v, list) and len(v) > 0:
                            items = v
                            break

                for it in items:
                    if not isinstance(it, dict):
                        continue
                    pk = it.get("pkNotice", "")
                    if not pk or pk in seen_pks:
                        continue
                    seen_pks.add(pk)

                    all_items.append({
                        "pkNotice": pk,
                        "title": (it.get("ancmHdlnCntnt") or "").strip(),
                        "publish_date": _parse_dt(it.get("ancmAncDt", "")),
                        "noticeType": it.get("noticeType", 0),
                        "purchaseType": it.get("purchaseType", 0),
                        "ancmCntnt": it.get("ancmCntnt", ""),  # 列表页可能也带部分内容
                    })
            except Exception as e:
                logger.warning(f"[{self.name}] 列表 API 解析失败: {str(e)[:60]}")

        page.close()
        logger.info(f"[{self.name}] 拦截列表 API {len(list_bodies)} 次, 去重后 {len(all_items)} 条")
        return all_items

    # ---------- 单条详情: goto hash + 拦截 getNoticeDetail ----------
    def _fetch_detail_via_pw(self, page, item: Dict) -> Optional[Dict]:
        """在给定 page 里 goto hash 路由 → 拦截详情 API → 返回 html + url"""
        detail_body_holder = []
        def on_detail(resp):
            if BOC_API_DETAIL in resp.url:
                try: detail_body_holder.append(resp.text())
                except: pass
        page.on('response', on_detail)

        pk = item.get("pkNotice", "")
        nt = item.get("noticeType", 0) or 0
        pt = item.get("purchaseType", 0) or 0

        detail_url = f"{BOC_BASE}#/first-page/detail?noticeType={nt}&pkNotice={pk}&purchaseType={pt}"
        try:
            page.goto(detail_url, wait_until='networkidle', timeout=20000)
        except Exception as e:
            logger.debug(f"[{self.name}] goto 详情失败: {str(e)[:60]}")
            return None

        page.wait_for_timeout(2000)

        if not detail_body_holder:
            return None

        try:
            j = json.loads(detail_body_holder[0])
            # 中行定制 JSON: respBody.data 才是详情对象
            data = (j.get("respBody") or j.get("data") or {})
            # 详情的 respBody 可能直接就是 dict (而非 {data: {...}})
            # 也可能是 {data: {...}} 嵌套
            if isinstance(data, dict) and "data" in data and isinstance(data["data"], dict):
                data = data["data"]
            if not isinstance(data, dict):
                return None

            ancm_cntnt = data.get("ancmCntnt", "")  # HTML 正文
            real_title = data.get("ancmHdlnCntnt", "")
            real_dt = data.get("ancmAncDt", "")
            # 其他可能的字段
            purchaser = ""
            for k in ["purchaser", "procurementOrg", "ancmOrg", "orgName"]:
                if data.get(k):
                    purchaser = str(data[k])[:100]
                    break

            return {
                "html": ancm_cntnt or "",
                "title_from_api": real_title,
                "publish_date_from_api": _parse_dt(real_dt),
                "purchaser": purchaser,
                "url": detail_url,
            }
        except Exception as e:
            logger.warning(f"[{self.name}] 详情 API JSON 解析失败: {str(e)[:60]}")
            return None

    # ---------- 主流程 ----------
    def run(self, max_pages: int = 30, **kwargs) -> Dict:
        logger.info(f"[{self.name}] ====== 开始采集 (max_pages={max_pages}) =====")

        self._ensure_browser()

        # 1. 拦截 SPA API 拿列表
        list_items = self._collect_list_via_pw()
        if not list_items:
            logger.warning(f"[{self.name}] 列表为空")
            return {"total": 0, "saved": 0, "failed": 0}

        list_items = list_items[:max_pages]
        logger.info(f"[{self.name}] 待采集 {len(list_items)} 条")

        # 2. 单条详情 (每条新开 page 也可以, 因为 SPA 详情页不依赖前一条状态)
        saved = 0
        failed = 0

        for idx, item in enumerate(list_items, 1):
            list_title = item.get("title", "")
            logger.info(f"[{self.name}] ====== [{idx}/{len(list_items)}] {list_title[:50]} =====")

            # 新 page 拿详情 (每次新开更干净, 避免 SPA 路由残留)
            detail_page = self._ctx.new_page()
            try:
                detail = self._fetch_detail_via_pw(detail_page, item)
            finally:
                try: detail_page.close()
                except Exception: pass

            if not detail:
                # 兜底: 列表 API 可能也带 ancmCntnt
                list_cntnt = item.get("ancmCntnt", "")
                if list_cntnt and len(list_cntnt) > 100:
                    detail = {
                        "html": list_cntnt,
                        "title_from_api": item.get("title", ""),
                        "publish_date_from_api": item.get("publish_date", ""),
                        "purchaser": "",
                        "url": f"{BOC_BASE}#/first-page/detail?noticeType={item.get('noticeType',0)}&pkNotice={item.get('pkNotice','')}&purchaseType={item.get('purchaseType',0)}",
                    }
                    logger.debug(f"[{self.name}] 用列表页自带内容兜底")
                else:
                    failed += 1
                    continue

            try:
                # 解析 ancmCntnt (就是 HTML 正文)
                html = detail.get("html", "")
                from bs4 import BeautifulSoup

                title = detail.get("title_from_api") or item.get("title", "")
                pub_date = detail.get("publish_date_from_api") or item.get("publish_date", "")
                purchaser = detail.get("purchaser", "")
                bid_type, notice_nature = _guess_bid_type(title, item.get("noticeType", 0))

                buyer = purchaser
                if not buyer:
                    # 尝试从 HTML 里找采购人
                    soup = BeautifulSoup(html, "lxml") if html else None
                    if soup:
                        for text in soup.stripped_strings:
                            text = text.strip()
                            for kw in ["采购人", "招标人", "建设单位", "采购单位"]:
                                if kw in text and len(text) < 80:
                                    m = re.search(r'(?:%s)[:：]\s*(.+?)(?:\s|$|，|；)' % re.escape(kw), text)
                                    if m:
                                        buyer = m.group(1).strip()[:50]
                                        break
                            if buyer:
                                break

                # 正文
                content = ""
                if html:
                    soup = BeautifulSoup(html, "lxml")
                    content = clean_content(soup)
                elif detail.get("body_text"):
                    content = detail["body_text"]

                bid_data = {
                    "title": title,
                    "url": detail["url"],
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

            time.sleep(0.8)

        self._close_browser()
        logger.info(f"[{self.name}] done: total={len(list_items)} saved={saved} failed={failed}")
        return {"total": len(list_items), "saved": saved, "failed": failed}
