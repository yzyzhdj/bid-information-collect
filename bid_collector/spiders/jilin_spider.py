"""
吉林省公共资源交易中心采集器 (政府采购)
API: https://haiyun.jl.gov.cn/irs/front/search

数据特征:
  - 列表通过 IRS 搜索 API (POST JSON) 返回, 响应中含 listAndBox 列表
  - 通过 URL 路径段区分 6 个分类:
      zfcg/zbgg      招标公告
      zfcg/zbggzfcg  中标/成交结果公告
      zfcg/bggg      变更/澄清公告
      zfcg/fbgg      废标/终止公告
      zfcg/zqyjgg    征求意见公告 (主要是单一来源公示)
      zfcg/htgg      合同公告
  - 详情页: http://www.ggzyzx.jl.gov.cn/jyxx/zfcg/{sub}/{yyyymm}/t{yyyymmdd}_{id}.html
  - 详情页正文在 div.c_main 中, 字段以 "项目编号:xxx" / "名 称:xxx" / "联系方式:xxx" 等格式给出
"""

import re
import json
import urllib3
urllib3.disable_warnings()

import requests
from datetime import datetime
from bs4 import BeautifulSoup
from loguru import logger

from bid_collector.spiders.base import BaseSpider, clean_content
from bid_collector.config import REQUEST_TIMEOUT


BASE_URL = "http://www.ggzyzx.jl.gov.cn"
API_URL = "https://haiyun.jl.gov.cn/irs/front/search"
LIST_PAGE_URL = "http://www.ggzyzx.jl.gov.cn/jyxx/zfcg/zbgg/"

# 6 个分类 (sub_code) -> 配置
# 通过 URL 路径段第 2 段识别: jyxx/zfcg/{sub_code}/...
# 抓取时一次拉大量数据, 按 url 段过滤
SUBCATEGORY_CONFIG = {
    "zbgg": {
        "name": "招标公告",
        "bid_type": "招标公告",
        "notice_nature": "招标公告",
        "category": "其他",       # 政府采购种类多, 由 classify_bid_category 细化
        "bid_phase": "招标",
        "url_seg": "zbgg",
    },
    "zbggzfcg": {
        "name": "中标/成交结果公告",
        "bid_type": "中标公告",
        "notice_nature": "中标公告",
        "category": "其他",
        "bid_phase": "中标",
        "url_seg": "zbggzfcg",
    },
    "bggg": {
        "name": "变更/澄清公告",
        "bid_type": "变更公告",
        "notice_nature": "变更公告",
        "category": "其他",
        "bid_phase": "招标",        # 变更公告阶段仍是招标
        "url_seg": "bggg",
    },
    "fbgg": {
        "name": "废标/终止公告",
        "bid_type": "废标公告",
        "notice_nature": "废标公告",
        "category": "其他",
        "bid_phase": "废标",
        "url_seg": "fbgg",
    },
    "zqyjgg": {
        "name": "征求意见公告",
        "bid_type": "征求意见公告",
        "notice_nature": "征求意见公告",
        "category": "其他",
        "bid_phase": "招标",        # 征求意见在招标阶段前
        "url_seg": "zqyjgg",
        "search_word": "意见",      # 用"意见"搜索能更精准拉到该分类
    },
    "htgg": {
        "name": "合同公告",
        "bid_type": "合同公告",
        "notice_nature": "合同公告",
        "category": "其他",
        "bid_phase": "中标",        # 合同公告在中标后
        "url_seg": "htgg",
        "search_word": "合同",      # htgg 数据极少, 用"合同"搜索
    },
}


