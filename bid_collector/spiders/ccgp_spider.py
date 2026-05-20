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
        section_tables = soup.select("table")
        for table in section_tables:
            rows = table.select("tr")
            section = {}
            for row in rows:
                cells = row.select("td")
                if len(cells) >= 2:
                    label = cells[0].get_text(strip=True)
                    value = cells[1].get_text(strip=True)
                    if "标段" in label and "名称" in label:
                        section["section_name"] = value
                    elif "包" in label and "编号" in label:
                        section["package_number"] = value
                    elif "估算价" in label or "合同价格" in label or "预算" in label:
                        section["estimated_price"] = value
                    elif "分类" in label and "名称" in label:
                        section["section_category"] = classify_category(value)
                    elif "招标类别" in label:
                        section["bidding_category"] = value
                    elif "资格条件" in label or "资质" in label:
                        section["qualification"] = value
                    elif "标段内容" in label or "采购需求" in label:
                        section["section_content"] = value
            if section:
                sections.append(section)

        if not sections:
            section_matches = re.findall(r"第([一二三四五六七八九十\d]+)[标段包]", text)
            if section_matches:
                for i, _ in enumerate(section_matches):
                    sections.append({
                        "section_name": f"第{section_matches[i]}标段",
                    })

        for section in sections:
            if not section.get("section_category"):
                raw = section.get("section_name", "") + " " + section.get("section_content", "")
                section["section_category"] = classify_category(raw)
            if not section.get("section_content"):
                work = extract_work_content(text)
                if work:
                    section["section_content"] = work

        return sections

    def _extract_attachments(self, soup, page_url):
        attachments = []
        seen_urls = set()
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
        total_saved = 0
        categories = kwargs.get("categories", list(self.LIST_URLS.keys()))
        for category in categories:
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
