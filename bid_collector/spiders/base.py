import hashlib
import os
import re
import time
from datetime import datetime
import requests
from abc import ABC, abstractmethod
from loguru import logger
from bid_collector.config import HEADERS, REQUEST_DELAY, REQUEST_TIMEOUT, MAX_RETRIES, ATTACHMENT_DIR, ATTACHMENT_EXTENSIONS
from bid_collector.db.mysql_helper import db_manager


def clean_content(soup_or_element):
    from bs4 import BeautifulSoup, Tag
    element = soup_or_element
    for tag in element.find_all(["script", "style", "img"]):
        tag.decompose()

    # 保留 HTML 表格结构，移除危险属性
    dangerous_attrs = ["onclick", "onload", "onerror", "onmouseover", "onmouseout"]
    for tag in element.find_all(True):
        for attr in dangerous_attrs:
            if attr in tag.attrs:
                del tag.attrs[attr]
        # 移除javascript:链接
        if tag.get("href") and str(tag.get("href")).lower().startswith("javascript:"):
            del tag.attrs["href"]

    # 返回清理后的 HTML
    html = element.decode()
    # 移除多余空白
    html = re.sub(r"\n\s*\n", "\n", html)
    return html.strip()


BID_INFO_FIELDS = [
    "source", "title", "url", "buyer", "buyer_contact", "agent",
    "agent_contact", "deadline", "budget", "publish_date",
    "bidding_method", "supervisor", "notice_nature", "bid_type",
    "open_bid_time", "province", "city", "project_number", "content", "transaction_result",
    "correction_content", "open_bid_record", "url_hash", "parent_id",
    "winner", "win_amount", "winner_contact", "industry", "buyer_type", "doc_get_time",
    "buyer_address", "agent_address", "max_price",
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


class BaseSpider(ABC):
    def __init__(self, name):
        self.name = name
        self.session = requests.Session()
        self.session.headers.update(HEADERS)
        self.stop_check = None
        # 当前正在使用的代理 (用于失败时 mark_failed)
        self._current_proxy = None
        # 是否对本采集器启用代理
        self._use_proxy = True
        # 记录本采集器代理使用统计
        self._proxy_success = 0
        self._proxy_fail = 0

    def _should_stop(self):
        if self.stop_check and self.stop_check():
            return True
        return False

    def _get_proxies(self) -> dict:
        """获取本请求要使用的代理 (如果启用)"""
        try:
            from bid_collector.utils.proxy import proxy_rotator
            if not proxy_rotator.is_enabled() or not self._use_proxy:
                return {}
            p = proxy_rotator.get_proxy()
            if p:
                self._current_proxy = p
                return {"http": p.url, "https": p.url}
        except Exception as e:
            logger.debug(f"[{self.name}] 获取代理失败: {e}")
        self._current_proxy = None
        return {}

    def _mark_proxy_success(self):
        try:
            from bid_collector.utils.proxy import proxy_rotator
            if self._current_proxy:
                proxy_rotator.mark_success(self._current_proxy)
                self._proxy_success += 1
        except Exception:
            pass
        finally:
            self._current_proxy = None

    def _mark_proxy_failed(self):
        try:
            from bid_collector.utils.proxy import proxy_rotator
            if self._current_proxy:
                proxy_rotator.mark_failed(self._current_proxy)
                self._proxy_fail += 1
        except Exception:
            pass
        finally:
            self._current_proxy = None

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

    def request(self, url, method="GET", params=None, data=None, json=None, encoding=None, verify=True, force_new_proxy=False):
        """统一请求方法, 失败时自动换IP重试 (若启用代理)"""
        from urllib.parse import urlparse
        from bid_collector.config import REFERERS
        parsed = urlparse(url)
        domain = parsed.netloc
        referer = REFERERS.get(domain, f"https://{domain}/")

        last_err = None
        for attempt in range(MAX_RETRIES):
            if self._should_stop():
                return None
            try:
                proxies = self._get_proxies()
                # 用代理时, 每次都创建独立 session 避免 cookie/连接池指纹
                if proxies:
                    sess = requests.Session()
                    sess.headers.update(HEADERS)
                    sess.headers["Referer"] = referer
                else:
                    sess = self.session
                    if "Referer" not in sess.headers:
                        sess.headers["Referer"] = referer

                kwargs = dict(params=params, timeout=REQUEST_TIMEOUT, verify=verify)
                if proxies:
                    kwargs["proxies"] = proxies
                if json is not None:
                    kwargs["json"] = json
                elif data is not None:
                    kwargs["data"] = data
                if method == "GET":
                    resp = sess.get(url, **kwargs)
                else:
                    resp = sess.post(url, **kwargs)

                if encoding:
                    resp.encoding = encoding
                else:
                    resp.encoding = resp.apparent_encoding

                # 遇到限流/被封的状态码: 标记代理失败并换新IP重试
                if resp.status_code in (403, 429, 503):
                    logger.warning(f"[{self.name}] HTTP {resp.status_code} (疑似被封), 换IP重试: {url[:80]}")
                    self._mark_proxy_failed()
                    continue

                resp.raise_for_status()
                self._mark_proxy_success()
                return resp.text
            except requests.RequestException as e:
                last_err = e
                logger.warning(
                    f"[{self.name}] 请求失败(第{attempt + 1}次): {url[:80]}, 错误: {type(e).__name__}: {str(e)[:120]}"
                )
                self._mark_proxy_failed()
                if attempt < MAX_RETRIES - 1:
                    time.sleep(REQUEST_DELAY * (attempt + 1))
        if last_err:
            logger.error(f"[{self.name}] 请求最终失败: {url[:80]}, 最后错误: {last_err}")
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

        # 方法1：从表格中提取中标候选人（如"投标人名称"列）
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

        # 方法2：从纯文本中提取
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
        today = datetime.now().strftime("%Y-%m-%d")
        date_dir = os.path.join(ATTACHMENT_DIR, today)
        os.makedirs(date_dir, exist_ok=True)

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

            base_name = f"{bid_id}_{file_name}"
            local_path = os.path.join(date_dir, base_name)
            base, ext_part = os.path.splitext(local_path)
            counter = 1
            while os.path.exists(local_path):
                local_path = f"{base}_{counter}{ext_part}"
                counter += 1

            clean_url = original_url.strip()
            if clean_url.endswith(',') or clean_url.endswith('，'):
                clean_url = clean_url[:-1]
            clean_url = clean_url.replace(',"', '"').replace('，"', '"')
            if '?' in clean_url:
                parts = clean_url.split('?')
                params = parts[1]
                param_list = []
                for param in params.split('&'):
                    if '=' in param:
                        key, val = param.split('=', 1)
                        val = val.rstrip(',').rstrip('，')
                        param_list.append(f"{key}={val}")
                    else:
                        param_list.append(param)
                clean_url = f"{parts[0]}?{'&'.join(param_list)}"
            for attempt in range(3):
                try:
                    if "download.ccgp.gov.cn" in clean_url:
                        download_url = clean_url.replace("http://download.ccgp.gov.cn", "https://oss.ccgp.gov.cn")
                        download_url = download_url.replace("http://oss.ccgp.gov.cn", "https://oss.ccgp.gov.cn")
                        ccgp_headers = {
                            "Referer": "https://www.ccgp.gov.cn/",
                            "Origin": "https://www.ccgp.gov.cn",
                            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,image/apng,*/*;q=0.8",
                            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                            "Accept-Encoding": "gzip, deflate, br",
                            "Connection": "keep-alive",
                            "Upgrade-Insecure-Requests": "1",
                            "Sec-Ch-Ua": "\"Not/A)Brand\";v=\"8\", \"Chromium\";v=\"126\", \"Google Chrome\";v=\"126\"",
                            "Sec-Ch-Ua-Mobile": "?0",
                            "Sec-Ch-Ua-Platform": "\"Windows\"",
                            "Sec-Fetch-Dest": "document",
                            "Sec-Fetch-Mode": "navigate",
                            "Sec-Fetch-Site": "same-site",
                            "Sec-Fetch-User": "?1",
                        }
                        download_session = requests.Session()
                        download_session.headers.update(ccgp_headers)
                        download_session.mount("https://", requests.adapters.HTTPAdapter(max_retries=2))
                        resp = download_session.get(
                            download_url, timeout=60, stream=True, verify=False
                        )
                    else:
                        resp = self.session.get(
                            clean_url, timeout=60, stream=True, verify=False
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

                    with open(local_path, "wb") as f:
                        for chunk in resp.iter_content(chunk_size=8192):
                            f.write(chunk)
                    file_size = os.path.getsize(local_path)
                    local_rel_path = os.path.relpath(local_path, ATTACHMENT_DIR).replace("\\", "/")
                    download_ok = True
                    break
                except Exception as e:
                    logger.warning(f"[{self.name}] 下载附件失败(第{attempt+1}次): {clean_url}, 错误: {e}")
                    if os.path.exists(local_path):
                        os.remove(local_path)
                    time.sleep(3 * (attempt + 1))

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

    def _should_skip_item(self, item, detail_text=None):
        """统一过滤: 返回 (skip: bool, reason: str)
        过滤规则:
        1. 发布时间 > 今天 (未来的标讯, 显然是脏数据)
        2. 标题是 "1"/纯数字/空/太短
        3. 标题包含测试/占位关键词
        4. 内容空/太短/是占位文字
        """
        from datetime import datetime, date
        title = (item.get("title") or "").strip()
        title_l = title.lower()

        # 1. 标题过滤
        if not title:
            return True, "标题为空"
        if title in ("1", "2", "3", "4", "5", "6", "7", "8", "9", "0"):
            return True, f"标题是占位数字 ({title})"
        if title.isdigit():
            return True, f"标题是纯数字 ({title})"
        if len(title) < 5:
            return True, f"标题过短 ({len(title)} 字符): {title}"
        # 测试/占位关键词
        bad_words = ("test", "测试", "ceshi", "占位", "placeholder", "样例", "demo", "示例", "暂无")
        for w in bad_words:
            if w in title_l:
                return True, f"标题含测试/占位词 ({w}): {title[:30]}"
        # 重复字符 (如 "。。。。。" "------")
        if len(set(title)) <= 2 and len(title) >= 6:
            return True, f"标题是重复字符: {title[:30]}"

        # 2. 发布时间过滤 (未来的日期)
        pub = item.get("publish_date") or item.get("pub_date") or item.get("notice_pub_date")
        if pub:
            pub_str = str(pub).strip()
            pub_date = None
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
                try:
                    pub_date = datetime.strptime(pub_str[:19], fmt).date()
                    break
                except (ValueError, TypeError):
                    continue
            if pub_date:
                today = date.today()
                if pub_date > today:
                    return True, f"发布时间在未来 ({pub_date} > 今天 {today}): {title[:30]}"

        # 3. 内容过滤 (如果有 detail_text)
        if detail_text is not None:
            content = (detail_text or "").strip()
            if not content:
                return True, f"内容为空: {title[:30]}"
            if len(content) < 30:
                return True, f"内容过短 ({len(content)} 字符): {title[:30]} - {content[:30]}"
            # 占位文字
            placeholder_words = ("暂无内容", "暂无数据", "正在加载", "占位符", "敬请期待", "内容加载中", "无内容")
            if any(w in content for w in placeholder_words) and len(content) < 100:
                return True, f"内容是占位文字: {content[:30]}"

        return False, ""

    def run(self, max_pages=5, **kwargs):
        logger.info(f"[{self.name}] 开始采集, 最大页数: {max_pages}")
        total_saved = 0
        rate_limited_count = [0]  # 用列表实现 nonlocal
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
            # 限流标记
            if isinstance(items, dict) and items.get("__rate_limited__"):
                code = items.get("code")
                msg = items.get("message")
                rate_limited_count[0] += 1
                if rate_limited_count[0] >= 3:
                    logger.error(f"[{self.name}] 已连续 {rate_limited_count[0]} 次被限流 (code={code}), 停止本轮采集: {msg}")
                    break
                # 退避策略: 30s, 60s, 120s
                from bid_collector.config import RATE_LIMIT_RETRY_DELAYS
                wait_sec = RATE_LIMIT_RETRY_DELAYS[min(rate_limited_count[0] - 1, len(RATE_LIMIT_RETRY_DELAYS) - 1)]
                logger.warning(f"[{self.name}] API 限流 (code={code}), 等待 {wait_sec}s 后重试第 {page} 页...")
                if self._should_stop():
                    break
                time.sleep(wait_sec)
                page -= 1  # 重试这一页
                continue
            rate_limited_count[0] = 0  # 成功一次就重置

            if not items:
                logger.info(f"[{self.name}] 第 {page} 页无数据, 停止采集")
                break

            for item in items:
                if self._should_stop():
                    logger.info(f"[{self.name}] 收到停止信号, 中断采集")
                    break

                item_title = item.get("title", "")
                # 1. 过滤: 国土成交类型 (旧规则保留)
                if "国土成交" in item_title:
                    logger.info(f"[{self.name}] 跳过国土成交类型: {item_title[:30]}")
                    continue
                # 2. 过滤: 标题/日期脏数据 (新规则, 在拉详情前先过滤)
                skip, reason = self._should_skip_item(item)
                if skip:
                    logger.info(f"[{self.name}] 过滤跳过: {reason}")
                    continue
                try:
                    detail_html = self.fetch_detail(item["url"])
                    if detail_html:
                        detail = self.parse_detail(detail_html, item["url"])
                        records = detail.get("_records", [])
                        if not records:
                            detail_content = detail.get("content", "")
                            # 3. 过滤: 内容脏数据 (拉到详情后再过滤一次)
                            skip2, reason2 = self._should_skip_item(item, detail_text=detail_content)
                            if skip2:
                                logger.info(f"[{self.name}] 过滤跳过: {reason2}")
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
                                # 过滤 (应用到 merged 后)
                                rec_text = merged.get("content", "") or merged.get("description", "")
                                skip3, reason3 = self._should_skip_item(merged, detail_text=rec_text)
                                if skip3:
                                    logger.info(f"[{self.name}] 过滤跳过: {reason3}")
                                    continue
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
