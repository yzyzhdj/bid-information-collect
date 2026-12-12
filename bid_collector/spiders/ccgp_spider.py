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

    # 进程级记忆: 一旦确认 WAF 拦截 HTTPS, 后续所有采集轮次/分类直接走 HTTP,
    # 避免每个分类第一次请求都白等 3 次 403 重试 (约 18 秒)
    _https_blocked = False

    def __init__(self):
        super().__init__(self.SOURCE)
        # www.ccgp.gov.cn 部署在网宿 CDN, WAF 会对被标记 IP 的 HTTPS 请求直接
        # 返回 403 (响应头 Ws-Action: bot), 而 80 端口 HTTP 回源请求可正常访问.
        # 首次 HTTPS 失败后自动降级 HTTP 并记忆; 也可用环境变量 CCGP_FORCE_HTTP=1
        # 强制全程 HTTP, 跳过探测.
        self._prefer_http = (
            os.getenv("CCGP_FORCE_HTTP", "0") == "1" or CcgpSpider._https_blocked
        )
        if self._prefer_http and not CcgpSpider._https_blocked:
            logger.info("[ccgp] CCGP_FORCE_HTTP=1, 全程使用 HTTP 访问")

    @staticmethod
    def _to_http(url):
        """将 www.ccgp.gov.cn 的 HTTPS 链接转为 HTTP (其他域名原样返回)"""
        if url and url.startswith("https://www.ccgp.gov.cn"):
            return "http://www.ccgp.gov.cn" + url[len("https://www.ccgp.gov.cn"):]
        return url

    def _request_auto_http(self, url):
        """请求 ccgp 页面, HTTPS 被 WAF 拦截时自动降级 HTTP.

        第一次降级成功后置 _prefer_http, 后续请求直接走 HTTP,
        避免每页/每条详情都重复 3 次 403 重试的开销.
        """
        if self._prefer_http:
            return self.request(self._to_http(url))
        html = self.request(url)
        if html is None:
            http_url = self._to_http(url)
            if http_url != url:
                logger.info(f"[ccgp] HTTPS 请求失败, 降级 HTTP 重试: {http_url[:90]}")
                html = self.request(http_url)
                if html is not None:
                    self._prefer_http = True
                    CcgpSpider._https_blocked = True
                    logger.info("[ccgp] HTTPS 被 WAF 拦截(403 bot), 后续请求自动切换为 HTTP")
        return html

    def fetch_list(self, page=1, **kwargs):
        category = kwargs.get("category", "gkzb")
        base_url = self.LIST_URLS.get(category, self.LIST_URLS["gkzb"])
        if page == 1:
            url = base_url
        else:
            url = base_url + f"index_{page - 1}.htm"
        return self._request_auto_http(url)

    def fetch_detail(self, url):
        if url and not url.startswith("http"):
            url = "https://www.ccgp.gov.cn" + url.lstrip("./")
        return self._request_auto_http(url)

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
            # 从 sections 中提取 top-level winner/win_amount (用于 中标公告 顶层显示)
            for s in sections:
                content = s.get("section_content", "")
                if "中标人" in content and not result.get("winner"):
                    m = re.search(r"中标人[：:]\s*(.+?)(?:;|;|详见|$)", content)
                    if m:
                        result["winner"] = m.group(1).strip()[:200]
                # 优先从 section 表格的 win_amount 列提取
                if s.get("win_amount") and not result.get("win_amount"):
                    result["win_amount"] = s["win_amount"]
                if s.get("estimated_price") and not result.get("win_amount"):
                    result["win_amount"] = s["estimated_price"]
                # 第一个有数据的标段即停止
                if result.get("winner") and result.get("win_amount"):
                    break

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
        return result

    def _extract_from_text(self, text):
        result = {}
        if not text:
            return result

        # 如果传入的是 HTML，先去除 HTML 标签
        if "<" in text and ">" in text:
            from bs4 import BeautifulSoup
            text = BeautifulSoup(text, "lxml").get_text(separator="\n")

        if not result.get("buyer"):
            m = re.search(r"(?:采购单位|采购人|招标人|建设单位|项目业主|业主单位|发包人|发包方|建设方|项目法人|委托方)[名称]*[：:]\s*([^\s,，。；;\n]+)", text)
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
            # 关键: 用 [ \t]* 不用 \s*, 防止 \n数字 残留
            # 兼容三种格式: 14点00分 / 14:00:00 / 14:00
            m = re.search(
                r"(?:截止时间|递交.*?截止时间|投标截止时间)[：:][\s\S]{0,40}?(\d{4}年\d{1,2}月\d{1,2}日[ \t]*\d{1,2}(?:[时:点]\d{1,2}(?:分?|:\d{1,2})?)?)",
                text,
            )
            if m:
                result["deadline"] = m.group(1).strip()
            else:
                # 兜底: 关键词后允许任意字符, 抓第一个日期
                m = re.search(
                    r"(?:截止时间|递交.*?截止时间|投标截止时间)[：:][\s\S]{0,80}?(\d{4}年\d{1,2}月\d{1,2}日)",
                    text,
                )
                if m:
                    result["deadline"] = m.group(1).strip()

        # 兜底: 投标截止时间就是开标时间, 若已识别 open_bid_time 但 deadline 仍为空则复用
        if not result.get("deadline") and result.get("open_bid_time"):
            result["deadline"] = result["open_bid_time"]

        if not result.get("open_bid_time"):
            # 关键: 用 [ \t]* 不用 \s*, 防止把后续 \n数字 吃进来
            m = re.search(
                r"开标时间[：:][ \t]*(\d{4}年\d{1,2}月\d{1,2}日[ \t]*\d{1,2}[时:点]\d{1,2}分?)",
                text,
            )
            if m:
                result["open_bid_time"] = m.group(1).strip()
            else:
                # 兜底: 允许 (空格/换行) 但只用第一个日期
                m = re.search(
                    r"开标时间[：:][\s\S]{0,15}?(\d{4}年\d{1,2}月\d{1,2}日)",
                    text,
                )
                if m:
                    result["open_bid_time"] = m.group(1).strip()

        if not result.get("bidding_method"):
            m = re.search(r"(?:采购方式|招标方式)[：:]\s*(\S+)", text)
            if m:
                # 去掉尾部标点: ；;,。 " " (中文/英文分号/逗号/句号/引号)
                v = m.group(1).strip().rstrip("；;,。\u3000\"'")
                if v: result["bidding_method"] = v[:50]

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

        if not result.get("project_number"):
            project_number_patterns = [
                r"(?:项目编号|招标编号|采购项目编号|采购编号|编号)[：:]\s*([^\s,，。；;\n]{4,50})",
                r"([A-Z]{2,4}[-_]?\d{4,10}[-_]?\d{2,6})",
                r"(?:CGP|ZC|GK|ZB)[-_]?\d{4,10}[-_]?\d{2,6}",
            ]
            for pat in project_number_patterns:
                m = re.search(pat, text)
                if m:
                    result["project_number"] = m.group(1).strip()
                    break

        # 中标公告字段 (仅适用于 中标公告/成交公告/中标结果)
        # 1) winner (供应商名称) — 出现在 "三、中标(成交)信息" 段 (中央公告格式)
        if not result.get("winner"):
            # 1a) "供应商名称:xxx" 形式 (中央公告)
            m = re.search(r"供应商名称[：:]\s*([^\n]+)", text)
            # 1c) "中标人:xxx" 形式 (其它变体)
            if not m:
                m = re.search(r"中标人[：:]\s*([^\n,，;；]+)", text)
            if m:
                val = m.group(1).strip()
                # 截断到 "供应商地址" 之前
                val = re.split(r"(?:供应商地址|地\s*址|联系人|电话)", val, maxsplit=1)[0].strip()
                # 过滤明显错误 (地址/数字/过短)
                if val and len(val) >= 2 and val not in ("/", "-", "无", "无供应商"):
                    if not re.match(r"^[\d,，\.]+$", val):  # 不是纯数字
                        result["winner"] = val[:200]

        # 2) win_amount (中标(成交)金额 / 总中标金额)
        if not result.get("win_amount"):
            # 多种格式兼容
            patterns = [
                # 中央公告: "中标（成交）金额：1071.0946380（万元）"
                r"中标[（(]成交[）)]\s*金额[：:]?\s*"
                r"(￥)?\s*([\d,，]+\.?\d*\s*"
                r"(?:[（(]\s*(?:万\s*元|元|人民币)\s*[）)]|\s*(?:万元|元|人民币)))",
                # 地方公告: "总中标金额: ￥3918.500000 万元（人民币）"
                r"总中标金额[：:]?\s*"
                r"(￥)?\s*([\d,，]+\.?\d*\s*"
                r"(?:[（(]\s*(?:万\s*元|元|人民币)\s*[）)]|\s*(?:万元|元|人民币)))",
                # 通用: "中标金额: 123 万元"
                r"(?:成交金额|中标金额|成交价|中标价|投标报价)[：:]?\s*"
                r"(￥)?\s*([\d,，]+\.?\d*\s*"
                r"(?:[（(]\s*(?:万\s*元|元|人民币)\s*[）)]|\s*(?:万元|元|人民币)))",
                # 元单位 (无 万)
                r"中标[（(]成交[）)]\s*金额[：:]?\s*"
                r"(￥)?\s*([\d,，]+\.?\d*\s*元)",
            ]
            for pat in patterns:
                m = re.search(pat, text)
                if m:
                    # 拼接金额和单位
                    val = (m.group(1) or "") + m.group(2)
                    result["win_amount"] = val.strip()[:200]
                    break

        # 3) winner_contact (项目联系方式 = 项目联系人 + 电话)
        if not result.get("winner_contact"):
            m_name = re.search(r"项目联系人[：:]\s*([^\n]+)", text)
            m_tel = re.search(r"项目联系电话[：:]\s*([\d\-]+)", text)
            if not m_tel:
                m_tel = re.search(r"电\s*话[：:]\s*(\d[\d\-\s（）\(\)]{5,30})", text)
            parts = []
            if m_name:
                parts.append(m_name.group(1).strip())
            if m_tel:
                parts.append(m_tel.group(1).strip())
            if parts:
                result["winner_contact"] = " ".join(parts)[:200]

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

            # DEBUG
            import sys as _sys
            _sys.stderr.write(f"[DEBUG] table: rows={len(rows)} first_cell_text={first_cell_text[:20]!r} is_summary={is_summary} cells={len(first_data_cells)}\n")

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
                    elif ("中标" in h and "金额" in h) or ("成交" in h and "金额" in h):
                        # 中标/成交金额列 — 用于提取 win_amount
                        if "win_amount" not in col_map:
                            col_map["win_amount"] = idx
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
                    elif ("供应商名称" in h or h == "供应商") and "supplier" not in col_map:
                        # 优先匹配"供应商名称"或单独的"供应商"列 (排除"供应商地址"覆盖)
                        col_map["supplier"] = idx
                    elif "供应商" in h and "地址" in h and "supplier_address" not in col_map:
                        col_map["supplier_address"] = idx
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

                # DEBUG
                import sys as _sys
                _sys.stderr.write(f"[DEBUG] table idx={len(sections)} col_map={col_map}\n")
                _sys.stderr.write(f"[DEBUG] header_texts={header_texts}\n")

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
                                elif field == "win_amount":
                                    # 中标/成交金额列 — 保存到 section 的 win_amount 字段
                                    section["win_amount"] = val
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
            att_id = att_id.rstrip(",")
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
                if href.startswith("//"):
                    # 协议相对 URL: //download.ccgp.gov.cn/xxx.pdf
                    href = "https:" + href
                elif href.startswith("/"):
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

    def run(self, max_pages=5, start_date=None, **kwargs):
        """start_date: 静态 HTML 列表, 由 base 层 post-filter 处理."""
        total_saved = 0
        categories = kwargs.get("categories", list(self.LIST_URLS.keys()))
        for category in categories:
            if self._should_stop():
                logger.info(f"[{self.name}] 收到停止信号, 跳过分类 {category}")
                break
            self._current_category = category
            kwargs["category"] = category
            logger.info(f"[{self.name}] 采集分类: {category}")
            total_saved += super().run(max_pages=max_pages, start_date=start_date, **kwargs)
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
