import os
import re
import json
import time
from datetime import datetime
from bs4 import BeautifulSoup
from loguru import logger
from bid_collector.spiders.base import BaseSpider, clean_content
from bid_collector.config import REQUEST_TIMEOUT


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


DEAL_CLASSIFY_MAP = {
    "01": "工程建设",
    "02": "政府采购",
    "03": "土地使用权",
    "04": "矿业权",
    "05": "国有产权",
    "21": "碳排放权",
    "22": "排污权",
    "23": "药品采购",
    "24": "二类疫苗",
    "25": "林权",
    "90": "其他",
}

INFORMATION_TYPE_MAP = {
    "0101": "招标/资审公告",
    "0102": "开标记录",
    "0103": "招标/资审文件澄清",
    "0104": "交易结果公示",
    "0201": "招标公告",
    "0202": "中标公告",
    "0203": "更正公告",
    "0301": "招拍挂公告",
    "0302": "成交宗地",
    "0501": "信息披露",
    "0502": "交易结果",
    "9001": "交易公告",
    "9002": "成交公示",
}

DEAL_STAGE_MAP = {
    "0101": "工程建设-招标/资审公告",
    "0102": "工程建设-开标记录",
    "0103": "工程建设-文件澄清",
    "0104": "工程建设-交易结果公示",
    "0201": "政府采购-招标公告",
    "0202": "政府采购-中标公告",
    "0203": "政府采购-更正公告",
}

DEFAULT_CATEGORIES = [
    # 只按 DEAL_CLASSIFY (业务类型) 分组, 不设 DEAL_STAGE
    # 这样 API 返回该业务类型下所有阶段 (招标/中标/澄清/公示) 的混合数据
    # 每个业务类型单独翻页, 避开 total=1000 的硬上限
    {"deal_classify": "01", "deal_stage": "",  "label": "工程建设 (全阶段)"},
    {"deal_classify": "02", "deal_stage": "",  "label": "政府采购 (全阶段)"},
    {"deal_classify": "03", "deal_stage": "",  "label": "土地使用权 (全阶段)"},
    {"deal_classify": "04", "deal_stage": "",  "label": "矿业权 (全阶段)"},
    {"deal_classify": "05", "deal_stage": "",  "label": "国有产权 (全阶段)"},
    {"deal_classify": "25", "deal_stage": "",  "label": "林权 (全阶段)"},
    {"deal_classify": "90", "deal_stage": "",  "label": "其他 (全阶段)"},
]


