import os
import re
from datetime import datetime
from bs4 import BeautifulSoup
from loguru import logger
from bid_collector.spiders.base import BaseSpider, clean_content
from bid_collector.utils.regions import extract_region


CATEGORY_MAP = {
    "服务": "服务类",
    "货物": "货物类",
    "工程": "工程类",
    "施工": "工程类",
    "监理": "服务类",
    "设计": "服务类",
    "咨询": "服务类",
    "采购": "货物类",
    "设备": "货物类",
    "材料": "货物类",
    "信息化": "服务类",
    "软件": "货物类",
    "维修": "工程类",
    "改造": "工程类",
    "建设": "工程类",
}


def classify_category(text):
    if not text:
        return "其他类"
    for keyword, category in CATEGORY_MAP.items():
        if keyword in text:
            return category
    return "其他类"


def extract_work_content(text):
    if not text:
        return None
    patterns = [
        r"(?:采购需求|项目需求|工作内容|工作范围|服务内容|服务范围|采购内容)[：:]\s*([^\n]{10,200})",
        r"(?:项目概况|项目简介|项目背景)[：:]\s*([^\n]{10,200})",
        r"(?:一、项目[概基本]况|一、采购需求|一、项目需求)\s*\n?\s*([^\n]{10,200})",
    ]
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            return m.group(1).strip()
    return None


