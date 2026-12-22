"""
青海省公共资源交易平台采集器
API: https://www.qhggzyjy.gov.cn/inteligentsearch/rest/inteligentSearch/getFullTextData

数据特征：
  - 列表 + 详情 同源 POST API (JSON body)
  - records 中已包含 title、content (含完整正文)、linkurl、xiaquname、gonggaotype 等
  - 通过 condition.fieldName=categorynum + equalList 控制分类
  - 通过 pn/rn 控制分页
  - 通过 time 字段控制日期范围

分类编号 categorynum 含义（前 6 位行业大类，后 3 位子分类）：
  行业大类 (一级):
    001 工程建设
    002 政府采购
    003 产权交易
    004 土地及矿权
    005 药品采购
    006-010 要素交易/其他

  工程建设(001) 子分类:
    001001 计划招标公告
    001002 招标公告
    001003 资格预审公告
    001004 澄清变更
    001005 中标候选人公示
    001006 中标结果公示
    001007 合同公告
    001008 终止公告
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


BASE_URL = "https://www.qhggzyjy.gov.cn"
API_URL = "https://www.qhggzyjy.gov.cn/inteligentsearch/rest/inteligentSearch/getFullTextData"
LIST_PAGE_URL = "https://www.qhggzyjy.gov.cn/ggzy/jyxx/001001/transinfo_list.html"

# 工程建设 (001001) - 招标公告 / 资格预审 / 澄清 / 中标候选人 / 中标结果 / 合同 / 终止
JSGC_ZBGG_CATEGORYS = [
    "001001001",  # 计划招标公告
    "001001002",  # 招标公告
    "001001003",  # 资格预审公告
    "001001004",  # 澄清变更
    "001001005",  # 中标候选人公示
    "001001006",  # 中标结果公示
    "001001007",  # 合同公告
    "001001008",  # 终止公告
    "001001010",  # 招标计划 / 其它
]

# 政府采购 (001002) - 招标公告 / 资格预审 / 结果 / 合同 / 终止
ZFCG_CATEGORYS = [
    "001002001",  # 招标公告
    "001002002",  # 资格预审公告
    "001002003",  # 澄清变更
    "001002004",  # 中标候选人公示 / 中标结果
    "001002005",  # 中标结果
    "001002006",  # 合同公告
    "001002007",  # 终止公告
    "001002008",  # 其它
]

# 关键行业大类
CATEGORY_TYPE_MAP = {
    "zfcg": {"nums": ZFCG_CATEGORYS, "name": "政府采购", "category": "货物类", "notice_nature": "招标公告"},
    "jsgc": {"nums": JSGC_ZBGG_CATEGORYS, "name": "工程建设", "category": "工程类", "notice_nature": "招标公告"},
}

# 青海 categorynum (9 位) → 公告类型 中文名
QH_CATEGORYNUM_BID_TYPE = {
    # 工程建设 (001001xxx)
    "001001001": "招标预告",   # 计划招标公告 → 归入招标计划(招标预告)
    "001001002": "招标公告",
    "001001003": "资格预审公告",
    "001001004": "澄清变更",
    "001001005": "中标候选人公示",
    "001001006": "中标结果公示",
    "001001007": "合同公告",
    "001001008": "其它",
    "001001010": "招标预告",   # 招标计划 → 归入招标计划(招标预告)
    # 政府采购 (001002xxx)
    "001002001": "招标公告",
    "001002002": "资格预审公告",
    "001002003": "澄清变更",
    "001002004": "中标候选人公示",
    "001002005": "中标结果",
    "001002006": "合同公告",
    "001002007": "终止公告",
    "001002008": "其它",
}


class QhggzySpider(BaseSpider):
    """青海省公共资源交易平台采集器"""

    SOURCE = "青海省公共资源交易平台"

    def __init__(self):
        super().__init__(self.SOURCE)
        self.session.headers.update({
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": LIST_PAGE_URL,
            "Origin": BASE_URL,
        })
        self.target_sub_codes = ["jsgc", "zfcg"]

    # ----------------------------- 列表 API -----------------------------
    def fetch_list(self, page=1, **kwargs):
        """通过 POST JSON 获取列表数据 (每页 10 条)

        Args:
            sub_code: 'jsgc'(工程建设) | 'zfcg'(政府采购)
            page_size: 每页条数
            start_date: 开始日期 YYYY-MM-DD
            end_date: 结束日期 YYYY-MM-DD
        """
        sub_code = kwargs.get("sub_code", "jsgc")
        page_size = kwargs.get("page_size", 10)
        # 关键修复: start_date/end_date 为 None/空时不要传 time 字段
        # (API 在 startTime/endTime 为空字符串时返回 0 条)
        start_date = kwargs.get("start_date") or None
        end_date = kwargs.get("end_date") or None

        if sub_code not in CATEGORY_TYPE_MAP:
            logger.warning(f"[{self.name}] 未知 sub_code: {sub_code}, 使用默认 jsgc")
            sub_code = "jsgc"

        categorynums = CATEGORY_TYPE_MAP[sub_code]["nums"]

        param = {
            "token": "",
            "pn": (page - 1) * page_size,
            "rn": page_size,
            "sdt": "",
            "edt": "",
            "wd": "",
            "inc_wd": "",
            "exc_wd": "",
            "fields": "title",
            "cnum": "001;002;003;004;005;006;007;008;009;010",
            "sort": '{"showdate":"0"}',
            "ssort": "title",
            "cl": 5000,
            "terminal": "",
            "condition": [],
            "time": [
                {
                    "fieldName": "showdate",
                    "startTime": f"{start_date} 00:00:00",
                    "endTime": f"{end_date} 23:59:59",
                }
            ] if (start_date and end_date) else [],
            "highlights": "title",
            "unionCondition": [{
                "fieldName": "categorynum",
                "equal": None,
                "equalList": categorynums,
                "notEqual": None,
                "notEqualList": None,
            }],
            "statistics": None,
            "accuracy": "100",
            "noParticiple": "0",
            "searchRange": None,
            "isBusiness": 1,
        }

        try:
            return self.request(
                API_URL, method="POST", json=param,
                verify=False, encoding="utf-8",
            )
        except Exception as e:
            logger.error(f"[{self.name}] 请求API失败: {e}")
            return None

    def parse_list(self, html):
        """解析列表响应. content 字段可能含完整正文或摘要"""
        if not html:
            return []
        try:
            data = json.loads(html)
        except json.JSONDecodeError:
            logger.warning(f"[{self.name}] 列表数据非JSON格式, 原文: {html[:200]}")
            return []

        result = data.get("result") or {}
        records = result.get("records", [])
        if not records:
            return []

        items = []
        for r in records:
            try:
                title = r.get("title", "") or ""
                # 标题去 HTML 标签
                title = re.sub(r"<[^>]+>", "", title).strip()
                if not title:
                    continue

                linkurl = r.get("linkurl", "")
                if not linkurl:
                    continue
                # 拼接绝对 URL
                if linkurl.startswith("http"):
                    url = linkurl
                elif linkurl.startswith("/"):
                    url = BASE_URL + linkurl
                else:
                    url = BASE_URL + "/" + linkurl

                # 发布时间 (showdate 优先, 然后 webdate, 然后 infodate)
                publish_date = r.get("showdate") or r.get("webdate") or r.get("infodate")

                # 公告类型
                gonggaotype = r.get("gonggaotype", "")

                # 分类编号
                categorynum = r.get("categorynum", "")

                # 区县
                xiaquname = r.get("xiaquname") or r.get("xiaquname", "")

                # content 字段 (含 HTML 标签, 长度 5000 字符)
                content = r.get("content", "") or ""
                # 关键: 青海 API 返回的 content 字段含 &nbsp; 等 HTML 实体,
                # 必须在 list 阶段就解码, 否则入库后前端会显示 "&nbsp;" 字面量
                from bid_collector.spiders.base import _decode_html_entities
                content = _decode_html_entities(content)

                items.append({
                    "title": title,
                    "url": url,
                    "publish_date": publish_date,
                    "categorynum": categorynum,
                    "gonggaotype": gonggaotype,
                    "xiaquname": xiaquname,
                    "content": content,
                })
            except Exception as e:
                logger.error(f"[{self.name}] 解析列表项失败: {e}")
        return items

    # ----------------------------- 详情页: 验证/补全 -----------------------------
    def fetch_detail(self, url):
        """访问详情页获取完整 HTML. 大部分情况 list 已含 content, 详情页仅用于核对"""
        if not url:
            return None
        return self.request(url, verify=False, encoding="utf-8")

    def parse_detail(self, html, url):
        """解析详情页, 提取完整正文 HTML

        青海详情页结构: <div class="info xiangxiyekuang"> 包含 <table> 表格
        或 <div class="article-content"> / <div class="content"> / <div class="detail">
        """
        if not html:
            return {"_records": []}

        soup = BeautifulSoup(html, "lxml")

        # 优先级 1: 青海专用容器 (含表格化的项目编号/采购人/预算等)
        text_div = None
        for selector in [
            "div.info.xiangxiyekuang",  # 青海主用
            "div.xiangxiyekuang",
            "div.article-content", "div.article",
            "div.detail-content", "div.content", "div.text", "div.detailShow", "div.detail",
            "main", "article",
        ]:
            el = soup.select_one(selector)
            if el:
                # 排除仅含标题或导航的容器
                text = el.get_text(strip=True)
                if len(text) > 50:
                    text_div = el
                    break

        if not text_div:
            # fallback: 用整个 body
            body = soup.select_one("body")
            if body:
                text_div = body
            else:
                return {"_records": []}

        # 附件提取必须在 clean_content 之前, 因为 clean_content 会删除 onclick 属性
        # (青海附件用 onclick="ztbfjyz('/wzds/.../downloadZtbAttach.jspx?...')" 模式)
        attachments = self._extract_attachments(soup, url)

        # 用 clean_content 提取 HTML 表格结构 (这是关键 - 保留 <table>)
        # 注意: clean_content 会删除 onclick/onload 等事件属性, 所以附件提取要先做
        content_html = clean_content(text_div)

        # 同时提取纯文本用于预算/项目信息提取
        content_text = text_div.get_text("\n", strip=True)

        return {
            "_records": [{
                "title": None,  # 用 list 阶段 title, 避免站名覆盖
                "content": content_html or content_text,  # 优先 HTML
                "content_text": content_text,
                "attachments": attachments,
                "sections": [],
            }]
        }

    def _extract_attachments(self, soup, url):
        """提取页面中所有附件链接 (PDF/Word/Excel/压缩包)

        青海详情页附件常见形式:
        1. <a href="/xxx/xxx.pdf">  相对路径
        2. <a href="javascript:void(0);" onclick="ztbfjyz('/wzds/.../downloadZtbAttach.jspx?attachGuid=...', '', '')" title="xxx.pdf">
           真实下载 URL 在 onclick 的 ztbfjyz() 第一个参数中
        """
        attachments = []
        if not soup or not url:
            return attachments

        # 排除的扩展名
        skip_exts = (".css", ".js", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg", ".woff")

        seen = set()
        # 匹配 onclick="ztbfjyz('/path/to/download?...', ...)" 中的 URL
        onclick_re = re.compile(r"ztbfjyz\(\s*['\"]([^'\"]+)['\"]")

        for a in soup.find_all("a"):
            href = a.get("href", "").strip()
            text = a.get_text(strip=True)
            title = a.get("title", "").strip()
            name = title or text

            # 方式1: 直接 href 中的文件链接
            if href and not href.startswith("#") and not href.startswith("javascript:"):
                if any(href.lower().endswith(ext) for ext in skip_exts):
                    continue
                if not re.search(r"\.(pdf|docx?|xlsx?|zip|rar|7z|txt|csv|pptx?|wps)(?:\?|$|#)", href, re.I):
                    continue
                if href.startswith("http"):
                    att_url = href
                elif href.startswith("//"):
                    att_url = "https:" + href
                elif href.startswith("/"):
                    att_url = BASE_URL + href
                else:
                    att_url = BASE_URL + "/" + href
            # 方式2: onclick="ztbfjyz('/path...', ...)" 中的下载链接
            elif name and re.search(r"\.(pdf|docx?|xlsx?|zip|rar|7z|pptx?)(?:\?|$|#|[\s])", name, re.I):
                onclick = a.get("onclick", "")
                m = onclick_re.search(onclick)
                if not m:
                    continue
                path = m.group(1)
                if path.startswith("http"):
                    att_url = path
                elif path.startswith("/"):
                    att_url = BASE_URL + path
                else:
                    att_url = BASE_URL + "/" + path
            else:
                continue

            # 去重
            if att_url in seen:
                continue
            seen.add(att_url)

            if not name or len(name) < 2:
                name = att_url.split("/")[-1].split("?")[0] or "附件"

            attachments.append({
                "url": att_url,
                "name": name[:200],
            })
        return attachments

    def _should_skip_item(self, item, detail_text=None):
        """青海平台特殊过滤: API 有时返回站名作为 title, 需额外排除"""
        # 父类过滤先跑
        skip, reason = super()._should_skip_item(item, detail_text=detail_text)
        if skip:
            return skip, reason

        # 青海特有: title 出现站名/通用名
        title = item.get("title", "")
        bad_titles = (
            "青海省公共资源交易网",
            "青海省公共资源交易中心",
            "公共资源交易",
            "交易信息",
        )
        # 标题太短 (4 字符) 或仅含"公告"等通用词
        if title in bad_titles or title.startswith(bad_titles):
            return True, f"标题是站名/通用名: {title[:30]}"
        # title 形如 "<地区>公共资源交易网" (例如 "海北州公共资源交易网")
        if re.match(r"^[\u4e00-\u9fff]{2,8}州?市?(?:区|县)?公共资源交易", title):
            return True, f"标题是地区站名: {title[:30]}"
        return False, ""

    def _is_quality_record(self, record):
        """质量过滤: 关键字段(招标方式/采购单位/采购联系人/招标代理/代理联系人/项目编号/预算/截止/开标)大部分缺失的不入库

        字段分组 (按重要性):
          核心: 招标方式(bidding_method), 采购单位(buyer), 招标代理(agent), 项目编号(project_number)
          重要: 采购联系人(buyer_contact), 代理联系人(agent_contact), 预算金额(budget)
          时点: 投标截止(deadline), 开标时间(open_bid_time)

        规则:
          - 核心字段缺失 >= 2 个 -> 跳过
          - 核心+重要字段缺失 >= 4 个 -> 跳过
          - 否则入库
        """
        core_fields = ("bidding_method", "buyer", "agent", "project_number")
        important_fields = ("buyer_contact", "agent_contact", "budget")
        time_fields = ("deadline", "open_bid_time")

        missing_core = sum(1 for f in core_fields if not record.get(f))
        missing_important = sum(1 for f in important_fields if not record.get(f))
        missing_time = sum(1 for f in time_fields if not record.get(f))

        # 中标结果类公告: 时点字段非必需, 调整规则
        notice = record.get("notice_nature", "")
        is_winning_result = "中标" in notice or notice == "成交公告"

        if is_winning_result:
            # 中标结果: 核心+重要缺失 >= 3 个就跳过 (因为时点字段不适用)
            if missing_core + missing_important >= 3:
                return False, (
                    f"中标结果类核心/重要字段缺失 {missing_core+missing_important} 个 "
                    f"(核心缺{missing_core}: {[f for f in core_fields if not record.get(f)]}, "
                    f"重要缺{missing_important}: {[f for f in important_fields if not record.get(f)]})"
                )
        else:
            # 招标类公告: 核心字段缺失 >= 2 个 -> 跳过
            if missing_core >= 2:
                return False, (
                    f"核心字段缺失 {missing_core} 个: "
                    f"{[f for f in core_fields if not record.get(f)]}"
                )
            # 核心+重要缺失 >= 4 个 -> 跳过
            if missing_core + missing_important >= 4:
                return False, (
                    f"核心+重要字段缺失 {missing_core+missing_important} 个"
                )

        return True, ""

    # ----------------------------- 运行入口 -----------------------------
    def run(self, max_pages=5, sub_codes=None, start_date=None,
            end_date=None, **kwargs):
        """
        遍历子分类 (jsgc/zfcg) 采集, 每页 10 条.

        Args:
            max_pages: 每个子分类最多爬多少页
            sub_codes: 子分类代码列表 ['jsgc'] / ['zfcg'] / ['jsgc','zfcg']
            start_date / end_date: 采集日期范围 (yyyy-MM-dd), 默认 None 表示不限
        """
        if sub_codes is None:
            sub_codes = list(self.target_sub_codes)
        self.target_sub_codes = sub_codes

        logger.info(
            f"[{self.name}] 开始采集, 子分类={sub_codes}, 日期={start_date or '-'}~{end_date or '-'}, 最大页数={max_pages}"
        )
        total_saved = 0
        for sub_code in sub_codes:
            if self._should_stop():
                logger.info(f"[{self.name}] 收到停止信号, 中断采集")
                break
            cfg = CATEGORY_TYPE_MAP.get(sub_code)
            if not cfg:
                logger.warning(f"[{self.name}] 未知子分类: {sub_code}, 跳过")
                continue
            logger.info(f"[{self.name}] [{cfg['name']}] 开始采集...")
            for page in range(1, max_pages + 1):
                if self._should_stop():
                    break
                logger.info(f"[{self.name}] [{cfg['name']}] 第 {page} 页...")
                html = self.fetch_list(
                    page=page, sub_code=sub_code, page_size=10,
                    start_date=start_date, end_date=end_date,
                )
                if not html:
                    logger.warning(f"[{self.name}] [{cfg['name']}] 第 {page} 页获取失败")
                    continue
                items = self.parse_list(html)
                if not items:
                    logger.info(f"[{self.name}] [{cfg['name']}] 第 {page} 页无数据, 停止该子分类")
                    break

                # 安全网: post-filter 早于 start_date 的
                if start_date:
                    items = self._filter_by_date(items, start_date)
                    if not items:
                        logger.info(f"[{self.name}] [{cfg['name']}] 第 {page} 页已全部早于 {start_date}, 停止")
                        break

                for item in items:
                    if self._should_stop():
                        break
                    try:
                        url = item.get("url", "")
                        # list 已含 content 字段, 详情页用于获取 HTML 表格 + 附件
                        detail_html = self.fetch_detail(url) if url else None
                        detail_content = ""
                        detail_attachments = []
                        if detail_html:
                            detail = self.parse_detail(detail_html, url)
                            # parse_detail 返回 {"_records": [{...}]}, 取第一条
                            records = detail.get("_records", [])
                            if records:
                                rec0 = records[0]
                                detail_content = rec0.get("content", "") or rec0.get("content_text", "")
                                detail_attachments = rec0.get("attachments", []) or []
                            else:
                                # 兼容老格式
                                detail_content = detail.get("content", "")
                                detail_attachments = detail.get("attachments", []) or []

                        # 1) list 阶段过滤: 标题/日期脏数据
                        skip, reason = self._should_skip_item(item)
                        if skip:
                            logger.info(f"[{self.name}] 过滤跳过: {reason}")
                            continue

                        # 2) detail 阶段过滤: 内容脏数据
                        content_for_check = detail_content or item.get("content", "")
                        skip2, reason2 = self._should_skip_item(item, detail_text=content_for_check)
                        if skip2:
                            logger.info(f"[{self.name}] 过滤跳过: {reason2}")
                            continue

                        # 3) 构造记录
                        record = self._build_record(
                            item, detail_content, detail_attachments, cfg,
                        )

                        # 4) 质量过滤: 关键字段(招标方式/采购单位/招标代理等)大部分缺失的不入库
                        is_quality, quality_reason = self._is_quality_record(record)
                        if not is_quality:
                            logger.info(
                                f"[{self.name}] 质量过滤跳过: {quality_reason}, "
                                f"标题: {record.get('title', '')[:40]}"
                            )
                            continue

                        if self.save_bid(record):
                            total_saved += 1
                    except Exception as e:
                        logger.error(
                            f"[{self.name}] 处理失败: {item.get('title', '')[:30]}, 错误: {e}"
                        )
                    import time as _t
                    _t.sleep(0.2)
        logger.info(f"[{self.name}] 采集完成, 共保存 {total_saved} 条")
        return total_saved

    def _build_record(self, item, detail_content, detail_attachments, cfg):
        """根据列表项 + 详情页内容构建入库记录"""
        title = item.get("title", "")
        # 优先使用详情页 HTML, 列表 content 字段(API 已返回 HTML) 作为兜底
        content_html = detail_content or item.get("content", "")
        if not content_html:
            content_html = ""

        # 提取纯文本 (用于正则匹配字段)
        if content_html:
            plain_text = re.sub(r"<[^>]+>", " ", content_html)
            plain_text = plain_text.replace("\xa0", " ").replace("&nbsp;", " ")
            plain_text = re.sub(r"\s+", " ", plain_text).strip()
        else:
            plain_text = ""

        # 公告类型: 从 categorynum (9位) 映射, 兜底用 cfg["name"]
        categorynum = item.get("categorynum", "")
        bid_type_text = QH_CATEGORYNUM_BID_TYPE.get(categorynum) or cfg["name"]

        record = {
            "title": title,
            "url": item.get("url") or "",
            "source": self.SOURCE,
            "bid_type": bid_type_text,    # 公告类型: 招标公告/中标候选人公示/...
            "category": cfg["category"],  # 采购分类: 货物类/工程类/...
            "notice_nature": cfg["notice_nature"],
            "content": content_html,  # 存 HTML, 供前端展示
            "province": "青海省",
            "city": item.get("xiaquname"),
            "publish_date": self._parse_date(item.get("publish_date")),
            "attachments": detail_attachments or [],
        }
        # 提取结构化字段
        record.update(self._extract_fields(plain_text, content_html))
        return record

    def _extract_fields(self, text, html=""):
        """从正文中提取标准字段 (参照 ccgp 的 _extract_from_text 思路)"""
        result = {}
        if not text:
            return result

        # 0) 表格解析 (优先尝试, 青海详情页常含 table)
        if html:
            table_fields = self._parse_table_fields(html)
            for k, v in table_fields.items():
                if v and k not in result:
                    result[k] = v

        # 1) 项目编号 (兼容 jsgc 和 zfcg 格式)
        if not result.get("project_number"):
            for pat in [
                # 青海特有: "项目编号   E6301000076061993001001"  / "青海胜亚公招（服务）2026-017-1号"
                r"(?:项目编号|采购项目编号|招标项目编号|采购编号|招标编号|项目代码|标段编号)\s+([A-Za-z0-9\u4e00-\u9fff\-_()（）/]+?)(?=\s+(?:采购项目名称|采购方式|采购预算|各包要求|采购人|采购单位|招标人|项目名称|预算|资金|$))",
                # 标准: "项目编号：xxx"
                r"(?:项目编号|采购项目编号|招标项目编号|采购编号|招标编号|项目代码)[：:]\s*([A-Za-z0-9\u4e00-\u9fff\-_()（）/]{4,80}?)(?=\s*(?:项目名称|采购人|采购单位|采购方式|预算|资金|号|$))",
                # 兜底: 30字符以内含数字和字母的"编号"形式
                r"(?:项目编号|采购项目编号|招标编号|标段编号)[：:\s]+([A-Z0-9][A-Za-z0-9\-_/]{6,40}?)(?=[)）\s]|号|的|$)",
            ]:
                m = re.search(pat, text)
                if m:
                    val = m.group(1).strip()
                    # 截断: 去掉尾部标点 (常见有 "）" 等)
                    val = re.sub(r"[、,，;；。 )）]+$", "", val)
                    if val and len(val) >= 4:
                        result["project_number"] = val[:100]
                        break

        # 2) 预算金额 (支持空格分隔, 兼容 jsgc "标段合同估算价" / "标段估算价" 等)
        if not result.get("budget"):
            for pat in [
                # 标准冒号
                r"(?:采购预算(?:控制额度)?|项目预算|最高限价|预算金额|控制价|总投资额|投资额|标段(?:合同)?估算价|合同估算价)[：:]*\s*([\d,]+\.?\d*\s*(?:万元|万|元)?)",
                # 青海特有 (空格分隔): "采购预算控制额度   1750000.00元" / "合同估算价 1680.0万元"
                r"(?:采购预算(?:控制额度)?|项目预算|最高限价|预算金额|控制价|总投资额|投资额|标段(?:合同)?估算价|合同估算价)\s+([\d,]+\.?\d*\s*(?:万元|万|元)?)",
            ]:
                m = re.search(pat, text)
                if m:
                    val = m.group(1).strip()
                    val = re.split(r"[\s,，。；;]+|项目分包|采购需求|采购方式", val, maxsplit=1)[0].strip()
                    if val and re.search(r"\d", val):
                        result["budget"] = val[:200]
                        break

        # 3) 采购方式 / 招标方式
        if not result.get("bidding_method"):
            for pat in [
                r"(?:采购方式|招标方式|竞价方式)[：:]\s*(\S+?)(?=[\s,，。；;,。\u3000]|$)",
                r"(?:采购方式|招标方式|竞价方式)\s+(\S+?)(?=\s+(?:采购预算|项目分包|各包要求|各包供应商|$))",
                # 叙述句: "现对...项目进行公开招标" / "现对...采购进行公开招标"
                r"现对.{0,80}?进行(公开招标|邀请招标|竞争性磋商|竞争性谈判|竞争性磋商谈判|单一来源|询价|竞争性磋商采购|竞争性谈判采购|询价采购)",
                # 叙述句: "对...项目进行公开招标"
                r"对.{0,80}?进行(公开招标|邀请招标|竞争性磋商|竞争性谈判|竞争性磋商谈判|单一来源|询价|竞争性磋商采购|竞争性谈判采购|询价采购)",
                # 简短标签: "公开招标" 在冒号/句号前
                r"(?:^|\n)\s*(公开招标|邀请招标|竞争性磋商|竞争性谈判|单一来源|询价)\s*[\n\r,，。；;]",
            ]:
                m = re.search(pat, text)
                if m:
                    v = m.group(1).strip().rstrip("；;,。\"'").strip()
                    if v and len(v) >= 2 and not v.isdigit():
                        result["bidding_method"] = v[:50]
                        break

        # 4) 公告类型推断
        if not result.get("notice_nature") or result.get("notice_nature") in ("正常公告", "招标公告"):
            head = text[:400]
            if "中标结果" in head or "中标候选人公示" in head:
                result["notice_nature"] = "中标结果"
            elif "中标公告" in head:
                result["notice_nature"] = "中标公告"
            elif "竞争性磋商" in head:
                result["notice_nature"] = "竞争性磋商"
            elif "竞争性谈判" in head:
                result["notice_nature"] = "竞争性谈判"
            elif "公开招标" in head:
                result["notice_nature"] = "招标公告"
            elif "询价" in head:
                result["notice_nature"] = "询价"
            elif "单一来源" in head:
                result["notice_nature"] = "单一来源"
            elif "邀请招标" in head:
                result["notice_nature"] = "邀请招标"

        # 5) 采购人 / 采购单位 / 招标人
        if not result.get("buyer"):
            for pat in [
                # 标准: "采购人：xxx 联系人：..."  / "招标人：xxx" (允许前缀"招标/采购"+代理机构)
                r"(?:采购单位|采购人|招标人|项目业主|采购单位名称|业主单位|建设单位|发包人|发包方|建设方|项目法人|委托方)[：:]\s*([^\s,，。；;]{2,80}?)(?=\s*(?:(?:招标|采购)?代理机构|联系人|联系电话|地址|联系方式|地\s*址|经办人|办公电话|$))",
                # 青海特有 (空格分隔): "招标人 玛多县...局 代理机构 青海..."
                r"(?:采购单位|采购人|招标人|项目业主|业主单位|建设单位|发包人|发包方|建设方|项目法人|委托方)\s+([^\s,，。；;]{2,80}?)(?=\s+(?:联系人|联系电话|地址|联系方式|代理机构|代理|资金来源|工程地点|招标范围|计划工期|$))",
                # 委托方提取
                r"受\s+([^\s,，。；;]{2,60}?)\s+委托",
                # "采购单位及联系人电话  采购单位：xxx"
                r"采购单位及联系人电话\s*采购单位[：:\s]+([^\s,，。；;]{2,80}?)(?=\s*(?:联系人|联系电话|地址|联系方式|$))",
                # "建设单位：xxx" / "项目业主为xxx" / "发包人：xxx"
                r"(?:建设单位|项目业主|发包人|发包方|建设方|项目法人|委托方)[：:]\s*([^\s,，。；;\n]{2,80}?)(?=\s*(?:经办人|联系人|联系电话|办公电话|地址|联系方式|代理机构|$))",
                r"项目业主为\s*([^\s,，。；;\n]{2,80})",
            ]:
                m = re.search(pat, text)
                if m:
                    val = m.group(1).strip()
                    val = re.sub(r"^(名称|是)[:：]\s*", "", val)
                    if val and val not in ("/", "-") and len(val) >= 2:
                        result["buyer"] = val[:200]
                    break

        # 兜底: 产权交易/资产租赁类公告 (无"采购人/招标人"标签, 但有"交易方式/受让方/出让人"等)
        # 青海分类 003 产权交易 / 004 土地及矿权 都可能用到
        if "buyer" not in result or not result["buyer"]:
            is_property_trade = any(
                kw in text
                for kw in ("交易方式", "受让方", "出让人", "转让方", "出让方", "交易标的", "挂牌价格")
            )
            if is_property_trade:
                # 1) 优先表格字段 (出让人/转让方/出让方)
                table_buyer = result.get("_table_buyer")
                if table_buyer:
                    result["buyer"] = table_buyer[:200]
                # 2) 兜底: 用"项目名称"作为 buyer (常见格式: "xx房产五年租赁使用权")
                if not result.get("buyer"):
                    m = re.search(r"项目名\s*称[：:]\s*([^\n]{4,200})", text)
                    if m:
                        # 截到 "交易方式" 等关键词
                        name = re.split(
                            r"交易方式|受让方|出让人|转让方|出让方|交易标的|标的名称|挂牌价|项目编号|挂牌起始",
                            m.group(1)
                        )[0].strip()
                        if name and len(name) >= 4:
                            result["buyer"] = name[:200]

        # 6) 采购人联系人/电话
        if not result.get("buyer_contact"):
            buyer_contact_parts = []

            # 在采购单位/采购人 段后, 提取联系人 + 电话
            # 模式 A: "联系人：xxx 联系电话：xxx"  (贪婪匹配, 避免非贪婪导致截断)
            m = re.search(
                r"联系人[：:]\s*([^\s,，。；;]{2,20}?)"
                r"(?=\s*(?:联系人|联系电话|联系地址|电话[：:]|地\s*址|$))"
                r"(?:\s*联系电话[：:]\s*([0-9\-+\s]{7,20}))?",
                text,
            )
            if m:
                name = m.group(1).strip()
                phone = (m.group(2) or "").strip()
                if name and name not in ("/", "-"):
                    buyer_contact_parts.append(f"联系人:{name}")
                if phone:
                    buyer_contact_parts.append(f"电话:{phone}")

            # 模式 B: "采购单位联系人：xxx 联系电话：xxx" (带前缀)
            if not buyer_contact_parts:
                m = re.search(
                    r"(?:采购人|采购单位|招标人)[^,，。；;]*?联系人[：:]\s*([^\s,，。；;]{2,20}?)(?=\s*(?:联系人|联系电话|联系地址|电话[：:]|$))(?:\s*联系电话[：:]\s*([0-9\-+\s]{7,20}))?",
                    text,
                )
                if m:
                    name = m.group(1).strip()
                    phone = (m.group(2) or "").strip()
                    if name and name not in ("/", "-"):
                        buyer_contact_parts.append(f"联系人:{name}")
                    if phone:
                        buyer_contact_parts.append(f"电话:{phone}")

            # 模式 C: 联系人和电话分散 (青海特殊: "联系人:xxx 联系人:yyy 电  话:xxx 电  话:yyy")
            if not buyer_contact_parts or len(buyer_contact_parts) < 2:
                # 找第一个 "联系人:xxx" (在第一个 "电话:" 之前)
                m = re.search(
                    r"联系人[：:]\s*([^\s,，。；;]{2,20}?)(?=\s*(?:联系人|电话|电\s*话|联系|$))",
                    text,
                )
                if m:
                    name = m.group(1).strip()
                    if name and name not in ("/", "-"):
                        if not buyer_contact_parts:
                            buyer_contact_parts.append(f"联系人:{name}")
                # 找第一个电话 (7-20位数字)
                m = re.search(r"(?<![0-9])(1[3-9]\d{9}|\d{3,4}-\d{7,8})(?![0-9])", text)
                if m and "电话" not in " ".join(buyer_contact_parts):
                    buyer_contact_parts.append(f"电话:{m.group(0).strip()}")

            if buyer_contact_parts:
                result["buyer_contact"] = " ".join(buyer_contact_parts)[:300]

        # 兜底: 如果 buyer_contact 还没有, 但文本里有 "联系电话：xxx" 跟在某些关键词后
        if not result.get("buyer_contact"):
            m = re.search(r"采购单位及联系人电话[^,，。;]*?联系电话[：:]\s*([0-9\-+\s]{7,20})", text)
            if m:
                result["buyer_contact"] = f"电话:{m.group(1).strip()}"[:300]

        # 7) 代理机构
        if not result.get("agent"):
            for pat in [
                # 标准 (允许前缀"招标/采购"+代理机构, 允许空格分隔)
                r"(?:采购代理机构|招标代理机构|代理机构|采购代理|招标代理)(?:名称|名\s*称)?[：:]\s*([^\s,，。；;]{2,80}?)(?=\s*(?:联系人|联系电话|地址|联系方式|地\s*址|$))",
                # 青海特有 (空格分隔): "代理机构 青海鸣升..."
                r"(?:采购代理机构|招标代理机构|代理机构|采购代理|招标代理)\s+([^\s,，。；;]{2,80}?)(?=\s+(?:联系人|联系电话|地址|联系方式|资金来源|工程地点|$))",
                # "采购代理机构及联系人电话  采购代理机构：xxx"
                r"采购代理机构及联系人电话\s*采购代理机构[：:\s]+([^\s,，。；;]{2,80}?)(?=\s*(?:联系人|联系电话|地址|联系方式|$))",
            ]:
                m = re.search(pat, text)
                if m:
                    val = m.group(1).strip()
                    val = re.sub(r"^(名称|是)[:：]\s*", "", val)
                    if val and val not in ("/", "-", "无") and len(val) >= 2:
                        result["agent"] = val[:200]
                        break

        # 8) 代理机构联系人/电话
        if not result.get("agent_contact"):
            agent_contact_parts = []
            # 模式 A: 完整组合
            m = re.search(
                r"(?:采购代理机构|招标代理机构|代理机构)[^,，。；;]*?联系人[：:]\s*"
                r"([^\s,，。；;]{2,20}?)(?=\s*(?:联系人|联系电话|联系地址|电话[：:]|$))"
                r"(?:\s*联系电话[：:]\s*([0-9\-+\s]{7,20}))?",
                text,
            )
            if m:
                name = m.group(1).strip()
                phone = (m.group(2) or "").strip()
                if name and name not in ("/", "-"):
                    agent_contact_parts.append(f"联系人:{name}")
                if phone:
                    agent_contact_parts.append(f"电话:{phone}")

            # 模式 B: 联系人和电话分散 (青海特殊)
            if not agent_contact_parts or len(agent_contact_parts) < 2:
                # 找 "代理机构...联系人:xxx" (在 "电话:" 之前)
                m = re.search(
                    r"(?:采购代理机构|招标代理机构|代理机构)[^,，。；;]{0,80}?联系人[：:]\s*"
                    r"([^\s,，。；;]{2,20}?)(?=\s*(?:联系人|电话|电\s*话|联系|$))",
                    text,
                )
                if m:
                    name = m.group(1).strip()
                    if name and name not in ("/", "-"):
                        if not agent_contact_parts:
                            agent_contact_parts.append(f"联系人:{name}")
                # 找代理机构后的电话 (找第二个 11位手机号 或带区号座机)
                phones = re.findall(r"(?<![0-9])(1[3-9]\d{9}|\d{3,4}-\d{7,8})(?![0-9])", text)
                if phones and "电话" not in " ".join(agent_contact_parts):
                    # 优先取第二个电话 (因为第一个通常是采购人)
                    phone = phones[1] if len(phones) >= 2 else phones[0]
                    agent_contact_parts.append(f"电话:{phone}")

            if agent_contact_parts:
                result["agent_contact"] = " ".join(agent_contact_parts)[:300]

        # 9) 投标截止时间
        if not result.get("deadline"):
            # 通用时间 token: 2026年07月14日 10时00分 / 2026-07-14 10:00:00 / 2026年07月14日 10:00
            time_token = r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*\d{1,2}\s*[时:：点]\s*\d{1,2}(?:\s*分)?"
            patterns = [
                # 青海常见: "5.1 投标文件递交的截止时间（投标截止时间，下同）为2026年07月14日 10时00分"
                r"投标文件递交的截止时间.{0,40}?为\s*(" + time_token + ")",
                r"投标文件递交.{0,5}?截止时间[^为]*为\s*(" + time_token + ")",
                r"投标文件递交截止时间[^为]*为\s*(" + time_token + ")",
                r"投标文件递交截止时间[：:\s]*(" + time_token + ")",
                # 标准
                r"投标截止时间[：:\s]*(" + time_token + r"|\d{4}-\d{1,2}-\d{1,2}\s+\d{1,2}:\d{1,2}(?::\d{1,2})?)",
                r"投标截止时间[：:\s]*(\d{4}-\d{1,2}-\d{1,2}\s+\d{1,2}:\d{1,2}(?::\d{1,2})?)",
                r"(?:响应文件(?:提交)?截止时间|提交(?:响应|投标)文件截止时间|开标及递交文件截止时间)[：:\s]*(" + time_token + ")",
                r"(?:截止时间|响应截止)[：:\s]*(" + time_token + ")",
            ]
            for pat in patterns:
                m = re.search(pat, text)
                if m:
                    val = re.sub(r"\s+", "", m.group(1))
                    result["deadline"] = val[:50]
                    break

        # 10) 开标时间
        if not result.get("open_bid_time"):
            time_token = r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*\d{1,2}\s*[时:：点]\s*\d{1,2}(?:\s*分)?"
            patterns = [
                # 含"开启"等变体: "5.2 投标文件开启时间:2026年07月14日 10时00分"
                r"(?:开标|开启)时间[：:\s]*(" + time_token + r"|\d{4}-\d{1,2}-\d{1,2}\s+\d{1,2}:\d{1,2}(?::\d{1,2})?)",
                r"(?:开标|开启)时间[：:\s]*(\d{4}-\d{1,2}-\d{1,2}\s+\d{1,2}:\d{1,2}(?::\d{1,2})?)",
                # 兜底: 截止时间后 N 天的"开标"语句
                r"开标[^为]{0,30}为\s*(" + time_token + ")",
            ]
            for pat in patterns:
                m = re.search(pat, text)
                if m:
                    val = re.sub(r"\s+", "", m.group(1))
                    result["open_bid_time"] = val[:50]
                    break

        # 11) 监督部门 / 监管部门 (字段已废弃, 不再采集)
        pass

        # 12) 采购人地址
        if not result.get("buyer_address"):
            m = re.search(
                r"(?:采购人|采购单位|招标人)[^,，。；;]*?(?:地址|地\s*址)[：:]\s*"
                r"([^\n]{4,150}?)(?=\s*(?:联系人|联系电话|采购代理机构|招标代理机构|代理机构|$))",
                text,
            )
            if m:
                val = m.group(1).strip()
                # 截断: 去除"地    址："或"采购单位..."等后续标签
                val = re.split(r"(?:地\s*址|采购单位|招标人|采购代理机构|招标代理机构|联系人|联系电话|联系地址)[：:]", val, maxsplit=1)[0].strip()
                if val and val not in ("/", "-") and len(val) >= 4:
                    result["buyer_address"] = val[:200]

        # 13) 中标价 / 成交价 (中标结果公告特有)
        if not result.get("win_amount"):
            for pat in [
                # 青海常用: "成交总金额：1846600.00元" / "成交金额：xxx"
                r"成交总金额[：:\s]+([\d,]+\.?\d*\s*[万]?元?)",
                r"成交金额[：:]*\s*[（(]?小写[）)][：:]*\s*([\d,]+\.?\d*\s*[万]?元?)",
                r"成交金额[：:\s]+([\d,]+\.?\d*\s*[万]?元?)",
                r"中标总金额[：:\s]+([\d,]+\.?\d*\s*[万]?元?)",
                # 青海其他: "成交公司：xxx 成交价格：234903.57元"
                r"成交价格[：:]\s*([\d,]+\.?\d*\s*[万]?元?)",
                # 标准: "中标价 24682954.940元"
                r"中标价[：:]\s*([\d,]+\.?\d*\s*[万]?元?)",
                r"中标金额[：:]\s*([\d,]+\.?\d*\s*[万]?元?)",
                r"中标价格[：:]\s*([\d,]+\.?\d*\s*[万]?元?)",
                r"成交价[：:]\s*([\d,]+\.?\d*\s*[万]?元?)",
            ]:
                m = re.search(pat, text)
                if m:
                    val = m.group(1).strip()
                    val = re.split(r"[；;,，。\s]+", val, maxsplit=1)[0].strip()
                    if val and re.search(r"\d", val):
                        result["win_amount"] = val[:200]
                        break

        # 14) 中标人 / 成交人 (中标结果公告特有)
        if not result.get("winner"):
            for pat in [
                # 青海常用: "成交人：青海星晨水利水电工程有限公司；"
                r"成交人[：:]\s*([\u4e00-\u9fff（）()A-Za-z0-9·\.\s]{2,80}?)(?=[；;,，\n]|大写|小写|工期|响应|$)",
                r"成交供应商[：:]\s*([\u4e00-\u9fff（）()A-Za-z0-9·\.\s]{2,80}?)(?=[；;,，\n]|大写|小写|工期|$)",
                # 青海其他: "成交公司：青海铭拓建设工程有限公司  成交价格：234903.57元"
                r"成交公司[：:]\s*([\u4e00-\u9fff（）()A-Za-z0-9·\.\s]{2,80}?)(?=\s*(?:成交价格|工期)|[；;,，\n]|$)",
                # "中标供应商名称：xxx" / "中标供应商名称 xxx" (含括号信息, 在"中标金额"前停止)
                r"中标供应商名称[：:\s]+([\u4e00-\u9fff（）()A-Za-z0-9·\.\s]{2,80}?)(?=\s*(?:[（(]|中标金额|交货期|工期|响应|$|[；;,，\n]))",
                # 标准
                r"中标人名称\s+([\u4e00-\u9fff（）()A-Za-z0-9]{2,80}?)(?=\s*(?:/|联合体|完全响应|$))",
                r"中标人[：:]\s*([\u4e00-\u9fff（）()A-Za-z0-9·\.\s]{2,80}?)(?=[；;,，\n]|大写|小写|工期|$)",
                r"中标供应商名称[：:]\s*([\u4e00-\u9fff（）()A-Za-z0-9·\.\s]{2,80}?)(?=[（(（]|$|\n)",
                r"中标供应商[：:]\s*([\u4e00-\u9fff（）()A-Za-z0-9]{2,80})",
                # 多标段格式: "中标单位:xxx有限公司," 或 "标段名称:...,中标单位:xxx,中标价格"
                r"中标单位[：:]\s*([\u4e00-\u9fff（）()A-Za-z0-9·\.\s]{2,80}?)(?=[,，;；]|备注|$|\n)",
            ]:
                m = re.search(pat, text)
                if m:
                    val = m.group(1).strip().rstrip("；;,，")
                    if val and val not in ("/", "-", "详见", "无", "空") and not val.isdigit() and len(val) >= 4:
                        result["winner"] = val[:200]
                        break

        # 15) 中标人 / 成交人 联系方式 (兜底, 中标公告中可能没有, 但政府采购有)
        if not result.get("winner_contact"):
            winner_contact_parts = []

            # 模式 A: "供应商联系电话：xxx" / "中标人联系电话：xxx" / "成交供应商联系电话：xxx"
            m = re.search(
                r"(?:中标人|成交供应商|中标供应商|供应商|成交人)\s*联\s*系\s*电\s*话[：:]\s*([0-9\-+\s\(\)]{7,30})",
                text,
            )
            if m:
                phone = m.group(1).strip()
                if phone and phone not in ("/", "-", "空") and re.search(r"\d", phone):
                    winner_contact_parts.append(f"电话:{phone}")

            # 模式 B: "供应商联系方式：xxx" (含电话/邮箱等)
            if not winner_contact_parts:
                m = re.search(
                    r"(?:中标人|成交供应商|中标供应商|供应商)\s*联\s*系\s*方\s*式[：:]\s*([^\n,，；;]{7,60})",
                    text,
                )
                if m:
                    val = m.group(1).strip()
                    if val and val not in ("/", "-", "空") and re.search(r"\d", val):
                        winner_contact_parts.append(f"联系方式:{val}")

            if winner_contact_parts:
                result["winner_contact"] = " ".join(winner_contact_parts)[:300]

        return result

    def _parse_table_fields(self, html):
        """解析详情页 HTML 表格, 提取 key-value 字段

        青海详情页常含 <table> 展示 项目编号/采购人/预算 等信息
        表格结构特点:
        - 内嵌 <table width="845" border="1"> 含 2列 k-v
        - 4列表格 (中标结果): 表头"序号|中标(成交)金额|中标供应商名称|中标供应商地址" + 数据行
        - 复合标签如 "采购单位及联系人电话" 后跟复合值 "采购单位：xxx 联系人：xxx 联系电话：xxx"
        """
        result = {}
        if not html or "<table" not in html:
            return result
        try:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(html, "lxml")
        except Exception:
            return result

        # 1) 解析 <table> 中的所有 k-v 行
        # 青海详情页 <table> 结构: 1行 1列说明, 1行 含内嵌 <table>, 1行 1列内嵌表格
        # 内嵌 <table> 每行有 2-4 列, 2列时为 label | value
        # 关键: 只取直接子 td (排除内嵌表格的 td)
        for tbl in soup.find_all("table"):
            # 收集所有行, 尝试识别 4列表格 (中标结果)
            trs = tbl.find_all("tr")
            rows = []
            for tr in trs:
                tds = tr.find_all("td", recursive=False)
                cells = [td.get_text(" ", strip=True).replace("\xa0", " ").strip() for td in tds]
                cells = [c for c in cells if c]
                if len(cells) >= 2:
                    rows.append(cells)
            self._parse_rows(result, rows)

        # 2) 在每个段落(含 <p> / <div>)内查找 "label：value" 模式
        # 关键: 跳过非叶子节点(避免外层 <tr>/<td>/<div> 与内层 <p> 重复匹配同一对 label-value)
        for tag in soup.find_all(["p", "div", "span", "li"]):
            if tag.find(["p", "div", "span", "li"]):
                continue
            text = tag.get_text(" ", strip=True).replace("\xa0", " ")
            if not text or len(text) > 800:
                continue
            for m in re.finditer(r"([\u4e00-\u9fffA-Za-z()（）]{2,20}[：:])\s*([^\n]{2,200})", text):
                label = m.group(1).rstrip("：:")
                value = m.group(2).strip()
                value = re.split(r"[\s,，；;。]{2,}", value, maxsplit=1)[0].strip()
                if value and value not in ("/", "-", "无") and len(value) >= 2:
                    self._map_table_kv(result, label, value)
        return result

    def _parse_rows(self, result, rows):
        """解析表格行, 支持 2列k-v / 4列中标结果 / 2列对比(招标人|代理机构) 三种结构"""
        if not rows:
            return

        # 检测是否存在 "中标结果表" (含"中标人名称"或"序号"/"排序"表头)
        has_4col_result_table = False
        header_row = None
        data_row = None
        for r in rows:
            if len(r) >= 3 and (
                any(kw in r[0] for kw in ("序号", "名次", "排名", "排序"))
                or "中标人名称" in r[0]
            ):
                # 可能是中标结果表头
                if any("中标" in c or "成交" in c or "供应商" in c or "金额" in c or "候选人" in c or "中标价" in c
                       for c in r):
                    header_row = r
                    has_4col_result_table = True
                    continue
            if has_4col_result_table and data_row is None and r != header_row:
                # 第一行非表头的数据行, 4列 (序号/金额/名称/地址)
                if len(r) >= 3:
                    data_row = r
                    break

        if has_4col_result_table and header_row and data_row:
            self._parse_bid_result_table(result, header_row, data_row)
            return

        # 检测是否存在 "双列对比表格" (左:招标人/采购人, 右:招标代理机构/采购代理机构)
        # 关键: 每行恰好 2 cell, 第 1 行左cell含"招标人/采购人", 第 1 行右cell含"代理机构"
        # 这样可以正确拆分两列, 避免"联系人:孟老师 联系人:马女士"错位
        if len(rows) >= 2 and all(len(r) == 2 for r in rows):
            first_left, first_right = rows[0][0], rows[0][1]
            if (any(kw in first_left for kw in ("招标人", "采购人", "采购单位"))
                and any(kw in first_right for kw in ("招标代理机构", "采购代理机构", "代理机构"))):
                self._parse_double_column_table(result, rows)
                return

        # 默认: 2列k-v / 4列k-v 解析
        for cells in rows:
            for i in range(0, len(cells) - 1, 2):
                label = cells[i]
                value = cells[i + 1]
                if not value or value in ("/", "-", " "):
                    continue
                if len(value) > 200:
                    continue
                if not label or label in ("/", "-", " "):
                    continue
                # 跳过 value 看起来也是 label 的情况 (如"中标人名称"|"联合体单位名称" header 配对)
                if self._looks_like_label(value) and self._looks_like_label(label):
                    continue
                self._map_table_kv(result, label, value)

    def _parse_double_column_table(self, result, rows):
        """解析 双列对比表格 (左:招标人/采购人, 右:招标代理机构/采购代理机构)

        每行 2 cell, 第 1 cell 属 buyer, 第 2 cell 属 agent
        每 cell 是 "label: value" 形式, 例如 "联系人:孟老师" / "电  话:0972-8516952"
        """
        if not rows:
            return
        for r in rows:
            if len(r) != 2:
                continue
            left_cell, right_cell = r[0], r[1]
            # 解析左cell 中的 "label: value" 喂给 _map_table_kv (kind=buyer)
            self._parse_cell_kv(left_cell, result, kind="buyer")
            # 解析右cell (kind=agent)
            self._parse_cell_kv(right_cell, result, kind="agent")

    def _parse_cell_kv(self, cell_text, result, kind="buyer"):
        """解析 "label: value" 形式的 cell 文本, 按 kind 路由到 buyer/agent 字段

        cell_text 样例: "联系人:孟老师" / "电  话:0972-8516952" / "招标人:民和县教育局"
        """
        if not cell_text:
            return
        # 先尝试用 "label：value" 模式切分
        m = re.match(r"^([^：:]+)[：:]\s*(.+)$", cell_text)
        if not m:
            return
        label = m.group(1).strip()
        value = m.group(2).strip()
        if not value or value in ("/", "-", "无", " "):
            return
        if len(value) > 200:
            return

        # 标签标准化: 去除中间多余空格 (如 "电    话" -> "电话")
        label_norm = re.sub(r"\s+", "", label)
        # 是否是"电话"类标签
        is_phone = "电话" in label_norm or "电  话" in label or "电 话" in label

        # 根据 kind 路由到标准字段
        if kind == "buyer":
            # 关键: 不要走 _map_table_kv 的"联系人"通用规则(它无视 kind),
            # 否则会 set buyer_contact 多次/错位. 直接处理
            if any(kw in label for kw in ("采购人", "招标人", "采购单位", "业主")):
                if "buyer" not in result:
                    result["buyer"] = value[:200]
            elif "联系人" in label_norm or "联系人" in label:
                # 已有则保留(避免重复)
                if "buyer_contact" not in result or "联系人" not in result.get("buyer_contact", ""):
                    if "buyer_contact" not in result:
                        result["buyer_contact"] = f"联系人:{value}"[:300]
            elif is_phone:
                cur = result.get("buyer_contact")
                if not cur:
                    result["buyer_contact"] = f"电话:{value}"[:300]
                elif "电话" not in cur:
                    result["buyer_contact"] = (cur + f" 电话:{value}")[:300]
            elif "地址" in label_norm or "地  址" in label:
                if "buyer_address" not in result and len(value) >= 4:
                    result["buyer_address"] = value[:200]
            # 其他字段: 走通用 _map_table_kv
            else:
                self._map_table_kv(result, label, value)
        else:  # agent
            if any(kw in label for kw in ("采购代理机构", "招标代理机构", "代理机构", "代理")):
                if "agent" not in result:
                    v = re.split(r"[\s,，;；]+", value, maxsplit=1)[0].strip()
                    if v and v not in ("/", "-", "无") and len(v) >= 2:
                        result["agent"] = v[:200]
            elif "联系人" in label_norm or "联系人" in label:
                if "agent_contact" not in result or "联系人" not in result.get("agent_contact", ""):
                    if "agent_contact" not in result:
                        result["agent_contact"] = f"联系人:{value}"[:300]
            elif is_phone:
                cur = result.get("agent_contact")
                if not cur:
                    result["agent_contact"] = f"电话:{value}"[:300]
                elif "电话" not in cur:
                    result["agent_contact"] = (cur + f" 电话:{value}")[:300]
            # 其他字段: 走通用 _map_table_kv
            else:
                self._map_table_kv(result, label, value)

    @staticmethod
    def _looks_like_label(text):
        """判断文本是否看起来像表格标签 (短, 含特定关键词)"""
        if not text or len(text) > 20:
            return False
        label_keywords = (
            "名称", "地址", "金额", "编号", "方式", "单位", "人名称", "人姓名", "候选人",
            "资格", "能力", "条件", "业绩", "工期", "质量", "报价", "证号", "负责人",
            "供应商", "代理机构", "采购人", "招标人", "联系人", "电话", "邮箱",
        )
        return any(kw in text for kw in label_keywords)

    def _parse_bid_result_table(self, result, header_row, data_row):
        """解析 4列中标结果表 (序号|金额|供应商名称|供应商地址 或 中标人名称|联合体|资格|中标价)

        header_row 样例 1: ['序号', '中标（成交）金额（元）', '中标供应商名称', '中标供应商地址']
        data_row   样例 1: ['1', '234903.57', '青海铭拓...', '青海省...']

        header_row 样例 2: ['中标人名称', '联合体单位名称', '资格能力条件', '中标价', '交货(服务)期']
        data_row   样例 2: ['某某公司', '/', '响应', '1988500元', '50']
        """
        # 找到每个 header 对应的列下标, 然后从 data_row 取值
        for col_idx, header_cell in enumerate(header_row):
            if col_idx >= len(data_row):
                break
            value = data_row[col_idx].strip()
            if not value or value in ("/", "-", "无", "空", " "):
                continue
            # 跳过 data_row 中也像 label 的项
            if self._looks_like_label(value):
                continue
            if "序号" in header_cell or "名次" in header_cell or "排名" in header_cell or "排序" in header_cell:
                continue  # 序号列, 跳过
            # 金额列
            if "金额" in header_cell or "中标价" in header_cell or "价格" in header_cell or "报价" in header_cell:
                if "win_amount" not in result and re.search(r"\d", value):
                    result["win_amount"] = value[:200]
                continue
            # 供应商名称 / 中标人名称 列
            if "供应商" in header_cell and ("名称" in header_cell or "名" in header_cell):
                if "winner" not in result and len(value) >= 4:
                    result["winner"] = value[:200]
                continue
            if "中标人" in header_cell and ("名称" in header_cell or "名" in header_cell):
                if "winner" not in result and len(value) >= 4:
                    result["winner"] = value[:200]
                continue
            if "中标人" in header_cell and "地址" in header_cell:
                if "buyer_address" not in result and len(value) >= 4:
                    result["buyer_address"] = value[:200]
                continue
            if "候选人" in header_cell and "名称" in header_cell:
                # 中标候选人公示格式: 只取第1名 (data_row[0] 应是 "1" 或 "第1名")
                if "winner" not in result and len(value) >= 4:
                    result["winner"] = value[:200]
                continue
            if "候选人" in header_cell and "报价" in header_cell:
                if "win_amount" not in result and re.search(r"\d", value):
                    result["win_amount"] = value[:200]
                continue
            # 供应商地址列
            if "供应商" in header_cell and "地址" in header_cell:
                if "buyer_address" not in result and len(value) >= 4:
                    result["buyer_address"] = value[:200]
                continue
            # 兜底: 通过 _map_table_kv 处理
            self._map_table_kv(result, header_cell, value)

    def _map_table_kv(self, result, label, value):
        """根据表格标签名映射到标准字段"""
        if not label or not value:
            return

        # 跳过无关字段
        skip_labels = ("品目", "行业", "行政区", "公告时间", "获取采购文件", "开标地点",
                       "文件售价", "评审专家", "公告期限", "附件", "供应商资格条件",
                       "项目分包个数", "采购需求", "踏勘时间", "答疑时间", "签到时间",
                       "评审时间", "保证金缴纳截止时间", "履约期限", "服务时间", "服务范围",
                       "服务要求", "服务标准", "服务内容", "标项", "是否专门面向",
                       "是否联合体", "是否进口", "评审委员会成员名单", "评标委员会成员名单",
                       "投标、开标地点", "投标、开标地点")
        if any(kw in label for kw in skip_labels):
            return

        # ============== 复合标签: "采购单位及联系人电话" / "采购代理机构及联系人电话" ==============
        # 这两个标签后跟一个 value 含 "采购单位：xxx 联系人：xxx 联系电话：xxx" 形式
        # value 内已包含采购人/代理机构/联系人/电话, 需解析复合 value
        if "采购单位及联系人电话" in label or ("联系人电话" in label and "采购单位" in label):
            self._parse_compound_value(result, value, kind="buyer")
            return
        if "采购代理机构及联系人电话" in label or ("联系人电话" in label and "代理" in label):
            self._parse_compound_value(result, value, kind="agent")
            return
        if "财政部门监督电话" in label or ("监督电话" in label and "财政" in label):
            # 通常 "单位名称：空 联系电话：空" - 跳过空值
            return
        if "监管部门" in label and "电话" in label:
            return

        # 特殊: "各包中标内容、数量、价格、合同履行日期及供应商名称" 行
        # value 形如: "成交人：xxx有限公司；成交金额：小写：1846600.00元；大写：...；工期：163天；..."
        # 包含 成交人(winner) + 成交金额(win_amount)
        if "中标内容" in label and "供应商" in label:
            self._parse_winner_value(result, value)
            return
        if "成交内容" in label and "数量" in label:
            self._parse_winner_value(result, value)
            return

        # 1) 项目编号类
        if any(kw in label for kw in ("项目编号", "采购项目编号", "招标项目编号", "项目代码", "采购编号", "招标编号")):
            if "project_number" not in result:
                v = re.split(r"[\s,，;；]+", value, maxsplit=1)[0].strip()
                # 截断尾部标点 (含全角右括号）
                v = re.sub(r"[、,，;；。 )）]+$", "", v)
                if v and len(v) >= 4:
                    result["project_number"] = v[:100]
            return

        # 2) 中标/成交金额 (必须在预算之前: "成交总金额" 不包含"采购预算"等关键词, 但顺序安全)
        if any(kw in label for kw in ("成交总金额", "成交金额", "中标总金额", "中标金额", "中标价格", "中标价", "成交价")):
            if "win_amount" not in result:
                v = re.split(r"[\s,，;；]+", value, maxsplit=1)[0].strip()
                v = re.sub(r"^[（(]?小写[）):：]\s*", "", v)  # 去 "(小写:" 前缀
                if v and re.search(r"\d", v):
                    result["win_amount"] = v[:200]
            return

        # 2.1) 中标供应商名称 / 中标(成交)供应商 / 中标人名称 (4列表格 label)
        if any(kw in label for kw in ("中标供应商名称", "中标（成交）供应商名称", "中标供应商", "成交供应商名称",
                                      "中标人名称", "第一中标人", "中标人")):
            if "winner" not in result:
                v = value.strip()
                # 截断 "（评审总得分...）" 等括号信息
                v = re.split(r"[（(]", v, maxsplit=1)[0].strip()
                if v and v not in ("/", "-", "无", "空") and len(v) >= 4:
                    result["winner"] = v[:200]
            return

        # 2.2) 中标(成交)金额 (带括号 label, 如 "中标（成交）金额（元）")
        if "中标（成交）金额" in label or "中标(成交)金额" in label:
            if "win_amount" not in result:
                v = value.strip()
                if v and re.search(r"\d", v):
                    result["win_amount"] = v[:200]
            return

        # 2.3) 中标供应商地址 (扩展 winner_address 字段)
        if "中标供应商地址" in label or "中标人地址" in label or "成交供应商地址" in label:
            if "buyer_address" not in result:
                v = value.strip()
                if v and v not in ("/", "-", "无") and len(v) >= 4:
                    result["buyer_address"] = v[:200]
            return

        # 3) 预算金额类
        if any(kw in label for kw in ("预算金额", "项目预算", "采购预算", "最高限价", "控制价")):
            if "budget" not in result:
                v = re.split(r"[\s,，;；]+", value, maxsplit=1)[0].strip()
                if v and re.search(r"\d", v):
                    result["budget"] = v[:200]
            return

        # 3.1) 产权交易/资产租赁: 出让人/转让方/出让方
        if any(kw in label for kw in ("出让人", "转让方", "出让方", "出让人名称", "转让方名称")):
            if "buyer" not in result:
                v = re.split(r"[\s,，;；]+", value, maxsplit=1)[0].strip()
                if v and v not in ("/", "-", "无") and len(v) >= 2:
                    result["buyer"] = v[:200]
            return

        # 3) 采购方式
        if any(kw in label for kw in ("采购方式", "招标方式", "竞价方式")):
            if "bidding_method" not in result:
                v = value.rstrip("；;,。\"'").strip()
                if v and len(v) >= 2 and not v.isdigit():
                    result["bidding_method"] = v[:50]
            return

        # 4) 采购人/采购单位
        if any(kw in label for kw in ("采购人名称", "采购单位名称")):
            if "buyer" not in result:
                v = re.split(r"[\s,，;；]+", value, maxsplit=1)[0].strip()
                if v and v not in ("/", "-", "无") and len(v) >= 2:
                    result["buyer"] = v[:200]
            return

        # 5) 采购人地址
        if "地址" in label and ("采购人" in label or "采购单位" in label or "招标人" in label):
            if "buyer_address" not in result:
                result["buyer_address"] = value[:200]
            return

        # 6) 联系人 (label 含 联系人 不含 代理)
        # 关键: 已有联系人时不再 append, 避免"联系人:孟老师 联系人:孟老师"重复
        if "联系人" in label and "代理" not in label:
            if "buyer_contact" not in result:
                result["buyer_contact"] = f"联系人:{value}"[:300]
            return

        # 7) 联系电话
        if "联系电话" in label or "电话" in label:
            if "代理" in label:
                if "agent_contact" not in result:
                    result["agent_contact"] = f"电话:{value}"[:300]
            else:
                # 已有 buyer_contact 但缺"电话"时, 才追加电话
                cur = result.get("buyer_contact")
                if not cur:
                    result["buyer_contact"] = f"电话:{value}"[:300]
                elif "电话" not in cur:
                    result["buyer_contact"] = (cur + f" 电话:{value}")[:300]
            return

        # 8) 代理机构
        if any(kw in label for kw in ("代理机构名称", "采购代理", "招标代理")):
            if "agent" not in result:
                v = re.split(r"[\s,，;；]+", value, maxsplit=1)[0].strip()
                if v and v not in ("/", "-", "无") and len(v) >= 2:
                    result["agent"] = v[:200]
            return

        # 9) 监督部门 (字段已废弃, 不再采集)
        if any(kw in label for kw in ("监督部门", "监管部门", "同级财政", "行政监督", "纪检监督")):
            return

        # 10) 投标截止时间
        if "截止时间" in label or "截止日期" in label:
            if "deadline" not in result:
                val_clean = re.sub(r"\s+", "", value)
                result["deadline"] = val_clean[:50]
            return

        # 11) 开标时间
        if "开标时间" in label:
            if "open_bid_time" not in result:
                val_clean = re.sub(r"\s+", "", value)
                result["open_bid_time"] = val_clean[:50]
            return

    def _parse_winner_value(self, result, value):
        """解析 "各包中标内容..." 行的复合 value
        格式: "成交人：xxx有限公司；成交金额：小写：1846600.00元；大写：...；工期：163天；成交内容、数量：..."
        也可能: "中标人：xxx；中标价格：xxx元；..."
        还可能: "标段名称:xxx,中标单位:yyy,中标价格:0;备注:无"
        """
        if not value or value in ("/", "-", "无"):
            return

        # 1) 成交人 / 中标人
        if "winner" not in result:
            m = re.search(
                r"(?:成交人|中标人|成交供应商|中标供应商|供应商名称|中标单位|供应商名称)[：:]\s*"
                r"([\u4e00-\u9fff（）()A-Za-z0-9·\.\s]{2,80}?)(?=\s*[；;,，\n]|\s*[（(]|\s+(?:成交金额|中标金额|成交|中标|大写|小写|工期|响应|备注|$))",
                value,
            )
            if m:
                name = m.group(1).strip().rstrip("；;,，")
                # 过滤 "详见xxx" / 数字 / 标段名（标段名通常不以"公司"/"厂"等结尾）
                if name and not name.startswith("详见") and not name.isdigit() and len(name) >= 4:
                    result["winner"] = name[:200]

        # 2) 成交金额 / 中标金额
        if "win_amount" not in result:
            # 优先匹配 "成交金额：小写：1846600.00元" 形式 (取小写部分)
            m = re.search(
                r"(?:成交金额|中标金额|成交总金额|中标价格|中标价|成交价)\s*[（(]?\s*小写\s*[）)]\s*[：:]?\s*"
                r"([\d,]+\.?\d*\s*元?)",
                value,
            )
            if not m:
                m = re.search(
                    r"(?:成交金额|中标金额|成交总金额|中标价格|中标价|成交价)[：:]\s*"
                    r"([\d,]+\.?\d*\s*元?)",
                    value,
                )
            if m:
                amt = m.group(1).strip().rstrip("；;,，")
                if amt and re.search(r"\d", amt):
                    result["win_amount"] = amt[:200]

    def _parse_compound_value(self, result, value, kind="buyer"):
        """解析 "采购单位及联系人电话" 类的复合 value
        格式: "采购单位：xxx 联系人：xxx 联系电话：xxx 联系地址：xxx"
        """
        if not value or value in ("/", "-", "无"):
            return
        prefix = "采购单位" if kind == "buyer" else "采购代理机构"

        # 名称
        m = re.search(rf"{prefix}[：:]\s*([^\s,，；;]+?)(?=\s*(?:联系人|联系电话|联系地址|$))", value)
        if m:
            name = m.group(1).strip()
            if name and name not in ("/", "-", "空") and len(name) >= 2:
                result_key = "buyer" if kind == "buyer" else "agent"
                if result_key not in result:
                    result[result_key] = name[:200]
        # 联系人
        m = re.search(r"联系人[：:]\s*([^\s,，；;]+?)(?=\s*(?:联系电话|联系地址|$))", value)
        if m:
            name = m.group(1).strip()
            if name and name not in ("/", "-", "空") and len(name) >= 2:
                contact_key = "buyer_contact" if kind == "buyer" else "agent_contact"
                existing = result.get(contact_key, "")
                if "联系人" not in existing:
                    new = f"联系人:{name}"
                    result[contact_key] = (existing + " " + new).strip() if existing else new
        # 联系电话
        m = re.search(r"联系电话[：:]\s*([0-9\-+\s]{7,20})", value)
        if m:
            phone = m.group(1).strip()
            if phone and phone not in ("/", "-", "空") and re.search(r"\d", phone):
                contact_key = "buyer_contact" if kind == "buyer" else "agent_contact"
                existing = result.get(contact_key, "")
                if "电话" not in existing:
                    new = f"电话:{phone}"
                    result[contact_key] = (existing + " " + new).strip() if existing else new
        # 联系地址 (注意: address 后面应跟其他字段或行末, 而不是 "采购代理机构")
        m = re.search(r"联系地址[：:]\s*([^\n]+?)(?=\s*(?:联系人|联系电话|采购单位|采购代理机构|采购代理机构开户|财政部门|其他|$))", value)
        if m:
            addr = m.group(1).strip()
            if addr and addr not in ("/", "-", "空") and len(addr) >= 4:
                if kind == "buyer" and "buyer_address" not in result:
                    result["buyer_address"] = addr[:200]

    @staticmethod
    def _parse_date(date_str):
        if not date_str:
            return None
        if isinstance(date_str, (int, float)):
            try:
                return datetime.fromtimestamp(date_str / 1000)
            except (ValueError, OSError):
                return None
        date_str = str(date_str).strip()
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
            try:
                return datetime.strptime(date_str, fmt)
            except ValueError:
                continue
        return None
