"""
江西省公共资源交易平台采集器
API: https://www.jxsggzy.cn/XZinterface/rest/esinteligentsearch/getFullTextDataNew

数据特征：
  - 列表 + 详情都用一个 POST API 返回
  - records 中已经包含 title、content、linkurl、webdate、categoryname 等完整字段
  - 通过 unionCondition.equalList 控制 categorynum（分类编号）
  - 通过 time 字段控制日期范围
  - 通过 pn/rn 控制分页

分类编号 categorynum 含义（前6位为行业大类，后3位为子分类）：
  行业大类:
    002001 房建及市政工程
    002002 交通工程
    002003 水利工程
    002004 重点工程
    002005 其他项目
    002006 政府采购
    002007~002011 ...（水利、土地、产权等）
    002013 其它项目
    002021 小额工程

  子分类:
    001 交易公告
    002/004/005 成交公示（不同大类编号不同）
    003 答疑澄清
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


BASE_URL = "https://www.jxsggzy.cn"
API_URL = "https://www.jxsggzy.cn/XZinterface/rest/esinteligentsearch/getFullTextDataNew"

# 交易公告(001) 的 categorynum 列表（来自 trade.js）
JYGG_CATEGORYNUMS = [
    "002001001", "002002002", "002003001", "002004001", "002005001",
    "002006001", "002007001", "002008001", "002009001", "002010001",
    "002011001", "002013001", "002015001", "002016001", "002017001",
    "002021001", "002019001", "002018001", "002020001",
]

# 成交公示(002/004/005) 的 categorynum 列表
CJGS_CATEGORYNUMS = [
    "002001004", "002002005", "002003005", "002004004", "002005004",
    "002006004", "002007002", "002008002", "002009002", "002010002",
    "002011002", "002013002", "002015002", "002016005", "002017002",
    "002021002", "002019005", "002018005", "002020005",
]

SUBCATEGORY_MAP = {
    "jygg": {"nums": JYGG_CATEGORYNUMS, "name": "交易公告", "bid_type": "工程类", "notice_nature": "招标公告"},
    "cjgs": {"nums": CJGS_CATEGORYNUMS, "name": "成交公示", "bid_type": "工程类", "notice_nature": "中标公示"},
}

BID_TYPE_KEYWORDS = {
    "工程": "工程类", "施工": "工程类", "监理": "工程类", "设计": "服务类",
    "咨询": "服务类", "采购": "货物类", "货物": "货物类", "设备": "货物类",
    "材料": "货物类", "服务": "服务类", "维修": "工程类", "改造": "工程类",
    "建设": "工程类", "信息化": "服务类", "软件": "货物类",
}


class JiangxiSpider(BaseSpider):
    """江西省公共资源交易平台采集器"""

    SOURCE = "江西省公共资源交易平台"

    def __init__(self):
        super().__init__(self.SOURCE)
        self.session.headers.update({
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": "https://www.jxsggzy.cn/jyxx/trade.html",
            "Origin": "https://www.jxsggzy.cn",
        })
        self.target_sub_codes = ["jygg", "cjgs"]

    # ----------------------------- 列表/详情同源 API -----------------------------
    def fetch_list(self, page=1, **kwargs):
        """通过 POST API 获取数据（每页 10 条）"""
        sub_code = kwargs.get("sub_code", "jygg")
        page_size = kwargs.get("page_size", 10)
        start_date = kwargs.get("start_date", "2026-01-01")
        end_date = kwargs.get("end_date", "2026-12-31")
        categorynums = SUBCATEGORY_MAP[sub_code]["nums"]

        param = {
            "token": "",
            "pn": (page - 1) * page_size,
            "rn": page_size,
            "sdt": "", "edt": "",
            "wd": "", "inc_wd": "", "exc_wd": "",
            "fields": "", "cnum": "",
            "sort": '{"webdate":"0","id":"0"}',
            "ssort": "", "cl": 500, "terminal": "",
            "condition": [],
            "time": [{
                "fieldName": "webdate",
                "startTime": f"{start_date} 00:00:00",
                "endTime": f"{end_date} 23:59:59"
            }],
            "highlights": "",
            "unionCondition": [{
                "fieldName": "categorynum",
                "equal": None,
                "equalList": categorynums,
                "notEqual": None,
                "notEqualList": None
            }],
            "accuracy": "",
            "noParticiple": "1",
            "searchRange": None,
            "noWd": True,
        }
        try:
            resp = self.session.post(API_URL, json=param, timeout=REQUEST_TIMEOUT, verify=False)
            resp.encoding = "utf-8"
            return resp.text
        except Exception as e:
            logger.error(f"[{self.name}] 请求API失败: {e}")
            return None

    def parse_list(self, html):
        """解析 API 返回。content 字段只取前 500 字符（搜索引擎限制），详情要再访问"""
        if not html:
            return []
        try:
            data = json.loads(html)
        except json.JSONDecodeError:
            logger.warning(f"[{self.name}] 返回非JSON")
            return []
        result = data.get("result") or {}
        records = result.get("records", [])
        items = []
        for r in records:
            title = r.get("titlenew") or r.get("title") or ""
            title = re.sub(r"<[^>]+>", "", title).strip()
            if not title:
                continue
            linkurl = r.get("linkurl", "")
            url = (BASE_URL + linkurl) if linkurl and not linkurl.startswith("http") else linkurl
            items.append({
                "title": title,
                "url": url,
                "publish_date": r.get("infodate") or r.get("webdate"),
                "categorynum": r.get("categorynum"),
                "categoryname": r.get("categoryname"),
                "xiaquname": r.get("xiaquname"),
                "kaibiaotype": r.get("kaibiaotype"),
                "zhaobiaofangshi": r.get("zhaobiaofangshi"),
            })
        return items

    # ----------------------------- 详情页：实际获取完整内容 -----------------------------
    def fetch_detail(self, url):
        """访问详情页获取完整 HTML"""
        if not url:
            return None
        try:
            resp = self.session.get(url, timeout=REQUEST_TIMEOUT, verify=False)
            resp.encoding = "utf-8"
            return resp.text
        except Exception as e:
            logger.error(f"[{self.name}] 请求详情页失败: {url}, 错误: {e}")
            return None

    def parse_detail(self, html, url):
        """解析详情页：完整内容位于 div.text 区域，字段信息以"1.采购人信息 名称：xxx"形式存在"""
        if not html:
            return {"_records": []}
        soup = BeautifulSoup(html, "lxml")

        # 找完整内容：div.text
        text_div = soup.select_one("div.text")
        if not text_div:
            # 兼容其它结构
            for sel in ["div.article-content", "div.content-body", "div.content"]:
                if soup.select_one(sel):
                    text_div = soup.select_one(sel)
                    break
        if not text_div:
            return {"_records": []}

        # 包装后清理
        content_html = clean_content(text_div)

        return {"_records": [{
            "content": content_html,
        }]}

    # ----------------------------- 字段提取 -----------------------------
    @staticmethod
    def _classify_bid_type(text):
        if not text:
            return "其他类"
        for kw, cat in BID_TYPE_KEYWORDS.items():
            if kw in text:
                return cat
        return "其他类"

    def _extract_fields(self, text):
        """从 text 提取标准字段（兼容 div.text 段落格式）

        江西详情页通常是单行多段结构（一整段文本中包含1. 2. 3. 等数字分项），
        因此先用数字标号切分，再在每段内匹配字段。
        """
        result = {}
        if not text:
            return result
        # 清理 HTML 标签
        plain = re.sub(r"<[^>]+>", "", text)
        plain = re.sub(r"&nbsp;", " ", plain)
        # 把不间断空格 \xa0 转为普通空格
        plain = plain.replace("\xa0", " ")
        # 合并行内多余空白为单个空格
        plain = re.sub(r"[ \t\u3000]+", " ", plain)
        # 关键: 保留 \n，因为单行多段格式的所有换行已在 div.text 阶段丢失。
        # 但如果原文真有换行（如 div 段落），用换行切分更稳。

        # ===== 0. 先尝试 HTML 表格解析（中标候选人公示等表格格式） =====
        table_fields = self._parse_table_fields(text)
        for k, v in table_fields.items():
            if v and k not in result:
                result[k] = v

        # ===== 第一步: 用数字段标 "1. 2. 3." 切分 =====
        # 在 "1." 这样的段标前插入换行，让每段独立
        # 注意: 排除 "1.0" "2.0" 这种小数点，和 "1590000.00" 这种金额
        # 要求: 数字段标后是空白+中文/字母（避免金额小数点被误切）
        normalized = re.sub(r"(?<!\d)(\d{1,2})\.(?=\s*[\u4e00-\u9fa5A-Z])", r"\n\1.", plain)
        normalized = re.sub(r"\[(\d+)\](\d{1,2})\.", r"[\1]\n\2.", normalized)  # 处理 [10]2. → 换行

        # 处理 中文数字段标 "一、" "二、" 等前面紧跟句号/空白时, 插入换行
        # 例如: "递交 响应文件 。 一、项目基本情况" → "递交 响应文件 。 \n一、项目基本情况"
        normalized = re.sub(r"([。；\s])([一二三四五六七八九十]、)", r"\1\n\2", normalized)

        # 处理 电话+段标 连写 (如 0795-25451822.采购) - 拆分以避免吞并
        normalized = re.sub(r"([0-9\-]{7,15})(\d{1,2})\.(?=[\u4e00-\u9fa5A-Z])", r"\1\n\2.", normalized)

        # ===== 第二步: 在"地址""联系方式""电话""邮箱"前插入换行 =====
        # 只要前面是普通字符（不是英文单词/数字/中文/特殊符号）就切
        # 用 \S 当前方字符模式 (任何非空白)
        def split_kw(match):
            return "\n" + match.group(1)

        # 字段名前的字符: 中文字符 / ASCII字母 / 数字 / 标点(都算"前一个value")
        # 所以允许任何字符 + 关键词 切分
        normalized = re.sub(r"(地\s*址[：:])", split_kw, normalized)
        normalized = re.sub(r"(联\s*系\s*方\s*式[：:])", split_kw, normalized)
        normalized = re.sub(r"(联\s*系\s*电\s*话[：:])", split_kw, normalized)
        normalized = re.sub(r"(电\s*话[：:])", split_kw, normalized)
        normalized = re.sub(r"(邮\s*编[：:])", split_kw, normalized)
        normalized = re.sub(r"(邮\s*箱[：:])", split_kw, normalized)
        normalized = re.sub(r"(电\s*子\s*函\s*件[：:])", split_kw, normalized)
        normalized = re.sub(r"(电\s*子\s*邮\s*箱[：:])", split_kw, normalized)
        normalized = re.sub(r"(项\s*目\s*联\s*系\s*人[：:])", split_kw, normalized)
        normalized = re.sub(r"(项\s*目\s*联\s*系\s*电\s*话[：:])", split_kw, normalized)
        normalized = re.sub(r"(供\s*应\s*商\s*联\s*系\s*人[：:])", split_kw, normalized)
        normalized = re.sub(r"(供\s*应\s*商\s*联\s*系\s*电\s*话[：:])", split_kw, normalized)
        normalized = re.sub(r"(供\s*应\s*商\s*地\s*址[：:])", split_kw, normalized)
        normalized = re.sub(r"(开\s*标\s*时\s*间[：:])", split_kw, normalized)
        normalized = re.sub(r"(磋\s*商\s*时\s*间[：:])", split_kw, normalized)
        normalized = re.sub(r"(截\s*止\s*时\s*间[：:])", split_kw, normalized)
        normalized = re.sub(r"(投\s*标\s*截\s*止\s*时\s*间[：:])", split_kw, normalized)
        normalized = re.sub(r"(响\s*应\s*文\s*件\s*提\s*交\s*截\s*止\s*时\s*间[：:])", split_kw, normalized)

        # 切分:得到每段
        segments = [s.strip() for s in normalized.split("\n") if s.strip()]

        def find_in_segments(key_pattern):
            """在每段内找 key:value"""
            # 通用 stop words: 截断到下一个常见字段名（应对无\n\s{2,}的情况）
            stop = (r"\s{2,}|\s*项目名称\s*[：:]\s*|\s*项目编号\s*[：:]\s*|\s*预算金额\s*[：:]\s*|"
                    r"\s*最高限价.*?[：:]\s*|\s*采购需求\s*[：:]\s*|\s*合同履行期限\s*[：:]\s*|"
                    r"\s*采购方式\s*[：:]\s*|\s*联系人\s*[：:]\s*|\s*联系方式\s*[：:]\s*|"
                    r"\s*电话\s*[：:]\s*|\s*地址\s*[：:]\s*|\s*邮箱\s*[：:]\s*|\s*名称\s*[：:]\s*|"
                    r"\s*保证金\s*[：:]\s*|\s*数量\s*[：:]\s*|\s*单位\s*[：:]\s*|"
                    r"\s*本项目.*?[：:]\s*|\s*是否.*?[：:]\s*|"
                    r"[一二三四五六七八九十]、|\d+\.\s*[\u4e00-\u9fa5]")
            for seg in segments:
                m = re.search(key_pattern + r"[：:]\s*(.{1,200}?)(?=" + stop + r"|$)", seg)
                if m:
                    val = m.group(1).strip()
                    val = re.split(
                        r"\s{2,}|\d+\.\s*[^\d]+|[一二三四五六七八九十]、|"
                        r"项目名称|项目编号|预算金额|最高限价|采购需求|合同履行期限|"
                        r"采购方式|联系人|联系方式|电话|地址|邮箱|名称|保证金|数量|单位",
                        val
                    )[0].strip()
                    if val and len(val) >= 2:
                        return val
            return None

        # 项目编号
        v = find_in_segments(r"项目编号")
        if v: result["project_number"] = v[:100]
        # 预算金额
        v = find_in_segments(r"预算金额")
        if v: result["budget"] = v[:200]
        # 最高限价 - 支持 "最高限价：xxx" 和 "最高限价（如有）：xxx" 两种格式
        m = re.search(r"最高限价\s*[（(]?[^）)]*[）)]?\s*[：:]\s*(\d[\d,.]*)\s*元?", plain)
        if m:
            result["max_price"] = m.group(1).strip()[:200]
        # 兜底: 公告中没有"预算金额："字段时, 用最高限价作为预算金额
        if (not result.get("budget") or result.get("budget") == "-") and result.get("max_price"):
            result["budget"] = (result["max_price"] + "元")[:200]

        # 招标人/采购人 名称（在"采购人信息名称："）
        # 1. 优先在每段中匹配"采购人信息"段
        buyer_idx = -1
        for i, seg in enumerate(segments):
            # 排除正文里偶然包含"采购人"的情况, 只在以下情形进入:
            #   a) 段内含 "采购人信息" 或 "采购人 信息"
            #   b) 段首是数字+点+采购人 开头
            is_label_seg = (
                "采购人信息" in seg or "采购人 信息" in seg or
                re.match(r"^[\d]+\.\s*采购人", seg.strip()) or
                re.match(r"^采购人\s*名\s*称[：:]", seg.strip())
            )
            if is_label_seg:
                m = re.search(r"采购人(?:\s*信息)?\s*名\s*称[：:]\s*(.{2,200}?)$", seg)
                if m:
                    # 强制从第一个 "地址" / "联系方式" / "电话" 等关键词处切分
                    raw = m.group(1).strip()
                    # 1) 用 数字段标(2. 3.) + 关键词(地址/联系方式/电话/邮箱/邮编) 切分
                    parts = re.split(
                        r"(?:^|\s|\d{8,})(?:\d{1,2}\.\s|\d+\.|地\s*址|联\s*系\s*方\s*式|联\s*系\s*电\s*话|项\s*目\s*联\s*系\s*人|电\s*话|邮\s*编|邮\s*箱|项\s*目\s*名\s*称)(?:[：:]|$)",
                        raw, maxsplit=1
                    )
                    name = parts[0].strip()
                    # 截止到下一个数字段标(2. 3. 等)或关键词
                    name = re.split(r"\d+\.\s|代理机构|监督|采购代理机构|采购人\s+2", name)[0].strip()
                    if name:
                        result["buyer"] = name[:200]
                        buyer_idx = i
                # 兼容新格式: "1.采购人信息" 后面是 "名称：xxx"（无冒号连接 label）
                if buyer_idx < 0 and re.match(r"^[\d]+\.\s*采购人\s*信息\s*$", seg.strip()):
                    buyer_idx = i  # 占位, 后面在 buyer_idx+1+ 扫描
                if buyer_idx >= 0:
                    break  # 成功才退出
        # 备选: 用"采购人 名称：xxx"或"采购人：xxx"
        if "buyer" not in result:
            for i, seg in enumerate(segments):
                if re.search(r"采购人\s*名\s*称[：:]", seg):
                    m = re.search(r"采购人\s*名\s*称[：:]\s*(.{2,200}?)(?:\s{2,}|$)", seg)
                    if m:
                        result["buyer"] = m.group(1).strip()[:200]
                        buyer_idx = i
                    break

        # 采购人地址/联系方式/名称：在 buyer_idx 之后（或 -1 即全段）查找
        # 字段被切到独立段(如"地 址：xxx"),需要跨段扫描直到下一节
        scan_start = buyer_idx + 1 if buyer_idx >= 0 else 0
        scan_end = min(scan_start + 8, len(segments))
        for j in range(scan_start, scan_end):
            seg = segments[j]
            if "采购代理" in seg or "项目监管" in seg:
                break
            # 下一节 "1.项目联系" "2.项目联系" 等停止
            if buyer_idx >= 0 and j > buyer_idx and re.match(r"^[\d]+\.\s*项目联系", seg.strip()):
                break
            # 在新格式中, buyer 段只是 label, 名称在后续段
            if "buyer" not in result:
                m = re.match(r"^名\s*称[：:]\s*(.+?)(?:\s{2,}|$)", seg)
                if m:
                    v = m.group(1).strip()
                    if v and len(v) >= 2 and v not in ("/", "-"):
                        result["buyer"] = v[:200]
            if "buyer_address" not in result:
                m = re.match(r"^地\s*址[：:]\s*(.+?)(?:\s{2,}|$)", seg)
                if m:
                    v = m.group(1).strip()
                    if v: result["buyer_address"] = v[:200]
            if "buyer_contact" not in result:
                m = re.match(r"^联\s*系\s*方\s*式[：:]\s*(.+?)(?:\s{2,}|$)", seg)
                if m:
                    v = m.group(1).strip()
                    if v: result["buyer_contact"] = v[:200]
        # 兜底: 在 buyer 段本身找
        if (buyer_idx >= 0 and ("buyer_address" not in result or "buyer_contact" not in result)):
            seg = segments[buyer_idx]
            if "buyer_address" not in result:
                m2 = re.search(r"采购人(?:\s*信息)?\s*地\s*址[：:]\s*(.{2,200}?)(?:\s{2,}|$)", seg)
                if m2:
                    v = m2.group(1).strip()
                    v = re.split(r"\d+\.\s|项目联系人|代理机构|监督|联\s*系\s*方\s*式|联\s*系\s*电\s*话|电\s*话|邮\s*编|邮\s*箱", v)[0].strip()
                    if v: result["buyer_address"] = v[:200]
            if "buyer_contact" not in result:
                m3 = re.search(r"采购人(?:\s*信息)?\s*联\s*系\s*方\s*式[：:]\s*(.{2,200}?)(?:\s{2,}|$)", seg)
                if m3:
                    v = m3.group(1).strip()
                    v = re.split(r"\d+\.\s|项目联系人|代理机构|监督|联\s*系\s*电\s*话|电\s*话|邮\s*编|邮\s*箱", v)[0].strip()
                    if v: result["buyer_contact"] = v[:200]

        # 代理机构（采购代理机构 / 招标代理机构）
        agent_idx = -1
        for i, seg in enumerate(segments):
            # 排除正文里偶然包含"采购代理机构"/"招标代理机构"的情况, 只在以下情形进入:
            is_label_seg = (
                "采购代理机构信息" in seg or "招标代理机构信息" in seg or
                re.match(r"^[\d]+\.\s*(?:采购|招标)代理机构\s*信息", seg.strip()) or
                re.match(r"^(?:采购|招标)代理机构\s*名\s*称[：:]", seg.strip())
            )
            if is_label_seg:
                m = re.search(r"(?:采购|招标)代理机构(?:\s*信息)?\s*名\s*称[：:]\s*(.{2,200}?)$", seg)
                if m:
                    raw = m.group(1).strip()
                    parts = re.split(
                        r"(?:^|\s|\d{8,})(?:\d{1,2}\.\s|\d+\.|地\s*址|联\s*系\s*方\s*式|联\s*系\s*电\s*话|电\s*话|邮\s*编|邮\s*箱)(?:[：:]|$)",
                        raw, maxsplit=1
                    )
                    name = parts[0].strip()
                    name = re.split(r"\d+\.\s|项目联系人|监督", name)[0].strip()
                    if name:
                        result["agent"] = name[:200]
                        agent_idx = i
                # 兼容新格式: "2.采购代理机构信息" 后是 "名称：xxx"
                if agent_idx < 0 and re.match(r"^[\d]+\.\s*(?:采购|招标)代理机构\s*信息\s*$", seg.strip()):
                    agent_idx = i  # 占位
                if agent_idx >= 0:
                    break  # 成功才退出

        # 代理地址/联系方式：在 agent_idx 之后段中查找
        # 同时扫描到"3.项目联系方式"段(若存在)以提取电话作为代理联系
        if agent_idx >= 0:
            contact_parts = []
            for j in range(agent_idx + 1, min(agent_idx + 12, len(segments))):
                seg = segments[j]
                # 遇到 "采购人" / "项目监管" / 数字段标 停止
                if j > agent_idx and ("采购人" in seg and "信息" in seg and re.match(r"^[\d]+\.", seg.strip())):
                    break
                if "项目监管" in seg:
                    break
                # 下一节 "1.采购人" 停止
                if re.match(r"^[\d]+\.\s*采购人", seg.strip()) and j > agent_idx:
                    break
                # 名称 (新格式, label 段后是 "名称：xxx")
                if "agent" not in result:
                    m = re.match(r"^名\s*称[：:]\s*(.+?)(?:\s{2,}|$)", seg)
                    if m:
                        v = m.group(1).strip()
                        if v and len(v) >= 2 and v not in ("/", "-"):
                            result["agent"] = v[:200]
                if "agent_address" not in result:
                    m = re.match(r"^地\s*址[：:]\s*(.+?)(?:\s{2,}|$)", seg)
                    if m:
                        v = m.group(1).strip()
                        if v: result["agent_address"] = v[:200]
                # 联系方式段: 项目联系人 / 电话 / 电子函件 / 邮箱
                m = re.match(r"^项\s*目\s*联\s*系\s*人[：:]\s*(.+?)(?:\s{2,}|$)", seg)
                if m:
                    contact_parts.append(f"项目联系人:{m.group(1).strip()}")
                    continue
                m = re.match(r"^电\s*话[：:]\s*(.+?)(?:\s{2,}|$)", seg)
                if m:
                    contact_parts.append(f"电话:{m.group(1).strip()}")
                    continue
                m = re.match(r"^(?:电\s*子\s*函\s*件|电\s*子\s*邮\s*箱|邮\s*箱)[：:]\s*(.+?)(?:\s{2,}|$)", seg)
                if m:
                    contact_parts.append(f"邮箱:{m.group(1).strip()}")
                    continue
                m = re.match(r"^联\s*系\s*方\s*式[：:]\s*(.+?)(?:\s{2,}|$)", seg)
                if m:
                    contact_parts.append(f"联系方式:{m.group(1).strip()}")
                    continue
            if contact_parts:
                result["agent_contact"] = " ".join(contact_parts)[:300]
            # 兜底: 在 agent 段本身找
            if "agent_address" not in result or "agent_contact" not in result:
                seg = segments[agent_idx]
                if "agent_address" not in result:
                    m2 = re.search(r"(?:采购|招标)代理机构(?:\s*信息)?\s*地\s*址[：:]\s*(.{2,200}?)(?:\s{2,}|$)", seg)
                    if m2:
                        v = m2.group(1).strip()
                        v = re.split(r"\d+\.\s|项目联系人|监督|联\s*系\s*方\s*式|联\s*系\s*电\s*话|电\s*话|邮\s*编|邮\s*箱", v)[0].strip()
                        if v: result["agent_address"] = v[:200]
                if "agent_contact" not in result:
                    m3 = re.search(r"(?:采购|招标)代理机构(?:\s*信息)?\s*联\s*系\s*方\s*式[：:]\s*(.{2,200}?)(?:\s{2,}|$)", seg)
                    if m3:
                        v = m3.group(1).strip()
                        v = re.split(r"\d+\.\s|项目联系人|监督|联\s*系\s*电\s*话|电\s*话|邮\s*编|邮\s*箱", v)[0].strip()
                        if v: result["agent_contact"] = v[:200]

        # 项目联系人
        m = re.search(r"项目联系人[：:]\s*(.{2,30}?)(?:\s{2,}|电话|地址|$)", plain)
        if m: result["project_contact"] = m.group(1).strip()[:100]
        # 电话
        m = re.search(r"(?<![A-Za-z\d])电\s*话[：:]\s*([0-9\-\s]{7,30})", plain)
        if m: result["phone"] = m.group(1).strip()[:100]
        # 截止时间 - 支持多种格式
        m = re.search(r"(?:响应文件(?:提交)?截止时间|提交响应文件截止时间|投标截止时间)[：:]\s*([0-9\-:\s年月日时分点]{8,40})", plain)
        if not m:
            # 新格式: "四、提交投标文件截止时间、开标时间和地点" 后是 "2026年07月06日 09点30分"
            m = re.search(r"提交投标文件截止时间[、，]开标时间和地点\s*([0-9\-:\s年月日时分点]{8,40})", plain)
        if not m:
            # 更通用: 在 "四、" 后紧跟日期, 允许日期数字间空格(2026 年 6 月 23 日)
            m = re.search(r"[四五六七八九十]、[、\s]*提交(?:\s*响应\s*文件)?\s*截止时间[、，\s\S]{0,30}?([12]\d{3}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*\d{1,2}\s*点\s*\d{1,2}\s*分?)", plain)
        if not m:
            # 兜底: 找所有 2026年X月X日 HH点MM分 模式(必须在"四、提交响应文件..."段附近)
            m = re.search(r"提交\s*响应\s*文件\s*截止时间.{0,100}?([12]\d{3}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日)", plain)
        if m: result["deadline"] = m.group(1).strip()[:50]

        # 开标/磋商时间 - 支持 "开标时间 X"（无冒号）和 "开标时间：X" 两种格式
        m = re.search(r"(?:开标时间|磋商时间|开启时间|谈判时间)[：:\s]+([0-9\-:\s年月日时分点]{4,40})", plain)
        if not m:
            # 新格式: 截止时间和开标时间共用同一日期
            m = re.search(r"提交投标文件截止时间[、，]开标时间和地点\s*([0-9\-:\s年月日时分点]{8,40})", plain)
        if not m:
            # 通用: "四、提交响应文件截止时间、磋商时间和地点" 后面日期
            m = re.search(r"[四五六七八九十]、[、\s]*提交(?:\s*响应\s*文件)?\s*截止时间[、，\s\S]{0,30}?([12]\d{3}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*\d{1,2}\s*点\s*\d{1,2}\s*分?)", plain)
        if m and "open_bid_time" not in result: result["open_bid_time"] = m.group(1).strip()[:50]
        # 招标方式 (zhaobiaofangshi: C 公开招标, etc.)
        zbfsmap = {"A": "公开招标", "B": "邀请招标", "C": "竞争性磋商", "D": "竞争性谈判",
                   "E": "询价", "F": "单一来源", "G": "其他"}
        # 中标金额 (在 中标信息段内)
        # 支持: 中标金额 / 中标（成交）金额 / 成交金额 / 成交（中标）金额
        m = re.search(
            r"(?:中\s*标|成\s*交)[^：:]{0,15}?金\s*额\s*[：:]\s*([0-9.,元万\s]{1,30})",
            plain,
        )
        if m:
            amt = m.group(1).strip()
            # 截断到下一个段标处
            amt = re.split(r"九、|一、|二、|三、|四、|五、|六、|七、|八、|\d+\.\s", amt, maxsplit=1)[0].strip()
            if amt: result["win_amount"] = amt[:200]
        # 中标/成交 供应商/单位名称
        m = re.search(
            r"(?:中标|成交)(?:（成交）|（中标）|（成交）|供\s*应\s*商|（候选人）|（人）)?\s*信息[\s\S]{0,40}?供\s*应\s*商\s*名\s*称[：:]\s*([^\n]{1,100})",
            plain,
        )
        if m:
            name = m.group(1).strip()
            # 去掉后续字段
            for stop in ("供应商联系人", "供应商联系电话", "供应商地址", "代理机构", "采购人信息", "采购代理机构信息", "凡对本次", "七、", "8、", "9、", "项目编号", "评审"):
                if stop in name:
                    name = name.split(stop)[0].strip()
            result["winner"] = name[:300]
        else:
            # 备选: 直接匹配"供应商名称：xxx"
            m = re.search(r"供\s*应\s*商\s*名\s*称[：:]\s*([^\n]{1,100})", plain)
            if m:
                name = m.group(1).strip()
                for stop in ("供应商联系人", "供应商联系电话", "供应商地址", "代理机构", "采购人信息"):
                    if stop in name:
                        name = name.split(stop)[0].strip()
                result["winner"] = name[:300]
            else:
                # 备选: 中标人/中标单位
                m = re.search(
                    r"(?:中标人|中标单位|成交人|成交单位|中标供应商)\s*名称[：:]\s*([^\n]{1,100})",
                    plain,
                )
                if m:
                    name = m.group(1).strip()
                    for stop in ("地址", "联系方式", "联系人"):
                        if stop in name:
                            name = name.split(stop)[0].strip()
                    result["winner"] = name[:300]

        # 中标人联系方式 (供应商联系电话 / 中标单位联系方式)
        m = re.search(
            r"供\s*应\s*商\s*联\s*系\s*电\s*话[：:]\s*([0-9\-\s\+\(\)]{7,30})",
            plain,
        )
        if not m:
            m = re.search(
                r"(?:中标人|成交供应商|中标供应商)\s*联\s*系\s*电\s*话[：:]\s*([0-9\-\s\+\(\)]{7,30})",
                plain,
            )
        if not m:
            m = re.search(
                r"供\s*应\s*商\s*联\s*系\s*方\s*式[：:]\s*([0-9\-\s\+\(\)]{7,30})",
                plain,
            )
        if m:
            contact = m.group(1).strip()
            result["winner_contact"] = contact[:200]
        return result

    # ----------------------------- 表格解析 -----------------------------
    def _parse_table_fields(self, html):
        """解析 HTML 表格（如中标候选人公示格式），返回 key-value 字典

        处理两种表格行结构：
        - [label, value]：2列
        - [label1, value1, label2, value2]：4列（左右各一对）
        - [label1, value1, label2, value2, label3, value3]：6列
        """
        result = {}
        if not html or "<table" not in html:
            return result
        try:
            from bs4 import BeautifulSoup
        except ImportError:
            return result
        try:
            soup = BeautifulSoup(html, "lxml")
        except Exception:
            return result
        # 找最外层 text 容器
        text_div = soup.select_one("div.text") or soup
        tables = text_div.find_all("table") if hasattr(text_div, "find_all") else []
        if not tables:
            return result

        # label -> value 映射（只取第一次出现的 value, 避免重复候选单位）
        kvs = {}
        first_seen = set()
        for tbl in tables:
            for tr in tbl.find_all("tr"):
                tds = tr.find_all("td")
                cells = [td.get_text(" ", strip=True).replace("\xa0", " ").strip() for td in tds]
                cells = [c for c in cells if c != ""]
                if len(cells) < 2:
                    continue
                for i in range(0, len(cells) - 1, 2):
                    label = cells[i]
                    value = cells[i + 1]
                    if not value or value in ("/", "-", " "):
                        continue
                    if label not in first_seen:
                        kvs[label] = value
                        first_seen.add(label)

        if not kvs:
            return result

        # ===== 字段映射 =====
        # 招标人 -> 采购人
        if "buyer" not in result:
            v = kvs.get("招标人")
            if v: result["buyer"] = v[:200]
        # 中标候选人1单位名称 -> 中标人（取第一候选人）
        if "winner" not in result:
            for k in ("中标候选人1单位名称", "中标候选人排序", "中标人名称"):
                v = kvs.get(k)
                if v:
                    result["winner"] = v[:300]
                    break
        # 投标报价 (第一处 = 中标候选人1) -> 中标金额
        if "win_amount" not in result:
            for k, v in kvs.items():
                if k == "投标报价":
                    result["win_amount"] = v[:200]
                    break
        # 招标人联系人及电话 - 格式: "崇仁县城市管理局 13807949451"
        if "buyer_contact" not in result:
            v = kvs.get("招标人联系人及电话")
            if v:
                phone_m = re.search(r"(\d{7,15})", v)
                if phone_m:
                    result["buyer_contact"] = phone_m.group(1)[:200]
        # 招标代理机构联系人及电话 - 格式: "江西方正招标代理有限公司 15279415006"
        if "agent_contact" not in result or "agent" not in result:
            v = kvs.get("招标代理机构联系人及电话")
            if v:
                m2 = re.match(r"^(\S+?)\s+(\d{7,15})", v)
                if m2:
                    if "agent" not in result:
                        result["agent"] = m2.group(1)[:200]
                    result["agent_contact"] = m2.group(2)[:200]
                else:
                    phone_m = re.search(r"(\d{7,15})", v)
                    if phone_m:
                        result["agent_contact"] = phone_m.group(1)[:200]
        # 监管部门联系方式
        if "supervisor" not in result:
            v = kvs.get("监管部门联系方式")
            if v:
                m2 = re.match(r"^(\S+?)\s+(\S+)", v)
                if m2:
                    result["supervisor"] = m2.group(1)[:200]
                else:
                    result["supervisor"] = v[:200]
        # 最高投标限价
        if "max_price" not in result:
            v = kvs.get("最高投标限价")
            if v and v != "元":
                result["max_price"] = v[:200]
        # 开标时间
        if "open_bid_time" not in result:
            v = kvs.get("开标时间")
            if v: result["open_bid_time"] = v[:50]
        # 工程类别 -> industry
        if "industry" not in result:
            v = kvs.get("工程类别")
            if v: result["industry"] = v[:100]
        # 项目编号
        if "project_number" not in result:
            for k in ("项目编号", "工程编号", "招标编号"):
                v = kvs.get(k)
                if v: result["project_number"] = v[:100]; break
        # 预算金额
        if "budget" not in result:
            v = kvs.get("预算金额")
            if v and v != "元":
                result["budget"] = v[:200]
        return result

    def _map_bidding_method(self, zhaobiaofangshi):
        if not zhaobiaofangshi:
            return None
        m = {"A": "公开招标", "B": "邀请招标", "C": "竞争性磋商", "D": "竞争性谈判",
             "E": "询价", "F": "单一来源"}
        return m.get(zhaobiaofangshi, "其他")

    # ----------------------------- 运行入口 -----------------------------
    def run(self, max_pages=1, sub_codes=None, start_date="2026-01-01",
            end_date="2026-12-31", **kwargs):
        """
        Args:
            max_pages: 每个分类最多爬取多少页（每页 10 条）
            sub_codes: 子分类代码列表 ['jygg'] / ['cjgs'] / ['jygg','cjgs']
            start_date / end_date: 采集日期范围 (yyyy-MM-dd)
        """
        if sub_codes is None:
            sub_codes = ["jygg", "cjgs"]
        self.target_sub_codes = sub_codes

        logger.info(
            f"[{self.name}] 开始采集, 子分类={sub_codes}, 日期={start_date}~{end_date}, 最大页数={max_pages}"
        )
        total_saved = 0
        for sub_code in sub_codes:
            if self._should_stop():
                break
            cfg = SUBCATEGORY_MAP[sub_code]
            logger.info(f"[{self.name}] [{cfg['name']}] 开始采集...")
            for page in range(1, max_pages + 1):
                if self._should_stop():
                    break
                logger.info(f"[{self.name}] [{cfg['name']}] 第 {page} 页...")
                html = self.fetch_list(
                    page=page, sub_code=sub_code,
                    start_date=start_date, end_date=end_date
                )
                if not html:
                    logger.warning(f"[{self.name}] [{cfg['name']}] 第 {page} 页获取失败")
                    continue
                items = self.parse_list(html)
                if not items:
                    logger.info(f"[{self.name}] [{cfg['name']}] 第 {page} 页无数据, 停止该子分类")
                    break

                for item in items:
                    if self._should_stop():
                        break
                    try:
                        url = item.get("url", "")
                        # 访问详情页拿完整内容
                        detail_html = self.fetch_detail(url) if url else None
                        if not detail_html:
                            logger.warning(f"[{self.name}] 详情页获取失败: {url}")
                            continue
                        detail = self.parse_detail(detail_html, url)
                        records = detail.get("_records", [])
                        if not records:
                            continue
                        for record in records:
                            record = self._build_record(item, record.get("content", ""), cfg)
                            record["publish_date"] = self._parse_date(item.get("publish_date"))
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

    def _build_record(self, item, detail_content_html, cfg):
        """根据列表项 + 详情页完整内容构建入库记录"""
        title = item.get("title", "")
        content_html = detail_content_html or ""

        # 提取纯文本用于字段提取（不调用 clean_content，保留原文以便表格/标签解析）
        plain_for_extract = re.sub(r"<[^>]+>", " ", content_html)
        plain_for_extract = plain_for_extract.replace("\xa0", " ").replace("&nbsp;", " ")
        plain_for_extract = re.sub(r"\s+", " ", plain_for_extract).strip()

        record = {
            "title": title,
            "url": item.get("url") or "",
            "source": self.SOURCE,
            "bid_type": cfg["bid_type"],
            "notice_nature": cfg["notice_nature"],
            "content": content_html,
            "province": "江西省",
            "city": item.get("xiaquname"),
            "kaibiaotype": item.get("kaibiaotype"),
            "area": item.get("xiaquname"),
            "bidding_method": self._map_bidding_method(item.get("zhaobiaofangshi")),
        }
        # 提取结构化字段
        record.update(self._extract_fields(content_html))
        # bid_type 重分类
        record["bid_type"] = self._classify_bid_type(plain_for_extract) or cfg["bid_type"]
        return record

    @staticmethod
    def _parse_date(date_str):
        if not date_str:
            return None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d"):
            try:
                return datetime.strptime(str(date_str).strip(), fmt)
            except ValueError:
                continue
        return None