class CcgpSpider(BaseSpider):
    SOURCE = "中国政府采购网"
    LIST_URLS = {
        "gkzb": "https://www.ccgp.gov.cn/cggg/zygg/gkzb/",
        "zbgg": "https://www.ccgp.gov.cn/cggg/zygg/zbgg/",
        "gkzb_df": "https://www.ccgp.gov.cn/cggg/dfgg/gkzb/",
        "zbgg_df": "https://www.ccgp.gov.cn/cggg/dfgg/zbgg/",
    }
    BID_TYPE_MAP = {
        "gkzb": "招标公告",
        "zbgg": "中标公告",
        "gkzb_df": "招标公告",
        "zbgg_df": "中标公告",
    }

    def __init__(self):
        super().__init__(self.SOURCE)

    def fetch_list(self, page=1, **kwargs):
        category = kwargs.get("category", "gkzb")
        base_url = self.LIST_URLS.get(category, self.LIST_URLS["gkzb"])
        if page == 1:
            url = base_url
        else:
            url = base_url + f"index_{page - 1}.htm"
        return self.request(url)

    def fetch_detail(self, url):
        if url and not url.startswith("http"):
            url = "https://www.ccgp.gov.cn" + url.lstrip("./")
        return self.request(url)

    def parse_list(self, html):
        if not html:
            return []
        soup = BeautifulSoup(html, "lxml")
        items = []
        list_items = soup.select("ul.c_list_bid li")
        if not list_items:
            list_items = soup.select("ul.vT_z_list li, ul.vF_z_list li")
        if not list_items:
            list_items = soup.select("li.vT_z_list_line01")

        category = getattr(self, "_current_category", "gkzb")

        for li in list_items:
            try:
                a_tag = li.select_one("a")
                if not a_tag:
                    continue
                title = a_tag.get_text(strip=True)
                href = a_tag.get("href", "")
                if href and not href.startswith("http"):
                    if href.startswith("./"):
                        base_url = self.LIST_URLS.get(category, self.LIST_URLS["gkzb"])
                        href = base_url + href.lstrip("./")
                    elif href.startswith("/"):
                        href = "https://www.ccgp.gov.cn" + href
                    else:
                        base_url = self.LIST_URLS.get(category, self.LIST_URLS["gkzb"])
                        href = base_url + href

                publish_date = None
                ems = li.select("em")
                for em in ems:
                    em_text = em.get_text(strip=True)
                    parsed = self._parse_date(em_text)
                    if parsed:
                        publish_date = parsed
                        break

                items.append({
                    "title": title,
                    "url": href,
                    "publish_date": publish_date,
                    "bid_type": self.BID_TYPE_MAP.get(category, None),
                    "buyer": None,
                    "buyer_contact": None,
                    "agent": None,
                    "agent_contact": None,
                    "deadline": None,
                    "budget": None,
                    "bidding_method": "公开招标",
                    "supervisor": None,
                    "notice_nature": "正常公告",
                    "open_bid_time": None,
                    "content": None,
                    "transaction_result": None,
                    "sections": [],
                })
            except Exception as e:
                logger.error(f"解析列表项失败: {e}")
        return items

    def parse_detail(self, html, url):
        if not html:
            return {}
        soup = BeautifulSoup(html, "lxml")
        result = {"notice_nature": "正常公告", "bidding_method": "公开招标"}

        pub_date_meta = soup.select_one("meta[name='PubDate']")
        if pub_date_meta:
            date_text = pub_date_meta.get("content", "")
            result["publish_date"] = self._parse_date(date_text)

        summary_table = soup.select_one("div.table table")
        if summary_table:
            result.update(self._parse_summary_table(summary_table))

        content_div = soup.select_one("div.vF_detail_content")
        if content_div:
            result["content"] = clean_content(content_div)
        else:
            content_div = soup.select_one("div.vT_z_main, div.vF_z_main, div.article-content")
            if content_div:
                result["content"] = clean_content(content_div)
            else:
                body = soup.select_one("body")
                if body:
                    result["content"] = clean_content(body)[:5000]

        text = result.get("content", "")
        result.update(self._extract_from_text(text))

        sections = self._parse_sections(soup, text)
        if sections:
            result["sections"] = sections

        attachments = self._extract_attachments(soup, url)
        if attachments:
            result["attachments"] = attachments

        return result

    def _parse_summary_table(self, table):
        result = {}
        rows = table.select("tr")
        for row in rows:
            cells = row.select("td")
            pairs = []
            if len(cells) >= 2:
                pairs.append((cells[0].get_text(strip=True), cells[1].get_text(strip=True)))
            if len(cells) >= 4:
                pairs.append((cells[2].get_text(strip=True), cells[3].get_text(strip=True)))
            for label, value in pairs:
                if "联系方式" in label or "地址" in label:
                    if "采购单位联系方式" in label or "采购人联系" in label:
                        result["buyer_contact"] = (result.get("buyer_contact", "") + " " + value).strip()
                    elif "代理机构联系方式" in label or "代理机构联系" in label:
                        result["agent_contact"] = (result.get("agent_contact", "") + " " + value).strip()
                elif "项目联系人" in label:
                    result["buyer_contact"] = (result.get("buyer_contact", "") + " " + value).strip()
                elif "项目联系电话" in label:
                    result["buyer_contact"] = (result.get("buyer_contact", "") + " " + value).strip()
                elif "采购单位" in label:
                    result["buyer"] = value
                elif "采购人名称" in label:
                    result["buyer"] = value
                elif "采购人联系人" in label:
                    result["buyer_contact"] = (result.get("buyer_contact", "") + " " + value).strip()
                elif "采购人联系电话" in label:
                    result["buyer_contact"] = (result.get("buyer_contact", "") + " " + value).strip()
                elif "代理机构名称" in label:
                    result["agent"] = value
                elif "代理机构联系人" in label:
                    result["agent_contact"] = (result.get("agent_contact", "") + " " + value).strip()
                elif "代理机构联系电话" in label:
                    result["agent_contact"] = (result.get("agent_contact", "") + " " + value).strip()
                elif "公告时间" in label:
                    result["publish_date"] = self._parse_date(value)
                elif "开标时间" in label:
                    result["open_bid_time"] = value
                elif "预算金额" in label:
                    result["budget"] = value
                elif "采购方式" in label:
                    result["bidding_method"] = value
                elif "同级财政" in label or "监督" in label:
                    result["supervisor"] = value
                elif "项目编号" in label or "采购项目编号" in label:
                    result["project_number"] = value
                elif "招标文件编号" in label or "招标编号" in label or "采购编号" in label:
                    result["tender_number"] = value
        return result

    def _extract_from_text(self, text):
        result = {}
        if not text:
            return result

        if not result.get("buyer"):
            m = re.search(r"(?:采购单位|采购人|招标人)[名称]*[：:]\s*([^\s,，。；;\n]+)", text)
            if m:
                result["buyer"] = m.group(1).strip()

        if not result.get("buyer_contact"):
            m = re.search(r"(?:采购单位|采购人)[^\n]*?联系人[：:]\s*([^\s,，。；;\n]+)", text)
            if m:
                result["buyer_contact"] = m.group(1).strip()
            m = re.search(r"(?:采购单位|采购人)[^\n]*?联系电话[：:]\s*([^\s,，。；;\n]+)", text)
            if m:
                existing = result.get("buyer_contact", "")
                result["buyer_contact"] = f"{existing} {m.group(1).strip()}".strip()

        if not result.get("agent"):
            m = re.search(r"(?:代理机构|招标代理)[名称]*[：:]\s*([^\s,，。；;\n]+)", text)
            if m:
                result["agent"] = m.group(1).strip()

        if not result.get("agent_contact"):
            m = re.search(r"代理机构[^\n]*?联系人[：:]\s*([^\s,，。；;\n]+)", text)
            if m:
                result["agent_contact"] = m.group(1).strip()
            m = re.search(r"代理机构[^\n]*?联系电话[：:]\s*([^\s,，。；;\n]+)", text)
            if m:
                existing = result.get("agent_contact", "")
                result["agent_contact"] = f"{existing} {m.group(1).strip()}".strip()

        if not result.get("budget"):
            budget_patterns = [
                r"(?:预算金额|项目预算|最高限价|预算)[：:]\s*([\d,]+\.?\d*\s*万?元)",
                r"(?:中标|成交).{0,4}金额[：:]*\s*\n?\s*([\d,]+\.?\d*\s*元)",
                r"金额[（(]元[）)][：:]*\s*\n?\s*([\d,]+\.?\d*)",
                r"(?:投标最高限价|预算金额|项目预算|最高限价|预算|投资额)[：:]\s*([\d,]+\.?\d*\s*万?元?)",
                r"(?:中标|成交)\s*金额[：:]*\s*([\d,]+\.?\d*\s*元)",
            ]
            for pat in budget_patterns:
                m = re.search(pat, text)
                if m:
                    result["budget"] = m.group(1).strip()
                    break

        if not result.get("deadline"):
            m = re.search(
                r"(?:截止时间|递交.*?截止时间|投标截止时间)[：:]\s*(\d{4}年\d{1,2}月\d{1,2}日\s*\d{1,2}[时:点]\d{1,2}分?)",
                text,
            )
            if m:
                result["deadline"] = m.group(1).strip()

        if not result.get("open_bid_time"):
            m = re.search(
                r"开标时间[：:]\s*(\d{4}年\d{1,2}月\d{1,2}日\s*\d{1,2}[时:点]\d{1,2}分?)",
                text,
            )
            if m:
                result["open_bid_time"] = m.group(1).strip()

        if not result.get("bidding_method"):
            m = re.search(r"(?:采购方式|招标方式)[：:]\s*(\S+)", text)
            if m:
                result["bidding_method"] = m.group(1).strip()

        if not result.get("supervisor"):
            m = re.search(r"(?:监督部门|监管部门|同级财政)[名称]*[：:]\s*([^\s,，。；;\n]+)", text)
            if m:
                result["supervisor"] = m.group(1).strip()

        if not result.get("project_number"):
            patterns = [
                r"(?:项目编号|采购项目编号)[：:]\s*([A-Z0-9\-_/（）\(\)]{5,50})",
                r"(?:项目编号)[：:]*\s*\n?\s*([A-Z0-9\-_/（）\(\)]{5,50})",
            ]
            for pat in patterns:
                m = re.search(pat, text)
                if m:
                    result["project_number"] = m.group(1).strip()
                    break

        if not result.get("tender_number"):
            patterns = [
                r"(?:招标文件编号|招标编号|采购编号)[：:]\s*([A-Z0-9\-_/（）\(\)]{3,50})",
                r"(?:招标文件编号|招标编号)[：:]*\s*\n?\s*([A-Z0-9\-_/（）\(\)]{3,50})",
            ]
            for pat in patterns:
                m = re.search(pat, text)
                if m:
                    result["tender_number"] = m.group(1).strip()
                    break

        if result.get("notice_nature") == "正常公告" or not result.get("notice_nature"):
            if "竞争性磋商" in text[:300]:
                result["notice_nature"] = "竞争性磋商"
            elif "竞争性谈判" in text[:300]:
                result["notice_nature"] = "竞争性谈判"
            elif "邀请招标" in text[:300]:
                result["notice_nature"] = "邀请招标"
            elif "询价" in text[:300]:
                result["notice_nature"] = "询价"
            elif "公开招标" in text[:300]:
                result["notice_nature"] = "正常公告"

        province, city = extract_region(text)
        if province:
            result["province"] = province
        if city:
            result["city"] = city

        return result

    def _parse_sections(self, soup, text):
        sections = []
        seen_sections = set()

        summary_labels = {"采购项目名称", "品目", "采购单位", "行政区域", "公告时间",
                         "项目联系人", "项目联系电话", "采购单位地址", "采购单位联系方式",
                         "代理机构名称", "代理机构地址", "代理机构联系方式", "获取招标文件",
                         "开标时间", "开标地点", "招标文件售价", "评审专家",
                         "总中标金额", "公告期限", "附件", "公告信息", "联系人及联系方式"}

        for table in soup.select("table"):
            rows = table.select("tr")
            if not rows:
                continue

            first_data_cells = rows[0].select("td")
            if not first_data_cells:
                continue

            first_cell_text = first_data_cells[0].get_text(strip=True)
            is_summary = first_cell_text in summary_labels or len(first_data_cells) == 1

            if is_summary:
                continue

            header_texts = [c.get_text(strip=True) for c in first_data_cells]
            is_multi_col = len(first_data_cells) >= 3

            if is_multi_col:
                col_map = {}
                for idx, h in enumerate(header_texts):
                    if ("标段" in h and "名称" in h) or "合同包名称" in h or ("包" in h and "名称" in h and "编" not in h):
                        col_map["section_name"] = idx
                    elif "包号" in h or ("包" in h and "编号" in h) or "标段编号" in h:
                        col_map["package_number"] = idx
                    elif "估算" in h or "预算金额" in h or "合同" in h and "价" in h:
                        col_map["estimated_price"] = idx
                    elif "分类" in h:
                        col_map["section_category"] = idx
                    elif "招标类别" in h:
                        col_map["bidding_category"] = idx
                    elif "招标文件" in h:
                        col_map["bid_document"] = idx
                    elif "资格" in h or "资质" in h:
                        col_map["qualification"] = idx
                    elif "标段内容" in h or "采购需求" in h:
                        col_map["section_content"] = idx
                    elif "供应商" in h:
                        col_map["supplier"] = idx
                    elif "服务名称" in h or "货物名称" in h or "合同包名称" in h:
                        col_map["service_name"] = idx
                    elif "包组或产品名称" in h:
                        col_map["package_name"] = idx
                    elif "服务范围" in h or "货物范围" in h:
                        col_map["service_scope"] = idx
                    elif "服务要求" in h or "货物要求" in h or h == "要求":
                        col_map["service_requirement"] = idx
                    elif "服务时间" in h:
                        col_map["service_time"] = idx
                    elif "服务标准" in h:
                        col_map["service_standard"] = idx
                    elif "序号" in h:
                        col_map["seq"] = idx
                    elif "最高限价" in h:
                        col_map["max_price"] = idx
                    elif "备注" in h:
                        col_map["remark"] = idx

                for row in rows[1:]:
                    cells = row.select("td")
                    if len(cells) < 2:
                        continue

                    all_empty = all(c.get_text(strip=True) == "" for c in cells)
                    if all_empty:
                        continue

                    is_header_row = True
                    for c in cells:
                        t = c.get_text(strip=True)
                        if t and t not in header_texts:
                            is_header_row = False
                            break
                    if is_header_row and len(cells) == len(first_data_cells):
                        continue

                    section = {}
                    for field, col_idx in col_map.items():
                        if col_idx < len(cells):
                            val = cells[col_idx].get_text(strip=True)
                            if val and val != "-":
                                if field == "section_category":
                                    section[field] = classify_category(val)
                                elif field == "supplier":
                                    section.setdefault("section_content", "")
                                    if section["section_content"]:
                                        section["section_content"] += "; 中标人: " + val
                                    else:
                                        section["section_content"] = "中标人: " + val
                                elif field == "package_name":
                                    if not section.get("section_name"):
                                        section["section_name"] = "第" + val + "标段"
                                elif field == "seq":
                                    section["section_name"] = "第" + val + "标段"
                                elif field == "max_price":
                                    if not section.get("estimated_price"):
                                        section["estimated_price"] = val
                                elif field == "remark":
                                    section.setdefault("section_content", "")
                                    if section["section_content"]:
                                        section["section_content"] += "; 备注: " + val
                                    else:
                                        section["section_content"] = "备注: " + val
                                elif field in ("service_name", "service_scope", "service_requirement", "service_time", "service_standard"):
                                    if val and val not in ("详见招标文件", "详见招标文件。"):
                                        section.setdefault("section_content", "")
                                        label_map = {
                                            "service_name": "服务名称",
                                            "service_scope": "服务范围",
                                            "service_requirement": "服务要求",
                                            "service_time": "服务时间",
                                            "service_standard": "服务标准",
                                        }
                                        section["section_content"] += label_map.get(field, "") + ": " + val + "; "
                                else:
                                    section[field] = val

                    if section:
                        key = section.get("section_name", "") + section.get("package_number", "") + section.get("estimated_price", "")
                        if not key:
                            content_snippet = (section.get("section_content", "") or "")[:30]
                            key = content_snippet
                        if key and key not in seen_sections:
                            seen_sections.add(key)
                            sections.append(section)
                        elif not key:
                            sections.append(section)
            else:
                section = {}
                is_section_table = False
                for row in rows:
                    cells = row.select("td")
                    if len(cells) >= 2:
                        label = cells[0].get_text(strip=True)
                        value = cells[1].get_text(strip=True)
                        if label in summary_labels:
                            is_section_table = False
                            break
                        if "标段" in label and "名称" in label:
                            is_section_table = True
                            section["section_name"] = value
                        elif "包" in label and "编号" in label:
                            is_section_table = True
                            section["package_number"] = value
                        elif ("估算" in label or "合同价格" in label) and "预算" not in label:
                            is_section_table = True
                            section["estimated_price"] = value
                        elif "分类" in label and "名称" in label:
                            is_section_table = True
                            section["section_category"] = classify_category(value)
                        elif "招标类别" in label:
                            is_section_table = True
                            section["bidding_category"] = value
                        elif "资格条件" in label or "资质" in label:
                            is_section_table = True
                            section["qualification"] = value
                        elif "标段内容" in label or "采购需求" in label:
                            is_section_table = True
                            section["section_content"] = value

                if is_section_table and section:
                    key = section.get("section_name", "") + section.get("package_number", "")
                    if key not in seen_sections:
                        seen_sections.add(key)
                        sections.append(section)

        if not sections:
            section_matches = re.findall(r"第([一二三四五六七八九十\d]+)[标段包]", text)
            if section_matches:
                seen_names = set()
                for match in section_matches:
                    name = f"第{match}标段"
                    if name not in seen_names:
                        seen_names.add(name)
                        section = {"section_name": name}
                        winner_pattern = re.search(
                            re.escape(name) + r"[：:]*\s*([^\s,，。；;\n（(（]+(?:公司|集团|有限|部|院|所|处|中心)[^\s,，。；;\n）)）]*)",
                            text
                        )
                        if winner_pattern:
                            section["section_content"] = f"中标人: {winner_pattern.group(1).strip()}"
                        price_pattern = re.search(
                            re.escape(name) + r"[：:]*.*?((?:投标报价|折扣)[（(]*[^；;\n]{3,30})",
                            text
                        )
                        if price_pattern:
                            existing = section.get("section_content", "")
                            section["section_content"] = f"{existing}; 报价: {price_pattern.group(1).strip()}" if existing else f"报价: {price_pattern.group(1).strip()}"
                        sections.append(section)

        for section in sections:
            if not section.get("section_category"):
                raw = section.get("section_name", "") + " " + section.get("section_content", "")
                section["section_category"] = classify_category(raw)

        return sections

    def _extract_attachments(self, soup, page_url):
        attachments = []
        seen_urls = set()

        for a in soup.select("a.bizDownload"):
            att_id = a.get("id", "").strip()
            text = a.get_text(strip=True)
            if not att_id:
                continue
            href = "http://download.ccgp.gov.cn/oss/download?uuid=" + att_id
            if href in seen_urls:
                continue
            file_name = text if text and len(text) < 200 else att_id
            seen_urls.add(href)
            attachments.append({"url": href, "name": file_name})

        for a in soup.select("a[href]"):
            href = a.get("href", "").strip()
            text = a.get_text(strip=True)
            if not href or href.startswith("#") or href.startswith("javascript"):
                continue
            if href in seen_urls:
                continue

            is_attachment = False
            ext = os.path.splitext(href.split("?")[0])[1].lower()
            if ext in {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".zip", ".rar", ".7z", ".ppt", ".pptx"}:
                is_attachment = True
            elif any(kw in text for kw in ["下载", "附件", "招标文件", "文件"]):
                if ext in {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".zip", ".rar", ".7z", ".ppt", ".pptx", ""}:
                    is_attachment = True

            if not is_attachment:
                continue

            if not href.startswith("http"):
                if href.startswith("/"):
                    href = "https://www.ccgp.gov.cn" + href
                elif href.startswith("./"):
                    base = page_url.rsplit("/", 1)[0]
                    href = base + "/" + href.lstrip("./")
                else:
                    base = page_url.rsplit("/", 1)[0]
                    href = base + "/" + href

            file_name = text if text and len(text) < 200 else href.split("/")[-1].split("?")[0]
            seen_urls.add(href)
            attachments.append({"url": href, "name": file_name})

        return attachments

    def run(self, max_pages=5, **kwargs):
        self._warm_up("https://www.ccgp.gov.cn/")
        total_saved = 0
        categories = kwargs.get("categories", list(self.LIST_URLS.keys()))
        for category in categories:
            if self._should_stop():
                logger.info(f"[{self.name}] 收到停止信号, 跳过分类 {category}")
                break
            self._current_category = category
            kwargs["category"] = category
            logger.info(f"[{self.name}] 采集分类: {category}")
            total_saved += super().run(max_pages=max_pages, **kwargs)
        return total_saved

    @staticmethod
    def _parse_date(date_str):
        if not date_str:
            return None
        date_str = date_str.strip()
        for fmt in (
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%Y-%m-%d",
            "%Y.%m.%d",
            "%Y年%m月%d日 %H:%M",
            "%Y年%m月%d日",
        ):
            try:
                return datetime.strptime(date_str, fmt)
            except ValueError:
                continue
        match = re.search(r"(\d{4}[-./]\d{1,2}[-./]\d{1,2})", date_str)
        if match:
            for fmt in ("%Y-%m-%d", "%Y.%m.%d"):
                try:
                    return datetime.strptime(match.group(1), fmt)
                except ValueError:
                    continue
        return None
