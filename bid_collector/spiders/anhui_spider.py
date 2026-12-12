"""安徽省公共资源交易监管网爬虫 (https://ggzy.ah.gov.cn/zfcg/list).

技术特点:
1. 传统服务端渲染 (JSP), 无需 headless 浏览器, 直接 requests 抓取
2. 列表分页: POST /zfcg/list, body: currentPage=N&bulletinNature=1&time=&jyptId=&region=
3. 详情页: GET /zfcg/newDetail?guid={UUID}&tenderProjectType=&bulletinNature={1|3}
4. 公告类型: bulletinNature=1 采购公告, =3 交易结果
5. 反爬: 网宿 WAF (宽松), 需保持 JSESSIONID Cookie + 真实 UA + 请求间隔
"""
import re
import time
import hashlib
from datetime import datetime
from urllib.parse import urljoin, urlparse, parse_qs
import requests
from bs4 import BeautifulSoup
from loguru import logger
from bid_collector.spiders.base import BaseSpider
from bid_collector.config import REQUEST_DELAY


class AnhuiSpider(BaseSpider):
    """安徽省公共资源交易监管网爬虫"""

    SOURCE = "安徽省公共资源交易监管网"
    BASE_URL = "https://ggzy.ah.gov.cn"
    LIST_URL = "/zfcg/list"
    DETAIL_URL = "/zfcg/newDetail"

    # bulletinNature → bid_phase
    BULLETIN_NATURE_PHASE = {
        "1": "招标",  # 采购公告
        "3": "中标",  # 交易结果
    }

    # 列表页地区文本 → 公告类型 (从 span.area 文本 "【市-区县- 公告类型】" 解析)
    AREA_BID_TYPE_MAP = {
        "采购公告": "招标公告",
        "采购结果": "中标通知",
        "交易结果": "中标通知",
        "合同公告": "合同公告",
        "合同及履约": "合同公告",
        "更正公告": "信息变更",
        "废标公告": "废标公告",
    }

    def __init__(self):
        super().__init__(self.SOURCE)
        self._session = None

    def _get_session(self):
        """获取带 Cookie 的 requests Session"""
        if self._session is None:
            self._session = requests.Session()
            self._session.headers.update({
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                              "AppleWebKit/537.36 (KHTML, like Gecko) "
                              "Chrome/120.0.0.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9",
                "Referer": self.BASE_URL + self.LIST_URL,
            })
        return self._session

    # ------------------------------------------------------------------
    # 4 个抽象方法实现
    # ------------------------------------------------------------------

    def fetch_list(self, page=1, **kwargs):
        """返回列表 HTML 字符串.

        通过 POST 表单提交翻页:
        body: currentPage=N&bulletinNature=1&time=&jyptId=&region=
        """
        session = self._get_session()
        bulletin_nature = kwargs.get("bulletin_nature", "1")  # 默认采购公告
        try:
            data = {
                "currentPage": str(page),
                "bulletinNature": bulletin_nature,
                "time": "",
                "jyptId": "",
                "region": "",
            }
            url = self.BASE_URL + self.LIST_URL
            resp = session.post(url, data=data, timeout=30)
            resp.encoding = resp.apparent_encoding or "utf-8"
            if resp.status_code != 200:
                logger.error(f"[{self.name}] fetch_list page={page} 状态码={resp.status_code}")
                return ""
            return resp.text
        except Exception as e:
            logger.error(f"[{self.name}] fetch_list page={page} 失败: {e}")
            return ""

    def parse_list(self, html):
        """解析列表 HTML, 返回 items"""
        if not html:
            return []
        try:
            soup = BeautifulSoup(html, "lxml")
        except Exception:
            soup = BeautifulSoup(html, "html.parser")

        items = []
        # 列表项: div.list > ul:nth-child(2) > li.list-item
        for li in soup.select("div.list li.list-item"):
            try:
                a = li.select_one("a")
                if not a:
                    continue
                href = a.get("href", "")
                if not href:
                    continue
                detail_url = urljoin(self.BASE_URL, href)

                # 解析 guid 和 bulletinNature
                parsed = urlparse(detail_url)
                qs = parse_qs(parsed.query)
                guid = qs.get("guid", [""])[0]
                bulletin_nature = qs.get("bulletinNature", [""])[0]

                # 标题: 优先 title 属性 (完整), 兜底文本 (截断)
                title_span = a.select_one("span.title")
                title = ""
                if title_span:
                    title = title_span.get("title", "") or title_span.get_text(strip=True)

                # 地区/分类: "【宣城市-宣州区- 采购公告】"
                area_span = a.select_one("span.area")
                area_text = area_span.get_text(strip=True) if area_span else ""
                region, city, bid_type_from_area = self._parse_area_text(area_text)

                # 发布时间
                date_span = li.select_one("span.date")
                publish_date = ""
                if date_span:
                    publish_date = date_span.get_text(strip=True)

                # bid_phase: 优先从 bulletinNature 判断, 兜底从 area 文本
                bid_phase = self.BULLETIN_NATURE_PHASE.get(bulletin_nature, "")
                if not bid_phase:
                    for k, v in self.AREA_BID_TYPE_MAP.items():
                        if k in area_text:
                            if "中标" in v or "成交" in v:
                                bid_phase = "中标"
                            elif "合同" in v:
                                bid_phase = "中标"
                            else:
                                bid_phase = "招标"
                            break

                # bid_type
                bid_type = bid_type_from_area or (
                    "招标公告" if bulletin_nature == "1" else "中标通知"
                )

                if not title:
                    continue

                item = {
                    "title": title,
                    "url": detail_url,
                    "publish_date": publish_date,
                    "bid_type": bid_type,
                    "bid_phase": bid_phase,
                    "category": "其他类",  # 政府采购, 默认其他类, 详情页再细化
                    "province": "安徽",
                    "city": city or "",
                    "region": region or "",
                    "url_hash": hashlib.sha256(detail_url.encode()).hexdigest(),
                    "guid": guid,
                    "bulletin_nature": bulletin_nature,
                    "area_text": area_text,
                }
                items.append(item)
            except Exception as e:
                logger.debug(f"[{self.name}] 解析列表项失败: {e}")
                continue
        return items

    def _parse_area_text(self, area_text):
        """解析 '【宣城市-宣州区- 采购公告】' → (region, city, bid_type)"""
        if not area_text:
            return "", "", ""
        # 去除【】
        text = area_text.strip("【】[]()（）").strip()
        # 按 - 分割
        parts = re.split(r"[-\-—]", text)
        parts = [p.strip() for p in parts if p.strip()]
        region = parts[0] if parts else ""
        city = ""
        bid_type = ""
        if len(parts) >= 2:
            city = parts[0]
            region = parts[1] if len(parts) >= 2 else parts[0]
        # 从最后一段识别公告类型
        if parts:
            last = parts[-1]
            for k, v in self.AREA_BID_TYPE_MAP.items():
                if k in last:
                    bid_type = v
                    break
        return region, city, bid_type

    def fetch_detail(self, url):
        """返回详情 HTML 字符串.

        详情页内容通过 AJAX POST /zfcg/newDetailSub 加载:
        - type=bulletin (采购公告, bulletinNature=1)
        - type=zbjg (中标结果, bulletinNature=3)
        - body: type={type}&bulletinNature={bn}&guid={guid}&statusGuid=

        本方法直接调用该 API, 返回 HTML 片段 (含 article-text-box 正文).
        """
        session = self._get_session()
        try:
            # 从 URL 解析 guid 和 bulletinNature
            parsed = urlparse(url)
            qs = parse_qs(parsed.query)
            guid = qs.get("guid", [""])[0]
            bn = qs.get("bulletinNature", [""])[0]
            if not guid:
                logger.error(f"[{self.name}] URL 无 guid 参数: {url}")
                return ""

            # 先 GET 详情页 (建立 Referer + 维持 session)
            try:
                session.get(url, timeout=20)
            except Exception:
                pass

            # 调用 newDetailSub API
            api_type = "zbjg" if bn == "3" else "bulletin"
            api_url = self.BASE_URL + "/zfcg/newDetailSub"
            data = {
                "type": api_type,
                "bulletinNature": bn,
                "guid": guid,
                "statusGuid": "",
            }
            resp = session.post(api_url, data=data, timeout=30)
            resp.encoding = resp.apparent_encoding or "utf-8"
            if resp.status_code != 200:
                logger.error(f"[{self.name}] fetch_detail 状态码={resp.status_code}, url={url}")
                return ""
            return resp.text
        except Exception as e:
            logger.error(f"[{self.name}] fetch_detail 失败: {e}")
            return ""

    def parse_detail(self, html, url):
        """解析详情页 HTML, 提取完整字段"""
        if not html:
            return {}
        try:
            soup = BeautifulSoup(html, "lxml")
        except Exception:
            soup = BeautifulSoup(html, "html.parser")

        result = {}

        # 1. content: 详情正文 (主体容器)
        content_html = ""
        # 尝试多个容器选择器
        for selector in [
            "div.detail-content", "div.content", "div.article-content",
            "div.main-content", "div.detail", "div.article",
            "div.content-info", "div.info-content",
            ".article-body", ".detail-body",
        ]:
            container = soup.select_one(selector)
            if container:
                content_html = str(container)
                break
        if not content_html:
            # 兜底: 找最大的 div
            divs = soup.find_all("div")
            best_div = None
            best_len = 0
            for d in divs:
                t = d.get_text(strip=True)
                if len(t) > best_len:
                    best_len = len(t)
                    best_div = d
            if best_div and best_len > 100:
                content_html = str(best_div)

        content_text = soup.get_text(separator="\n", strip=True) if not content_html else \
            BeautifulSoup(content_html, "lxml").get_text(separator="\n", strip=True)
        # 清理文本 (去多余空白/HTML 实体等)
        if content_text:
            content_text = re.sub(r"\n{3,}", "\n\n", content_text)
            content_text = re.sub(r"[ \t]+", " ", content_text)
            content_text = content_text.strip()
        # 归一化: 合并被换行符分割的数字/中文 (PDF转文本问题, 影响所有字段提取)
        if content_text:
            content_text = self._normalize_text_numbers(content_text)
        result["content"] = content_text or content_html

        # 2. 从正文提取字段
        if content_text:
            # 项目编号
            project_number = self._extract_field(content_text, [
                # 贪婪匹配: 后面跟中文/标点/换行 结束
                r"项目编号[：:]\s*([A-Za-z0-9][A-Za-z0-9\-_/#]{3,80}?)(?=[，。、;；\s\n（(]|$)",
                r"采购编号[：:]\s*([A-Za-z0-9][A-Za-z0-9\-_/#]{3,80}?)(?=[，。、;；\s\n（(]|$)",
                r"招标编号[：:]\s*([A-Za-z0-9][A-Za-z0-9\-_/#]{3,80}?)(?=[，。、;；\s\n（(]|$)",
                # 兜底: 中间无标点, 用中文边界
                r"项目编号[：:]\s*([A-Za-z0-9][A-Za-z0-9\-_/#]{3,80}?)(?=[\u4e00-\u9fa5])",
            ])
            result["project_number"] = project_number

            # 采购人 (buyer)
            buyer = self._extract_buyer(content_text)
            result["buyer"] = buyer

            # 代理机构 (agent)
            agent = self._extract_agent(content_text)
            result["agent"] = agent

            # 采购人联系方式
            buyer_contact = self._extract_contact(content_text, "采购人")
            result["buyer_contact"] = buyer_contact

            # 代理机构联系方式
            agent_contact = self._extract_contact(content_text, "代理机构")
            result["agent_contact"] = agent_contact

            # 采购人地址
            buyer_address = self._extract_address(content_text, "采购人")
            result["buyer_address"] = buyer_address

            # 代理机构地址
            agent_address = self._extract_address(content_text, "代理机构")
            result["agent_address"] = agent_address

            # 预算金额
            budget = self._extract_budget(content_text)
            result["budget"] = budget

            # 最高限价
            max_price = self._extract_max_price(content_text)
            result["max_price"] = max_price

            # 投标截止时间 (deadline)
            deadline = self._extract_deadline(content_text)
            result["deadline"] = deadline

            # 开标时间
            open_bid_time = self._extract_open_bid_time(content_text)
            result["open_bid_time"] = open_bid_time

            # 业务规则 1: 开标时间 = 投标截止时间 (政府采购惯例, 截止即开启)
            # 互相补全: 任一为空时, 用对方填充
            if deadline and not open_bid_time:
                open_bid_time = deadline
                result["open_bid_time"] = open_bid_time
            elif open_bid_time and not deadline:
                deadline = open_bid_time
                result["deadline"] = deadline

            # 中标供应商 (winner)
            winner = self._extract_winner(content_text)
            result["winner"] = winner

            # 中标金额
            win_amount = self._extract_win_amount(content_text)
            result["win_amount"] = win_amount

            # 业务规则 2: 中标（成交）金额就是预算金额
            # 仅在中标/成交阶段（bid_phase="中标"）适用, 此时:
            #   - 中标通知里只有"中标（成交）金额", 没有"预算"
            #   - 实际上中标（成交）金额 = 预算金额 (政府采购几乎无折扣)
            # 互相补全: 任一为空时, 用对方填充
            # 注意: bid_phase 在 list 阶段已确定, 通过 result["bid_phase"] 获取
            current_bid_phase = result.get("bid_phase", "")
            if current_bid_phase == "中标":
                if win_amount and not budget:
                    budget = win_amount
                    result["budget"] = budget
                elif budget and not win_amount:
                    win_amount = budget
                    result["win_amount"] = win_amount

            # 业务规则 3: 最高投标限价就是预算金额
            # 仅在招标阶段（bid_phase="招标"）适用, 此时:
            #   - 招标公告里只有"最高投标限价"或"预算", 本质相同
            #   - 最高投标限价 = 预算金额
            # 互相补全: 任一为空时, 用对方填充
            max_price = result.get("max_price", "")
            if current_bid_phase == "招标":
                if max_price and not budget:
                    budget = max_price
                    result["budget"] = budget
                elif budget and not max_price:
                    max_price = budget
                    result["max_price"] = max_price

            # 招标方式 (兜底从标题推断, 适用于中标公告正文无关键词的场景)
            # title 从 url 解析或从详情页 H2/title 标签获取
            title_from_detail = ""
            try:
                t_el = soup.find(["h1", "h2", "h3"]) or soup.select_one(".article-title")
                if t_el:
                    title_from_detail = t_el.get_text(strip=True)
            except Exception:
                pass
            bidding_method = self._extract_bidding_method(content_text, title_from_detail)
            result["bidding_method"] = bidding_method

        # 3. 发布时间: 详情页正文可能有, 兜底用 URL 参数
        if not result.get("publish_date"):
            # 详情页正文找 "公告时间" 等
            for pat in [
                r"发布日期[：:]\s*(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}[日号]?(?:\s*\d{1,2}:\d{1,2}(:\d{1,2})?)?)",
                r"公告时间[：:]\s*(\d{4}[-/年]\d{1,2}[-/月]\d{1,2}[日号]?)",
            ]:
                m = re.search(pat, content_text or "")
                if m:
                    result["publish_date"] = self._normalize_date(m.group(1))
                    break

        # 4. 附件提取: 安徽详情页的 PDF/Word/Excel 等附件
        #    链接在 <a href="...pdf/doc/..."> 标签中
        #    注意: 排除 "原文链接" 等导航链接
        attachments = []
        try:
            for tag in soup.find_all(["a", "iframe", "embed"]):
                href = tag.get("href", "") or tag.get("src", "")
                if not href:
                    continue
                # 只保留附件类型链接
                if not any(ext in href.lower() for ext in [".pdf", ".doc", ".docx", ".xls", ".xlsx", ".zip", ".rar"]):
                    continue
                # 排除导航/原文链接 (其 href 通常不含 PDF 等扩展名, 但 原文链接 指向外站)
                if "jump.html" in href or "javascript:" in href:
                    continue
                # 文件名
                name = tag.get_text(strip=True) or ""
                if not name or len(name) < 3:
                    # 从 URL 提取
                    from urllib.parse import unquote
                    name = unquote(href.split("/")[-1].split("?")[0]) or "附件"
                attachments.append({"url": href, "name": name})
        except Exception as e:
            logger.debug(f"[{self.name}] 提取附件失败: {e}")
        if attachments:
            result["attachments"] = attachments

        return result

    # ------------------------------------------------------------------
    # 字段提取辅助方法
    # ------------------------------------------------------------------

    def _extract_field(self, text, patterns):
        """通用字段提取: 按多个 pattern 依次匹配 (支持跨行)"""
        for pat in patterns:
            m = re.search(pat, text, re.MULTILINE)
            if m:
                val = m.group(1).strip().rstrip(",，;；:：.。 \n")
                if val and len(val) <= 80:
                    return val
        return None

    def _extract_buyer(self, text):
        """提取采购人/招标人.

        支持模式:
        - "采购人：XXX"
        - "采购人信息\n名 称：XXX" (安徽格式)
        - "名 称：XXX" (在采购人信息段后)
        """
        # 模式1: 直接 "采购人：XXX"
        patterns = [
            r"采购人[（(]名称[)）][：:]\s*([^\s,，;；。\n]{2,60})",
            r"采购人名称[：:]\s*([^\s,，;；。\n]{2,60})",
            r"采购人[：:]\s*([^\s,，;；。\n]{2,60})",
            r"招标人[（(]名称[)）][：:]\s*([^\s,，;；。\n]{2,60})",
            r"招标人名称[：:]\s*([^\s,，;；。\n]{2,60})",
            r"招标人[：:]\s*([^\s,，;；。\n]{2,60})",
        ]
        result = self._extract_field(text, patterns)
        if result:
            return result

        # 模式2: 安徽特有 "采购人信息\n名 称：XXX"
        # 找到 "采购人信息" 后面紧跟的 "名 称：XXX"
        m = re.search(r"采购人信息\s*\n\s*名\s*称[：:]\s*([^\s,，;；。\n]{2,60})", text)
        if m:
            val = m.group(1).strip()
            # 名称可能被换行分割到下一行 (如 "蒙城县自然资源和规划\n局")
            end_pos = m.end()
            if end_pos < len(text):
                tail = text[end_pos:end_pos+8]
                m2 = re.match(r"\s*\n\s*([\u4e00-\u9fa5]{1,4})", tail)
                if m2:
                    suffix = m2.group(1)
                    # 黑名单: 这些词是下一字段的开头, 不应拼入
                    # 单字: 地(地\n址), 名(名\n称), 电(电\n话), 联(联\n系), 项(项\n目)
                    # 多字: 地址, 名称, 电话, 联系人, 项目, 公示
                    blacklist = ("地", "名", "电", "联", "项", "公", "开", "地址", "名称", "电话", "联系人", "项目", "公示", "开启", "联")
                    if suffix not in blacklist:
                        candidate = val + suffix
                        if len(candidate) <= 30:
                            val = candidate
            return val

        # 模式3: "招标人信息\n名 称：XXX"
        m = re.search(r"招标人信息\s*\n\s*名\s*称[：:]\s*([^\s,，;；。\n]{2,60})", text)
        if m:
            val = m.group(1).strip()
            end_pos = m.end()
            if end_pos < len(text):
                tail = text[end_pos:end_pos+8]
                m2 = re.match(r"\s*\n\s*([\u4e00-\u9fa5]{1,4})", tail)
                if m2:
                    suffix = m2.group(1)
                    blacklist = ("地", "名", "电", "联", "项", "公", "开", "地址", "名称", "电话", "联系人", "项目", "公示", "开启", "联")
                    if suffix not in blacklist:
                        candidate = val + suffix
                        if len(candidate) <= 30:
                            val = candidate
            return val

        return None

    def _extract_agent(self, text):
        """提取代理机构.

        支持模式:
        - "代理机构：XXX"
        - "代理机构信息\n名 称：XXX" (安徽格式)
        """
        patterns = [
            r"代理机构[（(]名称[)）][：:]\s*([^\s,，;；。\n]{2,60})",
            r"代理机构名称[：:]\s*([^\s,，;；。\n]{2,60})",
            r"采购代理机构[：:]\s*([^\s,，;；。\n]{2,60})",
            r"招标代理机构[：:]\s*([^\s,，;；。\n]{2,60})",
            r"代理机构[：:]\s*([^\s,，;；。\n]{2,60})",
        ]
        result = self._extract_field(text, patterns)
        if result:
            return result

        # 安徽特有: "代理机构信息\n名 称：XXX"
        m = re.search(r"代理机构信息\s*\n\s*名\s*称[：:]\s*([^\s,，;；。\n]{2,60})", text)
        if m:
            val = m.group(1).strip()
            # 名称可能被换行分割到下一行 (如 "蒙城县鲲鹏项目管理有限责任公司\n地")
            # 但"地"是下一字段"地\n址:"的开头, 不应被拼入
            end_pos = m.end()
            if end_pos < len(text):
                tail = text[end_pos:end_pos+8]
                m2 = re.match(r"\s*\n\s*([\u4e00-\u9fa5]{1,4})", tail)
                if m2:
                    suffix = m2.group(1)
                    # 黑名单: 下一字段的开头字/词, 不应拼入
                    blacklist = ("地", "名", "电", "联", "项", "公", "开", "地址", "名称", "电话", "联系人", "项目", "公示", "开启", "联")
                    if suffix not in blacklist:
                        candidate = val + suffix
                        if len(candidate) <= 30:
                            val = candidate
            return val

        return None

    def _extract_contact(self, text, org_type):
        """提取联系方式. org_type: '采购人' or '代理机构'.

        支持模式:
        - "采购人联系方式：xxx"
        - "采购人信息\n... 联系方式：xxx" (安徽格式)
        - "联系方式：xxx" (在采购人信息段内)
        - 段内联系方式后可能带"姜先生18055009292、18955017952"中文+电话混合格式
        """
        # 模式1: 直接 "org_type联系方式：xxx" (限制最多 13 字符, 中国电话最长 13 字符)
        patterns = [
            rf"{org_type}[（(]联系方式[)）][：:]\s*([0-9\-+/()（）\s]{{4,13}})",
            rf"{org_type}联系方式[：:]\s*([0-9\-+/()（）\s]{{4,13}})",
            rf"{org_type}电话[：:]\s*([0-9\-+/()（）\s]{{4,13}})",
            rf"{org_type}[（(]电话[)）][：:]\s*([0-9\-+/()（）\s]{{4,13}})",
        ]
        val = self._extract_field(text, patterns)
        if val:
            return self._clean_phone(val)

        # 模式2: 安徽特有 - 在 "采购人信息" 或 "代理机构信息" 段内找 "联系方式：xxx"
        section_kw = "采购人信息" if org_type == "采购人" else "代理机构信息"
        idx = text.find(section_kw)
        if idx >= 0:
            # 限制段落只到下一段开头
            section_start = idx
            # 关键难点: 归一化把电话和后续段号拼到一起 (如 "78200163.项目")
            # 解决: 找下一"段号.标题"模式作为截断点
            contact_idx = text.find("联系方式", section_start)
            if contact_idx > 0:
                search_from = contact_idx
                # 段号 = 1-9 后面跟 "." 后面跟中文 (中文字段名通常是 2-4 个汉字)
                # 关键: 段号前是中文/标点/换行
                stop_m = re.search(r"(?<=[\u4e00-\u9fa5：：，,。、；;\s])([1-9])\.[\u4e00-\u9fa5]{2,4}", text[search_from:])
                if not stop_m:
                    stop_m = re.search(r"(?:\n)([1-9])\.[\u4e00-\u9fa5]{2,4}", text[search_from:])
                if stop_m:
                    section_end = search_from + stop_m.start()
                else:
                    section_end = section_start + 500
                section = text[section_start:section_end]
                # 段内"联系方式：xxx": 允许中文人名+电话混合 (如"姜先生、刘先生18055009292、18955017952")
                # 截断点: "地\s*址"/"联系人"/"项目联系人"/"3." 段号/换行
                m = re.search(r"联系方式[：:]\s*([\s\S]{2,80}?)(?=\s*(?:地\s*址|联系人|项目联系人|\d{4}年|^\d+\.|$))", section)
                if m:
                    raw = m.group(1).strip()
                    # 段号清理: 去除电话号码误合并的段号 (如 "179522.采购..." → "17952...")
                    # 模式: 数字(电话号码末位)+ 段号数字 + "." + 中文段名
                    # 例: "18055009292、189550179522.采购代理机构" → "18055009292、1895501795采购代理机构"
                    raw = re.sub(r"(?<=\d)\d\.([\u4e00-\u9fa5]{2,4})", r"", raw)
                    # 从 raw 中提取第一个电话号码
                    # 1. 11 位手机
                    m_phone = re.search(r"1[3-9]\d{9}", raw)
                    if m_phone:
                        return m_phone.group(0)
                    # 2. 座机: 0xx-xxxxxxx / 0xxx-xxxxxxx
                    m_phone = re.search(r"0\d{2,3}-?\d{7,8}", raw)
                    if m_phone:
                        phone = m_phone.group(0)
                        # 验证: 13 位座机后跟段号 (数字+.中文) 时, 截断到 12 位
                        # 例: "0551-63411413.采购..." → "0551-6341141"
                        if len(phone) == 13:
                            after = raw[m_phone.end():m_phone.end()+20]
                            sec_m = re.match(r"\d\.[\u4e00-\u9fa5]{2,4}", after)
                            if sec_m:
                                phone = phone[:12]
                        return phone
                    # 3. 兜底: 纯数字
                    m_phone = re.search(r"[\d\-]{7,13}", raw)
                    if m_phone:
                        return m_phone.group(0)

        # 模式3: 代理机构用 "项目联系方式"
        if org_type == "代理机构":
            m = re.search(r"项目联系方式[：:]\s*([0-9\-+/()（）\s]{4,13})", text)
            if m:
                return self._clean_phone(m.group(1))

        return None

    def _clean_phone(self, raw):
        """清理电话号码: 去空白, 去除因换行产生的重复字符, 避免跨段截取.

        常见格式:
        - "13966861596" (11位手机号)
        - "0563-8602712" (区号-7位号码)
        - "13966861596、0558-7820016" (多个号码取第一个)
        - "13966861596\n2" (PDF 误加的换行+数字, 去除)
        - "0558-78200163" (归一化后追加了段号"3.", 需要截断)
        - "0558-78200163.项目联系方式" (raw 中可能带有后续文字, 需要截断)
        """
        if not raw:
            return None
        # 去空白
        s = re.sub(r"\s+", "", raw)
        # 多个号码用 / 、 , 分隔, 只取第一个
        s = re.split(r"[/、,，;；]", s)[0]
        # 修复 归一化错误: 电话号码+段号误合并
        # 模式: 电话号码后紧跟 ".数字.中文" 段号模式
        # 例如 "0558-78200163.项目联系方式" 应截断为 "0558-7820016"
        # 特征: ".1-9" 段号, 后面跟 "." + 中文
        # 注意: "0558-78200163.项目" 中, "." 前面是 63 (电话号码末+段号), 后面是 "项目" (段标题)
        # 解决: 找到 ".1-9.中文" 模式, 在第一个 "." 前断开
        m_section = re.search(r"\.([1-9])\.[\u4e00-\u9fa5]", s)
        if m_section:
            # 段号位置
            section_pos = m_section.start() + 1  # "1-9" 数字位置
            # 段号前是电话号码, 截断到第一个 "."
            cut_pos = m_section.start()
            s = s[:cut_pos]
        # 优先尝试匹配 11位手机号 或 标准座机
        m = re.match(r"^(1[3-9]\d{9})", s)
        if m:
            s = m.group(1)
        else:
            # 标准座机: 0xxx-xxxxxxx (4位区号-7位本地, 共 12 字符) - 优先
            m7 = re.match(r"^(0\d{3}-\d{7})", s)
            m8 = re.match(r"^(0\d{3}-\d{8})", s)
            if m7 and m8:
                # 都有匹配, 说明 s >= 13 字符, 选哪一个?
                # 优先 7 位 (12 字符), 因为 8 位 (13 字符) 可能是电话号码+段号误合并
                # 验证: 如果 s[12] 是 1-9 (段号数字), 选择 7 位 (12 字符)
                # 如果 s[12] 是 0 或没有第 13 位, 选择 8 位 (13 字符)
                if len(s) > 12 and s[12] in '123456789':
                    s = m7.group(1)  # 7 位 - 12 字符
                else:
                    s = m8.group(1)  # 8 位 - 13 字符
            elif m7:
                s = m7.group(1)
            elif m8:
                s = m8.group(1)
            else:
                # 3 位区号-7位本地 (0xx-xxxxxxx 共 11 字符)
                m = re.match(r"^(0\d{2}-\d{7})", s)
                if m:
                    s = m.group(1)
        # 检测末尾是否有重复字符 (如 "86027122" 末尾的 "2" 重复)
        while len(s) > 13 and s[-1] == s[-2]:
            s = s[:-1]
        return s if len(s) >= 7 else None

    def _extract_address(self, text, org_type):
        """提取地址.

        支持模式:
        - "采购人地址：xxx"
        - "采购人信息\n... 地 址：xxx" (安徽格式)
        """
        # 模式1: 直接 "org_type地址：xxx"
        patterns = [
            rf"{org_type}[（(]地址[)）][：:]\s*([^\s,，;；。\n]{{4,80}})",
            rf"{org_type}地址[：:]\s*([^\s,，;；。\n]{{4,80}})",
        ]
        val = self._extract_field(text, patterns)
        if val:
            return val

        # 模式2: 安徽特有 - 在 "采购人信息" 或 "代理机构信息" 段内找 "地 址：xxx"
        section_kw = "采购人信息" if org_type == "采购人" else "代理机构信息"
        idx = text.find(section_kw)
        if idx >= 0:
            # 段范围扩大到 800 字符, 允许地址跨行
            section = text[idx:idx + 800]
            # 地址: 地\s*址[：:]\s* 后跟多行内容 (直到 "联系人/联系" 等)
            # 模式: 地\s*址[：:]\s*([^\n]*?\n?.*?)(?=\s*(?:联系人|联系\s*方式|名\s*称|2\.|3\.|$))
            m = re.search(r"地\s*址[：:]\s*([^\n]*(?:\n(?![一二三四五六七八九十]、|[123]\.|联系人|联系\s*方式|名\s*称|\d{4}年)[^\n]*)*)", section)
            if m:
                val = m.group(1).strip().rstrip(",，;；。 ")
                # 清理: 去掉内部换行(地址通常一行)
                val = re.sub(r"\s*\n\s*", "", val)
                return val

        return None

    def _extract_budget(self, text):
        """提取预算金额"""
        patterns = [
            r"预算金额[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*万元",
            r"预算金额[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*元",
            r"预算[（(]万元[)）][：:]\s*([0-9]+(?:\.[0-9]+)?)",
            r"项目预算[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*万元",
            r"项目预算[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*元",
        ]
        for pat in patterns:
            m = re.search(pat, text)
            if m:
                try:
                    val = float(m.group(1))
                    if val <= 0:
                        continue
                    if "万元" in pat or "（万元）" in pat:
                        return f"{val:g}万元"
                    else:
                        return f"{val/10000:g}万元"
                except Exception:
                    continue
        return None

    def _extract_max_price(self, text):
        """提取最高限价"""
        patterns = [
            r"最高限价[（(]万元[)）][：:]\s*([0-9]+(?:\.[0-9]+)?)",
            r"最高限价[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*万元",
            r"最高限价[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*元",
            r"最高投标限价[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*万元",
            r"最高投标限价[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*元",
        ]
        for pat in patterns:
            m = re.search(pat, text)
            if m:
                try:
                    val = float(m.group(1))
                    if val <= 0:
                        continue
                    if "万元" in pat or "（万元）" in pat:
                        return f"{val:g}万元"
                    else:
                        return f"{val/10000:g}万元"
                except Exception:
                    continue
        return None

    def _normalize_text_numbers(self, text):
        """归一化文本中被换行符分割的数字/中文.

        安徽详情页是 PDF 转文本, 字符常被换行符分割:
        "蒙城县\\n2026城乡建设用地" → "蒙城县2026城乡建设用地"
        "2026年\\n7\\n月\\n24\\n日\\n09点15分" → "2026年7月24日09点15分"
        "9时\\n3\\n0分" → "9时30分"
        "联系方式\\n：\\n13966861596" → "联系方式:13966861596"
        "1\\n3966861596" → "13966861596"
        "中标\\n金额：994500元" → "中标金额：994500元" (合并中文+中文)

        策略:
        1. 删除 数字之间的 \n
        2. 删除 数字与"年/月/日/时/点/分"之间的 \n (避免"地点\n2026"误匹配)
        3. 中文+数字 紧贴时合并 (避免"局\n地"跨字段误合并)
        4. 中文+中文 之间的 \n (仅在 2-4 字短词时合并, 避免长段误合并)
        5. 关键词+冒号+内容 之间的 \n
        6. 数字+空格+数字 合并 (如 "1 3966861596" → "13966861596")
        7. 修复合并错误: 段号与电话号码误合并
        """
        if not text:
            return text
        # 1. 删除 数字之间的 \n: "2026年\n7\n月" → "2026年7月"
        text = re.sub(r"(\d)\n+(\d)", r"\1\2", text)
        # 1b. 删除 数字 + 小数点之间的 \n: "910000\n.00" → "910000.00"
        text = re.sub(r"(\d)\n+(\.)", r"\1\2", text)
        # 2. 删除 数字与"年/月/日/时/点/分"之间的 \n
        text = re.sub(r"(\d)\n+(年|月|日|时|点|分)", r"\1\2", text)
        # 3. 删除 "年/月/日/时/点/分"与数字之间的 \n (避免"地点\n2026"误匹配)
        text = re.sub(r"(?<=\d)(年|月|日|时|点|分)\n+(\d)", r"\1\2", text)
        # 4. 删除 中文+数字 之间的 \n: "蒙城县\n2026" → "蒙城县2026"
        text = re.sub(r"([\u4e00-\u9fa5])\n+(\d)", r"\1\2", text)
        # 5. 删除 数字+中文 之间的 \n: "2026\n城乡" → "2026城乡"
        text = re.sub(r"(\d)\n+([\u4e00-\u9fa5])", r"\1\2", text)
        # 6. 删除 关键词+冒号+内容 之间的 \n: "联系方式\n：\n139..."
        text = re.sub(r"([\u4e00-\u9fa5]+)\n+([：:])\n+", r"\1\2", text)
        # 6b. 删除 关键词+\n+冒号 之间的 \n: "金额\n：\n139..." → "金额：139..."
        text = re.sub(r"([\u4e00-\u9fa5]+)\n+([：:])", r"\1\2", text)
        # 7. 删除 数字+空格+数字 合并 (如 "1 3966861596" → "13966861596")
        text = re.sub(r"(\d)\s+(\d{10,})", r"\1\2", text)
        # 8. 删除 数字+\n+中文标点 之间的 \n: "0.00\n元" → "0.00元" (重复步骤5, 兜底)
        text = re.sub(r"(\d)\n+([\u4e00-\u9fa5])", r"\1\2", text)
        # 9. 删除 特定中文关键词内的换行: 名称, 地址, 电话, 联系人, 采购人, 代理机构, 供应商, 预算, 金额 等
        #    这些词被换行分割时, 合并它们 (避免 buyer/agent 提取失败)
        keyword_merge_patterns = [
            r"名\s*称", r"地\s*址", r"电\s*话", r"联\s*系方式", r"联\s*系人",
            r"采购人\s*信息", r"代理机构\s*信息", r"供应商\s*名称", r"成交\s*金额",
            r"中标\s*金额", r"中标\s*供应商", r"采购\s*代理", r"采购\s*人", r"联系\s*人",
            r"联系\s*方式", r"联系\s*地址", r"联系\s*电话",
        ]
        for kw_pat in keyword_merge_patterns:
            # 合并关键词内空白 (包括 \n 和 普通空白)
            text = re.sub(kw_pat.replace("\\s*", "\\s+"), lambda m: m.group(0).replace("\n", ""), text, flags=re.UNICODE)
        return text

    def _extract_deadline(self, text):
        """提取投标截止时间.

        支持模式:
        - "截止时间：2026年7月14日9时00分"
        - "截止时间：\n2026年\n7\n月\n14\n日\n9时\n3\n0分" (数字被换行分割)
        - "1.提交（上传）投标文件截止时间（开标时间）：2026年07月24日09点30分"
        - "投标文件递交截止时间：2026-07-14 09:00"
        - "提交投标文件截止时间、开标时间和地点\n时间：\n2026年7月24日09点15分"
        """
        # 预处理: 合并被换行符分割的数字
        text = self._normalize_text_numbers(text)

        patterns = [
            # 安徽特有: 标签 + 嵌套括号 + 时间 (如 "1.提交（上传）投标文件截止时间（开标时间）：xxx")
            # 允许 "截止时间" 和 "：" 之间有换行符, 允许时间格式 "09点30分" 或 "09:30"
            r"(?:提交[（(]上传[)）]?)?(?:投标文件|响应文件)?截止时间[（(]开标时间[)）]?\s*[：:]\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2})\s*[点时:]\s*(\d{1,2})(?:\s*分)?",
            r"投标文件递交截止时间\s*[：:]\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2})\s*[点时:]\s*(\d{1,2})(?:\s*分)?",
            r"递交截止时间\s*[：:]\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2})\s*[点时:]\s*(\d{1,2})(?:\s*分)?",
            r"截止时间\s*[：:]\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2})\s*[点时:]\s*(\d{1,2})(?:\s*分)?",
            # "提交投标文件截止时间、开标时间和地点\n时间：xxx"
            r"提交投标文件截止时间[、，,]?\s*开标时间[和与]?地点\s*\n\s*时间\s*[：:]\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2})\s*[点时:]\s*(\d{1,2})(?:\s*分)?",
            # "提交投标文件截止时间、开标时间和地点\n2026年..." (无"时间："前缀, 直接是时间)
            r"提交投标文件\s*\n?\s*截止时间[、，,]?\s*开标时间[和与]?地点\s*(?:\n\s*)?(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2})\s*[点时:]\s*(\d{1,2})(?:\s*分)?",
            # 简化模式: "截止时间、开标时间和地点2026年7月27日8点30分" (无"提交投标文件"前缀)
            r"截止时间[、，,]?\s*开标时间[和与]?地点\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2})\s*[点时:]\s*(\d{1,2})(?:\s*分)?",
            # 简化模式: "截止时间、开标时间和地点\n2026年7月27日..." (有换行)
            r"截止时间[、，,]?\s*开标时间[和与]?地点\s*\n\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2})\s*[点时:]\s*(\d{1,2})(?:\s*分)?",
            # 标准格式 (非中文日期)
            r"投标截止时间\s*[：:]\s*(\d{4})[年/-](\d{1,2})[月/-](\d{1,2})[日号]?\s*(\d{1,2})[点时:](\d{1,2})(?::\d{1,2})?",
            r"递交截止时间\s*[：:]\s*(\d{4})[年/-](\d{1,2})[月/-](\d{1,2})[日号]?\s*(\d{1,2})[点时:](\d{1,2})(?::\d{1,2})?",
            r"截止时间\s*[：:]\s*(\d{4})[年/-](\d{1,2})[月/-](\d{1,2})[日号]?\s*(\d{1,2})[点时:](\d{1,2})(?::\d{1,2})?",
        ]
        for pat in patterns:
            m = re.search(pat, text)
            if m:
                try:
                    year = m.group(1)
                    month = m.group(2).zfill(2)
                    day = m.group(3).zfill(2)
                    hour = m.group(4).zfill(2) if m.group(4) else "00"
                    minute = m.group(5).zfill(2) if m.group(5) else "00"
                    return f"{year}-{month}-{day} {hour}:{minute}:00"
                except Exception:
                    continue
        return None

    def _extract_open_bid_time(self, text):
        """提取开标时间.

        支持模式:
        - "开标时间：2026年7月14日9时00分"
        - "开标时间：\n2026年\n7\n月\n14\n日\n9时\n3\n0分" (数字被换行分割)
        - "五、开启\n1.时间：2026年7月14日9时00分"
        - "（开标时间）：2026年07月24日09点30分"
        """
        # 预处理: 合并被换行符分割的数字
        text = self._normalize_text_numbers(text)

        patterns = [
            # "开标时间：xxx" - 允许冒号前有换行, 允许时间格式 "09点30分" 或 "09:30"
            r"开标时间\s*[：:]\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2})\s*[点时:]\s*(\d{1,2})(?:\s*分)?",
            r"开标日期\s*[：:]\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2})\s*[点时:]\s*(\d{1,2})(?:\s*分)?",
            # "（开标时间）：xxx"
            r"[（(]开标时间[)）]\s*[：:]\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2})\s*[点时:]\s*(\d{1,2})(?:\s*分)?",
            # "五、开启\n1.时间：xxx" 或 "五、开启\n时间：xxx"
            r"开启\s*\n\s*\d*\.?\s*时间\s*[：:]\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2})\s*[点时:]\s*(\d{1,2})(?:\s*分)?",
            # 复合模式: "截止时间、开标时间和地点2026年7月27日8点30分" (与 deadline 共享)
            r"截止时间[、，,]?\s*开标时间[和与]?地点\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2})\s*[点时:]\s*(\d{1,2})(?:\s*分)?",
            r"截止时间[、，,]?\s*开标时间[和与]?地点\s*\n\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2})\s*[点时:]\s*(\d{1,2})(?:\s*分)?",
            # 标准格式
            r"开标时间\s*[：:]\s*(\d{4})[年/-](\d{1,2})[月/-](\d{1,2})[日号]?\s*(\d{1,2})[点时:](\d{1,2})(?::\d{1,2})?",
            # 兜底: "开标时间：xxx" (无分, 只有日期+时)
            r"开标时间\s*[：:]\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*(\d{1,2})\s*[点时]",
        ]
        for pat in patterns:
            m = re.search(pat, text)
            if m:
                try:
                    year = m.group(1)
                    month = m.group(2).zfill(2)
                    day = m.group(3).zfill(2)
                    hour = m.group(4).zfill(2) if m.group(4) else "00"
                    # 最后一个 pattern 没有 "分" 的捕获组, minute 默认 "00"
                    if len(m.groups()) >= 5 and m.group(5):
                        minute = m.group(5).zfill(2)
                    else:
                        minute = "00"
                    return f"{year}-{month}-{day} {hour}:{minute}:00"
                except Exception:
                    continue
        return None

    def _extract_winner(self, text):
        """提取中标供应商"""
        patterns = [
            r"中标[（(]成交[)）]供应商[：:]\s*([^\s,，;；。\n]{2,80})",
            r"中标供应商[：:]\s*([^\s,，;；。\n]{2,80})",
            r"成交供应商[：:]\s*([^\s,，;；。\n]{2,80})",
            r"供应商名称[：:]\s*([^\s,，;；。\n]{2,80})",
            r"中标人[：:]\s*([^\s,，;；。\n]{2,80})",
            r"成交人[：:]\s*([^\s,，;；。\n]{2,80})",
        ]
        return self._extract_field(text, patterns)

    def _extract_win_amount(self, text):
        """提取中标金额

        支持的格式:
        - "中标（成交）金额：123.45万元" (直接数字)
        - "成交金额：715000.00元" (元, 转换万元)
        - "成交金额：人民币柒拾壹万伍仟元整（715000.00元）" (大写 + 小写)
        - "中标（成交）金额：人民币叁拾柒万伍仟壹佰捌拾元整（375180.00元）"
        - "成交价：XXX元"
        - "中标金额：994500.00元" (无冒号空格)
        - "中标\n金额：\n994500.00元" (PDF换行分割)
        - "成交金额：伍拾玖万陆仟元整（小写：596000.00元）" (小写在括号)
        """
        if not text:
            return None
        # 模式1: 数字 + 万元/元 (允许任意空白/换行)
        patterns_digital = [
            (r"中标[（(]成交[)）]金额\s*[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*万元", "万元"),
            (r"中标[（(]成交[)）]金额\s*[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*元", "元"),
            (r"中标金额\s*[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*万元", "万元"),
            (r"中标金额\s*[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*元", "元"),
            (r"成交金额\s*[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*万元", "万元"),
            (r"成交金额\s*[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*元", "元"),
            (r"中标价\s*[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*万元", "万元"),
            (r"中标价\s*[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*元", "元"),
            (r"成交价\s*[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*万元", "万元"),
            (r"成交价\s*[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*元", "元"),
            (r"最终报价\s*[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*万元", "万元"),
            (r"最终报价\s*[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*元", "元"),
        ]
        # 模式2: 括号中的数字 (大写 + 括号内小写)
        # "成交金额：人民币 XXX 元整（715000.00元）"
        # "成交金额：伍拾玖万陆仟元整（小写：596000.00元）"
        patterns_paren = [
            (r"(?:中标[（(]成交[)）]金额|成交金额|中标金额|成交价|中标价)\s*[：:][^（(]*[（(]\s*(?:大写[：:]?\s*)?(?:小写[：:]\s*)?([0-9]+(?:\.[0-9]+)?)\s*元", "元"),
            (r"(?:中标[（(]成交[)）]金额|成交金额|中标金额|成交价|中标价)\s*[：:][^（(]*[（(]\s*[0-9]+(?:\.[0-9]+)?\s*元[^）)]*[）)]\s*\(?小写[：:]\s*([0-9]+(?:\.[0-9]+)?)\s*元", "元"),
        ]
        # 模式3: "人民币" 关键字 + 元
        # "中标（成交）金额：人民币 XXX 元整（大写）（375180.00元）"
        # "中标（成交）金额：人民币 XXX 元整（\n（375180.00元）\n"
        patterns_rmb = [
            (r"中标[（(]成交[)）]金额\s*[：:]\s*人民币[\u4e00-\u9fa5元角分零壹贰叁肆伍陆柒捌玖拾佰仟万亿]+(?:[（(][^)）]*[）)])*[（(]\s*([0-9]+(?:\.[0-9]+)?)\s*元", "元"),
            (r"成交金额\s*[：:]\s*人民币[\u4e00-\u9fa5元角分零壹贰叁肆伍陆柒捌玖拾佰仟万亿]+(?:[（(][^)）]*[）)])*[（(]\s*([0-9]+(?:\.[0-9]+)?)\s*元", "元"),
            (r"中标金额\s*[：:]\s*人民币[\u4e00-\u9fa5元角分零壹贰叁肆伍陆柒捌玖拾佰仟万亿]+(?:[（(][^)）]*[）)])*[（(]\s*([0-9]+(?:\.[0-9]+)?)\s*元", "元"),
        ]
        # 模式4: "费率" 模式 - 不应提取为金额, 但仍要识别
        # 费率形式: "成交费率：66.66%" 或 "成交费率为 66.66 %"
        if re.search(r"(?:成交|中标)费率为?\s*[\d.]+\s*%", text):
            # 费率形式, 跳过金额提取
            pass

        for patterns in [patterns_digital, patterns_paren, patterns_rmb]:
            for pat, unit in patterns:
                m = re.search(pat, text)
                if m:
                    try:
                        val = float(m.group(1))
                        if val <= 0:
                            continue
                        if unit == "万元":
                            return f"{val:g}万元"
                        else:
                            return f"{val/10000:g}万元"
                    except Exception:
                        continue
        return None

    def _extract_bidding_method(self, text, title=None):
        """提取招标方式.

        优先从正文提取, 兜底从标题推断 (适用于中标公告正文无招标方式关键词的场景).
        """
        # 优先从正文提取
        if "公开招标" in text:
            return "公开招标"
        if "竞争性磋商" in text:
            return "竞争性磋商"
        if "竞争性谈判" in text:
            return "竞争性谈判"
        if "单一来源" in text:
            return "单一来源"
        if "邀请招标" in text:
            return "邀请招标"
        if "询价" in text:
            return "询价"

        # 兜底: 从标题推断
        if title:
            if "竞争性磋商" in title:
                return "竞争性磋商"
            if "竞争性谈判" in title:
                return "竞争性谈判"
            if "单一来源" in title:
                return "单一来源"
            if "询价" in title:
                return "询价"
            if "公开招标" in title or "招标" in title:
                return "公开招标"
            # 中标/成交公告默认公开招标 (政府采购法默认方式)
            if any(kw in title for kw in ["中标", "成交", "合同"]):
                return "公开招标"
        return None

    def _normalize_date(self, date_str):
        """归一化日期字符串为 YYYY-MM-DD HH:MM:SS 格式"""
        if not date_str:
            return None
        try:
            # 替换中文日期分隔符
            s = re.sub(r"[年月]", "-", date_str)
            s = re.sub(r"[日号]", "", s)
            s = s.strip()
            # 尝试解析
            for fmt in ["%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"]:
                try:
                    return datetime.strptime(s, fmt).strftime("%Y-%m-%d %H:%M:%S")
                except Exception:
                    continue
            return s
        except Exception:
            return date_str

    # ------------------------------------------------------------------
    # 自定义 run (采集两类: 采购公告 + 交易结果)
    # ------------------------------------------------------------------

    def run(self, max_pages=5, start_date=None, **kwargs):
        """自定义采集流程

        采集策略:
        - 同时抓取采购公告 (bulletinNature=1) 和交易结果 (bulletinNature=3)
        - 每类各抓 max_pages 页 (每页 10 条)
        - 共 max_pages * 2 * 10 = max_pages * 20 条
        - 100 条需要 max_pages=5 (5 * 20 = 100)

        Args:
            max_pages: 每类抓取的页数
            start_date: 起始日期 (YYYY-MM-DD), 早于此日期的跳过
        """
        logger.info(f"[{self.name}] 开始采集, max_pages={max_pages}")

        cutoff_date = None
        if start_date:
            try:
                if isinstance(start_date, str):
                    cutoff_date = datetime.strptime(start_date, "%Y-%m-%d").date()
                else:
                    cutoff_date = start_date
            except Exception:
                pass

        # 1. 抓取列表 (两类)
        all_items = []
        for bulletin_nature, label in [("1", "采购公告"), ("3", "交易结果")]:
            if self._should_stop():
                break
            logger.info(f"[{self.name}] 抓取 {label} (bulletinNature={bulletin_nature})")
            for page in range(1, max_pages + 1):
                if self._should_stop():
                    break
                html = self.fetch_list(page, bulletin_nature=bulletin_nature)
                if not html:
                    logger.warning(f"[{self.name}] {label} page {page} 无数据")
                    break
                items = self.parse_list(html)
                if not items:
                    logger.warning(f"[{self.name}] {label} page {page} 解析 0 条")
                    break
                # 日期过滤
                if cutoff_date:
                    filtered = []
                    for it in items:
                        try:
                            d = datetime.strptime(it.get("publish_date", ""), "%Y-%m-%d").date()
                            if d >= cutoff_date:
                                filtered.append(it)
                        except Exception:
                            filtered.append(it)
                    items = filtered
                all_items.extend(items)
                logger.info(f"[{self.name}] {label} page {page}: {len(items)} 条, 累计 {len(all_items)} 条")
                time.sleep(REQUEST_DELAY)

        if not all_items:
            logger.warning(f"[{self.name}] 无列表数据")
            return 0

        # 2. 去重 (按 url_hash)
        seen = set()
        unique = []
        for it in all_items:
            h = it.get("url_hash")
            if h and h not in seen:
                seen.add(h)
                unique.append(it)
        if len(unique) < len(all_items):
            logger.info(f"[{self.name}] 去重: {len(all_items)} → {len(unique)} 条")
        all_items = unique

        # 3. 抓详情并入库
        saved = 0
        skipped = 0
        for i, item in enumerate(all_items, 1):
            if self._should_stop():
                break

            # 脏数据过滤 (标题)
            skip_result = self._should_skip_item(item)
            if isinstance(skip_result, tuple):
                skip, reason = skip_result
            else:
                skip, reason = bool(skip_result), str(skip_result)
            if skip:
                skipped += 1
                logger.warning(f"[{self.name}] 跳过(标题) {i}/{len(all_items)}: {reason}")
                continue

            try:
                detail_html = ""
                for attempt in range(1, 3):
                    detail_html = self.fetch_detail(item["url"])
                    if detail_html:
                        break
                    if attempt < 2:
                        logger.debug(f"[{self.name}] 详情第 {i} 条第 {attempt} 次失败, 重试...")
                        time.sleep(3)

                if not detail_html:
                    skipped += 1
                    logger.warning(f"[{self.name}] 跳过(详情空) {i}/{len(all_items)}: {item.get('title', '')[:40]}")
                    continue

                detail = self.parse_detail(detail_html, item["url"])
                merged = {**item, **detail}

                skip_result = self._should_skip_item(merged, detail.get("content", ""))
                if isinstance(skip_result, tuple):
                    skip, reason = skip_result
                else:
                    skip, reason = bool(skip_result), str(skip_result)
                if skip:
                    skipped += 1
                    logger.warning(f"[{self.name}] 跳过(内容) {i}/{len(all_items)}: {reason}")
                    continue

                if self.save_bid(merged):
                    saved += 1

                if i % 10 == 0:
                    logger.info(f"[{self.name}] 进度 {i}/{len(all_items)}, 已保存 {saved}")

            except Exception as e:
                logger.error(f"[{self.name}] 详情抓取失败 ({i}/{len(all_items)}): {e}")

            time.sleep(REQUEST_DELAY)

        logger.info(f"[{self.name}] 采集完成, 保存 {saved} 条, 跳过 {skipped} 条")
        return saved