class JilinSpider(BaseSpider):
    """吉林省公共资源交易中心采集器 (政府采购)"""

    SOURCE = "吉林省公共资源交易中心"

    def __init__(self):
        super().__init__(self.SOURCE)
        self.session.headers.update({
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": LIST_PAGE_URL,
            "Origin": "http://www.ggzyzx.jl.gov.cn",
        })
        # 默认 6 个分类全跑
        self.target_sub_codes = list(SUBCATEGORY_CONFIG.keys())
        # 关键修复: fetch_list 失败时, 把详细错误存到 _last_fetch_error,
        # 让 task_manager 的 logging_fetch_list 包装能读取并写入实时日志
        # 修复前: 管理后台只显示"❌ 第 N 页列表获取失败", 无法判断是限流/SSL/超时/反爬
        self._last_fetch_error = None
        # 关键修复 (生产环境 2026-07-25 反馈定时采集失败):
        # 吉林 IRS 平台对代理 IP 返回 code:1002 "参数错误" 伪装反爬 + 频繁 RemoteDisconnected
        # 用户实测: 不开代理能采集, 开启代理走 siyetian 代理池后定时批量失败
        # 强制禁用代理, 让 base.request() 走直连 (fetch_list 已是直连)
        self._use_proxy = False
        # 关键: 真实浏览器请求头, 降低被 IRS 风控识别为爬虫的概率
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/120.0.0.0 Safari/537.36",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Accept-Encoding": "gzip, deflate",
            "Connection": "keep-alive",
        })

    # ============== 列表 API (POST) ==============
    def fetch_list(self, page=1, **kwargs):
        """通过 IRS 搜索 API 获取列表数据

        Args:
            sub_code: 子分类 (zbgg/zbggzfcg/bggg/fbgg/zqyjgg/htgg),
                     留空则拉所有数据 (searchWord=公告)
            page_size: 每页条数
            start_date / end_date: 日期范围 (YYYY-MM-DD)
        """
        page_size = kwargs.get("page_size", 20)
        start_date = kwargs.get("start_date") or None
        end_date = kwargs.get("end_date") or None
        sub_code = kwargs.get("sub_code")

        # 根据 sub_code 决定 searchWord
        # zqyjgg 用"意见"才能拉到; htgg 用"合同"; 其他用"公告"
        if sub_code and sub_code in SUBCATEGORY_CONFIG:
            sw = SUBCATEGORY_CONFIG[sub_code].get("search_word", "公告")
        else:
            sw = "公告"

        param = {
            "code": "1892dd01822",      # 吉林省政府采购的 code
            "searchWord": sw,
            "orderBy": "time",
            "dataTypeId": "501",         # 必填, 否则 API 返回 0 条
            "searchBy": "all",
            "pageNo": page,
            "pageSize": page_size,
            "granularity": "ALL",
            "beginDateTime": start_date or "",
            "endDateTime": end_date or "",
            "isSearchForced": 0,
        }
        # 直接用 self.session 走底层 requests (避免 base.request() 重试逻辑吞掉具体错误)
        # 关键: 失败时记录详细诊断信息 (HTTP 状态码 + 响应内容前 200 字符 + 错误类型),
        #       让管理后台能直接看到失败原因, 不再仅显示"列表获取失败"
        # 错误同时保存到 self._last_fetch_error, 让 task_manager 的 logging_fetch_list 包装能读取
        from bid_collector.config import HEADERS, REQUEST_TIMEOUT
        self._last_fetch_error = None  # 重置
        try:
            resp = self.session.post(
                API_URL, json=param, verify=False, timeout=REQUEST_TIMEOUT,
            )
            resp.encoding = "utf-8"
            if resp.status_code != 200:
                # 关键修复: 显式记录状态码 + 响应体前 200 字符, 便于诊断限流/反爬
                preview = (resp.text or "")[:200].replace("\n", " ")
                err_msg = f"HTTP {resp.status_code}, 响应预览: {preview!r}"
                self._last_fetch_error = err_msg
                logger.warning(
                    f"[{self.name}] [page={page}] IRS API 返回非 200: {err_msg}"
                )
                return None
            if not resp.text or len(resp.text) < 50:
                err_msg = f"响应过短 (len={len(resp.text)}), 可能被风控"
                self._last_fetch_error = err_msg
                logger.warning(f"[{self.name}] [page={page}] IRS API {err_msg}")
                return None
            return resp.text
        except requests.RequestException as e:
            err_msg = f"{type(e).__name__}: {str(e)[:200]}"
            self._last_fetch_error = err_msg
            logger.warning(
                f"[{self.name}] [page={page}] IRS API 请求异常: {err_msg}"
            )
            return None
        except Exception as e:
            err_msg = f"{type(e).__name__}: {str(e)[:200]}"
            self._last_fetch_error = err_msg
            logger.warning(
                f"[{self.name}] [page={page}] IRS API 未知异常: {err_msg}"
            )
            return None

    def parse_list(self, html, sub_code=None):
        """解析列表响应, 根据 sub_code 过滤分类

        Args:
            sub_code: 留空则返回全部; 传具体 sub_code 时按 url 段过滤
        """
        if not html:
            return []
        try:
            data = json.loads(html)
        except json.JSONDecodeError:
            logger.warning(f"[{self.name}] 列表数据非 JSON: {html[:200]}")
            return []

        # IRS 响应结构: data.middle.listAndBox[].data.{url,title,pubtime,...}
        middle = data.get("data", {}).get("middle", {}) if isinstance(data, dict) else {}
        items_raw = middle.get("listAndBox", []) or []
        if not items_raw:
            return []

        # 限制 sub_code 到本采集器支持的子集
        if sub_code and sub_code not in SUBCATEGORY_CONFIG:
            logger.warning(f"[{self.name}] 未知 sub_code: {sub_code}")
            return []
        target_seg = SUBCATEGORY_CONFIG[sub_code]["url_seg"] if sub_code else None

        items = []
        for entry in items_raw:
            try:
                d = entry.get("data", {}) if isinstance(entry, dict) else {}
                if not d:
                    continue
                url = d.get("url", "") or ""
                if not url:
                    continue
                # 必须是 zfcg 分类
                if "/zfcg/" not in url:
                    continue
                # sub_code 过滤
                if target_seg:
                    seg_pattern = f"/zfcg/{target_seg}/"
                    if seg_pattern not in url:
                        continue
                else:
                    # 不过滤 sub_code 时, 跳过不在 6 个分类内的
                    if not any(f"/zfcg/{cfg['url_seg']}/" in url for cfg in SUBCATEGORY_CONFIG.values()):
                        continue

                title = d.get("title", "") or ""
                # 标题去 HTML 标签
                title = re.sub(r"<[^>]+>", "", title).strip()
                if not title:
                    continue

                # 发布日期 (IRS 字段是 'time', 格式: '2026-07-24' 或 '2026-07-24 12:34:56')
                pub = d.get("time", "") or d.get("pubtime", "") or d.get("pubTime", "") or d.get("publishDate", "")
                pub = self._parse_date(pub)

                items.append({
                    "title": title,
                    "url": url,
                    "publish_date": pub,
                    "summary": d.get("summary", "") or d.get("content", ""),
                    "_raw": d,  # 保留原始 data, 便于按 sub_code 推断
                })
            except Exception as e:
                logger.error(f"[{self.name}] 解析列表项失败: {e}")
        return items

    # ============== 详情页 (普通 HTML) ==============
    def fetch_detail(self, url):
        """访问详情页获取完整 HTML (GBK 编码)"""
        if not url:
            return None
        return self.request(url, verify=False, encoding="utf-8")

    def parse_detail(self, html, url):
        """解析详情页, 提取 c_main 区域正文 + 附件链接

        详情页结构:
            <div class="c_main"> ... 正文 ... </div>
        正文末尾通常有附件链接 (如 "招标文件正文.pdf").

        噪声清理 (id=666270 反馈):
        - 头部 UI 元素: "发布日期:xxx 来源: 阅读次数: 字体:[] 分享:"
        - 字体大小切换 + 分享按钮 div.r_links
        - 单一来源公告在"采购单位概况"无数据时显示"暂无公开信息"
        """
        if not html:
            return {"_records": []}

        soup = BeautifulSoup(html, "lxml")

        # 0) 移除页面 UI 噪声元素 (在找 c_main 之前)
        # 字体大小切换 + 分享按钮: <div class="r_links">字体:[] 分享:...</div>
        for sel in ["div.r_links", "div.share", "div.print", "div.toolbar",
                    "span.ydcs", "div[class*='share']", "div[class*='tool']"]:
            for el in soup.select(sel):
                el.decompose()
        # 含"阅读次数"/"分享"/"字体"/"我要打印"等文本的孤立标签
        for tag in soup.find_all(["div", "span", "label", "p"]):
            txt = tag.get_text(strip=True)
            if not txt or len(txt) > 80:
                continue
            # 全是 UI 标签文本才删
            if re.fullmatch(r"(?:发布日期[:：]?\S*\s*)?(?:来源[:：]?\s*)?(?:阅读次数[:：]?\s*)?(?:字体[:：]?)?(?:分享[:：]?)?(?:\[\s*\])?(?:\s*(?:分享|打印|关闭|字体))*\s*", txt):
                tag.decompose()
                continue
            if txt in ("来源：", "阅读次数：", "字体：", "分享：", "我要打印", "打印", "关闭"):
                tag.decompose()
                continue
            # 发布日期: 2025-07-08
            if re.fullmatch(r"发布日期[:：]\s*\d{4}[-/]\d{1,2}[-/]\d{1,2}", txt):
                tag.decompose()
                continue

        # 1) 找正文容器
        text_div = None
        for sel in [
            "div.c_main",
            "div.detail",
            "div.article-content",
            "div.content",
            "div.text",
            "div.article",
        ]:
            el = soup.select_one(sel)
            if el and len(el.get_text(strip=True)) > 100:
                text_div = el
                break
        if not text_div:
            body = soup.select_one("body")
            text_div = body
        if not text_div:
            return {"_records": []}

        # 1.5) 在 text_div 内清理审核员署名 div
        # 关键: 公告末尾的审核员署名 <div id="bottom_ly_box"> 包了 3 个 <p>:
        #   <p>初审：xxx</p> / <p>复审：xxx</p> / <p>终审：xxx</p>
        # 还可能有注释 <!-- 来源，初审--> 紧跟其前
        # 必须从 text_div 内部移除, 不能只对 soup 顶层处理 (c_main 内的 div 不会被外层选择器匹配)
        # 关键修复 (id=666484): 包含 div#bottom_ly_box (单一来源公告集中打包了初审/复审/终审)
        for sel in [
            "div#bottom_ly_box",        # 单一来源公告审核员署名打包 div
            "div.ly_box",               # 兼容变体 id
            "div.reviewer",             # 通用 class
            "div[class*='reviewer']",   # 模糊匹配
            "div[class*='audit']",      # 审计相关
        ]:
            for el in text_div.select(sel):
                el.decompose()
        # 兜底: 清理 text_div 内的孤立 <p>初审/复审/终审：xxx</p> 标签
        # 这些可能在某些公告里直接散落在末尾, 没有 bottom_ly_box 包裹
        for tag in text_div.find_all(["p", "div", "span"]):
            txt = tag.get_text(strip=True)
            if not txt or len(txt) > 60:
                continue
            if re.fullmatch(r"(?:来源|初审|复审|终审)\s*[:：]\s*[\S\s]{0,30}", txt):
                tag.decompose()

        # 2) 附件提取 (必须在 clean_content 之前)
        attachments = self._extract_attachments(soup, url)

        # 3) 清理后的 HTML
        content_html = clean_content(text_div)

        # 4) 纯文本 (用于正则匹配字段)
        content_text = text_div.get_text("\n", strip=True)
        content_text = re.sub(r"[ \t]+", " ", content_text)
        content_text = re.sub(r"\n{2,}", "\n", content_text).strip()
        # 兜底清理: 残留的 UI 噪声 (即使 HTML 元素已删除, get_text 后可能还有拼接的)
        # 模式: "发布日期：2025-07-08来源：阅读次数：字体：[]分享："
        content_text = re.sub(
            r"发布日期[:：]\s*\d{4}[-/]\d{1,2}[-/]\d{1,2}\s*"
            r"(?:来源[:：]\s*)?(?:阅读次数[:：]\s*)?"
            r"(?:字体[:：]?)\s*(?:\[\s*\])?\s*"
            r"(?:分享[:：]?\s*)?",
            "",
            content_text,
        )
        # 单独的"来源："/"阅读次数："/"字体：[]分享：" 等
        content_text = re.sub(r"\n?\s*来源[:：]\s*\n", "\n", content_text)
        content_text = re.sub(r"\n?\s*阅读次数[:：]\s*\n", "\n", content_text)
        content_text = re.sub(r"\n?\s*字体[:：]?\s*(?:\[\s*\])?\s*分享[:：]?\s*\n", "\n", content_text)
        # 关键修复 (id=666270): 清理审核员署名"来源："/"初审："/"复审："/"终审："
        # 公告末尾常有 "初审：xxx 复审：xxx 终审：xxx" 等审核流程署名, 不是公告内容
        # 多种格式:
        #   - "来源：xxxxx  初审：陈迪（开评标）  复审：于涛  终审：毕明深"
        #   - "来源：  初审：  复审：  终审：" (空值)
        #   - "来源：吉林省财政厅政府采购管理处" (政府采购管理处)
        #   - 文末直接以"终审：xxx"结尾 (无换行符)
        # 关键: 末尾追加 \n 让 "模式 1" 也能匹配文末
        content_text = content_text.rstrip() + "\n"
        for label in ("来源", "初审", "复审", "终审"):
            # 模式 1: 标签独占一行 (含空白), 行末必有 \n
            content_text = re.sub(rf"\n?\s*{label}[:：]\s*[^\n]*\n", "\n", content_text)
            # 模式 2: 标签在文末 (后面无内容, 但前面补了 \n 已被模式 1 处理, 这里处理孤立 "终审：xxx" 无冒号/空白的情况)
            content_text = re.sub(rf"\s*{label}[:：]\s*$", "", content_text)
            # 模式 3: 多个标签在一行 (如 "来源：xxx  初审：xxx  复审：xxx  终审：xxx")
            content_text = re.sub(rf"\s+{label}[:：][^\n]*?(?=\s+(?:来源|初审|复审|终审|联系人|联系方式|$))", "", content_text)
        # 兜底: 清理可能残留的 "来源" "初审" "复审" "终审" 单独行
        for label in ("来源", "初审", "复审", "终审"):
            content_text = re.sub(rf"\n\s*{label}[:：]?\s*\n", "\n", content_text)
        content_text = re.sub(r"\n{2,}", "\n", content_text).strip()

        return {
            "_records": [{
                "title": None,        # 用 list 阶段 title
                "content": content_html,
                "content_text": content_text,
                "attachments": attachments,
            }]
        }

    def _extract_attachments(self, soup, page_url):
        """提取附件链接 (PDF/Word/Excel/压缩包)"""
        if not soup or not page_url:
            return []
        from urllib.parse import urljoin, unquote

        attachments = []
        seen = set()
        # 排除的扩展名
        skip_exts = (".css", ".js", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg", ".woff", ".htm", ".html")
        ext_re = re.compile(
            r"\.(?:pdf|docx?|xlsx?|zip|rar|7z|tar|gz|pptx?|wps|et|dps|txt|csv|xml|json)(?:\?|$|#)",
            re.I,
        )

        for a in soup.find_all("a"):
            href = (a.get("href", "") or "").strip()
            text = a.get_text(strip=True)
            title = (a.get("title", "") or "").strip()
            name = title or text

            if not href or href.startswith("#") or href.startswith("javascript:"):
                # 兜底: 如果链接文本是 PDF 名称, 也尝试构造绝对 URL
                if name and ext_re.search(name):
                    # 无法确定 URL, 跳过
                    continue
                continue

            # 排除非文件链接
            if any(href.lower().endswith(ext) for ext in skip_exts):
                continue

            # 仅保留含扩展名的链接
            if not ext_re.search(href) and not (name and ext_re.search(name)):
                continue

            # 拼接绝对 URL
            if href.startswith("http"):
                full_url = href
            elif href.startswith("//"):
                full_url = "http:" + href
            elif href.startswith("/"):
                full_url = BASE_URL + href
            else:
                # 相对路径
                full_url = urljoin(page_url, href)

            if full_url in seen:
                continue
            seen.add(full_url)

            if not name:
                name = unquote(full_url.split("/")[-1].split("?")[0]) or "附件"
            attachments.append({"url": full_url, "name": name[:200]})

        return attachments

    def _parse_date(self, s):
        """统一日期解析: '2026-07-24' / '2026/07/24 12:34' / 各种格式 -> 'YYYY-MM-DD HH:MM:SS'"""
        if not s:
            return None
        s = str(s).strip()
        # 优先匹配 yyyy-mm-dd 或 yyyy/mm/dd
        m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
        if m:
            y, mo, d = m.group(1), m.group(2).zfill(2), m.group(3).zfill(2)
            # 尝试补上时间
            t = re.search(r"(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?", s)
            if t:
                hh, mm, ss = t.group(1).zfill(2), t.group(2).zfill(2), (t.group(3) or "00").zfill(2)
                return f"{y}-{mo}-{d} {hh}:{mm}:{ss}"
            return f"{y}-{mo}-{d} 00:00:00"
        # 紧凑格式 yyyymmdd
        m = re.search(r"(\d{4})(\d{2})(\d{2})", s)
        if m:
            return f"{m.group(1)}-{m.group(2)}-{m.group(3)} 00:00:00"
        return None

    # ============== 字段提取 ==============
    def _extract_fields(self, text, sub_code=None):
        """从详情页文本提取标准字段 (兼容 6 类公告的多种字段标签)

        Args:
            text: 纯文本
            sub_code: 用于限定 winner/win_amount 提取范围 (仅中标/合同/单一来源类)
        """
        result = {}
        if not text:
            return result

        # 0) 公告类型细判 (从标题/正文关键词)
        # 已在 build_record 阶段由 sub_code 决定, 这里不再覆盖

        # 1) 项目编号 (JLSZC2026... 风格, 14-20 位字母数字)
        if not result.get("project_number"):
            for pat in [
                # "项目编号: JLSZC20260030704"
                r"项目编号\s*[：:]\s*([A-Z][A-Z0-9\-]{8,30})",
                # "采购项目编号: JLSZC..."
                r"采购项目编号\s*[：:]\s*([A-Z][A-Z0-9\-]{8,30})",
                # 变更公告: "原公告的采购项目编号：JLSZC20260040201"
                r"原公告的采购项目编号\s*[：:]\s*([A-Z][A-Z0-9\-]{8,30})",
                # 废标公告: "采购项目 编号 ： JLSZC..." (项目/编号之间可能有空格)
                r"采购\s*项目\s*编号\s*[：:]\s*([A-Z][A-Z0-9\-]{8,30})",
                # 兜底: "编号 ： JLSZC..." (在废标公告"采购项目 编号"换行场景)
                r"编号\s*[：:]\s*([A-Z][A-Z0-9\-]{8,30})",
                # 单一来源中可能含 "项目编号:" 在不同位置
                r"项目编号\s*[：:]\s*([A-Z0-9][A-Z0-9\-]{8,30})",
            ]:
                m = re.search(pat, text)
                if m:
                    val = m.group(1).strip().rstrip(".,;；:：)） ")
                    if val and 8 <= len(val) <= 30:
                        result["project_number"] = val
                        break

        # 2) 预算金额
        if not result.get("budget"):
            for pat in [
                # "预算金额：1980000.00元" / "预算金额：198.00万元"
                r"预算金额\s*[：:]\s*([\d,]+\.?\d*)\s*(元|万元|万)",
                r"采购预算\s*[：:]\s*([\d,]+\.?\d*)\s*(元|万元|万)",
                # "拟采购的货物或服务的预算金额：2000000.00元"
                r"预算金额\s*[：:]\s*([\d,]+\.?\d*)\s*元",
            ]:
                m = re.search(pat, text)
                if m:
                    val = m.group(1).replace(",", "") + (m.group(2) if len(m.groups()) >= 2 else "元")
                    if val and re.search(r"\d", val):
                        # 关键: 归一化为 'X万元' 格式 (base.py 的 format_budget_wan 兜底,
                        # 但这里显式调用可避免历史数据格式问题)
                        try:
                            from bid_collector.utils.extractor import format_budget_wan
                            val = format_budget_wan(val)
                        except Exception:
                            pass
                        result["budget"] = val
                        break

        # 3) 采购人 / 招标人
        if not result.get("buyer"):
            buyer = self._extract_buyer_from_jl(text)
            if buyer:
                result["buyer"] = buyer

        # 4) 采购人联系方式
        if not result.get("buyer_contact"):
            contact = self._extract_contact_jl(text, kind="buyer")
            if contact:
                result["buyer_contact"] = contact

        # 5) 采购人地址
        if not result.get("buyer_address"):
            addr = self._extract_address_jl(text, kind="buyer")
            if addr:
                result["buyer_address"] = addr

        # 6) 代理机构 (默认是 "吉林省公共资源交易中心（吉林省政府采购中心）")
        if not result.get("agent"):
            agent = self._extract_agent_jl(text)
            if agent:
                result["agent"] = agent

        # 7) 代理机构联系人/电话
        if not result.get("agent_contact"):
            contact = self._extract_contact_jl(text, kind="agent")
            if contact:
                result["agent_contact"] = contact

        # 8) 代理机构地址
        if not result.get("agent_address"):
            addr = self._extract_address_jl(text, kind="agent")
            if addr:
                result["agent_address"] = addr

        # 9) 截止时间 / 开标时间
        deadline_val = None
        # 关键: 数字和单位之间可能有换行, 必须用 [\s\S] 替代 . 才能跨行匹配
        # 9.1 招标公告: "提交投标文件截止时间、开标时间和地点 2026年09月09日09点00分"
        m = re.search(
            r"提交投标文件截止时间[\s\S]{0,40}?(\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日(?:\s*\d{1,2}\s*[点时]\s*\d{1,2}\s*分?)?)",
            text
        )
        if m:
            deadline_val = self._norm_date(m.group(1))
        # 9.2 截止时间单独标签
        if not deadline_val:
            m = re.search(r"截止时间\s*[：:]\s*(\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日(?:\s*\d{1,2}\s*[点时]\s*\d{1,2}\s*分?)?)", text)
            if m:
                deadline_val = self._norm_date(m.group(1))
        # 9.3 变更公告: "提交投标文件截止时间（开标时间）和地点： 2026年09月08日09点00分"
        # 关键: 数字和单位之间可能换行 (HTML 转换常见), 用 \s* 允许
        if not deadline_val:
            m = re.search(
                r"截止时间[（(][\s\S]{0,20}?[）)][\s\S]{0,40}?(\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日(?:\s*\d{1,2}\s*[点时]\s*\d{1,2}\s*分?)?)",
                text
            )
            if m:
                deadline_val = self._norm_date(m.group(1))
        # 9.4 竞争性磋商/谈判公告: "响应文件提交 时间：2026年08月13日09点00分" / "并于2026年08月31日09点00分 前递交响应文件"
        if not deadline_val:
            m = re.search(
                r"响应文件提交[\s\S]{0,20}?[：:]?\s*(\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日(?:\s*\d{1,2}\s*[点时]\s*\d{1,2}\s*分?)?)",
                text
            )
            if m:
                deadline_val = self._norm_date(m.group(1))
        # 9.5 竞争性磋商叙述式: "并于2026年08月31日09点00分 前递交响应文件"
        if not deadline_val:
            m = re.search(
                r"于\s*(\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日(?:\s*\d{1,2}\s*[点时]\s*\d{1,2}\s*分?)?)\s*前递交",
                text
            )
            if m:
                deadline_val = self._norm_date(m.group(1))
        # 9.6 "开标时间：日期" / "开标日期：日期" (废标公告中常见, 单一来源公示)
        if not deadline_val:
            m = re.search(r"开标(?:时间|日期)\s*[：:]\s*(\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日(?:\s*\d{1,2}\s*[点时]\s*\d{1,2}\s*分?)?)", text)
            if m:
                deadline_val = self._norm_date(m.group(1))
        if deadline_val:
            result["deadline"] = deadline_val
            # 业务规则: 开标时间 = 截止时间
            if not result.get("open_bid_time"):
                result["open_bid_time"] = deadline_val
        elif not result.get("open_bid_time"):
            # 9.7 单独的开标时间
            m = re.search(r"开标时间\s*[：:]\s*(\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日(?:\s*\d{1,2}\s*[点时]\s*\d{1,2}\s*分?)?)", text)
            if m:
                result["open_bid_time"] = self._norm_date(m.group(1))

        # 10) 招标方式 / 采购方式
        if not result.get("bidding_method"):
            for pat in [
                # 标签型: "采购方式：公开招标"
                r"(?:采购方式|招标方式|竞价方式)\s*[：:]\s*([\u4e00-\u9fa5]{2,15})",
                # 标题中常见: "[电子化][公开招标]"
                r"\[(?:电子化|线下)?\]\s*\[(公开招标|邀请招标|竞争性磋商|竞争性谈判|单一来源|询价|竞争性磋商谈判)\]",
            ]:
                m = re.search(pat, text)
                if m:
                    val = m.group(1).strip()
                    if val and len(val) >= 2:
                        result["bidding_method"] = val[:50]
                        break

        # 11) 中标方 - 仅在 zbggzfcg/htgg/zqyjgg 中提取
        if sub_code in ("zbggzfcg", "htgg", "zqyjgg") and not result.get("winner"):
            for pat in [
                # 成交公告: "供应商名称：xxx"
                r"供应商名称\s*[：:]\s*([^\n,，。；;]{2,100}(?:公司|集团|有限|部|院|所|中心|学校|医院|大学))",
                # 合同公告: "供应商（乙方）：xxx"
                r"供应商（乙方）\s*[：:]\s*([^\n,，。；;]{2,100})",
                # 单一来源: "名称：《中国旅游报》社有限公司"
                r"名称\s*[：:]\s*(《[^\n,，。；;》]{2,50}》社有限公司|[^\n,，。；;]{2,100}(?:公司|集团|有限))",
            ]:
                m = re.search(pat, text)
                if m:
                    val = m.group(1).strip().rstrip(".,;；:： ")
                    if 2 <= len(val) <= 100:
                        result["winner"] = val
                        break

        # 12) 中标金额 (成交金额/合同金额/中标金额) - 仅在 zbggzfcg/htgg 中提取
        if sub_code in ("zbggzfcg", "htgg") and not result.get("win_amount"):
            for pat in [
                # 成交结果公告: "成交金额:xxx"
                r"成交金额\s*[：:]\s*([\d,]+\.?\d*)\s*元",
                # 中标结果公告: "中标金额:xxx" (中标结果)
                r"中标金额\s*[：:]\s*([\d,]+\.?\d*)\s*元",
                # 合同公告: "合同金额:xxx"
                r"合同金额\s*[：:]\s*([\d,]+\.?\d*)",
                # 兜底: "金额:xxx元" (在结果公告中标段)
                r"金额\s*[：:]\s*([\d,]+\.?\d*)\s*元",
            ]:
                m = re.search(pat, text)
                if m:
                    val = m.group(1).replace(",", "") + "元"
                    if val:
                        result["win_amount"] = val
                        break

        return result

    def _extract_buyer_from_jl(self, text):
        """从吉林详情页文本提取采购人/招标人

        支持换行分隔 (HTML 经 get_text("\\n") 后, 标签间会有 \\n)

        三种主要格式:
        1. 招标公告/中标/变更: "1.采购人信息" + 换行 + "名 称：xxx" (有 "信息" 后缀)
        2. 单一来源公示: "采购人：xxx" (直接标签, 无"信息"后缀, 整段不含"1.采购人")
        3. 合同公告: "采购人（甲方）：xxx" (无 "1." 前缀, 有括号)

        关键修复 (id=666329 zqyjgg): 字符类允许换行, 否则 PDF 转换导致的
        "采购人:\\n吉林省\\n人力资源和社会保障厅" 会被截断到 "吉林省".
        修复方法: pattern 字符类从 [^\n,，。；;()（）] 改为 [\\s\\S], 然后在 val
        处理阶段合并内部空白, 同时用 lookahead 限定到下一个字段标签前
        (避免跨段到 "联 系 人" 等联系方式段).
        """
        for pat in [
            # 格式1: 招标公告/中标/变更: "1.采购人信息" + "名 称：xxx"
            r"1\.\s*采购人信息[\s\S]{0,40}?名\s*称\s*[：:]\s*([^\n]{2,80})",
            r"1\.\s*采购人[\s\S]{0,30}?信息[\s\S]{0,40}?名\s*称\s*[：:]\s*([^\n]{2,80})",
            # 格式2: 合同公告: "采购人（甲方）：xxx"
            r"采购人[（(]甲方[）)]\s*[：:]?\s*([^\n]{2,80})",
            # 通用: "采购人：xxx" / "招标人：xxx" (单一来源格式)
            # 关键修复 (id=666329): 字符类允许换行 (PDF 转换常见),
            # lookahead 限定到下一个字段标签前, 避免跨段到"联 系 人"等联系方式段
            r"(?:采购人|招标人)\s*[：:]\s*([\s\S]{2,200}?)(?=\s*(?:项目名称|联系人|联系地址|联系|地址|方式|预算|联\s*系\s*地\s*址|联\s*系\s*人|$))",
            # 通用叙述式: "采购人 xxx" (必须紧跟一个中文字符, 且 lookbehind 不能是 1./数字/点)
            # 关键修复 (id=666329): 字符类允许换行
            r"(?<![1-9\.\s、])\s*(?:采购人|招标人)\s+([\s\S]{2,200}?)(?=\s*(?:项目名称|联系人|联系地址|联系|地址|方式|预算|联\s*系\s*地\s*址|联\s*系\s*人|$))",
            # 变更公告: "名 称：xxx 地址：xxx 联系人：xxx 联系方式：xxx"
            r"名\s*称\s*[：:]\s*([^\n]{2,80}?)(?=\s*(?:地\s*址|联系))",
        ]:
            m = re.search(pat, text)
            if m:
                val = m.group(1).strip()
                # 关键修复 (id=666329): 合并 val 内部空白/换行 (PDF 转换常见, 如 "吉林省\n人力资源和社会保障厅")
                val = re.sub(r"[\s\n]+", "", val)
                # 截断到 "地址/联系方式" 等关键词前
                val = re.split(r"(?:地\s*址|联系|方\s*式|电话|邮箱|邮编)", val, maxsplit=1)[0].strip()
                if 2 <= len(val) <= 60:
                    return val
        return None

    def _extract_agent_jl(self, text):
        """从吉林详情页文本提取代理机构

        三种主要格式:
        1. "2.采购代理机构信息" + 换行 + "名 称：xxx" (有 "信息" 后缀)
        2. 合同公告: "3.吉林省公共资源交易中心（吉林省政府采购中心）" (无 "信息" 后缀)
        3. 单一来源/中标: "采购代理机构：xxx" (叙述式)
        """
        # 模式1: "2.采购代理机构信息" + 换行 + "名 称：xxx"
        m = re.search(
            r"2\.\s*采购代理机构[\s\S]{0,30}?信息[\s\S]{0,40}?名\s*称\s*[：:]\s*([^\n]{2,80})",
            text
        )
        if m:
            val = m.group(1).strip()
            val = re.split(r"(?:地\s*址|联系|方\s*式|电话|邮箱|邮编|项目联系人)", val, maxsplit=1)[0].strip()
            val = re.sub(r"\s+", "", val)
            if 2 <= len(val) <= 80:
                return val
        # 模式2: 合同公告/中标公告中 "3.吉林省公共资源交易中心（吉林省政府采购中心）"
        m = re.search(
            r"3\.\s*吉林省公共资源交易中心[（(][^）)]+[）)]",
            text
        )
        if m:
            val = m.group(0)[2:].strip()
            val = re.sub(r"\s+", "", val)
            if 2 <= len(val) <= 80:
                return val
        # 模式3: 叙述式 - "采购代理机构：xxx"
        m = re.search(r"采购代理机构\s*[：:]\s*([^\n,，。；;]{2,80})", text)
        if m:
            val = m.group(1).strip().rstrip(".,;；:： ")
            val = re.sub(r"\s+", "", val)
            if 2 <= len(val) <= 80:
                return val
        # 模式4: 兜底 - 变更公告: "2.吉林省公共资源交易中心（吉林省政府采购中心）"
        m = re.search(
            r"2\.\s*吉林省公共资源交易中心[（(][^）)]+[）)]",
            text
        )
        if m:
            val = m.group(0)[2:].strip()
            val = re.sub(r"\s+", "", val)
            if 2 <= len(val) <= 80:
                return val
        return None

    def _extract_contact_jl(self, text, kind="buyer"):
        """提取联系人/联系方式
        kind='buyer' 取采购人区段; kind='agent' 取代理机构区段

        多种区段格式:
        1. "1.采购人信息" ... "名 称" "联 系 人" "联系方式" (标准型)
        2. "1.采购人" ... "联 系 人" "联系地址" "联系电话" (单一来源型)
        3. "采购人（甲方）" ... "地址" "联系方式" (合同公告型)
        """
        # 1) 截取区段: 三种格式的起始标记
        if kind == "buyer":
            # 格式1: "1.采购人信息" 到 "2.采购代理机构" 之间
            seg_match = re.search(
                r"1\.\s*采购人[\s\S]{0,30}?信息([\s\S]+?)(?=(?:2\.\s*采购代理机构|2\.\s*吉林省公共资源交易中心|九、|十、|$))",
                text
            )
            # 格式2: 单一来源型 "1.采购人" (无"信息") 到 "2." 之间
            if not seg_match:
                seg_match = re.search(
                    r"1\.\s*采购人([\s\S]+?)(?=(?:2\.\s*财政部门|2\.\s*采购代理机构|九、|十、|$))",
                    text
                )
            # 格式3: 合同公告型 "采购人（甲方）" 到 "供应商" 之间
            if not seg_match:
                seg_match = re.search(
                    r"采购人[（(]甲方[）)]([\s\S]+?)(?=供应商[（(]乙方[）)]|$)",
                    text
                )
        else:
            # 代理: "2.采购代理机构信息" 到 "3." 之间
            seg_match = re.search(
                r"2\.\s*采购代理机构[\s\S]{0,30}?信息([\s\S]+?)(?=(?:3\.|九、|十、|$))",
                text
            )
            # 兜底: 变更公告/合同公告中"2.吉林省公共资源交易中心"作为代理机构
            if not seg_match:
                seg_match = re.search(
                    r"2\.\s*吉林省公共资源交易中心[\s\S]+?([\s\S]+?)(?=(?:三、|九、|十、|$))",
                    text
                )
        if not seg_match:
            return None
        seg = seg_match.group(1)

        # 2) 在区段内找 "联系人" + "联系方式" 模式
        # 典型: "联 系 人：王淼\n联系方式：15584481890" / "联系人：王淼 联系方式：15584481890"
        name = None
        phone = None
        m = re.search(r"联\s*系\s*人\s*[：:]\s*([^\s,，。；;\n]{2,20})", seg)
        if m:
            name = m.group(1).strip()
        # 优先匹配 "联系方式" 标签
        m = re.search(r"联系方式\s*[：:]\s*([\d\-]{7,20})", seg)
        if m:
            phone = m.group(1).strip()
        # 备选: "联系电话"
        if not phone:
            m = re.search(r"联系电话\s*[：:]\s*([\d\-]{7,20})", seg)
            if m:
                phone = m.group(1).strip()
        # 备选: "电话"
        if not phone:
            m = re.search(r"(?<![市话长途])电\s*话\s*[：:]\s*([\d\-]{7,20})", seg)
            if m:
                phone = m.group(1).strip()
        if not phone and not name:
            return None
        if name and phone:
            return f"{name} {phone}"
        return phone or name

    def _extract_address_jl(self, text, kind="buyer"):
        """提取地址"""
        if kind == "buyer":
            # 格式1: "1.采购人信息" 段
            seg_match = re.search(
                r"1\.\s*采购人[\s\S]{0,30}?信息([\s\S]+?)(?=(?:2\.\s*采购代理机构|2\.\s*吉林省公共资源交易中心|九、|十、|$))",
                text
            )
            # 格式2: 单一来源型 "1.采购人" 段
            if not seg_match:
                seg_match = re.search(
                    r"1\.\s*采购人([\s\S]+?)(?=(?:2\.\s*财政部门|2\.\s*采购代理机构|九、|十、|$))",
                    text
                )
            # 格式3: 合同公告型 "采购人（甲方）" 段
            if not seg_match:
                seg_match = re.search(
                    r"采购人[（(]甲方[）)]([\s\S]+?)(?=供应商[（(]乙方[）)]|$)",
                    text
                )
        else:
            seg_match = re.search(
                r"2\.\s*采购代理机构[\s\S]{0,30}?信息([\s\S]+?)(?=(?:3\.|九、|十、|$))",
                text
            )
            if not seg_match:
                seg_match = re.search(
                    r"2\.\s*吉林省公共资源交易中心[\s\S]+?([\s\S]+?)(?=(?:三、|九、|十、|$))",
                    text
                )
        if not seg_match:
            return None
        seg = seg_match.group(1)
        # 兼容 "地 址：xxx" / "地址:xxx" / "联系地址:xxx"
        m = re.search(r"(?:地\s*址|联系地址)\s*[：:]\s*([^\n]{4,80})", seg)
        if m:
            val = m.group(1).strip()
            # 截断到 "联系人/电" 前
            val = re.split(r"(?:联\s*系|电\s*话|联系方式)", val, maxsplit=1)[0].strip()
            val = re.sub(r"\s+", "", val)
            if 4 <= len(val) <= 60:
                return val
        return None

    def _norm_date(self, s):
        """规范化日期: '2026年09月09日09点00分' -> '2026-09-09 09:00:00'"""
        if not s:
            return None
        s = re.sub(r"\s+", "", s)
        m = re.search(
            r"(\d{4})年(\d{1,2})月(\d{1,2})日(?:(\d{1,2})点(\d{1,2})分?)?",
            s
        )
        if not m:
            return None
        y, mo, d = m.group(1), m.group(2).zfill(2), m.group(3).zfill(2)
        if m.group(4) and m.group(5):
            hh, mm = m.group(4).zfill(2), m.group(5).zfill(2)
            return f"{y}-{mo}-{d} {hh}:{mm}:00"
        return f"{y}-{mo}-{d} 09:00:00"

    # ============== 运行入口 ==============
    def run(self, max_pages=5, sub_codes=None, start_date=None,
            end_date=None, **kwargs):
        """遍历子分类采集

        Args:
            max_pages: 每个子分类最多爬多少页
            sub_codes: 子分类代码列表, 留空跑全部 6 类
            start_date / end_date: 采集日期范围 (YYYY-MM-DD), None 表示不限
        """
        if sub_codes is None:
            sub_codes = list(self.target_sub_codes)
        # 过滤掉未定义的 sub_code
        sub_codes = [s for s in sub_codes if s in SUBCATEGORY_CONFIG]
        if not sub_codes:
            logger.warning(f"[{self.name}] 无有效 sub_code, 退出")
            return 0
        self.target_sub_codes = sub_codes

        logger.info(
            f"[{self.name}] 开始采集, 子分类={sub_codes}, "
            f"日期={start_date or '-'}~{end_date or '-'}, 最大页数: {max_pages}"
        )
        total_saved = 0
        # 每个 sub_code 独立跑 (节省时间, 因为 API 一次会返回 6 类混合数据, 过滤后单页可能 0-5 条)
        for sub_code in sub_codes:
            if self._should_stop():
                break
            cfg = SUBCATEGORY_CONFIG[sub_code]
            logger.info(f"[{self.name}] [{cfg['name']}] 开始采集...")
            total_saved += self._run_one_category(
                sub_code, cfg, max_pages, start_date, end_date
            )
        logger.info(f"[{self.name}] 采集完成, 共保存 {total_saved} 条")
        return total_saved

    def _run_one_category(self, sub_code, cfg, max_pages, start_date, end_date):
        """跑单个分类"""
        page_size = 20
        target_seg = cfg["url_seg"]
        saved = 0
        empty_pages = 0
        # 列表获取失败计数器 (用于整分类暂停避免持续请求被封)
        list_fail_count = 0
        for page in range(1, max_pages + 1):
            if self._should_stop():
                break
            logger.info(f"[{self.name}] [{cfg['name']}] 第 {page} 页...")
            # 把 sub_code 传给 fetch_list, 让其用正确的 searchWord
            html = None
            # 关键修复 (生产环境反馈 2026-07-25 01:08 失败):
            # 单次 fetch_list 失败时, 在外层再重试 2 次, 避免因临时网络抖动错过整页
            # fetch_list 内部只请求 1 次, 失败时这里重试, 让 jilin 在生产环境的总重试次数达 3 次
            for list_attempt in range(3):
                if self._should_stop():
                    break
                html = self.fetch_list(
                    page=page, page_size=page_size,
                    start_date=start_date, end_date=end_date,
                    sub_code=sub_code,
                )
                if html:
                    break
                # 失败重试前等一段时间 (防止被持续请求触发更严限流)
                # 第 1 次失败等 5s, 第 2 次失败等 10s
                if list_attempt < 2:
                    wait_sec = 5 * (list_attempt + 1)
                    logger.info(
                        f"[{self.name}] [{cfg['name']}] 第 {page} 页获取失败, "
                        f"等待 {wait_sec}s 后重试 ({list_attempt + 1}/2)..."
                    )
                    import time as _t
                    _t.sleep(wait_sec)
            if not html:
                logger.warning(f"[{self.name}] [{cfg['name']}] 第 {page} 页获取失败 (已重试 3 次)")
                empty_pages += 1
                list_fail_count += 1
                # 关键: 连续失败 ≥ 3 次后, 整个分类暂停 60s (避免被持续封)
                # 防止 IRS 平台对持续请求触发更严的封禁
                if list_fail_count >= 3 and list_fail_count < 6:
                    pause_sec = 60
                    logger.warning(
                        f"[{self.name}] [{cfg['name']}] 连续 {list_fail_count} 页失败, "
                        f"暂停 {pause_sec}s 后继续..."
                    )
                    import time as _t
                    _t.sleep(pause_sec)
                if empty_pages >= 3:
                    break
                continue
            # 成功后重置失败计数
            list_fail_count = 0
            items = self.parse_list(html, sub_code=sub_code)
            if not items:
                # 该页没匹配到, 不直接 break (可能下页又有), 但如果连续 3 页都空就停
                empty_pages += 1
                if empty_pages >= 3 and page > 1:
                    logger.info(f"[{self.name}] [{cfg['name']}] 连续 {empty_pages} 页无数据, 停止")
                    break
                if page > 1:
                    logger.info(f"[{self.name}] [{cfg['name']}] 第 {page} 页无数据, 继续尝试下页")
                continue
            empty_pages = 0

            # 日期后过滤
            if start_date and items:
                items = self._filter_by_date(items, start_date)
            if not items:
                # 全是老数据, 但不直接 break (因为 IRS API 不支持 start_date 时, 可能 1-50 页跨多年)
                continue

            logger.info(f"[{self.name}] [{cfg['name']}] 第 {page} 页 {len(items)} 条候选")

            for item in items:
                if self._should_stop():
                    break
                try:
                    url = item.get("url", "")
                    detail_html = self.fetch_detail(url) if url else None
                    detail_content = ""
                    detail_attachments = []
                    detail_content_text = ""  # 保留换行的纯文本, 用于字段提取
                    if detail_html:
                        detail = self.parse_detail(detail_html, url)
                        records = detail.get("_records", [])
                        if records:
                            rec0 = records[0]
                            detail_content = rec0.get("content", "") or rec0.get("content_text", "")
                            detail_content_text = rec0.get("content_text", "") or ""
                            detail_attachments = rec0.get("attachments", []) or []
                        else:
                            detail_content = detail.get("content", "")
                            detail_attachments = detail.get("attachments", []) or []

                    # 1) list 阶段过滤
                    skip, reason = self._should_skip_item(item)
                    if skip:
                        logger.info(f"[{self.name}] 过滤跳过: {reason}")
                        continue

                    # 2) detail 阶段过滤
                    content_for_check = detail_content or item.get("summary", "")
                    skip2, reason2 = self._should_skip_item(item, detail_text=content_for_check)
                    if skip2:
                        logger.info(f"[{self.name}] 过滤跳过: {reason2}")
                        continue

                    # 3) 构造记录 - 把 content_text 注入 item 让 _build_record 用
                    record = self._build_record(
                        item, detail_content, detail_content_text, detail_attachments, cfg, sub_code
                    )
                    if self.save_bid(record):
                        saved += 1
                except Exception as e:
                    logger.error(
                        f"[{self.name}] 处理失败: {item.get('title', '')[:30]}, 错误: {e}"
                    )
                import time as _t
                _t.sleep(0.3)
        return saved

    def _build_record(self, item, detail_content, detail_content_text, detail_attachments, cfg, sub_code):
        """构造入库记录

        关键: 字段提取依赖换行符作为字段边界 (如 "采购人:xxx\\n项目名称:..."),
        必须用 content_text (保留换行) 而非从 HTML 重新生成 (会丢失换行).

        特殊处理: zqyjgg 段下经常混入"单一来源"公告, 需从标题识别并修正 bid_type.
        """
        title = item.get("title", "")
        content_html = detail_content or ""

        # 优先用从 parse_detail 传过来的 content_text (含换行)
        # 兜底: 实在没有 content_text 才从 HTML 重建
        plain_text = detail_content_text or ""
        if not plain_text and content_html:
            plain_text = re.sub(r"<[^>]+>", " ", content_html)
            plain_text = plain_text.replace("\xa0", " ").replace("&nbsp;", " ")
            plain_text = re.sub(r"[ \t]+", " ", plain_text).strip()

        # 决定 bid_type / notice_nature (允许基于 title 调整)
        bid_type = cfg["bid_type"]
        notice_nature = cfg["notice_nature"]
        bid_phase = cfg["bid_phase"]
        # zqyjgg 中可能混入"单一来源"公告: [电子化][单一来源]xxx采用单一来源的公告
        if sub_code == "zqyjgg" and ("单一来源" in title):
            bid_type = "其他公告"  # 单一来源既不是征求意见也不是中标
            notice_nature = "单一来源公示"
            bid_phase = "招标"      # 单一来源在招标阶段确定中标方
        # 废标公告识别: title 含【废标公告】或【终止公告】
        if sub_code == "fbgg":
            if "终止公告" in title:
                notice_nature = "终止公告"
            elif "废标公告" in title:
                notice_nature = "废标公告"
            bid_phase = "废标"
        # 变更公告: title 含 [变更公告] 或 [澄清公告]
        if sub_code == "bggg":
            if "澄清公告" in title:
                notice_nature = "澄清公告"
            else:
                notice_nature = "变更公告"

        record = {
            "title": title,
            "url": item.get("url") or "",
            "source": self.SOURCE,
            "bid_type": bid_type,
            "category": cfg["category"],
            "notice_nature": notice_nature,
            "bid_phase": bid_phase,
            "content": content_html,
            "province": "吉林省",
            "city": None,
            "publish_date": self._parse_date(item.get("publish_date")),
            "attachments": detail_attachments or [],
        }
        # 字段提取 (基于保留换行的 content_text)
        record.update(self._extract_fields(plain_text, sub_code=sub_code))
        return record
