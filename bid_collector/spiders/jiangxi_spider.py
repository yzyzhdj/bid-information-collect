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

# 招标计划 的 categorynum 列表 (实测 002001006 = 招标计划)
ZBJH_CATEGORYNUMS = [
    "002001006",
]

SUBCATEGORY_MAP = {
    "jygg": {
        "nums": JYGG_CATEGORYNUMS,
        "name": "交易公告",          # 保留 (向后兼容, 详见 bid_type)
        "bid_type": "招标公告",      # 显式标准 bid_type (避免被 normalize_bid_type 收敛为 "其他公告")
        "category": "工程类",
        "notice_nature": "招标公告",
        "bid_phase": "招标",         # 显式业务阶段 (避免从 "其他公告" 反推错为 "中标")
    },
    "cjgs": {
        "nums": CJGS_CATEGORYNUMS,
        "name": "成交公示",
        "bid_type": "候选人公示",    # 成交公示通常是中标候选人公示
        "category": "工程类",
        "notice_nature": "中标公示",
        "bid_phase": "中标",
    },
    "zbjh": {
        "nums": ZBJH_CATEGORYNUMS,
        "name": "招标计划",
        "bid_type": "招标预告",
        "category": "工程类",
        "notice_nature": "招标预告",
        "bid_phase": "招标",
    },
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
        self.target_sub_codes = ["jygg", "cjgs", "zbjh"]

    # ----------------------------- 列表/详情同源 API -----------------------------
    def fetch_list(self, page=1, **kwargs):
        """通过 POST API 获取数据（每页 10 条）"""
        sub_code = kwargs.get("sub_code", "jygg")
        page_size = kwargs.get("page_size", 10)
        # 关键修复: start_date/end_date 为 None/空时不要传 time 字段
        # (API 在 startTime/endTime 为空字符串时返回 0 条, time=[] 则不限日期)
        start_date = kwargs.get("start_date") or None
        end_date = kwargs.get("end_date") or None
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
            "time": [
                {
                    "fieldName": "webdate",
                    "startTime": f"{start_date} 00:00:00",
                    "endTime": f"{end_date} 23:59:59"
                }
            ] if (start_date and end_date) else [],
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
            # 走 self.request() 自动应用代理 + 完整 headers + 限流重试
            return self.request(API_URL, method="POST", json=param, verify=False, encoding="utf-8")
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
        # 走 self.request() 自动应用代理 + 完整 headers + 限流重试
        return self.request(url, verify=False, encoding="utf-8")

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

        # 附件提取必须在 clean_content 之前, 因为 clean_content 会删除 onclick 属性
        # (江西附件用 onclick="ztbfjyz('/XZEWB-FRONT/.../downloadztbattach?...')" 模式)
        attachments = self._extract_attachments(soup, url)

        # 包装后清理
        content_html = clean_content(text_div)

        return {"_records": [{
            "content": content_html,
            "attachments": attachments,
        }]}

    def _extract_attachments(self, soup, page_url):
        """提取附件链接.

        江西详情页附件常见形式:
        1. <a href="/xxx/xxx.pdf">  相对路径
        2. <a href="http://...xxx.pdf">  绝对路径
        3. <a href="//cdn.xxx.com/xxx.pdf">  协议相对
        4. <a href="javascript:void(0);" onclick="ztbfjyz('/XZEWB-FRONT/.../downloadztbattach?attachGuid=...', '1', '1')" title="xxx.pdf">
           真实下载 URL 在 onclick 的 ztbfjyz() 第一个参数中
        """
        attachments = []
        seen = set()
        from urllib.parse import urljoin, unquote
        base_dir = page_url.rsplit("/", 1)[0] + "/" if page_url else None

        ext_re = re.compile(
            r"\.(?:pdf|docx?|xlsx?|zip|rar|7z|tar|gz|pptx?|wps|et|dps)(?:\?|$|#)",
            re.I,
        )
        # 匹配 onclick="ztbfjyz('/path/to/download?...', ...)" 中的 URL
        onclick_re = re.compile(r"ztbfjyz\(\s*['\"]([^'\"]+)['\"]")

        for a in soup.find_all("a"):
            href = a.get("href", "").strip()
            text = a.get_text(strip=True)
            title = a.get("title", "").strip()
            name = title or text

            # 方式1: 直接 href 中的文件链接
            if href and not href.startswith("#") and not href.startswith("javascript:"):
                if not ext_re.search(href):
                    continue
                if href.startswith("//"):
                    full_url = "https:" + href
                elif href.startswith("http"):
                    full_url = href
                elif href.startswith("/"):
                    full_url = BASE_URL + href
                elif base_dir:
                    full_url = urljoin(base_dir, href)
                else:
                    full_url = BASE_URL + "/" + href
            # 方式2: onclick="ztbfjyz('/path...', ...)" 中的下载链接
            elif name and ext_re.search(name):
                onclick = a.get("onclick", "")
                m = onclick_re.search(onclick)
                if not m:
                    continue
                path = m.group(1)
                if path.startswith("http"):
                    full_url = path
                elif path.startswith("/"):
                    full_url = BASE_URL + path
                else:
                    full_url = BASE_URL + "/" + path
            else:
                continue

            if full_url in seen:
                continue
            seen.add(full_url)

            if not name:
                name = unquote(full_url.split("/")[-1].split("?")[0]) or "附件"
            attachments.append({"url": full_url, "name": name[:200]})

        return attachments

    # ----------------------------- 字段提取 -----------------------------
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

        # ===== 第三步: 合并 "1." 单独成段 + 下一段  =====
        # 当 HTML 中 1. 标号独占一段(如 <p>1.</p><p>招标人信息</p>),
        # get_text 切出 "1." 和 "招标人信息" 两段, 需合并为 "1.招标人信息" 以匹配 label 段标
        merged = []
        i = 0
        while i < len(segments):
            seg = segments[i]
            # 纯数字+点: "1." "2." "10." 等
            if re.match(r"^\d{1,2}\.?\s*$", seg) and i + 1 < len(segments):
                seg = seg + segments[i + 1]
                i += 2
            else:
                i += 1
            merged.append(seg.strip())
        segments = [s for s in merged if s]

        # ===== 第四步: 合并"地址/电话"延续段  =====
        # 当 <p>地址：xxx</p><p>2</p><p>号楼</p><p>12</p><p>层</p> 形式的地址被切到多段,
        # 把后续短段(纯数字+号层街室楼等)拼到前一段
        # 规则: 上一段以 "地址[：:]" / "联系电话[：:]" / "电话[：:]" / "联系人[：:]" 结尾, 后面连续短段(<=10字 + 无冒号)
        continuation_keys = (
            "地址", "联系电话", "电话", "联系人", "邮箱", "邮政编码"
        )
        merged2 = []
        i = 0
        # 短段黑名单: 单独成段时不是地址延续 (应保持独立)
        CONTINUATION_DENY = {
            "联系", "邮箱", "项目", "采购人", "招标人", "监督", "项目编号",
            "邮政编码", "联系人", "代理", "监督单位", "项目联系方式",
            "招标方式", "采购方式", "总预算", "最高限价", "联系电话", "电话",
        }
        while i < len(segments):
            seg = segments[i]
            # 检查是否以 "key[：:]" 开头 (含联系方式字段)
            is_field_start = False
            for k in continuation_keys:
                if re.match(rf"^{re.escape(k)}\s*[：:]", seg):
                    is_field_start = True
                    break
            if is_field_start:
                # 拼接到下一段(若是短段)
                j = i + 1
                while j < len(segments):
                    nxt = segments[j]
                    # 停止条件: 下一段是数字段标/含冒号的字段段
                    if re.match(r"^\d{1,2}\.\s*", nxt) or "：" in nxt or ":" in nxt:
                        break
                    # 停止条件: 下一段太长(>15字)且不是数字
                    if len(nxt) > 15 and not re.match(r"^[\d\s一二三四五六七八九十]+$", nxt):
                        break
                    # 停止条件: 短段黑名单 (联系, 监督 等)
                    if nxt.strip() in CONTINUATION_DENY:
                        break
                    seg = seg + nxt
                    j += 1
                merged2.append(seg)
                i = j
            else:
                merged2.append(seg)
                i += 1
        segments = merged2

        def find_in_segments(key_pattern):
            """在每段内找 key:value"""
            # 通用 stop words: 截断到下一个常见字段名（应对无\n\s{2,}的情况）
            # 关键: 加入中文/英文右括号截断, 防止 "项目编号：XXX）的后续说明" 过度提取
            stop = (r"\s{2,}|\s*项目名称\s*[：:]\s*|\s*项目编号\s*[：:]\s*|\s*预算金额\s*[：:]\s*|"
                    r"\s*最高限价.*?[：:]\s*|\s*采购需求\s*[：:]\s*|\s*合同履行期限\s*[：:]\s*|"
                    r"\s*采购方式\s*[：:]\s*|\s*联系人\s*[：:]\s*|\s*联系方式\s*[：:]\s*|"
                    r"\s*电话\s*[：:]\s*|\s*地址\s*[：:]\s*|\s*邮箱\s*[：:]\s*|\s*名称\s*[：:]\s*|"
                    r"\s*保证金\s*[：:]\s*|\s*数量\s*[：:]\s*|\s*单位\s*[：:]\s*|"
                    r"\s*本项目.*?[：:]\s*|\s*是否.*?[：:]\s*|"
                    r"[)）]|\d+\.\s*[\u4e00-\u9fa5]|\d+\.\s+\d")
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
                    # 清理尾部 \n 及其后跟随的非时间字符 (如 "2026年6月30日10点00分\n5")
                    val = re.sub(r"\s*[\r\n]+\s*\S*$", "", val)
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
        # 1. 优先在每段中匹配"采购人信息"段 / "招标人信息"段
        buyer_idx = -1
        for i, seg in enumerate(segments):
            # 排除正文里偶然包含"采购人"的情况, 只在以下情形进入:
            #   a) 段内含 "采购人信息"/"招标人信息" 或 "采购人 信息"/"招标人 信息"
            #   b) 段首是数字+点+采购人/招标人 开头
            #   c) 段首是 "采购人"/"招标人" + 冒号
            is_label_seg = (
                "采购人信息" in seg or "采购人 信息" in seg or
                "招标人信息" in seg or "招标人 信息" in seg or
                "建设单位信息" in seg or "项目业主信息" in seg or
                re.match(r"^[\d]+\.\s*(?:采购人|招标人|建设单位|项目业主|业主单位|发包人|发包方|建设方|项目法人|委托方)", seg.strip()) or
                re.match(r"^(?:采购人|招标人|建设单位|项目业主|业主单位|发包人|发包方|建设方|项目法人|委托方)\s*名\s*称[：:]", seg.strip())
            )
            if is_label_seg:
                m = re.search(r"(?:采购人|招标人|建设单位|项目业主|业主单位|发包人|发包方|建设方|项目法人|委托方)(?:\s*信息)?\s*名\s*称[：:]\s*(.{2,200}?)$", seg)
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
                    name = re.split(r"\d+\.\s|代理机构|监督|采购代理机构|采购人\s+2|招标人\s+2", name)[0].strip()
                    if name:
                        result["buyer"] = name[:200]
                        buyer_idx = i
                # 兼容新格式: "1.采购人信息" 后面是 "名称：xxx"（无冒号连接 label）
                if buyer_idx < 0 and re.match(r"^[\d]+\.\s*(?:采购人|招标人)\s*信息\s*$", seg.strip()):
                    buyer_idx = i  # 占位, 后面在 buyer_idx+1+ 扫描
                # 兼容格式 C: "1.招标人：xxx" / "1.采购人：xxx" (label 后直接是冒号和名称)
                if buyer_idx < 0:
                    m2 = re.search(r"^[\d]+\.\s*(?:采购人|招标人)\s*[:：]\s*(.{2,200}?)$", seg.strip())
                    if m2:
                        raw = m2.group(1).strip()
                        # 切到 "地址" / "联系人" 等
                        raw = re.split(
                            r"(?:^|\s)(?:地\s*址|联系人|联系电话|联\s*系\s*方\s*式|联\s*系\s*电\s*话|电\s*话|邮\s*编|邮\s*箱|代理机构|监督单位|监督部门|采购代理机构|招标代理机构)(?:[：:]|$)",
                            raw, maxsplit=1
                        )[0].strip()
                        # 截到下一个数字段标
                        raw = re.split(r"\d+\.\s", raw)[0].strip()
                        if raw and len(raw) >= 2:
                            result["buyer"] = raw[:200]
                            buyer_idx = i
                if buyer_idx >= 0:
                    break  # 成功才退出
        # 备选: 用"采购人 名称：xxx"或"采购人：xxx" / "招标人 名称：xxx"或"招标人：xxx" / "建设单位：xxx" / "项目业主：xxx"
        if "buyer" not in result:
            for i, seg in enumerate(segments):
                if re.search(r"(?:采购人|招标人|建设单位|项目业主|业主单位|发包人|发包方|建设方|项目法人|委托方)\s*名\s*称[：:]", seg):
                    m = re.search(r"(?:采购人|招标人|建设单位|项目业主|业主单位|发包人|发包方|建设方|项目法人|委托方)\s*名\s*称[：:]\s*(.{2,200}?)(?:\s{2,}|$)", seg)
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
                # 兼容多种联系方式字段: 联系方式 / 联系电话 / 电话 / 项目联系人
                for kw_pat in [r"^联\s*系\s*方\s*式[：:]", r"^联\s*系\s*电\s*话[：:]",
                               r"^联\s*系\s*人[：:]", r"^项\s*目\s*联\s*系\s*人[：:]"]:
                    m = re.match(kw_pat + r"\s*(.+?)(?:\s{2,}|$)", seg)
                    if m:
                        v = m.group(1).strip()
                        if v: result["buyer_contact"] = v[:200]
                        break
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

        # 兜底: 通配 "建设单位：xxx" / "项目业主为xxx" / "发包人：xxx" 等格式
        if "buyer" not in result:
            full_text = "\n".join(segments)
            for pat in [
                r"(?:建设单位|项目业主|业主单位|发包人|发包方|建设方|项目法人|委托方)[：:]\s*([^\s,，。；;\n]{2,80}?)(?=\s*(?:经办人|联系人|联系电话|办公电话|地址|联系方式|代理机构|$))",
                r"项目业主为\s*([^\s,，。；;\n]{2,80})",
            ]:
                m = re.search(pat, full_text)
                if m:
                    result["buyer"] = m.group(1).strip()[:200]
                    break

        # 兜底: 产权交易/资产租赁类公告 (无"采购人/招标人"标签, 但有"交易方式/受让方/出让人")
        # 策略: 从"项目名称"或表格"出让人/转让方/出让方"提取 buyer
        if "buyer" not in result:
            full_text = "\n".join(segments)
            is_property_trade = any(
                kw in full_text
                for kw in ("交易方式", "受让方", "出让人", "转让方", "出让方", "交易标的")
            )
            if is_property_trade:
                # 1) 优先表格字段 (出让人/转让方/出让方)
                table_buyer = table_fields.get("buyer")
                if table_buyer:
                    result["buyer"] = table_buyer[:200]
                # 2) 兜底: 用"项目名称"作为 buyer (常见格式: "xx房产五年租赁使用权")
                if not result.get("buyer"):
                    m = re.search(r"项目名\s*称[：:]\s*([^\n]{4,200})", full_text)
                    if m:
                        # 截到 "交易方式" 等关键词
                        name = re.split(
                            r"交易方式|受让方|出让人|转让方|出让方|交易标的|标的名称|项目编号",
                            m.group(1)
                        )[0].strip()
                        if name and len(name) >= 4:
                            result["buyer"] = name[:200]

        # 代理机构（采购代理机构 / 招标代理机构）
        agent_idx = -1
        for i, seg in enumerate(segments):
            # 排除正文里偶然包含"采购代理机构"/"招标代理机构"的情况, 只在以下情形进入:
            is_label_seg = (
                "采购代理机构信息" in seg or "招标代理机构信息" in seg or
                re.match(r"^[\d]+\.\s*(?:采购|招标)代理机构\s*信息", seg.strip()) or
                re.match(r"^(?:采购|招标)代理机构\s*名\s*称[：:]", seg.strip()) or
                # 格式 C: "3.招标代理机构：xxx" / "2.监督单位：xxx" 等
                re.match(r"^[\d]+\.\s*(?:采购|招标)代理机构\s*[:：]", seg.strip()) or
                re.match(r"^[\d]+\.\s*监督单位\s*[:：]", seg.strip())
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
                # 兼容格式 C: "3.招标代理机构：xxx" / "2.采购代理机构：xxx"
                if agent_idx < 0:
                    m2 = re.search(r"^[\d]+\.\s*(?:采购|招标)代理机构\s*[:：]\s*(.{2,200}?)$", seg.strip())
                    if m2:
                        raw = m2.group(1).strip()
                        raw = re.split(
                            r"(?:^|\s)(?:地\s*址|联系人|联系电话|联\s*系\s*方\s*式|联\s*系\s*电\s*话|电\s*话|邮\s*编|邮\s*箱|监督单位|监督部门)(?:[：:]|$)",
                            raw, maxsplit=1
                        )[0].strip()
                        raw = re.split(r"\d+\.\s", raw)[0].strip()
                        if raw and len(raw) >= 2:
                            result["agent"] = raw[:200]
                            agent_idx = i
                if agent_idx >= 0:
                    break  # 成功才退出

        # 代理地址/联系方式：在 agent_idx 之后段中查找
        # 同时扫描到"3.项目联系方式"段(若存在)以提取电话作为代理联系
        if agent_idx >= 0:
            contact_parts = []
            for j in range(agent_idx + 1, min(agent_idx + 12, len(segments))):
                seg = segments[j]
                # 遇到 "采购人/招标人" / "项目监管/监督单位" / 数字段标 停止
                if j > agent_idx and ("采购人" in seg and "信息" in seg and re.match(r"^[\d]+\.", seg.strip())):
                    break
                if j > agent_idx and ("招标人" in seg and "信息" in seg and re.match(r"^[\d]+\.", seg.strip())):
                    break
                if "项目监管" in seg:
                    break
                if "监督单位" in seg:
                    break
                # 下一节 "1.采购人" / "1.招标人" 停止
                if re.match(r"^[\d]+\.\s*采购人", seg.strip()) and j > agent_idx:
                    break
                if re.match(r"^[\d]+\.\s*招标人", seg.strip()) and j > agent_idx:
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
                # 联系方式段: 项目联系人 / 电话 / 电子函件 / 邮箱 / 联系电话 / 联系人
                m = re.match(r"^项\s*目\s*联\s*系\s*人[：:]\s*(.+?)(?:\s{2,}|$)", seg)
                if m:
                    contact_parts.append(f"项目联系人:{m.group(1).strip()}")
                    continue
                m = re.match(r"^联\s*系\s*人[：:]\s*(.+?)(?:\s{2,}|$)", seg)
                if m:
                    contact_parts.append(f"联系人:{m.group(1).strip()}")
                    continue
                m = re.match(r"^电\s*话[：:]\s*(.+?)(?:\s{2,}|$)", seg)
                if m:
                    contact_parts.append(f"电话:{m.group(1).strip()}")
                    continue
                m = re.match(r"^联\s*系\s*电\s*话[：:]\s*(.+?)(?:\s{2,}|$)", seg)
                if m:
                    contact_parts.append(f"联系电话:{m.group(1).strip()}")
                    continue
                m = re.match(r"^(?:电\s*子\s*函\s*件|电\s*子\s*邮\s*箱|邮\s*箱)[：:]\s*(.+?)(?:\s{2,}|$)", seg)
                if m:
                    contact_parts.append(f"邮箱:{m.group(1).strip()}")
                    continue
                m = re.match(r"^联\s*系\s*方\s*式[：:]\s*(.+?)(?:\s{2,}|$)", seg)
                if m:
                    contact_parts.append(f"联系方式:{m.group(1).strip()}")
                    continue
                # 地址/电话 跨段延续: 当某段只含"2"或"号楼"等地址延续内容, 拼接到上一个地址/电话段
                # 简化: 跳过单数字段/单字地址段(避免误合并)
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
        # 电话 - 严格匹配: 数字+横线+空格, 7-13 位 (国内固话/手机长度)
        m = re.search(r"(?<![A-Za-z\d])电\s*话[：:]\s*([0-9\-\s]{7,30}?)(?=\s{2,}|\n|\d{1,2}\.\s|$|[^\d\-\s])", plain)
        if m:
            phone = m.group(1).strip()
            # 二次清洗: 去除末尾混入的短数字
            phone = re.sub(r"\s+\d{1,3}$", "", phone).strip()
            if phone: result["phone"] = phone[:100]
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
        # 关键修复: 时间字符类不包含 0-9 之外的字符, 并显式截断
        m = re.search(
            r"(?:开标时间|磋商时间|开启时间|谈判时间)[：:\s]+([12]\d{3}[\s\-年/.]\d{1,2}[\s月/.]\d{1,2}\s*日?\s*\d{1,2}\s*[：:点时]\s*\d{1,2}\s*分?)",
            plain,
        )
        if not m:
            # 新格式: 截止时间和开标时间共用同一日期
            m = re.search(r"提交投标文件截止时间[、，]开标时间和地点\s*([12]\d{3}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*\d{1,2}\s*点\s*\d{1,2}\s*分?)", plain)
        if not m:
            # 通用: "四、提交响应文件截止时间、磋商时间和地点" 后面日期
            m = re.search(r"[四五六七八九十]、[、\s]*提交(?:\s*响应\s*文件)?\s*截止时间[、，\s\S]{0,30}?([12]\d{3}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*\d{1,2}\s*点\s*\d{1,2}\s*分?)", plain)
        if not m:
            # 通用: "[小节]、开启 2026年X月X日 HH点MM分" 格式 (无"时间"二字, 实际项目常见)
            # 例: "五、开启 2026年07月03日 09点00分"
            m = re.search(
                r"[一二三四五六七八九十]+、[\s\u3000]*开启[\s\u3000]+([12]\d{3}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*\d{1,2}\s*点\s*\d{1,2}\s*分?)",
                plain,
            )
        if not m:
            # 兜底: "开启 2026年X月X日" 不带"时间"、不带小节号, 紧跟的时间
            m = re.search(
                r"开启[\s\u3000]+([12]\d{3}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*\d{1,2}\s*点\s*\d{1,2}\s*分?)",
                plain,
            )
        if m and "open_bid_time" not in result: result["open_bid_time"] = m.group(1).strip()[:50]
        # 招标方式: 内容兜底提取 (在 "1.招标方式：xxx" / "招标方式：xxx" 段落里)
        # 当 API list 返回的 zhaobiaofangshi 不在 A-G 时, 用正文兜底
        if "bidding_method" not in result:
            m = re.search(r"招\s*标\s*方\s*式[：:]\s*(\S{1,30}?)(?:\s{2,}|\n|$)", plain)
            if m:
                bm = self._map_bidding_method(m.group(1).strip())
                if bm and bm != "其他":
                    result["bidding_method"] = bm
        # 中标金额 (在 中标信息段内)
        # 支持: 中标金额 / 中标（成交）金额 / 成交金额 / 成交（中标）金额 / 中标价
        # 多行格式: "中标（成交）金额（元）\n\（%）：506000.00" (含跨行单位/百分号等)
        m = re.search(
            r"(?:中\s*标|成\s*交)[\s\S]{0,40}?金\s*额[\s\S]{0,30}?[：:]\s*([0-9.,]+(?:\.[0-9]+)?)",
            plain,
        )
        if not m:
            # 中标价
            m = re.search(r"中\s*标\s*价[：:]\s*([0-9.,]+(?:\.[0-9]+)?)", plain)
        if not m:
            # 成交金额（无前缀中标）— 排除百分号
            m = re.search(r"成\s*交\s*金\s*额[（(][^）)]*[）)][：:]\s*([0-9.,]+(?:\.[0-9]+)?)\s*([%元万千百十]?)", plain)
        if m:
            amt = m.group(1).strip()
            # 排除百分号 (折扣率) - 只检查值后面紧跟的字符是否为 %, 不检查整个周围文本
            # 字段名可能含 "（%）" 但值未必是百分号
            tail_char_idx = m.end(1)
            tail_chars = plain[tail_char_idx:tail_char_idx+5] if tail_char_idx < len(plain) else ""
            is_percent = tail_chars.lstrip().startswith("%")
            if is_percent:
                amt = ""
            else:
                amt = re.split(r"九、|一、|二、|三、|四、|五、|六、|七、|八、|\d+\.\s|\n", amt, maxsplit=1)[0].strip()
                if amt and not amt.endswith("%"):
                    # 自动添加单位 (元) 如果没有
                    if not re.search(r"[元万](\s*人民币)?$", amt):
                        amt = amt + "元"
                    result["win_amount"] = amt[:200]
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
                # 备选: 中标人/中标单位/成交人
                m = re.search(
                    r"(?:中标人|中标单位|成交人|成交单位|中标供应商)\s*名称[：:]\s*([^\n]{1,100})",
                    plain,
                )
                if not m:
                    # 备选: 预中标单位 (中标候选人公示) / 拟中标人
                    m = re.search(
                        r"(?:预\s*中\s*标\s*单\s*位|拟\s*中\s*标\s*人|第\s*一\s*中\s*标\s*候\s*选\s*人)\s*[：:]\s*([^\n]{1,100})",
                        plain,
                    )
                if m:
                    name = m.group(1).strip()
                    for stop in ("地址", "联系方式", "联系人", "投标报价", "中标价", "项目编号", "工期"):
                        if stop in name:
                            name = name.split(stop)[0].strip()
                    if name and name not in ("/", "-", "无"):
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
        """招标方式映射: 支持 A-F 字母码 / 中文文本两种输入

        优先级:
        1. 字母码 → 中文 (公开招标/邀请招标/...)
        2. 已是中文 → 校验是否在白名单, 是则原样返回
        3. 其他 → "其他"
        """
        if not zhaobiaofangshi:
            return None
        m = {"A": "公开招标", "B": "邀请招标", "C": "竞争性磋商", "D": "竞争性谈判",
             "E": "询价", "F": "单一来源", "G": "其他"}
        val = str(zhaobiaofangshi).strip()
        if val in m:
            return m[val]
        # 已是中文: 校验白名单
        valid_zh = {"公开招标", "邀请招标", "竞争性磋商", "竞争性谈判", "询价", "单一来源", "其他"}
        if val in valid_zh:
            return val
        return "其他"

    # ----------------------------- 运行入口 -----------------------------
    def run(self, max_pages=1, sub_codes=None, start_date=None,
            end_date=None, **kwargs):
        """
        Args:
            max_pages: 每个分类最多爬取多少页（每页 10 条）
            sub_codes: 子分类代码列表 ['jygg'] / ['cjgs'] / ['jygg','cjgs']
            start_date / end_date: 采集日期范围 (yyyy-MM-dd), 默认 None 表示不限
        """
        # 兼容旧调用: 若 start_date 仍为 2026 硬编码, 表示调用方未传, 此时取 None
        if start_date == "2026-01-01" and not kwargs.get("_legacy_default"):
            # 检查是否显式传入; 这里通过 __explicit_start 判断
            pass
        if sub_codes is None:
            sub_codes = ["jygg", "cjgs", "zbjh"]
        self.target_sub_codes = sub_codes

        # 若调用方未传 start_date/end_date, 用 None (不传给 API, 即不限日期)
        # base 层会在 super().run() 中加 post-filter; 但本采集器不走 super,
        # 所以这里也直接复用 base 的 post-filter 工具方法
        logger.info(
            f"[{self.name}] 开始采集, 子分类={sub_codes}, 日期={start_date or '-'}~{end_date or '-'}, 最大页数={max_pages}"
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

                # 安全网: post-filter 早于 start_date 的 (防止 API 端忽略)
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
                        # 访问详情页拿完整内容
                        detail_html = self.fetch_detail(url) if url else None
                        if not detail_html:
                            logger.warning(f"[{self.name}] 详情页获取失败: {url}")
                            continue
                        detail = self.parse_detail(detail_html, url)
                        records = detail.get("_records", [])
                        if not records:
                            continue
                        for detail_record in records:
                            record = self._build_record(item, detail_record.get("content", ""), cfg)
                            record["publish_date"] = self._parse_date(item.get("publish_date"))
                            # 合并详情页提取的附件 (parse_detail 返回的 attachments 不能丢)
                            if detail_record.get("attachments"):
                                record["attachments"] = detail_record["attachments"]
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
            "bid_type": cfg.get("bid_type", cfg["name"]),  # 优先用标准 bid_type, 避免被 normalize_bid_type 收敛
            "category": cfg.get("category", "工程类"),  # 采购分类
            "notice_nature": cfg["notice_nature"],
            "bid_phase": cfg.get("bid_phase"),  # 显式设置业务阶段, 避免 infer_bid_phase_from_bid_type 错推
            "content": content_html,
            "province": "江西省",
            "city": item.get("xiaquname"),
            "kaibiaotype": item.get("kaibiaotype"),
            "area": item.get("xiaquname"),
            "bidding_method": self._map_bidding_method(item.get("zhaobiaofangshi")),
        }
        # 提取结构化字段
        record.update(self._extract_fields(content_html))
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
