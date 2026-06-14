import os
import json
import re
from datetime import datetime
from bs4 import BeautifulSoup
from loguru import logger
from bid_collector.spiders.base import BaseSpider, clean_content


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


class CebSpider(BaseSpider):
    SOURCE = "中国招标投标公共服务平台"
    API_URL = "http://bulletin.cebpubservice.com/cutominfobroker/queryOptimizerBulletinInfo/getOptBulletinInfoList.do"

    def __init__(self):
        super().__init__(self.SOURCE)

    def fetch_list(self, page=1, **kwargs):
        data = {
            "pageNo": str(page),
            "pageSize": "20",
            "category_id": kwargs.get("category_id", ""),
            "bulletin_type": kwargs.get("bulletin_type", ""),
            "source_type": kwargs.get("source_type", ""),
            "region_id": kwargs.get("region_id", ""),
            "industry_id": kwargs.get("industry_id", ""),
            "keyword": kwargs.get("keyword", ""),
            "start_date": kwargs.get("start_date", ""),
            "end_date": kwargs.get("end_date", ""),
        }
        try:
            # 走 self.request() 自动应用代理 + 完整 headers + 限流重试
            return self.request(self.API_URL, method="POST", data=data, encoding="utf-8")
        except Exception as e:
            logger.error(f"[{self.name}] 请求列表失败: {e}")
            return None

    def fetch_detail(self, url):
        return self.request(url)

    def parse_list(self, html):
        if not html:
            return []
        try:
            data = json.loads(html)
        except json.JSONDecodeError:
            logger.warning(f"[{self.name}] 列表页非JSON格式")
            return []

        items = []
        records = data.get("data", {}).get("list", [])
        if not records:
            records = data.get("rows", [])
        if not records:
            return []

        for record in records:
            try:
                detail_id = record.get("id", "")
                title = record.get("bulletin_name", record.get("title", ""))
                publish_date_str = record.get("publish_date", record.get("release_date", ""))
                publish_date = self._parse_date(publish_date_str)
                bulletin_type = record.get("bulletin_type_name", record.get("bulletin_type", ""))
                industry = record.get("industry_name", record.get("industry", ""))
                source_platform = record.get("source_name", record.get("source", ""))

                detail_url = ""
                if detail_id:
                    detail_url = f"http://bulletin.cebpubservice.com/cutominfobroker/queryOptimizerBulletinInfo/getOptBulletinInfoDetail.do?id={detail_id}"

                items.append({
                    "title": title,
                    "url": detail_url or f"ceb://{detail_id}",
                    "publish_date": publish_date,
                    "bid_type": bulletin_type or None,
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
        result = {"notice_nature": "正常公告", "bidding_method": "公开招标"}
        try:
            data = json.loads(html)
            content_data = data.get("data", data)
            if isinstance(content_data, dict):
                result["content"] = content_data.get("bulletin_content", content_data.get("content", ""))
                result["buyer"] = content_data.get("tenderer", content_data.get("buyer"))
                result["agent"] = content_data.get("agency", content_data.get("agent"))
                result["budget"] = content_data.get("budget", content_data.get("budget_amount"))
                if not result.get("publish_date"):
                    date_str = content_data.get("publish_date", content_data.get("release_date"))
                    result["publish_date"] = self._parse_date(date_str)
        except json.JSONDecodeError:
            pass

        soup = BeautifulSoup(html, "lxml")
        content_div = soup.select_one("div.detail-content, div.article-content, div.content")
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

    def _extract_from_text(self, text):
        result = {}
        if not text:
            return result

        m = re.search(r"(?:招标人|采购人)[名称]*[：:]\s*([^\s,，。；;\n]+)", text)
        if m:
            result["buyer"] = m.group(1).strip()

        m = re.search(r"(?:招标人|采购人)[^\n]*?联系电话[：:]\s*([^\s,，。；;\n]+)", text)
        if m:
            result["buyer_contact"] = m.group(1).strip()

        m = re.search(r"(?:代理机构|招标代理)[名称]*[：:]\s*([^\s,，。；;\n]+)", text)
        if m:
            result["agent"] = m.group(1).strip()

        m = re.search(r"代理机构[^\n]*?联系电话[：:]\s*([^\s,，。；;\n]+)", text)
        if m:
            result["agent_contact"] = m.group(1).strip()

        # 兼容: 控制价/最高限价/预算金额/招标控制价/采购预算 等多种键名 + "人民币" / "RMB" / "￥" 前缀
        budget_keys_alt = (
            r"(?:招标控制价|投标最高限价|最高投标限价|采购预算|项目总预算"
            r"|预算金额|项目预算|最高限价|预算|投资额|控制价|估算价|合同价格|概算|限价)"
        )
        m = re.search(
            budget_keys_alt + r"[：:]\s*(?:人民币|RMB|￥)?\s*([\d,]+\.?\d*\s*万?元?)",
            text,
        )
        if m:
            result["budget"] = re.sub(r"\s+", "", m.group(1).strip())

        m = re.search(r"(?:中标|成交).{0,4}金额[：:]*\s*\n?\s*([\d,]+\.?\d*\s*元)", text)
        if not result.get("budget") and m:
            result["budget"] = m.group(1).strip()

        m = re.search(r"金额[（(]元[）)][：:]*\s*\n?\s*([\d,]+\.?\d*)", text)
        if not result.get("budget") and m:
            result["budget"] = m.group(1).strip() + "元"

        m = re.search(
            r"(?:截止时间|投标截止时间)[：:]\s*(\d{4}年\d{1,2}月\d{1,2}日\s*\d{1,2}[时:点]\d{1,2}分?)",
            text,
        )
        if m:
            result["deadline"] = m.group(1).strip()

        m = re.search(
            r"开标时间[：:]\s*(\d{4}年\d{1,2}月\d{1,2}日\s*\d{1,2}[时:点]\d{1,2}分?)",
            text,
        )
        if m:
            result["open_bid_time"] = m.group(1).strip()

        m = re.search(r"(?:招标方式|采购方式)[：:]\s*(\S+)", text)
        if m:
            result["bidding_method"] = m.group(1).strip()

        m = re.search(r"(?:监督部门|监管部门)[名称]*[：:]\s*([^\s,，。；;\n]+)", text)
        if m:
            result["supervisor"] = m.group(1).strip()

        return result

    def _parse_sections(self, soup, text):
        sections = []
        tables = soup.select("table")
        for table in tables:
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
                    href = "http://bulletin.cebpubservice.com" + href
                else:
                    base = page_url.rsplit("/", 1)[0]
                    href = base + "/" + href

            file_name = text if text and len(text) < 200 else href.split("/")[-1].split("?")[0]
            seen_urls.add(href)
            attachments.append({"url": href, "name": file_name})

        return attachments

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
        for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y年%m月%d日"):
            try:
                return datetime.strptime(date_str, fmt)
            except ValueError:
                continue
        return None
