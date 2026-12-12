import json
import re
import os
import tempfile
import pdfplumber
from Crypto.Cipher import DES
from Crypto.Util.Padding import unpad
import binascii
from bs4 import BeautifulSoup
from loguru import logger
from bid_collector.spiders.base import BaseSpider, clean_content


DES_KEY = b"54367819"
DES_IV = b"54367819"

API_BASE = "http://www.lzztbjd.cn:9002/pro-api"
MAIN_BASE = "http://www.lzztbjd.cn:9002"
SITE_BASE = "https://lzggzyjy.lanzhou.gov.cn"
SEARCH_API = "https://lzggzyjy.lanzhou.gov.cn/inteligentsearch/rest/esinteligentsearch/getFullTextDataNew"

# 所有采集分类配置
# categorynum: 网站分类编号（002开头为市本级，014开头为县区）
CATEGORY_CONFIG = [
    # 工程建设
    {
        "name": "招标/资审公告",
        "categorynums": ["002001001", "014001001"],
        "page_type": "search",
        "bid_type": "工程类",
        "notice_nature": "招标公告",
    },
    {
        "name": "澄清/变更公告",
        "categorynums": ["002001002", "014001002"],
        "page_type": "search",
        "bid_type": "工程类",
        "notice_nature": "变更公告",
    },
    {
        "name": "中标候选人公示",
        "categorynums": ["002001003", "014001003"],
        "page_type": "search",
        "bid_type": "工程类",
        "notice_nature": "中标公示",
    },
    {
        "name": "中标结果公示",
        "categorynums": ["002001004", "014001004"],
        "page_type": "search",
        "bid_type": "工程类",
        "notice_nature": "中标结果",
    },
    {
        "name": "资审/答疑澄清文件",
        "categorynums": ["002001007", "014001007"],
        "page_type": "search",
        "bid_type": "工程类",
        "notice_nature": "答疑澄清",
    },
    {
        "name": "招标文件",
        "categorynums": ["002001008", "014001008"],
        "page_type": "search",
        "bid_type": "工程类",
        "notice_nature": "招标文件",
    },
    {
        "name": "中标结果变更",
        "categorynums": ["002001009", "014001009"],
        "page_type": "search",
        "bid_type": "工程类",
        "notice_nature": "中标变更",
    },
    {
        "name": "招标计划",
        "path": "002001/002001010",
        "page_type": "aboutnew",
        "bid_type": "工程类",
        "notice_nature": "招标计划",
    },
    {
        "name": "招标文件预公示",
        "categorynums": ["002001011", "014001011"],
        "page_type": "search",
        "bid_type": "工程类",
        "notice_nature": "招标预公示",
    },
    # 政府采购
    {
        "name": "采购公告",
        "categorynums": ["002002001", "014002001"],
        "page_type": "search",
        "bid_type": "政府采购",
        "notice_nature": "招标公告",
    },
    {
        "name": "政府采购-澄清/变更公告",
        "categorynums": ["002002002", "014002002"],
        "page_type": "search",
        "bid_type": "政府采购",
        "notice_nature": "变更公告",
    },
    {
        "name": "中标/成交公示",
        "categorynums": ["002002003", "014002003"],
        "page_type": "search",
        "bid_type": "政府采购",
        "notice_nature": "中标公示",
    },
    # 权益类交易
    {
        "name": "出让公告",
        "categorynums": ["002003001", "014003001"],
        "page_type": "search",
        "bid_type": "权益类",
        "notice_nature": "交易公告",
    },
    {
        "name": "成交公告",
        "categorynums": ["002003002", "014003002"],
        "page_type": "search",
        "bid_type": "权益类",
        "notice_nature": "成交公告",
    },
    # 重大项目
    {
        "name": "重大项目-招标/采购公告",
        "categorynums": ["002006001", "014006001"],
        "page_type": "search",
        "bid_type": "重大项目",
        "notice_nature": "招标公告",
    },
    {
        "name": "重大项目-中标/成交公示",
        "categorynums": ["002006002", "014006002"],
        "page_type": "search",
        "bid_type": "重大项目",
        "notice_nature": "中标公示",
    },
    # 县区交易
    {
        "name": "县区交易-交易公告",
        "categorynums": ["002004001"],
        "page_type": "search",
        "bid_type": "县区交易",
        "notice_nature": "交易公告",
    },
    {
        "name": "县区交易-结果公示",
        "categorynums": ["002004002"],
        "page_type": "search",
        "bid_type": "县区交易",
        "notice_nature": "结果公示",
    },
    # 国有企业及其他交易
    {
        "name": "国有企业-交易公告",
        "categorynums": ["002007001", "014007001"],
        "page_type": "search",
        "bid_type": "国企交易",
        "notice_nature": "交易公告",
    },
    {
        "name": "国有企业-结果公示",
        "categorynums": ["002007002", "014007002"],
        "page_type": "search",
        "bid_type": "国企交易",
        "notice_nature": "结果公示",
    },
]


