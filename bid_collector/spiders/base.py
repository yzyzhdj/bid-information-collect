import hashlib
import os
import random
import re
import time
from abc import ABC, abstractmethod
from loguru import logger
from bid_collector.config import HEADERS, REQUEST_DELAY, REQUEST_TIMEOUT, MAX_RETRIES, ATTACHMENT_DIR, ATTACHMENT_EXTENSIONS, get_random_user_agent
from bid_collector.db.mysql_helper import db_manager

try:
    from curl_cffi.requests import Session as CffiSession
    HAS_CURL_CFFI = True
except ImportError:
    import requests
    HAS_CURL_CFFI = False


def clean_content(soup_or_element):
    from bs4 import BeautifulSoup, Tag
    element = soup_or_element
    for tag in element.find_all(["script", "style", "img"]):
        tag.decompose()

    for table in element.find_all("table"):
        rows = table.find_all("tr")
        table_lines = []
        for row in rows:
            cells = row.find_all(["td", "th"])
            cell_texts = []
            for cell in cells:
                text = cell.get_text(strip=True, separator=" ")
                text = re.sub(r"\s+", " ", text)
                cell_texts.append(text)
            if any(t for t in cell_texts):
                table_lines.append(" | ".join(cell_texts))
        if table_lines:
            table.replace_with(BeautifulSoup(
                "<p>【表格】</p>\n" + "\n".join(table_lines) + "\n<p>【/表格】</p>",
                "lxml"
            ).find("p").parent)

    text = element.get_text(separator="\n")
    lines = text.split("\n")
    cleaned = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if line.startswith("【表格】") or line.startswith("【/表格】"):
            cleaned.append(line)
            continue
        if "|" in line and line.count("|") >= 1:
            cleaned.append(line)
            continue
        cleaned.append(line)

    result = "\n".join(cleaned)
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result


BID_INFO_FIELDS = [
    "source", "title", "url", "buyer", "buyer_contact", "agent",
    "agent_contact", "deadline", "budget", "publish_date",
    "bidding_method", "supervisor", "notice_nature", "bid_type",
    "open_bid_time", "province", "city", "content", "transaction_result",
    "correction_content", "open_bid_record", "url_hash", "parent_id",
    "winner", "win_amount", "project_number", "tender_number",
]

BID_SECTION_FIELDS = [
    "bid_id", "section_name", "section_number", "package_number",
    "bid_document", "estimated_price", "section_category",
    "bidding_category", "qualification", "section_content",
]

BID_ATTACHMENT_FIELDS = [
    "bid_id", "file_name", "original_url", "local_path",
    "file_size", "file_type",
]

BROWSER_IMPERSONATE = "chrome124"