class GgzySpider(BaseSpider):
    SOURCE = "全国公共资源交易平台"
    API_URL = "https://www.ggzy.gov.cn/information/pubTradingInfo/getTradList"
    BASE_URL = "https://www.ggzy.gov.cn"

    def __init__(self):
        super().__init__(self.SOURCE)
        self.session.headers.update({
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": "https://www.ggzy.gov.cn/deal/dealList.html",
            "Origin": "https://www.ggzy.gov.cn",
        })

    def fetch_list(self, page=1, **kwargs):
        form_data = {
            "PAGENUMBER": str(page),
            "SOURCE_TYPE": kwargs.get("source_type", "1"),
        }
        deal_classify = kwargs.get("deal_classify", "")
        if deal_classify:
            form_data["DEAL_CLASSIFY"] = deal_classify
        deal_stage = kwargs.get("deal_stage", "")
        if deal_stage:
            form_data["DEAL_STAGE"] = deal_stage

        # 走 self.request() 自动应用代理 + 完整 headers + 限流重试
        return self.request(
            self.API_URL, method="POST", data=form_data, verify=False
        )

    def fetch_detail(self, url):
        if not url.startswith("http"):
            url = self.BASE_URL + url
        return self.request(url, verify=False)

    def parse_list(self, html):
        if not html:
            return []
        try:
            data = json.loads(html)
        except json.JSONDecodeError:
            logger.warning(f"[{self.name}] 列表数据非JSON格式, 原文: {html[:200]}")
            return []

        code = data.get("code")
        if code != 200:
            # 记录完整响应体（截断）便于诊断
            raw = html[:500] if html else ""
            msg = data.get("message") or data.get("msg") or ""
            logger.warning(
                f"[{self.name}] API返回错误: code={code}, msg={msg!r}, "
                f"body[:500]={raw!r}"
            )
            # code=800 通常是限流/校验失败
            if code in (800, 401, 403, 429):
                # 限流: 返回特殊标记让上层重试
                return {"__rate_limited__": True, "code": code, "message": msg}
            return []

        records = data.get("data", {}).get("records", [])
        if not records:
            return []

        items = []
        for record in records:
            try:
                title = record.get("title", "")
                title = re.sub(r'<[^>]+>', '', title).strip()
                url = record.get("url", "")
                if url and not url.startswith("http"):
                    url = self.BASE_URL + url

                publish_date = self._parse_date(record.get("publishTime"))
                info_type = record.get("informationType", "")
                info_type_text = record.get("informationTypeText", "")
                bid_type = INFORMATION_TYPE_MAP.get(info_type, info_type_text) if info_type else info_type_text or None
                biz_type_text = record.get("businessTypeText", "")
                industry_text = record.get("industryTypeText", "")
                source_platform = record.get("transactionSourcesPlatformText", "") or None
                project_code = record.get("tenderProjectCode", "") or None
                province_text = record.get("provinceText", "") or None

                items.append({
                    "title": title,
                    "url": url,
                    "publish_date": publish_date,
                    "bid_type": bid_type,
                    "buyer": None,
                    "buyer_contact": None,
                    "agent": None,
                    "agent_contact": None,
                    "deadline": None,
                    "budget": None,
                    "bidding_method": "公开招标",
                    "notice_nature": "正常公告",
                    "open_bid_time": None,
                    "content": None,
                    "transaction_result": None,
                    "sections": [],
                    "province": province_text,
                    "project_number": project_code,
                    "source_platform": source_platform,
                    "industry": industry_text,
                })
            except Exception as e:
                logger.error(f"[{self.name}] 解析列表项失败: {e}")
        return items

    TAB_MAP = {
        "0101": "招标/资审公告",
        "0102": "开标记录",
        "0104": "交易结果公示",
        "0105": "招标/资审文件澄清",
        "0201": "招标公告",
        "0202": "中标公告",
        "0203": "更正公告",
    }

    def _extract_detail_content(self, soup, url):
        detail_div = soup.select_one("div.detail")
        if detail_div:
            h4 = detail_div.select_one("h4.h4_o, h4")
            page_title = h4.get_text(strip=True) if h4 else ""
            page_title = self._clean_duplicated_title(page_title)

            content_parts = []
            for child in detail_div.children:
                if not hasattr(child, 'name') or not child.name:
                    continue
                if child.name in ("h4",) and "h4_o" in (child.get("class") or []):
                    continue
                if child.name == "p" and "p_o" in (child.get("class") or []):
                    continue
                if child.name == "script":
                    continue
                content_parts.append(child)

            if content_parts:
                content_text = clean_content(BeautifulSoup(
                    "".join(str(p) for p in content_parts), "lxml"
                ).select_one("body") or BeautifulSoup("", "lxml").select_one("body"))
            else:
                content_text = clean_content(detail_div)

            actual_title = self._extract_title_from_content(content_text) or page_title

            attachments = self._extract_attachments(soup, url)
            sections = self._parse_sections(soup, content_text)

            return content_text, actual_title, attachments, sections

        content_div = soup.select_one("div.detail-content, div.article-content, div.content, div.detailShow")
        if content_div:
            content_text = clean_content(content_div)
        else:
            body = soup.select_one("body")
            content_text = clean_content(body)[:5000] if body else ""

        actual_title = self._extract_title_from_content(content_text)
        attachments = self._extract_attachments(soup, url)
        sections = self._parse_sections(soup, content_text)

        return content_text, actual_title, attachments, sections

    @staticmethod
    def _clean_duplicated_title(title):
        if not title or len(title) < 10:
            return title
        half = len(title) // 2
        part1 = title[:half]
        part2 = title[half:]
        norm1 = re.sub(r'[()（）]', '', part1)
        norm2 = re.sub(r'[()（）]', '', part2)
        if norm1 == norm2:
            return part2.strip()
        if len(part1) > 4 and len(part2) > 4:
            from difflib import SequenceMatcher
            ratio = SequenceMatcher(None, part1, part2).ratio()
            if ratio > 0.8:
                return part2.strip()
        return title

    @staticmethod
    def _extract_title_from_content(content_text):
        if not content_text:
            return None
        lines = content_text.split("\n")
        checked = 0
        recent_lines = []
        for line in lines:
            # 关键: 提取标题前先剥掉 HTML 标签 (content_text 可能是 HTML)
            from bid_collector.spiders.base import clean_title
            plain_line = clean_title(line)
            line = plain_line.strip() if plain_line else line.strip()
            if not line:
                continue
            if line.startswith("【表格】") or line.startswith("【/表格】"):
                continue
            if " | " in line and re.match(r'[\u4e00-\u9fff\w]+\s*\|\s*', line):
                continue
            if re.match(r'发布时间|信息来源|原文链接', line):
                continue
            if re.match(r'\d{4}年\d{1,2}月\d{1,2}日', line):
                continue
            checked += 1
            if checked > 8:
                break
            if any(kw in line for kw in ["公告", "公示", "通知", "更正"]):
                clean = re.sub(r'\s+', '', line)
                if 4 <= len(clean) <= 100:
                    title_parts = []
                    for prev in recent_lines:
                        if len(prev) <= 30 and not re.match(r'\d+\.', prev) and not re.match(r'[一二三四五六七八九十]+[、.]', prev):
                            title_parts.append(prev)
                        else:
                            title_parts = []
                    title_parts.append(line)
                    combined = "".join(title_parts)
                    if len(combined) >= len(line):
                        return combined
                    return line
            recent_lines.append(line)
            if len(recent_lines) > 4:
                recent_lines.pop(0)
        return None

    def parse_detail(self, html, url):
        if not html:
            return {"_records": []}
        soup = BeautifulSoup(html, "lxml")

        tab_items = self._parse_tab_items(soup)

        if tab_items:
            records = self._parse_tabs_to_records(tab_items, url)
            return {"_records": records}
        else:
            content_text, actual_title, attachments, sections = self._extract_detail_content(soup, url)

            record = {"notice_nature": "正常公告", "bidding_method": "公开招标"}
            record["content"] = content_text
            if actual_title:
                record["title"] = actual_title
            record.update(self._extract_from_text(content_text))

            if sections:
                record["sections"] = sections

            if attachments:
                record["attachments"] = attachments

            return {"_records": [record]}

    def _parse_tabs_to_records(self, tab_items, base_url):
        records = []

        ANNOUNCEMENT_CODES = {"0101", "0201", "0501"}
        RESULT_CODES = {"0104", "0202", "0504", "0505"}

        # 收集招标阶段条目 (保留 tab_code, 用于决定 bid_type)
        # 元组: (tab_code, item)
        announcement_items = []
        for tab_code in ANNOUNCEMENT_CODES:
            if tab_code in tab_items:
                for it in tab_items[tab_code]:
                    announcement_items.append((tab_code, it))
        announcement_items.sort(key=lambda x: x[1].get("date", "") or "", reverse=False)

        result_items = []
        for tab_code in RESULT_CODES:
            if tab_code in tab_items:
                result_items.extend(tab_items[tab_code])

        for idx, (tab_code, ann_item) in enumerate(announcement_items):
            detail_url = ann_item.get("url")
            ann_title = ann_item.get("title", "")
            ann_date = ann_item.get("date", "")
            ann_content = None
            ann_actual_title = None
            ann_attachments = []
            ann_sections = []

            if detail_url:
                try:
                    detail_html = self.fetch_detail(detail_url)
                    if detail_html:
                        detail_soup = BeautifulSoup(detail_html, "lxml")
                        ann_content, ann_actual_title, ann_attachments, ann_sections = self._extract_detail_content(detail_soup, detail_url)
                except Exception as e:
                    logger.warning(f"[{self.name}] 获取招标公告详情失败: {ann_title[:30]}, 错误: {e}")

            if not ann_content:
                continue

            final_title = ann_actual_title or self._clean_duplicated_title(ann_title)

            # 修复: 根据 tab_code 映射为正确的 bid_type
            # 之前硬编码为 "交易公告", 导致 0101/0201/0501 (招标/资审/采购公告) 全部被错标
            # 现在用 INFORMATION_TYPE_MAP 反映真实 tab_code
            bid_type = INFORMATION_TYPE_MAP.get(tab_code) or "交易公告"
            notice_nature_map = {
                "0101": "招标公告",
                "0201": "招标公告",
                "0501": "信息披露",
            }
            notice_nature = notice_nature_map.get(tab_code, "交易公告")

            record = {
                "notice_nature": notice_nature,
                "bidding_method": "公开招标",
                "bid_type": bid_type,
                "content": ann_content,
                "title": final_title,
                "url": detail_url or base_url,
                "publish_date": ann_date,
            }
            record.update(self._extract_from_text(ann_content))
            if ann_sections:
                record["sections"] = ann_sections
            if ann_attachments:
                record["attachments"] = ann_attachments

            result_item = result_items[idx] if idx < len(result_items) else None
            if result_item:
                result_detail_url = result_item.get("url")
                result_title = result_item.get("title", "")
                result_content = None
                result_actual_title = None
                result_attachments = []

                if result_detail_url:
                    try:
                        result_html = self.fetch_detail(result_detail_url)
                        if result_html:
                            result_soup = BeautifulSoup(result_html, "lxml")
                            result_content, result_actual_title, result_attachments, _ = self._extract_detail_content(result_soup, result_detail_url)
                    except Exception as e:
                        logger.warning(f"[{self.name}] 获取中标公告详情失败: {result_title[:30]}, 错误: {e}")

                final_result_title = result_actual_title or self._clean_duplicated_title(result_title)

                if result_content:
                    record["bid_result"] = {
                        "content": result_content,
                        "title": final_result_title,
                        "url": result_detail_url or "",
                        "attachments": result_attachments,
                    }
                    # 关联了结果公告时, 从结果中提取 winner/win_amount 写入主记录
                    self._extract_winner_from_result(record, result_content)

            records.append(record)

        return records

    def _extract_winner_from_result(self, record, result_content):
        """从关联的中标/结果公告内容中提取 winner/win_amount 字段."""
        if not result_content:
            return
        text = result_content
        if "<" in text and ">" in text:
            from bs4 import BeautifulSoup
            text = BeautifulSoup(text, "lxml").get_text("\n", strip=True)

        if not record.get("winner"):
            # 多种中标人表述
            for pat in (
                r"中\s*标\s*人[：:]\s*([^\n,，;；]{2,100})",
                r"中\s*标\s*单\s*位[：:]\s*([^\n,，;；]{2,100})",
                r"中\s*标\s*供\s*应\s*商[：:]\s*([^\n,，;；]{2,100})",
                r"成\s*交\s*人[：:]\s*([^\n,，;；]{2,100})",
                r"供\s*应\s*商\s*名\s*称[：:]\s*([^\n,，;；]{2,100})",
            ):
                m = re.search(pat, text)
                if m:
                    val = m.group(1).strip()
                    for stop in ("地址", "联系方式", "联系人", "电话"):
                        if stop in val:
                            val = val.split(stop)[0].strip()
                    if val and val not in ("/", "-", "无", "无供应商"):
                        record["winner"] = val[:200]
                        break

        if not record.get("win_amount"):
            # 排除百分号 (折扣率), 排除明显非金额
            patterns = [
                r"中\s*标[（(]?\s*成\s*交[）)]?\s*金\s*额[（(]?\s*元\s*[）)]?\s*[（(]?\s*%?\s*[）)]?\s*[：:]\s*([0-9.,]+(?:\.[0-9]+)?)",
                r"成\s*交\s*金\s*额[：:]\s*([0-9.,]+(?:\.[0-9]+)?)",
                r"中\s*标\s*金\s*额[：:]\s*([0-9.,]+(?:\.[0-9]+)?)",
                r"中\s*标\s*价[：:]\s*([0-9.,]+(?:\.[0-9]+)?)",
            ]
            for pat in patterns:
                m = re.search(pat, text)
                if m:
                    val = m.group(1).strip()
                    # 排除百分号 (折扣率) 和非数字
                    if val and not val.endswith("%") and re.match(r"^[\d.,]+$", val):
                        record["win_amount"] = val + "元"
                        break

    def _parse_tab_items(self, soup):
        tab_items = {}
        tab_containers = soup.select("div.fully_toggle_cont")
        for container in tab_containers:
            div_id = container.get("id", "")
            m = re.search(r"div_(\d{4})", div_id)
            if not m:
                continue
            tab_code = m.group(1)
            items = []
            for li in container.select("li"):
                a_tag = li.select_one("a")
                if not a_tag:
                    continue
                title = a_tag.get("title", "") or a_tag.get_text(strip=True)
                title = re.sub(r'<[^>]+>', '', title).strip()
                detail_url = None
                onclick = a_tag.get("onclick", "")
                url_match = re.search(r"showDetail\s*\(\s*this\s*,\s*['\"]?(\d+)['\"]?\s*,\s*['\"]([^'\"]+)['\"]", onclick)
                if url_match:
                    detail_url = url_match.group(2)
                    if detail_url and not detail_url.startswith("http"):
                        detail_url = self.BASE_URL + detail_url
                date_span = li.select_one("span")
                date_text = date_span.get_text(strip=True) if date_span else None
                items.append({
                    "title": title,
                    "url": detail_url,
                    "date": date_text,
                })
            if items:
                tab_items[tab_code] = items
        return tab_items

    def _parse_tabs_with_content(self, tab_items, base_url):
        result = {"notice_nature": "正常公告", "bidding_method": "公开招标"}

        announcement_content = None
        bid_result_content = None
        bid_result_title = None
        bid_result_url = None
        bid_result_attachments = []

        for tab_code, items in tab_items.items():
            tab_name = self.TAB_MAP.get(tab_code, tab_code)
            for item in items:
                detail_url = item.get("url")
                if not detail_url:
                    continue
                try:
                    detail_html = self.fetch_detail(detail_url)
                    if not detail_html:
                        continue
                    detail_soup = BeautifulSoup(detail_html, "lxml")
                    content_div = detail_soup.select_one("div.detail-content, div.article-content, div.content, div.detailShow")
                    if content_div:
                        content_text = clean_content(content_div)
                    else:
                        body = detail_soup.select_one("body")
                        content_text = clean_content(body)[:5000] if body else ""

                    if tab_code in ("0101", "0201"):
                        if not announcement_content:
                            announcement_content = content_text
                            result["content"] = content_text
                    elif tab_code in ("0104", "0202"):
                        if not bid_result_content:
                            bid_result_content = content_text
                            bid_result_title = item.get("title", "")
                            bid_result_url = detail_url
                            bid_result_attachments = self._extract_attachments(detail_soup, detail_url)

                except Exception as e:
                    logger.warning(f"[{self.name}] 获取tab详情失败: {tab_name} - {item.get('title', '')[:30]}, 错误: {e}")

        if bid_result_content:
            result["bid_result"] = {
                "content": bid_result_content,
                "title": bid_result_title,
                "url": bid_result_url,
                "attachments": bid_result_attachments,
            }
            result["bid_type"] = "交易公告"
            result["notice_nature"] = "交易公告"
        else:
            has_result_tab = any(code in tab_items for code in ("0104", "0202"))
            if has_result_tab:
                result["bid_type"] = "交易结果"
                result["notice_nature"] = "已开标(无详情)"
            else:
                result["bid_type"] = "交易公告"
                result["notice_nature"] = "交易公告"

        return result

    @staticmethod
    def _merge_broken_lines(text):
        if not text:
            return text
        result = text
        result = re.sub(r'招\s+标\s+人', '招标人', result)
        result = re.sub(r'采\s+购\s+人', '采购人', result)
        result = re.sub(r'采\s+购\s+单\s+位', '采购单位', result)
        result = re.sub(r'联\s+系\s+方\s+式', '联系方式', result)
        result = re.sub(r'联\s+系\s+人', '联系人', result)
        result = re.sub(r'联\s+系\s+电\s+话', '联系电话', result)
        result = re.sub(r'代\s+理\s+机\s+构', '代理机构', result)
        result = re.sub(r'招\s+标\s+代\s+理', '招标代理', result)
        result = re.sub(r'投\s+标\s+人', '投标人', result)
        result = re.sub(r'监\s+督\s+部\s+门', '监督部门', result)
        result = re.sub(r'投\s+诉\s+电\s+话', '投诉电话', result)
        result = re.sub(r'开\s+标\s+时\s+间', '开标时间', result)
        result = re.sub(r'截\s+止\s+时\s+间', '截止时间', result)
        result = re.sub(r'预\s+算\s+金\s+额', '预算金额', result)
        result = re.sub(r'投\s+资\s+额', '投资额', result)
        result = re.sub(r'资\s+格\s+审\s+查', '资格审查', result)
        result = re.sub(r'公\s+开\s+招\s+标', '公开招标', result)
        result = re.sub(r'电\s+话', '电话', result)
        result = re.sub(r'地\s+址', '地址', result)
        result = re.sub(r'项\s+目\s+业\s+主', '项目业主', result)
        result = re.sub(r'名\s+称', '名称', result)
        result = re.sub(r'采\s+购\s+人\s+信\s+息', '采购人信息', result)
        result = re.sub(r'代\s+理\s+机\s+构\s+信\s+息', '代理机构信息', result)
        result = re.sub(r'(\d+[、.])\s*联\s*\n\s*系\s*方\s*式', r'\1联系方式', result)
        result = re.sub(r'([一二三四五六七八九十]+[、.])\s*联\s*\n\s*系\s*方\s*式', r'\1联系方式', result)
        result = re.sub(r'(\d+[、.])\s*联\s*\n\s*系\s*人', r'\1联系人', result)
        result = re.sub(r'([一二三四五六七八九十]+[、.])\s*联\s*\n\s*系\s*人', r'\1联系人', result)
        result = re.sub(r'(\d+[、.])\s*代\s*\n\s*理\s*机\s*构', r'\1代理机构', result)
        result = re.sub(r'([一二三四五六七八九十]+[、.])\s*代\s*\n\s*理\s*机\s*构', r'\1代理机构', result)
        result = re.sub(r'代\s*\n\s*理\s*\n\s*机\s*\n\s*构', '代理机构', result)
        result = re.sub(r'代\s*\n\s*理\s*\n\s*机\s*构', '代理机构', result)
        result = re.sub(r'代\s*\n\s*理\s*机\s*\n\s*构', '代理机构', result)
        result = re.sub(r'代\s*\n\s*理\s*机\s*构', '代理机构', result)
        result = re.sub(r'代理机\s*\n\s*构', '代理机构', result)
        result = re.sub(r'监\s*\n\s*督\s*\n\s*部\s*\n\s*门', '监督部门', result)
        result = re.sub(r'投\s*\n\s*诉\s*\n\s*电\s*\n\s*话', '投诉电话', result)
        result = re.sub(r'联\s*\n\s*系\s*\n\s*人', '联系人', result)
        result = re.sub(r'联\s*\n\s*系\s*人', '联系人', result)
        result = re.sub(r'联\s*系\s*\n\s*人', '联系人', result)
        result = re.sub(r'联\s*\n\s*系\s*\n\s*电\s*\n\s*话', '联系电话', result)
        result = re.sub(r'联\s*\n\s*系\s*\n\s*电\s*话', '联系电话', result)
        result = re.sub(r'联\s*\n\s*系\s*电\s*\n\s*话', '联系电话', result)
        result = re.sub(r'联\s*\n\s*系\s*电\s*话', '联系电话', result)
        result = re.sub(r'联系电话[：:]\s*\n\s*', '联系电话：', result)
        result = re.sub(r'招\s*\n\s*标\s*\n\s*人', '招标人', result)
        result = re.sub(r'采\s*\n\s*购\s*\n\s*人', '采购人', result)
        result = re.sub(r'招\s*\n\s*标\s*\n\s*代\s*\n\s*理', '招标代理', result)
        result = re.sub(r'投\s*\n\s*标\s*\n\s*人', '投标人', result)
        result = re.sub(r'开\s*\n\s*标\s*\n\s*时\s*\n\s*间', '开标时间', result)
        result = re.sub(r'截\s*\n\s*止\s*\n\s*时\s*\n\s*间', '截止时间', result)
        result = re.sub(r'预\s*\n\s*算\s*\n\s*金\s*\n\s*额', '预算金额', result)
        result = re.sub(r'投\s*\n\s*资\s*\n\s*额', '投资额', result)
        result = re.sub(r'资\s*\n\s*格\s*\n\s*审\s*\n\s*查', '资格审查', result)
        result = re.sub(r'公\s*\n\s*开\s*\n\s*招\s*\n\s*标', '公开招标', result)
        result = re.sub(r'(\d{3})\s*\n\s*(\d)\s*年', r'\1\2年', result)
        result = re.sub(r'(\d{3})\s*\n(\d)\s*年', r'\1\2年', result)
        result = re.sub(r'(\d)\s*\n\s*(\d)\s*年', lambda m: m.group(1)+m.group(2)+'年', result)
        result = re.sub(r'(\d{3})\s+(\d)\s*年', r'\1\2年', result)
        result = re.sub(r'(\d)\s+(\d)\s*年', r'\1\2年', result)
        result = re.sub(r'(\d)\s+(\d)\s*月', r'\1\2月', result)
        result = re.sub(r'(\d)\s+(\d)\s*日', r'\1\2日', result)
        result = re.sub(r'(\d{1,2})\s+月', r'\1月', result)
        result = re.sub(r'(\d{1,2})\s+日', r'\1日', result)
        result = re.sub(r'(\d{4})\s*年\s*\n?\s*(\d{1,2})\s*月\s*\n?\s*(\d{1,2})\s*日', r'\1年\2月\3日', result)
        result = re.sub(r'(\d{4})\s*年\s*(\d{1,2})\s*月', r'\1年\2月', result)
        result = re.sub(r'(\d{1,2})\s*[：:]\s*\n?\s*(\d{1,2})\s*[：:]\s*\n?\s*(\d{1,2})\s*时', r'\1:\2:\3时', result)
        result = re.sub(r'(\d{1,2})\s*[：:]\s*\n?\s*(\d{1,2})\s*时', r'\1:\2时', result)
        result = re.sub(r'(\d{1,2})\s*[：:]\s*\n?\s*(\d{1,2})\s*[：:]\s*\n?\s*(\d{1,2})', r'\1:\2:\3', result)
        result = re.sub(r'(\d{1,2})\s*[：:]\s*\n?\s*(\d{1,2})\s*(?!\d)', r'\1:\2', result)
        result = re.sub(r'(\d{1,2})\s+[：:]\s+(\d{1,2})', r'\1:\2', result)
        result = re.sub(r'(\d{1,2})\s+[：:]\s+(\d{1,2})\s+时', r'\1:\2时', result)
        result = re.sub(r'(\d)\s+[：:]\s+(\d)', r'\1:\2', result)
        result = re.sub(r'(\d)\s+(\d)(?=[年月日时分秒])', r'\1\2', result)
        for _ in range(3):
            result = re.sub(r'(\d{1,2}[：:])\s*\n\s*(\d{1,2})', r'\1\2', result)
            result = re.sub(r'(\d{1,2})\s*\n\s*(\d{1,2}\s*时)', r'\1\2', result)
        result = re.sub(r'上\s*\n\s*午', '上午', result)
        result = re.sub(r'下\s*\n\s*午', '下午', result)
        return result

    def _extract_from_text(self, text):
        result = {}
        if not text:
            return result

        # 如果传入的是 HTML，先去除 HTML 标签
        if "<" in text and ">" in text:
            from bs4 import BeautifulSoup
            text = BeautifulSoup(text, "lxml").get_text(separator="\n")

        merged_text = self._merge_broken_lines(text)

        table_data = self._parse_table_text(merged_text)
        result.update(self._extract_from_table_data(table_data))
        result.update(self._extract_from_plain_text(merged_text, result))

        return result

    def _parse_table_text(self, text):
        table_data = {}
        if not text:
            return table_data
        tables = re.split(r'【表格】|【/表格】', text)
        for table_content in tables:
            table_content = table_content.strip()
            if not table_content:
                continue
            self._parse_single_table(table_content, table_data)
        return table_data

    def _parse_single_table(self, table_content, table_data):
        lines = table_content.split('\n')
        rows = []
        for line in lines:
            line = line.strip()
            if '|' not in line:
                continue
            cells = [c.strip() for c in line.split('|')]
            cells = [c for c in cells if c]
            if len(cells) >= 2:
                rows.append(cells)
        if not rows:
            return
        is_three_col_contact = False
        if len(rows[0]) == 3 and rows[0][0] in ("单位或机构名称",) and ("招标人" in rows[0][1] or "采购人" in rows[0][1]):
            is_three_col_contact = True
            col2_key = rows[0][1]
            col3_key = rows[0][2]
            for row in rows[1:]:
                if len(row) == 2:
                    table_data[col2_key] = row[0]
                    table_data[col3_key] = row[1]
                elif len(row) >= 3:
                    table_data[col2_key + "_" + row[0]] = row[1]
                    table_data[col3_key + "_" + row[0]] = row[2]
        elif is_three_col_contact:
            pass
        else:
            for row in rows:
                if len(row) == 2:
                    table_data[row[0]] = row[1]
                elif len(row) == 3:
                    table_data[row[0]] = row[1]
                elif len(row) >= 4:
                    for idx in range(0, len(row), 2):
                        if idx + 1 < len(row):
                            key = row[idx]
                            val = row[idx + 1]
                            if key and val:
                                table_data[key] = val

    def _extract_from_table_data(self, table_data):
        result = {}

        buyer_keys = ["招标人", "采购人", "项目业主", "采购单位", "项目法人单位", "建设单位", "业主单位", "发包人", "发包方", "建设方", "项目法人", "委托方"]
        for key in buyer_keys:
            if key in table_data and not result.get("buyer"):
                result["buyer"] = table_data[key]

        agent_keys = ["招标代理机构", "代理机构", "招标代理"]
        for key in agent_keys:
            if key in table_data and not result.get("agent"):
                result["agent"] = table_data[key]

        if "联系人" in table_data:
            contact_val = table_data["联系人"]
            if "|" in contact_val:
                parts = [p.strip() for p in contact_val.split("|") if p.strip()]
                if len(parts) >= 1:
                    result["buyer_contact"] = parts[0]
                if len(parts) >= 2:
                    result["agent_contact"] = parts[1]
            else:
                if not result.get("buyer_contact"):
                    result["buyer_contact"] = contact_val

        if "电话" in table_data:
            phone_val = table_data["电话"]
            if "|" in phone_val:
                parts = [p.strip() for p in phone_val.split("|") if p.strip()]
                if len(parts) >= 1:
                    if result.get("buyer_contact"):
                        result["buyer_contact"] = result["buyer_contact"] + " " + parts[0]
                if len(parts) >= 2:
                    if result.get("agent_contact"):
                        result["agent_contact"] = result["agent_contact"] + " " + parts[1]
            else:
                if result.get("buyer_contact"):
                    result["buyer_contact"] = result["buyer_contact"] + " " + phone_val

        buyer_contact_key = None
        agent_contact_key = None
        for key in table_data:
            if key.startswith("招标人_联系人") or key.startswith("采购人_联系人"):
                buyer_contact_key = key
            elif key.startswith("招标代理机构_联系人") or key.startswith("代理机构_联系人"):
                agent_contact_key = key

        if buyer_contact_key and not result.get("buyer_contact"):
            result["buyer_contact"] = table_data[buyer_contact_key]
        if agent_contact_key and not result.get("agent_contact"):
            result["agent_contact"] = table_data[agent_contact_key]

        buyer_phone_key = None
        agent_phone_key = None
        for key in table_data:
            if key.startswith("招标人_电话") or key.startswith("采购人_电话"):
                buyer_phone_key = key
            elif key.startswith("招标代理机构_电话") or key.startswith("代理机构_电话"):
                agent_phone_key = key

        if buyer_phone_key:
            phone = table_data[buyer_phone_key]
            if result.get("buyer_contact"):
                result["buyer_contact"] = result["buyer_contact"] + " " + phone
        if agent_phone_key:
            phone = table_data[agent_phone_key]
            if result.get("agent_contact"):
                result["agent_contact"] = result["agent_contact"] + " " + phone

        budget_keys = [
            "预算金额", "项目预算", "最高限价", "投标最高限价", "控制价",
            "招标控制价", "采购预算", "项目总预算", "投资额", "估算价",
            "合同价格", "概算", "最高投标限价", "控制价(元)", "最高控制价",
        ]
        for key in budget_keys:
            if key in table_data and not result.get("budget"):
                val = table_data[key]
                # 容忍 "人民币" / "RMB" / "￥" 前缀, 兼容 "40.82万元" / "408200元" / "￥40.82万"
                # 注意: 必须先匹配 "万元" 再匹配 "万", 否则会截断
                m = re.search(
                    r"[\d.,]+\s*(?:万元|万|元)(?:\s*整)?|人民币\s*[\d.,]+\s*(?:万元|万|元)?|￥\s*[\d.,]+\s*(?:万元|万|元)?",
                    val
                )
                if m:
                    result["budget"] = re.sub(r"\s+", "", m.group(0).strip())
                else:
                    # 兜底: 提取首个数字部分
                    m2 = re.search(r"[\d.,]+", val)
                    if m2:
                        result["budget"] = m2.group(0).strip()

        method_keys = ["招标方式", "采购方式"]
        for key in method_keys:
            if key in table_data and not result.get("bidding_method"):
                v = table_data[key].strip().rstrip("；;,。\u3000\"'")
                if v: result["bidding_method"] = v[:50]

        return result

    def _extract_from_plain_text(self, text, existing):
        result = {}

        if not existing.get("buyer"):
            buyer_patterns = [
                r"(?:招标人|采购人|项目业主|采购单位|建设单位|业主单位|发包人|发包方|建设方|项目法人|委托方)[名称]*[：:]\s*([^\s,，。；;\n]+)",
                r"(?:采购人|招标人)信息\s*\n\s*名称\s*[：:]\s*\n?\s*([^\n,，。；;]+)",
                r"(?:招标人|采购人|项目业主|采购单位|建设单位|业主单位|发包人|发包方|建设方|项目法人|委托方)：[\s\n]*([^\n,，。；;]+)",
                r"(?:招标人|采购人|项目业主|采购单位|建设单位|业主单位|发包人|发包方|建设方|项目法人|委托方)\s*\n[\s\n]*([^\n,，。；;]+)",
            ]
            for pattern in buyer_patterns:
                m = re.search(pattern, text)
                if m:
                    result["buyer"] = m.group(1).strip()
                    break

        if not existing.get("agent"):
            agent_patterns = [
                r"(?:招标代理机构|代理机构|招标代理)[名称]*[：:]\s*([^\s,，。；;\n]+)",
                r"(?:采购代理机构|代理机构|招标代理机构)信息\s*\n\s*名称\s*[：:]\s*\n?\s*([^\n,，。；;]+)",
                r"(?:招标代理机构|代理机构|招标代理)：[\s\n]*([^\n,，。；;]+)",
                r"(?:招标代理机构|代理机构|招标代理)\s*\n[\s\n]*([^\n,，。；;]+)",
            ]
            for pattern in agent_patterns:
                m = re.search(pattern, text)
                if m:
                    result["agent"] = m.group(1).strip()
                    break

        lines = text.split("\n")
        current_section = "buyer"
        buyer_contact_name = None
        buyer_contact_phone = None
        buyer_address = None
        agent_contact_name = None
        agent_contact_phone = None
        agent_address = None

        i = 0
        while i < len(lines):
            line = lines[i].strip()
            if not line:
                i += 1
                continue

            # 段标识别: 用宽松匹配处理"招 标 人"/"代理机 构"等带空格的格式
            if re.search(r'招\s*标\s*人|采\s*购\s*人|采\s*购\s*单\s*位|采\s*购\s*人\s*信\s*息', line):
                current_section = "buyer"
            elif re.search(r'代\s*理\s*机\s*构|招\s*标\s*代\s*理|代\s*理\s*机\s*构\s*信\s*息', line):
                current_section = "agent"
            # 监督段不再设置 current_section 标记 (字段已废弃)

            # 地址: "地址：xxx" (在 buyer/agent 段有效)
            m_addr = re.match(r'^\s*地\s*址\s*[：:]\s*(.*)', line)
            if m_addr:
                val = m_addr.group(1).strip()
                if not val and i + 1 < len(lines):
                    next_line = lines[i + 1].strip()
                    if next_line and not re.match(r'(?:招标人|采购人|代理|电话|地址|名称|联系|联\s*系|日\s*期|监\s*督)', next_line):
                        val = next_line
                if val and current_section == "buyer" and not buyer_address:
                    buyer_address = val[:300]
                elif val and current_section == "agent" and not agent_address:
                    agent_address = val[:300]

            m = re.search(r'(?:联系人)[：:]\s*(.*)', line)
            if m:
                val = m.group(1).strip()
                if not val and i + 1 < len(lines):
                    next_line = lines[i + 1].strip()
                    if next_line and not re.match(r'(?:招标人|采购人|代理|电话|地址|名称|联系|地\s*址|名\s*称|日\s*期|监\s*督)', next_line):
                        val = next_line
                if val:
                    name_match = re.match(r'([\u4e00-\u9fff·]+(?:、[\u4e00-\u9fff·]+)*)', val)
                    if name_match:
                        val = name_match.group(1)
                    else:
                        val = re.split(r'[,，;；\s]', val)[0]
                    if current_section == "buyer":
                        buyer_contact_name = val
                    elif current_section == "agent":
                        agent_contact_name = val

            m = re.search(r'(?:联系电话|联系方式|电话|手机)[：:]\s*(.*)', line)
            if m:
                # 排除"投诉电话" (它属于监督段, 但前面有"电话"作为子串)
                is_complaint = re.search(r'投\s*诉\s*电\s*话', line)
                val = m.group(1).strip()
                if not val and i + 1 < len(lines):
                    next_line = lines[i + 1].strip()
                    if next_line and not re.match(r'(?:招标人|采购人|代理|联系人|地址|名称|联系|地\s*址|名\s*称|日\s*期|监\s*督)', next_line):
                        val = next_line
                if val and not is_complaint:
                    # 取所有电话号码 (可能多个用"、"或","分隔)
                    phones = re.findall(r'[\d\-]{7,15}', val)
                    if phones:
                        val = "、".join(phones)
                    else:
                        val = re.split(r'[,，;；]', val)[0].strip()
                    if current_section == "buyer":
                        buyer_contact_phone = val
                    elif current_section == "agent":
                        agent_contact_phone = val

            i += 1

        if not existing.get("buyer_contact") and not result.get("buyer_contact") and (buyer_contact_name or buyer_contact_phone):
            result["buyer_contact"] = " ".join(filter(None, [buyer_contact_name, buyer_contact_phone]))
        if not existing.get("agent_contact") and not result.get("agent_contact") and (agent_contact_name or agent_contact_phone):
            result["agent_contact"] = " ".join(filter(None, [agent_contact_name, agent_contact_phone]))
        if not existing.get("buyer_address") and not result.get("buyer_address") and buyer_address:
            result["buyer_address"] = buyer_address
        if not existing.get("agent_address") and not result.get("agent_address") and agent_address:
            result["agent_address"] = agent_address

        for key in ["buyer", "agent"]:
            if result.get(key):
                result[key] = re.sub(r'^名称\s*[：:]\s*', '', result[key])

        for key in ["buyer_contact", "agent_contact"]:
            if result.get(key):
                result[key] = re.sub(r'[（(]\s*$', '', result[key])

        if not existing.get("budget"):
            # 统一提取器: 内部使用 extractor 模块的最新 regex
            from bid_collector.utils.extractor import extract_budget_from_text
            budget = extract_budget_from_text(text)
            if budget:
                result["budget"] = budget
            else:
                # 兜底: 排名表 / 金额(元)
                m = re.search(r"(?:中标|成交).{0,4}金额[：:]*\s*\n?\s*([\d,]+\.?\d*\s*元)", text)
                if m:
                    result["budget"] = m.group(1).strip()
                if not result.get("budget"):
                    m = re.search(r"金额[（(]元[）)][：:]*\s*\n?\s*([\d,]+\.?\d*)", text)
                    if m:
                        result["budget"] = m.group(1).strip() + "元"

        # ===== 中标人 / 中标金额 / 中标人联系方式 (中标结果公告) =====
        if not existing.get("winner"):
            m = re.search(r"确定\s*(?:中标单位|中标人|成交供应商|成交单位|成交人)\s*[为是]?\s*[：:]?\s*([^\n\r；;;,，]{2,80}?)(?:\s*[；;,,]|$)", text)
            if m:
                v = m.group(1).strip()
                # 截到下一关键词(中标价/项目经理/注册编号等)
                v = re.split(r"(?:中标价|中标金额|项目经理|注册编号|工期|质量|评标|公示|项目)", v)[0].strip()
                if v and v not in ("/", "-", "无"):
                    result["winner"] = v[:200]
        if not existing.get("winner"):
            # 备选: "中标人/单位/供应商：xxx"
            m = re.search(r"(?:中标人|中标单位|中标供应商|成交供应商|成交单位|成交人)\s*[：:]\s*([^\n\r；;;,，]{2,80}?)(?:\s*[；;,,]|$)", text)
            if m:
                v = m.group(1).strip()
                v = re.split(r"(?:中标价|中标金额|项目经理|注册编号|工期|质量|评标|公示)", v)[0].strip()
                if v and v not in ("/", "-", "无"):
                    result["winner"] = v[:200]
        if not existing.get("winner"):
            # 备选2: 排名表 "1 XXX 4429260.01 91.61 1" (第一行/列) - 表格中"序号+公司名"
            m = re.search(r"序号\s+(?:投标单位名称|投标人名称|供应商名称|单位名称).*?\n.*?1\s+(\S+?(?:公司|集团|有限(?:责任)?公司))", text)
            if m:
                v = m.group(1).strip()
                v = re.split(r"\s+", v)[0]
                if v: result["winner"] = v[:200]

        if not existing.get("win_amount"):
            m = re.search(r"(?:中标价|成交价|中标金额|成交金额|签约价|合同价)\s*[为是]?\s*[：:]\s*([\d,]+\.?\d*\s*元?)", text)
            if m:
                result["win_amount"] = m.group(1).strip()[:100]
        if not existing.get("win_amount"):
            # 兜底: 排名表中"1 XXX 4429260.01 91.61 1" - 取"1 行 第二个数"作为中标价
            m = re.search(r"序号\s+(?:投标单位名称|投标人名称|供应商名称|单位名称).*?\n.*?1\s+\S+?\s+([\d,]+\.\d+)", text)
            if m:
                result["win_amount"] = (m.group(1).strip() + "元")[:100]

        if not existing.get("winner_contact"):
            # 在中标人段后扫"电话/联系人/邮箱" (不常出现, 兜底)
            if result.get("winner"):
                winner_pos = text.find(result["winner"])
                if winner_pos >= 0:
                    window = text[winner_pos: winner_pos + 200]
                    m = re.search(r"(?:电话|联系人|手机|联系方式)\s*[：:]\s*(\S+?)(?:\s|$)", window)
                    if m: result["winner_contact"] = m.group(1).strip()[:200]

        if not existing.get("deadline"):
            patterns = [
                r"投标文件递交截止时间[^。]*?(\d{4}年\d{1,2}月\d{1,2}日\s*\d{1,2}[：:点]\d{1,2}[：:点]?\d{0,2})",
                r"投标文件递交截止时间[^。]*?(\d{4}年\d{1,2}月\d{1,2}日\s*[上午下午]*\s*\d{1,2}[：:点]\d{1,2})",
                r"截止时间[^。]*?(\d{4}年\d{1,2}月\d{1,2}日\s*\d{1,2}[：:点]\d{1,2}[：:点]?\d{0,2})",
                r"截止时间[^。]*?(\d{4}年\d{1,2}月\d{1,2}日\s*[上午下午]*\s*\d{1,2}[：:点]\d{1,2})",
                r"(?:投标截止日期|投标截止时间|截止时间)[：:]\s*[\n\s]*(\d{4}年\d{1,2}月\d{1,2}日[\s\n]*[上午下午]*[\s\n]*\d{1,2}[：:]\d{1,2}(?:[：:]\d{1,2})?)",
                r"(?:投标截止日期|投标截止时间|截止时间)[：:]\s*[\n\s]*(\d{4}-\d{1,2}-\d{1,2}\s*\d{1,2}:\d{1,2}(?::\d{1,2})?)",
                r"(\d{4}年\d{1,2}月\d{1,2}日\s*\d{1,2}[：:点]\d{1,2})[^。\n]*?(?:截止|投标截止)",
                r"5\.1\s+投标文件递交时间[^。]*?(\d{4}年\d{1,2}月\d{1,2}日\s*\d{1,2}[：:点]\d{1,2})",
            ]
            for pattern in patterns:
                m = re.search(pattern, text)
                if m:
                    val = re.sub(r'\s+', ' ', m.group(1).strip())
                    result["deadline"] = val
                    break

        if not existing.get("open_bid_time"):
            patterns = [
                r"开标日期[：:]\s*[\n\s]*(\d{4}年\d{1,2}月\d{1,2}日[\s\n]*[上午下午]*[\s\n]*\d{1,2}[：:]\d{1,2}(?:[：:]\d{1,2})?)",
                r"开标时间[：:]\s*[\n\s]*(\d{4}年\d{1,2}月\d{1,2}日[\s\n]*[上午下午]*[\s\n]*\d{1,2}[：:]\d{1,2}(?:[：:]\d{1,2})?)",
                r"开标日期[：:]\s*[\n\s]*(\d{4}-\d{1,2}-\d{1,2}\s*\d{1,2}:\d{1,2}(?::\d{1,2})?)",
                r"开标时间[：:]\s*[\n\s]*(\d{4}-\d{1,2}-\d{1,2}\s*\d{1,2}:\d{1,2}(?::\d{1,2})?)",
                r"开标时间[^。]*?(\d{4}年\d{1,2}月\d{1,2}日\s*\d{1,2}[：:点]\d{1,2})",
                r"1\.\s*开标时间[^：:]*[：:][\s\n]*(\d{4}年\d{1,2}月\d{1,2}日\s*\d{1,2}[：:点]\d{1,2})",
                r"开标时间[^。]*?(\d{4}年\d{1,2}月\d{1,2}日\s*\d{1,2}时\d{1,2}分)",
            ]
            for pattern in patterns:
                m = re.search(pattern, text)
                if m:
                    val = re.sub(r'\s+', ' ', m.group(1).strip())
                    result["open_bid_time"] = val
                    break

        if not existing.get("project_number"):
            patterns = [
                r"(?:招标项目编号|项目编号|招标编号|项目代码|项目ID)[：:]\s*([^\s,，。；;\n]+)",
                r"(?:招标项目编号|项目编号|招标编号|项目代码|项目ID)[：:]\s*\n?\s*([^\s,，。；;\n]+)",
                r"招标编号[\s\S]*?([A-Z0-9-]+)",
                r"项目编号[\s\S]*?([A-Z0-9-]+)",
            ]
            for pattern in patterns:
                m = re.search(pattern, text)
                if m:
                    val = m.group(1).strip()
                    if len(val) >= 5:
                        result["project_number"] = val
                        break

        if not existing.get("bidding_method"):
            m = re.search(r"(?:招标方式|采购方式)[：:]\s*(\S+)", text)
            if m:
                # 去掉尾部标点: ；;,。 " " (中文/英文分号/逗号/句号/引号)
                v = m.group(1).strip().rstrip("；;,。\u3000\"'")
                if v: result["bidding_method"] = v[:50]

        # 监督部门 (字段已废弃, 不再采集)
        pass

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
                    elif "估算价" in label or "合同价格" in label:
                        section["estimated_price"] = value
                    elif "分类" in label and "名称" in label:
                        section["section_category"] = classify_category(value)
                    elif "招标类别" in label:
                        section["bidding_category"] = value
                    elif "资格条件" in label or "资质" in label:
                        section["qualification"] = value
                    elif "标段内容" in label or "建设规模" in label:
                        section["section_content"] = value
            if section:
                sections.append(section)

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
            # 1. URL 含文件扩展名
            ext = os.path.splitext(href.split("?")[0])[1].lower()
            if ext in {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".zip", ".rar", ".7z", ".ppt", ".pptx"}:
                is_attachment = True
            # 2. 链接文本含文件扩展名 (如 "采购需求.docx" 类型)
            elif re.search(r"\.(?:pdf|docx?|xlsx?|zip|rar|7z|pptx?)(?:\s|$)", text, re.IGNORECASE):
                is_attachment = True
            # 3. URL 含公共资源平台附件特征 (如 ?accessCode= 或 gpx-public-file)
            elif "?accesscode=" in href.lower() or "gpx-public-file" in href.lower() or "gpx-file" in href.lower():
                is_attachment = True
            # 4. 文本含"下载/附件/招标文件" + 文本含扩展名
            elif any(kw in text for kw in ["下载", "附件", "招标文件"]) and \
                 re.search(r"\.(?:pdf|docx?|xlsx?|zip|rar|7z|pptx?)", text, re.IGNORECASE):
                is_attachment = True
            # 5. 文本含"文件"且URL不含网页路径
            elif any(kw in text for kw in ["下载", "附件", "招标文件", "采购需求", "工程量清单"]):
                if ext in {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".zip", ".rar", ".7z", ".ppt", ".pptx", ""}:
                    is_attachment = True

            if not is_attachment:
                continue

            if not href.startswith("http"):
                if href.startswith("//"):
                    # 协议相对 URL: //cdn.example.com/xxx.pdf
                    href = "https:" + href
                elif href.startswith("/"):
                    href = self.BASE_URL + href
                else:
                    base = page_url.rsplit("/", 1)[0]
                    href = base + "/" + href

            file_name = text if text and len(text) < 200 else href.split("/")[-1].split("?")[0]
            # 如果文件名没有扩展名, 尝试从URL推断
            if "." not in file_name:
                ext_guess = os.path.splitext(href.split("?")[0])[1]
                if ext_guess:
                    file_name = file_name + ext_guess
                else:
                    file_name = file_name + ".bin"
            seen_urls.add(href)
            attachments.append({"url": href, "name": file_name})

        return attachments

    def run(self, max_pages=20, start_date=None, **kwargs):
        """start_date: 由 base 层 post-filter 处理 (本采集器 API 不支持 start_date).

        max_pages 从 5 提到 20: API 单类 total=1000, 每页 20 条,
        翻 20 页 = 400 条, 接近上限且不过度翻页 (避免被限流).
        """
        categories = kwargs.get("categories", DEFAULT_CATEGORIES)
        total_saved = 0
        # ggzy.gov.cn 反爬严格 (code=800 "操作过于频繁"), 分类间必须间隔
        # 否则短时间内连续 7 x max_pages 次 POST 直接触发 IP 级限流
        category_interval = 15  # 每采完一个 deal_classify 等 15s
        page_interval = 2       # 翻页间隔 (base.py 里 REQUEST_DELAY=3 已经有, 这里再叠加 2s)
        for i, cat in enumerate(categories):
            if self._should_stop():
                logger.info(f"[{self.name}] 收到停止信号, 跳过分类 {cat['label']}")
                break
            kwargs["deal_classify"] = cat["deal_classify"]
            kwargs["deal_stage"] = cat["deal_stage"]
            # 翻页间隔: 传给 base.run, 让其每次 fetch_list 完 sleep page_interval
            kwargs["_page_interval"] = page_interval
            logger.info(f"[{self.name}] 采集分类: {cat['label']}")
            saved = super().run(max_pages=max_pages, start_date=start_date, **kwargs)
            total_saved += saved
            # 分类间间隔 (最后一类不等)
            if i < len(categories) - 1:
                logger.info(
                    f"[{self.name}] [{cat['label']}] 完成 (本类 {saved} 条), "
                    f"等待 {category_interval}s 后采下一类..."
                )
                time.sleep(category_interval)
        return total_saved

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
        for fmt in ("%Y-%m-%d", "%Y.%m.%d", "%Y年%m月%d日", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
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