class LanzhouSpider(BaseSpider):
    def __init__(self):
        super().__init__("lanzhou")
        self.source_name = "兰州市公共资源交易中心"
        self.search_headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Accept': '*/*',
            'Content-Type': 'application/json',
            'X-Requested-With': 'XMLHttpRequest',
            'Referer': 'https://lzggzyjy.lanzhou.gov.cn/jygk/002001/002001001/list.html',
        }

    def _infer_category(self, item, category_cfg):
        """根据 categorynum 前缀推断采购分类 (工程类/服务类/货物类/其他).

        兰州 categorynum 前 6 位:
          002001 工程建设 → 工程类
          002002 政府采购 → 其他 (内容多样, 兜底为其他)
          002003 权益类   → 其他
          002004 县区交易 → 其他
          002005 交通工程 → 工程类
          002006 重大项目 → 工程类
          002007 国企交易 → 其他
        """
        from bid_collector.spiders.bid_type_helper import infer_category_from_num_prefix
        cn = item.get("categorynum", "")
        if not cn:
            name = category_cfg.get("name", "")
            if "工程" in name or "建设" in name:
                return "工程类"
            return "其他"
        return infer_category_from_num_prefix(cn)

    # ========== 搜索API方式 ==========

    def _search_api(self, categorynums, page=0, page_size=15, start_date=None):
        """调用搜索API获取列表数据"""
        union_conditions = []
        for cat in categorynums:
            union_conditions.append({
                "fieldName": "categorynum",
                "isLike": True,
                "likeType": 2,
                "equal": cat,
            })

        param = {
            "token": "",
            "pn": page * page_size,
            "rn": page_size,
            "sdt": start_date or "",
            "edt": "",
            "wd": "",
            "inc_wd": "",
            "exc_wd": "",
            "fields": "title;categorynum;zhuanzai;webdate",
            "cnum": "001",
            "sort": '{"webdate":"0"}',
            "ssort": "title",
            "cl": 10000,
            "terminal": "",
            "condition": None,
            "time": None,
            "highlights": "title",
            "statistics": None,
            "unionCondition": json.dumps(union_conditions),
            "accuracy": "",
            "noParticiple": "0",
            "searchRange": None,
            "isBusiness": "1",
        }

        try:
            # 走 self.request() 自动应用代理 + 完整 headers + 限流重试
            # 但 search_headers 包含 Content-Type=application/json, 用 json=param
            html = self.request(
                SEARCH_API, method="POST", json=param, encoding="utf-8"
            )
            if not html:
                return 0, []
            result = json.loads(html)
            if result.get("code") == 200 and result.get("result"):
                data = result["result"]
                total = int(data.get("totalcount", 0))
                records = data.get("records", [])
                return total, records
            else:
                logger.warning(f"[{self.name}] 搜索API返回 code={result.get('code')}: {html[:200]}")
        except Exception as e:
            logger.error(f"[{self.name}] 搜索API请求失败: {e}")
        return 0, []

    def _parse_search_record(self, record):
        """解析搜索API返回的单条记录"""
        title = record.get("title", "")
        webdate = record.get("webdate", "")
        linkurl = record.get("linkurl", "")
        cityname = record.get("cityname", "")
        categorynum = record.get("categorynum", "")
        infoid = record.get("infoid", "")
        content = record.get("content", "")

        # 构建完整URL
        if linkurl.startswith("http"):
            full_url = linkurl
        elif linkurl.startswith("/"):
            full_url = f"https://lzggzyjy.lanzhou.gov.cn{linkurl}"
        else:
            full_url = f"https://lzggzyjy.lanzhou.gov.cn/{linkurl}"

        # 提取日期
        date_str = ""
        if webdate:
            dm = re.search(r"(\d{4}-\d{2}-\d{2})", str(webdate))
            if dm:
                date_str = dm.group(1)

        return {
            "title": title,
            "url": full_url,
            "date": date_str,
            "cityname": cityname,
            "categorynum": categorynum,
            "infoid": infoid,
            "content_preview": content[:500] if content else "",
        }

    # ========== 抽象方法实现 ==========

    def fetch_list(self, page=1, **kwargs):
        # 搜索API模式下不使用此方法
        return None

    def fetch_detail(self, url):
        return self.request(url, verify=True)

    def parse_list(self, html):
        # 搜索API模式下不使用此方法
        return []

    def parse_detail(self, html, url):
        # 搜索API模式下不使用此方法
        return {}

    # ========== aboutnew类型页面解析（招标计划等） ==========

    def _des_decrypt(self, hex_str):
        ciphertext = binascii.unhexlify(hex_str)
        cipher = DES.new(DES_KEY, DES.MODE_CBC, DES_IV)
        plaintext = unpad(cipher.decrypt(ciphertext), DES.block_size)
        text = plaintext.decode("utf-8")
        try:
            return json.loads(text)
        except Exception:
            return text

    def _get_project_detail(self, project_id):
        url = f"{API_BASE}/web/front/biddingProjectPlan/selectList/{project_id}"
        try:
            resp = self.session.get(url, timeout=15, verify=False)
            result = resp.json()
            if result.get("code") == 200 and result.get("rows"):
                return result["rows"][0]
        except Exception as e:
            logger.warning(f"[{self.name}] 获取项目详情失败: {e}")
        return None

    def _download_pdf(self, file_url, project_id):
        full_url = self._build_full_url(file_url)
        try:
            resp = self.session.get(full_url, timeout=60, verify=False)
            if resp.status_code == 200 and (
                resp.content[:4] == b"%PDF"
                or "pdf" in resp.headers.get("Content-Type", "").lower()
            ):
                pdf_dir = os.path.join(tempfile.gettempdir(), "lanzhou_pdfs")
                os.makedirs(pdf_dir, exist_ok=True)
                pdf_path = os.path.join(pdf_dir, f"{project_id}.pdf")
                with open(pdf_path, "wb") as f:
                    f.write(resp.content)
                return pdf_path
        except Exception as e:
            logger.warning(f"[{self.name}] 下载PDF失败: {e}")
        return None

    @staticmethod
    def _build_full_url(file_url):
        """拼接完整 URL, 兼容绝对路径/相对路径/协议相对 URL"""
        if not file_url:
            return ""
        if file_url.startswith("//"):
            # 协议相对 URL (//cdn.example.com/xxx.pdf) → 补 https:
            return "https:" + file_url
        if file_url.startswith("http://") or file_url.startswith("https://"):
            return file_url
        # 相对路径 → 拼 MAIN_BASE
        return f"{MAIN_BASE}{file_url}"

    def _extract_pdf_text(self, pdf_path):
        with pdfplumber.open(pdf_path) as pdf:
            all_text = []
            all_tables = []
            for page in pdf.pages:
                text = page.extract_text()
                if text:
                    all_text.append(text)
                tables = page.extract_tables()
                for table in tables:
                    all_tables.append(table)
            return "\n".join(all_text), all_tables

    @staticmethod
    def _clean(s):
        if s is None:
            return ""
        return re.sub(r"\s+", " ", str(s)).strip()

    def _parse_bid_info(self, text, tables, api_detail):
        info = {
            "项目名称": "",
            "招标人": "",
            "代理机构": "",
            "投资额": "",
            "资金来源": "",
            "项目概况": "",
            "招标方式": "",
            "联系人": "",
            "联系电话": "",
            "计划工期": "",
            "项目地点": "",
            "项目编号": "",
            "标段信息": [],
        }

        info["项目名称"] = api_detail.get("projectName", "")

        m = re.search(r"([\u4e00-\u9fa5]+交[\u4e00-\u9fa5]*\[[\d]+\]\d+号?)", text)
        if not m:
            m = re.search(r"([\u4e00-\u9fa5]+[\u4e00-\u9fa5\w]*\[[\d]+\]\d+号?)", text)
        if m:
            info["项目编号"] = m.group(1).strip()

        m = re.search(r"(?:招标人|采购人|业主|建设单位|项目业主|发包人|发包方|建设方|项目法人|委托方)[（(][^)）]*[)）]?[：:]\s*(.+)", text)
        if m:
            info["招标人"] = m.group(1).strip()

        m = re.search(r"(?:招标代理|代理机构|招标代理机构)[：:]\s*(.+)", text)
        if m:
            info["代理机构"] = m.group(1).strip()

        from bid_collector.utils.extractor import extract_budget_from_text
        budget = extract_budget_from_text(text)
        if budget:
            info["投资额"] = budget
        elif api_detail.get("investment"):
            info["投资额"] = api_detail.get("investment")

        m = re.search(r"资金来源[：:\s]+(.+)", text)
        if m:
            info["资金来源"] = m.group(1).strip()

        m = re.search(
            r"(?:项目概况|建设内容|建设规模)[：:\s]+(.+?)(?=合同预估|招标标段|序号\s|标段类别|招标人[（(]|代理机构|资金来源)",
            text,
            re.DOTALL,
        )
        if m:
            info["项目概况"] = re.sub(r"\s+", " ", m.group(1).strip())[:500]

        m = re.search(r"(?:招标方式|采购方式|招标组织形式)[：:\s]+(.+?)$", text, re.MULTILINE)
        if m:
            val = m.group(1).strip()
            if not any(kw in val for kw in ["招标范围", "备注", "标段类别", "序号"]):
                info["招标方式"] = val

        m = re.search(r"(?:联系人|项目联系人)[：:\s]+(.+)", text)
        if m:
            info["联系人"] = m.group(1).strip()

        m = re.search(r"(?:联系电话|电话|联系方式)[：:\s]+([\d\-]+)", text)
        if m:
            info["联系电话"] = m.group(1).strip()
        elif api_detail.get("bidTelephone"):
            info["联系电话"] = api_detail.get("bidTelephone")

        m = re.search(r"(?:计划工期|工期|施工工期)[：:\s]+(.+)", text)
        if m:
            info["计划工期"] = m.group(1).strip()

        m = re.search(r"(?:项目地点|建设地点)[：:\s]+(.+)", text)
        if m:
            info["项目地点"] = m.group(1).strip()

        if tables:
            for table in tables:
                if not table or len(table) < 2:
                    continue
                for row in table:
                    if not row:
                        continue
                    cells = [self._clean(c) for c in row]
                    for ci, cell in enumerate(cells):
                        if cell == "项目名称" and ci + 1 < len(cells) and not info["项目名称"]:
                            info["项目名称"] = cells[ci + 1]
                        elif cell == "资金来源" and ci + 1 < len(cells) and not info["资金来源"]:
                            info["资金来源"] = cells[ci + 1]
                        elif cell == "项目概况" and ci + 1 < len(cells):
                            parts = [cells[j] for j in range(ci + 1, len(cells)) if cells[j] and cells[j] != "None"]
                            table_overview = " ".join(parts)[:500]
                            if len(table_overview) > len(info["项目概况"]):
                                info["项目概况"] = table_overview

                for ri, row in enumerate(table):
                    if not row:
                        continue
                    cells = [self._clean(c) for c in row]
                    first_cell = cells[0]
                    is_header = False
                    if "招标标段" in first_cell or "序号" in first_cell:
                        is_header = True
                    elif len(cells) > 1 and "序号" in cells[1]:
                        is_header = True
                    elif any("标段类别" in c for c in cells):
                        is_header = True

                    if is_header:
                        headers = cells
                        for data_row in table[ri + 1:]:
                            if not data_row:
                                continue
                            data_cells = [self._clean(c) for c in data_row]
                            if all(c == "" for c in data_cells):
                                continue
                            section = {}
                            for i, header in enumerate(headers):
                                if i < len(data_cells) and data_cells[i]:
                                    section[header] = data_cells[i]
                            if section and len(section) > 1:
                                info["标段信息"].append(section)
                        break

        if info["标段信息"]:
            for sec in info["标段信息"]:
                for key, val in sec.items():
                    clean_key = re.sub(r"\s+", "", key)
                    if "合同预估价" in clean_key and not info["投资额"]:
                        info["投资额"] = val + "万元"
                    elif "招标方式" in clean_key and not info["招标方式"]:
                        info["招标方式"] = val
                    elif "计划发布时间" in clean_key and not info["计划工期"]:
                        info["计划工期"] = val

        return info

    # ========== 详情页解析 ==========

    def _fetch_and_parse_detail(self, url):
        """获取并解析详情页"""
        html = self.request(url, verify=True)
        if not html:
            return {}
        soup = BeautifulSoup(html, "lxml")

        # 兰州网站使用 div.contents / div.article / div#mainContent 作为内容容器
        content_div = (
            soup.find("div", class_="contents")
            or soup.find("div", id="mainContent")
            or soup.find("div", class_="article")
            or soup.find("div", class_="detail-content")
            or soup.find("div", class_="article-content")
            or soup.find("div", class_="content")
            or soup.find("div", id="content")
            or soup.find("div", class_="text")
            or soup.find("article")
        )

        content_text = ""
        if content_div:
            content_text = clean_content(content_div)

        # 标题查找：h1/h2/.title
        title_tag = (
            soup.find("h1")
            or soup.find("h2")
            or soup.find("h3", class_="title")
            or soup.find("div", class_="detail-title")
        )
        title = title_tag.get_text(strip=True) if title_tag else ""

        date_str = ""
        # 优先从内容或源码中提取日期
        page_text = html
        dm = re.search(r"发布日期[：:]\s*(\d{4}-\d{2}-\d{2})", page_text)
        if dm:
            date_str = dm.group(1)
        else:
            date_tag = soup.find("span", class_="date") or soup.find("span", class_="time")
            if date_tag:
                dm2 = re.search(r"(\d{4}-\d{2}-\d{2})", date_tag.get_text())
                if dm2:
                    date_str = dm2.group(1)

        attachments = []
        for a in soup.find_all("a", href=True):
            href = a["href"]
            file_name = a.get_text(strip=True) or ""
            # 排除明显的导航/JS链接
            if not file_name or file_name in ["打印", "关闭", "下载", ""]:
                continue
            if any(ext in href.lower() for ext in [".pdf", ".doc", ".docx", ".xls", ".xlsx", ".rar", ".zip"]):
                # 协议相对 URL: //cdn.example.com/xxx.pdf
                if href.startswith("//"):
                    href = "https:" + href
                elif href.startswith("/"):
                    href = f"https://lzggzyjy.lanzhou.gov.cn{href}"
                elif not href.startswith("http"):
                    href = f"https://lzggzyjy.lanzhou.gov.cn{href}"
                attachments.append({"url": href, "name": file_name})

        info = self._extract_info_from_text(content_text)

        return {
            "title": title,
            "content": content_text,
            "date": date_str,
            "buyer": info.get("招标人", ""),
            "agent": info.get("代理机构", ""),
            "budget": info.get("投资额", ""),
            "bidding_method": info.get("招标方式", ""),
            "buyer_contact": info.get("联系人电话", ""),
            "deadline": info.get("投标截止", ""),
            "project_number": info.get("项目编号", ""),
            "winner": info.get("中标人", ""),
            "win_amount": info.get("中标金额", ""),
            "attachments": attachments,
        }

    def _extract_info_from_text(self, text):
        """从详情页文本中提取结构化信息"""
        info = {}

        # 如果传入的是 HTML，先去除 HTML 标签
        if "<" in text and ">" in text:
            from bs4 import BeautifulSoup
            text = BeautifulSoup(text, "lxml").get_text(separator="\n")

        # 规范化空白
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)

        m = re.search(r"(?:项目编号|招标编号|编\s*号)[：:]\s*([A-Za-z0-9\u4e00-\u9fa5\[\]（）\-_]+)", text)
        if m:
            info["项目编号"] = m.group(1).strip()

        m = re.search(r"(?:招标人|采购人|业主|建设单位|项目业主|发包人|发包方|建设方|项目法人|委托方)[：:]\s*(.+?)(?:\n|$)", text)
        if m:
            info["招标人"] = m.group(1).strip()[:300]

        m = re.search(r"(?:招标代理|代理机构|招标代理机构)[：:]\s*(.+?)(?:\n|$)", text)
        if m:
            info["代理机构"] = m.group(1).strip()[:300]

        m = re.search(
            r"(?:招标控制价|投标最高限价|最高投标限价|采购预算|项目总预算"
            r"|预算|投资额|项目总投资|估算总投资|概算|控制价|预算金额|最高限价|限价)"
            r"[：:]*\s*(?:人民币|RMB|￥)?\s*([\d,.]+\s*万?元?)",
            text,
        )
        if m:
            from bid_collector.utils.extractor import extract_budget_from_text
            budget = extract_budget_from_text(text)
            if budget:
                info["投资额"] = budget
            else:
                info["投资额"] = re.sub(r"\s+", "", m.group(1).strip())

        m = re.search(r"(?:招标方式|采购方式)[：:]\s*(.+?)(?:\n|$)", text)
        if m:
            info["招标方式"] = m.group(1).strip()

        m = re.search(r"(?:联系人|项目联系人)[：:]\s*(.+?)(?:\n|$)", text)
        if m:
            info["联系人"] = m.group(1).strip()

        m = re.search(r"(?:联系电话|电话)[：:]\s*([\d\-]+)", text)
        if m:
            info["联系人电话"] = m.group(1).strip()

        m = re.search(r"(?:投标截止|递交截止|开标时间)[：:]\s*(.+?)(?:\n|$)", text)
        if m:
            info["投标截止"] = m.group(1).strip()

        m = re.search(r"(?:第一中标候选人|中标候选人)[：:]*\s*([^\s,，。；;\n]+(?:公司|集团|有限)[^\s,，。；;\n]*)", text)
        if m:
            info["中标人"] = m.group(1).strip()

        m = re.search(r"(?:中标金额|成交金额|中标价格)[：:]*\s*([\d,.]+\s*万?元?)", text)
        if m:
            info["中标金额"] = m.group(1).strip()

        return info

    # ========== 主运行逻辑 ==========

    def _run_search_category(self, category, max_pages, start_date=None):
        """运行搜索API类型的分类采集"""
        saved = 0
        cat_name = category["name"]
        categorynums = category["categorynums"]
        page_size = 15

        logger.info(f"[{self.name}] 开始采集分类: {cat_name}, 起始日期: {start_date}")

        # 先获取总数
        total, first_records = self._search_api(categorynums, page=0, page_size=page_size,
                                                 start_date=start_date)
        if total == 0:
            logger.info(f"[{self.name}] [{cat_name}] 无数据")
            return 0

        logger.info(f"[{self.name}] [{cat_name}] 共 {total} 条数据")

        total_pages = min(max_pages, (total + page_size - 1) // page_size)

        for page in range(total_pages):
            if self._should_stop():
                break

            logger.info(f"[{self.name}] [{cat_name}] 采集第 {page + 1}/{total_pages} 页...")

            if page == 0:
                records = first_records
            else:
                _, records = self._search_api(categorynums, page=page, page_size=page_size,
                                              start_date=start_date)

            if not records:
                break

            logger.info(f"[{self.name}] [{cat_name}] 第 {page + 1} 页找到 {len(records)} 条")

            for record in records:
                if self._should_stop():
                    break
                try:
                    item = self._parse_search_record(record)
                    url = item["url"]

                    # 获取详情页
                    detail = self._fetch_and_parse_detail(url)
                    if not detail:
                        logger.debug(f"[{self.name}] 详情页获取失败: {item['title'][:30]}")
                        # 使用搜索结果中的预览内容
                        content = item.get("content_preview", "")
                        if not content or len(content.strip()) < 20:
                            continue
                    else:
                        content = detail.get("content", "")
                        if not content or len(content.strip()) < 20:
                            content = item.get("content_preview", "")

                    # 使用详情页标题或搜索结果标题
                    title = detail.get("title", "") or item["title"]

                    # 提取中标信息
                    winner = ""
                    win_amount = ""
                    if detail:
                        winner = detail.get("winner", "")
                        win_amount = detail.get("win_amount", "")
                    if not winner:
                        info = self._extract_info_from_text(content)
                        winner = info.get("中标人", "")
                        win_amount = info.get("中标金额", "")

                    bid_data = {
                        "source": self.source_name,
                        "title": title,
                        "url": url,
                        "buyer": detail.get("buyer", "") if detail else "",
                        "buyer_contact": detail.get("buyer_contact", "") if detail else "",
                        "agent": detail.get("agent", "") if detail else "",
                        "agent_contact": "",
                        "deadline": detail.get("deadline", "") if detail else "",
                        "budget": detail.get("budget", "") if detail else "",
                        "publish_date": item.get("date", "") or (detail.get("date", "") if detail else ""),
                        "bidding_method": detail.get("bidding_method", "") if detail else "",
                        "notice_nature": category["notice_nature"],
                        "bid_type": category["name"],  # 公告类型 (如 招标/资审公告, 中标候选人公示)
                        "category": self._infer_category(item, category),  # 采购分类 (工程类/服务类/货物类/其他)
                        "open_bid_time": "",
                        "province": "甘肃",
                        "city": "兰州",
                        "project_number": detail.get("project_number", "") if detail else "",
                        "content": content,
                        "transaction_result": "",
                        "parent_id": None,
                        "winner": winner,
                        "win_amount": win_amount,
                        "sections": [],
                        "attachments": detail.get("attachments", []) if detail else [],
                    }

                    if self.save_bid(bid_data):
                        saved += 1

                    import time
                    time.sleep(1)

                except Exception as e:
                    logger.error(f"[{self.name}] 处理失败: {record.get('title', '')[:30]}, 错误: {e}")

            import time
            time.sleep(2)

        logger.info(f"[{self.name}] [{cat_name}] 采集完成, 保存 {saved} 条")
        return saved

    def _run_aboutnew_category(self, category, max_pages):
        """运行aboutnew类型的分类采集（招标计划等，使用DES解密+PDF解析）"""
        saved = 0
        cat_name = category["name"]
        path = category["path"]

        logger.info(f"[{self.name}] 开始采集分类: {cat_name}")

        for page in range(1, max_pages + 1):
            if self._should_stop():
                break

            if page == 1:
                url = f"{SITE_BASE}/jygk/{path}/aboutnew.html"
            else:
                url = f"{SITE_BASE}/jygk/{path}/{page}.html"

            logger.info(f"[{self.name}] [{cat_name}] 采集第 {page} 页...")
            html = self.request(url, verify=True)
            if not html:
                continue

            # 解析aboutnew页面列表
            soup = BeautifulSoup(html, "lxml")
            items = []
            for li in soup.find_all("li"):
                a = li.find("a", href=True)
                if a and "detailed" in a.get("href", ""):
                    href = a["href"]
                    title = a.get_text(strip=True)
                    id_match = re.search(r"id=([a-f0-9]+)", href)
                    date_match = re.search(r"发布日期[：:]\s*(\d{4}-\d{2}-\d{2})", title)
                    if id_match:
                        clean_title = re.sub(r"^发布日期[：:]\s*\d{4}-\d{2}-\d{2}", "", title).strip()
                        encrypted_id = id_match.group(1)
                        detail_url = f"http://www.lzztbjd.cn:9002/website/bidding/detailed?id={encrypted_id}"
                        items.append({
                            "title": clean_title,
                            "url": detail_url,
                            "date": date_match.group(1) if date_match else "",
                            "encrypted_id": encrypted_id,
                        })

            if not items:
                break

            logger.info(f"[{self.name}] [{cat_name}] 第 {page} 页找到 {len(items)} 条")

            for item in items:
                if self._should_stop():
                    break
                try:
                    project_id = self._des_decrypt(item["encrypted_id"])
                    item["project_id"] = project_id

                    detail = self._get_project_detail(project_id)
                    if not detail:
                        logger.warning(f"[{self.name}] 获取详情失败: {item['title'][:30]}")
                        continue

                    upload_file = detail.get("uploadFileVo", {})
                    file_url = upload_file.get("url")

                    if not file_url:
                        logger.info(f"[{self.name}] 无PDF文件: {item['title'][:30]}")
                        continue

                    pdf_path = self._download_pdf(file_url, project_id)
                    if not pdf_path:
                        logger.warning(f"[{self.name}] PDF下载失败: {item['title'][:30]}")
                        continue

                    text, tables = self._extract_pdf_text(pdf_path)
                    info = self._parse_bid_info(text, tables, detail)

                    contact = info.get("联系人", "")
                    phone = info.get("联系电话", "")
                    buyer_contact = f"{contact} {phone}".strip() if (contact or phone) else ""

                    sections = []
                    for sec in info.get("标段信息", []):
                        sections.append({
                            "section_name": sec.get("标段类别", ""),
                            "section_number": sec.get("序号", ""),
                            "package_number": "",
                            "bid_document": sec.get("招标范围", ""),
                            "estimated_price": sec.get("合同预估价\n（万元）", sec.get("合同预估价", "")),
                            "section_category": sec.get("标段类别", ""),
                            "bidding_category": sec.get("招标组织形式", ""),
                            "qualification": "",
                            "section_content": "",
                        })

                    original_url = self._build_full_url(upload_file.get("url", ""))
                    file_name = upload_file.get("name", f"{project_id}.pdf")
                    if not file_name.lower().endswith(".pdf"):
                        file_name += ".pdf"

                    attachments = [{"url": original_url, "name": file_name}]

                    bid_data = {
                        "source": self.source_name,
                        "title": item["title"],
                        "url": item["url"],
                        "buyer": info.get("招标人", "") or detail.get("ownerUnit", ""),
                        "buyer_contact": buyer_contact,
                        "agent": info.get("代理机构", ""),
                        "agent_contact": "",
                        "deadline": info.get("计划工期", ""),
                        "budget": info.get("投资额", ""),
                        "publish_date": item.get("date", ""),
                        "bidding_method": info.get("招标方式", ""),
                        "notice_nature": category["notice_nature"],
                        "bid_type": category["name"],  # 公告类型 (如 招标/资审公告, 中标候选人公示)
                        "category": self._infer_category(item, category),  # 采购分类 (工程类/服务类/货物类/其他)
                        "open_bid_time": "",
                        "province": "甘肃",
                        "city": "兰州",
                        "project_number": info.get("项目编号", "") or str(item.get("project_id", "")),
                        "content": info.get("项目概况", ""),
                        "transaction_result": info.get("资金来源", ""),
                        "parent_id": None,
                        "winner": "",
                        "win_amount": "",
                        "sections": sections,
                        "attachments": attachments,
                    }

                    if self.save_bid(bid_data):
                        saved += 1

                    import time
                    time.sleep(1)

                except Exception as e:
                    logger.error(f"[{self.name}] 处理失败: {item.get('title', '')[:30]}, 错误: {e}")

            import time
            time.sleep(2)

        logger.info(f"[{self.name}] [{cat_name}] 采集完成, 保存 {saved} 条")
        return saved

    def run(self, max_pages=5, start_date=None, **kwargs):
        logger.info(f"[{self.name}] 开始采集兰州市公共资源交易中心, 最大页数: {max_pages}, 起始日期: {start_date}")
        total_saved = 0

        for category in CATEGORY_CONFIG:
            if self._should_stop():
                logger.info(f"[{self.name}] 收到停止信号, 中断采集")
                break

            cat_name = category["name"]
            page_type = category["page_type"]

            try:
                if page_type == "aboutnew":
                    saved = self._run_aboutnew_category(category, max_pages)
                else:
                    saved = self._run_search_category(category, max_pages, start_date=start_date)
                total_saved += saved
            except Exception as e:
                logger.error(f"[{self.name}] 分类 {cat_name} 采集异常: {e}")

        logger.info(f"[{self.name}] 全部分类采集完成, 共保存 {total_saved} 条")
        return total_saved