class BaseSpider(ABC):
    def __init__(self, name):
        self.name = name
        self.stop_check = None
        self._warmed_up = False
        if HAS_CURL_CFFI:
            self.session = CffiSession(impersonate=BROWSER_IMPERSONATE)
            logger.info(f"[{self.name}] 使用 curl_cffi (impersonate={BROWSER_IMPERSONATE})")
        else:
            import requests
            self.session = requests.Session()
            logger.warning(f"[{self.name}] curl_cffi 未安装，使用 requests（可能被反爬拦截）")
        self._update_session_headers()

    def _update_session_headers(self):
        headers = HEADERS.copy()
        headers["User-Agent"] = get_random_user_agent()
        self.session.headers.update(headers)

    def _warm_up(self, base_url):
        if self._warmed_up:
            return
        try:
            logger.info(f"[{self.name}] 预热: 访问 {base_url} 获取Cookie...")
            resp = self.session.get(base_url, timeout=REQUEST_TIMEOUT)
            if hasattr(resp, 'status_code') and resp.status_code == 200:
                self._warmed_up = True
                logger.info(f"[{self.name}] 预热成功，获取Cookie")
            else:
                logger.warning(f"[{self.name}] 预热返回状态码: {getattr(resp, 'status_code', 'unknown')}")
        except Exception as e:
            logger.warning(f"[{self.name}] 预热失败: {e}")

    def _should_stop(self):
        if self.stop_check and self.stop_check():
            return True
        return False

    @abstractmethod
    def fetch_list(self, page=1, **kwargs):
        pass

    @abstractmethod
    def fetch_detail(self, url):
        pass

    @abstractmethod
    def parse_list(self, html):
        pass

    @abstractmethod
    def parse_detail(self, html, url):
        pass

    def request(self, url, method="GET", params=None, data=None, encoding=None, verify=True):
        for attempt in range(MAX_RETRIES):
            try:
                self._update_session_headers()

                delay = REQUEST_DELAY + random.uniform(0.5, 2.5)
                time.sleep(delay)

                if HAS_CURL_CFFI:
                    resp = self.session.request(
                        method=method,
                        url=url,
                        params=params,
                        data=data,
                        timeout=REQUEST_TIMEOUT,
                        verify=verify,
                        allow_redirects=True,
                    )
                else:
                    if method == "GET":
                        resp = self.session.get(
                            url, params=params, timeout=REQUEST_TIMEOUT, verify=verify
                        )
                    else:
                        resp = self.session.post(
                            url, data=data, timeout=REQUEST_TIMEOUT, verify=verify
                        )

                if resp.status_code == 403:
                    logger.warning(
                        f"[{self.name}] 403 Forbidden (第{attempt + 1}次), URL: {url}"
                    )
                    if attempt < MAX_RETRIES - 1:
                        wait = 8 + random.uniform(0, 8)
                        logger.info(f"[{self.name}] 等待 {wait:.1f} 秒后重试...")
                        time.sleep(wait)
                        self._warmed_up = False
                    continue

                if resp.status_code == 429:
                    logger.warning(f"[{self.name}] 429 Too Many Requests, 等待后重试...")
                    time.sleep(30 + random.uniform(0, 10))
                    continue

                if encoding:
                    resp.encoding = encoding
                else:
                    resp.encoding = getattr(resp, 'apparent_encoding', 'utf-8') or 'utf-8'
                resp.raise_for_status()
                return resp.text
            except Exception as e:
                logger.warning(
                    f"[{self.name}] 请求失败(第{attempt + 1}次): {url}, 错误: {e}"
                )
                if attempt < MAX_RETRIES - 1:
                    backoff_delay = REQUEST_DELAY * (2 ** attempt) + random.uniform(0, 3)
                    logger.info(f"[{self.name}] 等待 {backoff_delay:.1f} 秒后重试...")
                    time.sleep(backoff_delay)
        logger.error(f"[{self.name}] 请求失败({MAX_RETRIES}次后放弃): {url}")
        return None

    @staticmethod
    def compute_url_hash(url):
        return hashlib.sha256(url.encode("utf-8")).hexdigest()

    def save_bid(self, bid_data):
        url_hash = self.compute_url_hash(bid_data["url"])
        existing = db_manager.query_one(
            "SELECT id FROM bid_info WHERE url_hash = %s", (url_hash,)
        )
        if existing:
            logger.debug(f"[{self.name}] 跳过已存在: {bid_data['title'][:30]}")
            return False

        title = bid_data.get("title", "")
        if "国土成交" in title:
            logger.info(f"[{self.name}] 跳过国土成交类型: {title[:30]}")
            return False

        bid_data["url_hash"] = url_hash
        if "source" not in bid_data:
            bid_data["source"] = self.name

        bid_result_data = bid_data.pop("bid_result", None)

        for field in BID_INFO_FIELDS:
            if field not in bid_data:
                bid_data[field] = None

        sql_params = {f: bid_data.get(f) for f in BID_INFO_FIELDS}
        placeholders = ", ".join([f"%({f})s" for f in BID_INFO_FIELDS])
        fields_str = ", ".join([f"`{f}`" for f in BID_INFO_FIELDS])
        sql = f"INSERT INTO bid_info ({fields_str}) VALUES ({placeholders})"
        bid_id = db_manager.execute(sql, sql_params)

        sections = bid_data.get("sections", [])
        if sections and bid_id:
            self._save_sections(bid_id, sections)

        attachments = bid_data.get("attachments", [])
        if attachments and bid_id:
            self._save_attachments(bid_id, attachments)

        logger.info(f"[{self.name}] 保存成功: {bid_data['title'][:50]}")

        if bid_result_data and bid_id:
            self._save_bid_result(bid_id, bid_data, bid_result_data)

        return True

    def _save_bid_result(self, parent_id, parent_data, bid_result_data):
        result_content = bid_result_data.get("content", "")
        result_title = bid_result_data.get("title", "") or parent_data.get("title", "")
        result_url = bid_result_data.get("url", "") or parent_data.get("url", "")

        if not result_content:
            return

        result_title = re.sub(r'<[^>]+>', '', result_title).strip()

        result_bid = {
            "source": parent_data.get("source"),
            "title": result_title if result_title else parent_data.get("title", ""),
            "url": result_url,
            "buyer": parent_data.get("buyer"),
            "buyer_contact": parent_data.get("buyer_contact"),
            "agent": parent_data.get("agent"),
            "agent_contact": parent_data.get("agent_contact"),
            "deadline": parent_data.get("deadline"),
            "budget": parent_data.get("budget"),
            "publish_date": parent_data.get("publish_date"),
            "bidding_method": parent_data.get("bidding_method"),
            "supervisor": parent_data.get("supervisor"),
            "notice_nature": "已开标",
            "bid_type": "交易结果",
            "open_bid_time": parent_data.get("open_bid_time"),
            "province": parent_data.get("province"),
            "city": parent_data.get("city"),
            "content": result_content,
            "transaction_result": None,
            "correction_content": None,
            "open_bid_record": None,
            "url_hash": self.compute_url_hash(result_url + "#result"),
            "parent_id": parent_id,
        }

        extracted = self._extract_bid_result_info(result_content)
        result_bid.update(extracted)

        for field in BID_INFO_FIELDS:
            if field not in result_bid:
                result_bid[field] = None

        sql_params = {f: result_bid.get(f) for f in BID_INFO_FIELDS}
        placeholders = ", ".join([f"%({f})s" for f in BID_INFO_FIELDS])
        fields_str = ", ".join([f"`{f}`" for f in BID_INFO_FIELDS])
        sql = f"INSERT INTO bid_info ({fields_str}) VALUES ({placeholders})"
        result_bid_id = db_manager.execute(sql, sql_params)

        if result_bid_id:
            result_attachments = bid_result_data.get("attachments", [])
            if result_attachments:
                self._save_attachments(result_bid_id, result_attachments)
            logger.info(f"[{self.name}] 保存中标公告: {result_bid['title'][:50]}")

    def _extract_bid_result_info(self, text):
        result = {}
        if not text:
            return result

        winner = None
        win_amount = None

        lines = text.split('\n')
        in_candidate_table = False
        for line in lines:
            line = line.strip()
            if '投标人名称' in line and '|' in line:
                in_candidate_table = True
                continue
            if in_candidate_table and '|' in line:
                cells = [c.strip() for c in line.split('|') if c.strip()]
                if len(cells) >= 2 and cells[1] and not cells[1].startswith('标段'):
                    if '公司' in cells[1] or '集团' in cells[1] or '有限' in cells[1]:
                        if not winner:
                            winner = cells[1]
                        if len(cells) >= 3 and not win_amount:
                            am = re.search(r'([\d,]+\.?\d*)', cells[2])
                            if am:
                                win_amount = am.group(1) + '元'
                        in_candidate_table = False
                        break
            elif in_candidate_table and not line:
                continue
            elif in_candidate_table and '【' in line:
                in_candidate_table = False

        if not winner:
            m = re.search(r"(?:第一中标候选人|中标候选人)[：:]*\s*([^\s,，。；;\n（(（]+(?:公司|集团|有限|部|院|所|处|中心)[^\s,，。；;\n）)）]*)", text)
            if m:
                winner = m.group(1).strip()

        if not winner:
            m = re.search(r"(?:中标|成交)(?:候选人|供应商|单位|人)[名称]*[：:]\s*([^\s,，。；;\n（(（]+(?:公司|集团|有限|部|院|所|处|中心)[^\s,，。；;\n）)）]*)", text)
            if m:
                winner = m.group(1).strip()

        if not winner:
            m = re.search(r"([^\s,，。；;\n（(（]+(?:公司|集团|有限))[^\s,，。；;\n]*为(?:第一)?(?:中标|成交)(?:候选人|供应商|单位|人)", text)
            if m:
                winner = m.group(1).strip()

        if winner:
            winner = re.sub(r"(为中标人|为成交供应商|为中标供应商|为中标候选人)$", "", winner)
            result["winner"] = winner

        if not win_amount:
            m = re.search(r"(?:中标|成交).{0,4}(?:金额|价格|报价)[：:]*\s*\n?\s*([\d,]+\.?\d*\s*万?元?)", text)
            if m:
                win_amount = m.group(1).strip()

        if win_amount:
            result["win_amount"] = win_amount

        return result

    def _save_sections(self, bid_id, sections):
        clean_sections = []
        for section in sections:
            section["bid_id"] = bid_id
            for field in BID_SECTION_FIELDS:
                if field not in section:
                    section[field] = None
            clean_sections.append({f: section.get(f) for f in BID_SECTION_FIELDS})

        placeholders = ", ".join([f"%({f})s" for f in BID_SECTION_FIELDS])
        fields_str = ", ".join([f"`{f}`" for f in BID_SECTION_FIELDS])
        sql = f"INSERT INTO bid_section ({fields_str}) VALUES ({placeholders})"
        try:
            db_manager.execute_many(sql, clean_sections)
            logger.debug(f"[{self.name}] 保存 {len(sections)} 个标段")
        except Exception as e:
            logger.error(f"[{self.name}] 保存标段失败: {e}")

    def _save_attachments(self, bid_id, attachments):
        if not attachments:
            return
        os.makedirs(ATTACHMENT_DIR, exist_ok=True)
        bid_dir = os.path.join(ATTACHMENT_DIR, str(bid_id))
        os.makedirs(bid_dir, exist_ok=True)

        saved_count = 0
        for att in attachments:
            original_url = att.get("url", "")
            file_name = att.get("name", "")
            if not original_url:
                continue

            if not file_name:
                file_name = original_url.split("/")[-1].split("?")[0]
                if not file_name or len(file_name) > 200:
                    file_name = f"attachment_{saved_count + 1}"

            ext = os.path.splitext(file_name)[1].lower()
            if ext and ext not in ATTACHMENT_EXTENSIONS:
                continue

            file_type = ext.lstrip(".") if ext else None
            local_rel_path = None
            file_size = None
            download_ok = False

            local_path = os.path.join(bid_dir, file_name)
            base, ext_part = os.path.splitext(local_path)
            counter = 1
            while os.path.exists(local_path):
                local_path = f"{base}_{counter}{ext_part}"
                counter += 1

            for attempt in range(2):
                try:
                    if HAS_CURL_CFFI:
                        resp = self.session.get(
                            original_url, timeout=30, allow_redirects=True
                        )
                    else:
                        resp = self.session.get(
                            original_url, timeout=30, stream=True, verify=False
                        )
                    resp.raise_for_status()
                    content_type = resp.headers.get("Content-Type", "")
                    if not file_type:
                        if "pdf" in content_type:
                            file_type = "pdf"
                        elif "word" in content_type or "msword" in content_type:
                            file_type = "docx"
                        elif "excel" in content_type or "spreadsheet" in content_type:
                            file_type = "xlsx"
                        elif "zip" in content_type:
                            file_type = "zip"
                        else:
                            file_type = "unknown"

                    content = resp.content
                    with open(local_path, "wb") as f:
                        f.write(content)
                    file_size = os.path.getsize(local_path)
                    local_rel_path = os.path.relpath(local_path, ATTACHMENT_DIR).replace("\\", "/")
                    download_ok = True
                    break
                except Exception as e:
                    logger.warning(f"[{self.name}] 下载附件失败(第{attempt+1}次): {original_url}, 错误: {e}")
                    if os.path.exists(local_path):
                        os.remove(local_path)
                    if attempt == 0:
                        time.sleep(2)

            if download_ok:
                saved_count += 1
                logger.debug(f"[{self.name}] 下载附件: {file_name} ({file_size} bytes)")
            else:
                logger.info(f"[{self.name}] 附件下载失败，仅保存链接: {file_name}")
                if os.path.exists(local_path):
                    os.remove(local_path)

            att_data = {
                "bid_id": bid_id,
                "file_name": os.path.basename(local_path) if download_ok else file_name,
                "original_url": original_url,
                "local_path": local_rel_path,
                "file_size": file_size,
                "file_type": file_type,
            }
            for field in BID_ATTACHMENT_FIELDS:
                if field not in att_data:
                    att_data[field] = None

            placeholders = ", ".join([f"%({f})s" for f in BID_ATTACHMENT_FIELDS])
            fields_str = ", ".join([f"`{f}`" for f in BID_ATTACHMENT_FIELDS])
            sql = f"INSERT INTO bid_attachment ({fields_str}) VALUES ({placeholders})"
            try:
                db_manager.execute(sql, att_data)
            except Exception as e:
                logger.error(f"[{self.name}] 保存附件记录失败: {e}")

        if saved_count:
            logger.info(f"[{self.name}] 共下载 {saved_count}/{len(attachments)} 个附件")
        else:
            logger.info(f"[{self.name}] 发现 {len(attachments)} 个附件，均下载失败，已保存链接")

    def run(self, max_pages=5, **kwargs):
        logger.info(f"[{self.name}] 开始采集, 最大页数: {max_pages}")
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

            for item in items:
                if self._should_stop():
                    logger.info(f"[{self.name}] 收到停止信号, 中断采集")
                    break

                item_title = item.get("title", "")
                if "国土成交" in item_title:
                    logger.info(f"[{self.name}] 跳过国土成交类型: {item_title[:30]}")
                    continue
                try:
                    detail_html = self.fetch_detail(item["url"])
                    if detail_html:
                        detail = self.parse_detail(detail_html, item["url"])
                        records = detail.get("_records", [])
                        if not records:
                            detail_content = detail.get("content", "")
                            if not detail_content or len(detail_content.strip()) < 20:
                                logger.info(f"[{self.name}] 公告内容为空，跳过: {item_title[:30]}")
                                continue
                            item.update(detail)
                            if self.save_bid(item):
                                total_saved += 1
                        else:
                            for record in records:
                                if self._should_stop():
                                    break
                                merged = dict(item)
                                merged.update(record)
                                if "title" not in record or not record["title"]:
                                    merged["title"] = item.get("title", "")
                                if self.save_bid(merged):
                                    total_saved += 1
                    time.sleep(REQUEST_DELAY)
                except Exception as e:
                    logger.error(f"[{self.name}] 处理失败: {item.get('title', '')[:30]}, 错误: {e}")

            if self._should_stop():
                break

            time.sleep(REQUEST_DELAY)

        logger.info(f"[{self.name}] 采集完成, 共保存 {total_saved} 条")
        return total_saved
