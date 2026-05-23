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
from bid_collector.spiders.base import BaseSpider


DES_KEY = b"54367819"
DES_IV = b"54367819"

API_BASE = "http://www.lzztbjd.cn:9002/pro-api"
MAIN_BASE = "http://www.lzztbjd.cn:9002"
LIST_URL = "https://lzggzyjy.lanzhou.gov.cn/jygk/002001/002001010/aboutnew.html"


class LanzhouSpider(BaseSpider):
    def __init__(self):
        super().__init__("lanzhou")
        self.source_name = "兰州市公共资源交易中心"

    def _des_decrypt(self, hex_str):
        ciphertext = binascii.unhexlify(hex_str)
        cipher = DES.new(DES_KEY, DES.MODE_CBC, DES_IV)
        plaintext = unpad(cipher.decrypt(ciphertext), DES.block_size)
        text = plaintext.decode("utf-8")
        try:
            return json.loads(text)
        except Exception:
            return text

    def fetch_list(self, page=1, **kwargs):
        if page == 1:
            url = LIST_URL
        else:
            url = f"https://lzggzyjy.lanzhou.gov.cn/jygk/002001/002001010/{page}.html"
        return self.request(url, verify=True)

    def fetch_detail(self, url):
        return url

    def parse_list(self, html):
        if not html:
            return []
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
                    clean_title = re.sub(
                        r"^发布日期[：:]\s*\d{4}-\d{2}-\d{2}", "", title
                    ).strip()
                    encrypted_id = id_match.group(1)
                    detail_url = f"http://www.lzztbjd.cn:9002/website/bidding/detailed?id={encrypted_id}"
                    items.append(
                        {
                            "title": clean_title,
                            "url": detail_url,
                            "date": date_match.group(1) if date_match else "",
                            "encrypted_id": encrypted_id,
                        }
                    )
        return items

    def parse_detail(self, html, url):
        return {"url": url}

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
        full_url = f"{MAIN_BASE}{file_url}"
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

        m = re.search(
            r"(?:招标人|采购人|业主|建设单位)[（(][^)）]*[)）]?[：:]\s*(.+)", text
        )
        if m:
            info["招标人"] = m.group(1).strip()

        m = re.search(r"(?:招标代理|代理机构|招标代理机构)[：:]\s*(.+)", text)
        if m:
            info["代理机构"] = m.group(1).strip()

        m = re.search(
            r"(?:合同预估价|投资额|预算|项目总投资|估算总投资|概算|控制价|预算金额)[：:]*\s*([\d,.]+\s*万?元?)",
            text,
        )
        if m:
            info["投资额"] = m.group(1).strip()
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

        m = re.search(
            r"(?:招标方式|采购方式|招标组织形式)[：:\s]+(.+?)$", text, re.MULTILINE
        )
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
                        for data_row in table[ri + 1 :]:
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

    def run(self, max_pages=5, **kwargs):
        logger.info(f"[{self.name}] 开始采集兰州市公共资源交易中心, 最大页数: {max_pages}")
        total_saved = 0

        for page in range(1, max_pages + 1):
            if self._should_stop():
                logger.info(f"[{self.name}] 收到停止信号, 中断采集")
                break

            logger.info(f"[{self.name}] 正在采集第 {page} 页...")
            html = self.fetch_list(page=page, **kwargs)
            if not html:
                logger.warning(f"[{self.name}] 第 {page} 页获取失败, 跳过")
                continue

            items = self.parse_list(html)
            if not items:
                logger.info(f"[{self.name}] 第 {page} 页无数据, 停止采集")
                break

            logger.info(f"[{self.name}] 第 {page} 页找到 {len(items)} 条")

            for item in items:
                if self._should_stop():
                    logger.info(f"[{self.name}] 收到停止信号, 中断采集")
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
                        sections.append(
                            {
                                "section_name": sec.get("标段类别", ""),
                                "section_number": sec.get("序号", ""),
                                "package_number": "",
                                "bid_document": sec.get("招标范围", ""),
                                "estimated_price": sec.get(
                                    "合同预估价\n（万元）", sec.get("合同预估价", "")
                                ),
                                "section_category": sec.get("标段类别", ""),
                                "bidding_category": sec.get("招标组织形式", ""),
                                "qualification": "",
                                "section_content": "",
                            }
                        )

                    original_url = f"{MAIN_BASE}{upload_file.get('url', '')}"
                    file_name = upload_file.get("name", f"{project_id}.pdf")
                    if not file_name.lower().endswith(".pdf"):
                        file_name += ".pdf"
                    file_size = (
                        os.path.getsize(pdf_path) if os.path.exists(pdf_path) else 0
                    )

                    attachments = [
                        {
                            "url": original_url,
                            "name": file_name,
                        }
                    ]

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
                        "supervisor": "",
                        "notice_nature": "招标计划",
                        "bid_type": "工程类",
                        "open_bid_time": "",
                        "province": "甘肃",
                        "city": "兰州",
                        "project_number": info.get("项目编号", "") or str(item.get("project_id", "")),
                        "content": info.get("项目概况", ""),
                        "transaction_result": info.get("资金来源", ""),
                        "correction_content": "",
                        "open_bid_record": "",
                        "parent_id": None,
                        "winner": "",
                        "win_amount": "",
                        "sections": sections,
                        "attachments": attachments,
                    }

                    if self.save_bid(bid_data):
                        total_saved += 1

                    import time
                    time.sleep(1)

                except Exception as e:
                    logger.error(
                        f"[{self.name}] 处理失败: {item.get('title', '')[:30]}, 错误: {e}"
                    )

            if self._should_stop():
                break

            import time
            time.sleep(2)

        logger.info(f"[{self.name}] 采集完成, 共保存 {total_saved} 条")
        return total_saved
