import re
import time
from datetime import datetime
from bs4 import BeautifulSoup
from loguru import logger
from bid_collector.spiders.base import BaseSpider, clean_content
from bid_collector.utils.regions import extract_region


def _normalize_field_labels(plain):
    """规范化字段标签：去掉"招  标  人"这类标签字间的空格.

    仅当标签后跟冒号时才规范化, 避免误伤正文中的正常文字.
    例: "招  标  人：陇南市实验小学" -> "招标人：陇南市实验小学"
    """
    if not plain:
        return plain
    labels = [
        "招标人", "采购人", "采购单位", "建设单位", "项目业主", "业主单位",
        "发包人", "发包方", "建设方", "项目法人", "委托方",
        "联系人", "联系电话", "电话", "传真", "办公电话",
        "招标代理机构", "采购代理机构", "采购代理单位", "代理机构", "代理单位",
        "项目编号", "招标编号", "采购编号", "采购文件标号", "采购文件编号",
        "文件编号", "标段编号", "项目名称",
        "预算金额", "预算", "控制价", "采购方式",
        "开标时间", "投标截止时间", "中标人", "中标供应商",
        "中标金额", "中标价格", "地址", "联系方式", "经办人",
        "拟定唯一供应商", "拟定供应商", "供应商名称", "供应商地址",
        "响应文件递交截止时间", "递交投标文件截止时间",
        "提交投标文件截止时间",
        "投标文件递交截止时间", "投标文件递交的截止时间",
        "投标文件递交文件截止时间",
        "文件递交截止时间", "文件递交的截止时间", "递交截止时间",
    ]
    for label in labels:
        spaced = r"\s*".join(re.escape(ch) for ch in label)
        plain = re.sub(spaced + r"(\s*[：:])", label + r"\1", plain)
    return plain


class GansuSpider(BaseSpider):
    """甘肃经济信息网爬虫 (https://www.gsei.com.cn/html/1273/)"""

    SOURCE = "甘肃经济信息网"

    # 栏目映射: column_key -> (栏目ID, 栏目名称, bid_phase, bid_type, bidding_method)
    COLUMNS = {
        "gkzb":  ("1336", "公开招标",       "招标", "招标公告",   "公开招标"),
        "zbgg":  ("1337", "中标公示",       "中标", "中标公示",   None),
        "jzcs":  ("1662", "竞争性磋商/谈判", "招标", "竞争性磋商", "竞争性磋商"),
        "gzgg":  ("1657", "更正公告",       "招标", "更正公告",   None),
        "fbzz":  ("1656", "废标终止",       "招标", "废标公告",   None),
        "qtgg":  ("1663", "其他公告",       "招标", "其他公告",   None),
        "dyly":  ("1664", "单一来源公示",   "招标", "单一来源公示", "单一来源"),
    }

    LIST_URLS = {
        key: f"https://www.gsei.com.cn/html/{col_id}/"
        for key, (col_id, _, _, _, _) in COLUMNS.items()
    }

    def __init__(self):
        super().__init__(self.SOURCE)
        self._current_column = "gkzb"

    # ------------------------------------------------------------------
    # 多栏目采集入口
    # ------------------------------------------------------------------

    def run(self, max_pages=5, start_date=None, **kwargs):
        """逐栏目采集"""
        columns = kwargs.get("columns")
        if columns:
            if isinstance(columns, str):
                columns = [c.strip() for c in columns.split(",") if c.strip()]
            invalid = [c for c in columns if c not in self.COLUMNS]
            if invalid:
                logger.warning(f"[{self.name}] 未知栏目(已忽略): {invalid}")
            columns = [c for c in columns if c in self.COLUMNS]
        else:
            columns = list(self.COLUMNS.keys())

        logger.info(f"[{self.name}] 开始采集，共 {len(columns)} 个栏目: "
                     f"{', '.join(self.COLUMNS[c][1] for c in columns)}")

        total_saved = 0
        for i, column_key in enumerate(columns, 1):
            if self._should_stop():
                logger.info(f"[{self.name}] 收到停止信号，终止采集")
                break

            col_id, col_name, _, _, _ = self.COLUMNS[column_key]
            self._current_column = column_key
            logger.info(f"[{self.name}] ({i}/{len(columns)}) 栏目: {col_name} ({col_id})")

            kwargs["column"] = column_key
            try:
                saved = super().run(max_pages=max_pages, start_date=start_date, **kwargs)
                total_saved += saved
                logger.info(f"[{self.name}] 栏目 {col_name} 完成, 本次保存 {saved} 条")
            except Exception as e:
                logger.error(f"[{self.name}] 栏目 {col_name} 采集失败: {e}")
                continue

        logger.info(f"[{self.name}] 全部栏目采集完成, 共保存 {total_saved} 条")
        return total_saved

    # ------------------------------------------------------------------
    # 4 个抽象方法实现
    # ------------------------------------------------------------------

    def fetch_list(self, page=1, **kwargs):
        """获取列表页 HTML"""
        column = kwargs.get("column", self._current_column)
        col_id = self.COLUMNS.get(column, ("1336",))[0]
        if page == 1:
            url = f"https://www.gsei.com.cn/html/{col_id}/"
        else:
            url = f"https://www.gsei.com.cn/html/{col_id}/list-{page}.html"
        return self.request(url)

    def fetch_detail(self, url):
        """获取详情页 HTML"""
        if url and not url.startswith("http"):
            url = "https://www.gsei.com.cn" + url
        return self.request(url)

    def parse_list(self, html):
        """解析列表页"""
        if not html:
            return []
        soup = BeautifulSoup(html, "lxml")
        items = []

        # 主列表选择器: div.list 下的 ul li (避免误抓侧边栏)
        list_items = soup.select("div.list ul li")
        if not list_items:
            list_items = soup.select("div.list li")

        col_info = self.COLUMNS.get(self._current_column)
        bid_phase = col_info[2] if col_info else "招标"
        bid_type = col_info[3] if col_info else None
        bidding_method = col_info[4] if col_info else None
        col_id = col_info[0] if col_info else None

        for li in list_items:
            try:
                a_tag = li.find("a")
                if not a_tag:
                    continue
                title = a_tag.get_text(strip=True)
                if not title or len(title) < 4:
                    continue
                href = a_tag.get("href", "")
                if href and not href.startswith("http"):
                    if href.startswith("/"):
                        href = "https://www.gsei.com.cn" + href
                    else:
                        href = "https://www.gsei.com.cn/" + href

                # 过滤侧边栏: 只保留当前栏目的链接 (URL 含 /{col_id}/)
                if col_id and f"/{col_id}/" not in href:
                    continue

                # 发布日期: 优先从列表项文本提取 (格式 "2026-06-25标题...")
                publish_date = None
                li_text = li.get_text(strip=True)
                m = re.match(r"(\d{4}-\d{1,2}-\d{1,2})", li_text)
                if m:
                    publish_date = self._parse_date(m.group(1))
                # 兜底: 从 URL 提取 (/html/{col_id}/{YYYY-MM-DD}/content-{id}.html)
                if not publish_date:
                    m = re.search(r"/(\d{4}-\d{2}-\d{2})/content-", href)
                    if m:
                        publish_date = self._parse_date(m.group(1))

                items.append({
                    "title": title,
                    "url": href,
                    "publish_date": publish_date,
                    "bid_phase": bid_phase,
                    "bid_type": bid_type,
                    "bidding_method": bidding_method,
                    "buyer": None,
                    "buyer_contact": None,
                    "agent": None,
                    "agent_contact": None,
                    "deadline": None,
                    "budget": None,
                    "notice_nature": "正常公告",
                    "open_bid_time": None,
                    "content": None,
                    "transaction_result": None,
                    "sections": [],
                })
            except Exception as e:
                logger.error(f"[{self.name}] 解析列表项失败: {e}")
        return items

    def parse_detail(self, html, url):
        """解析详情页"""
        if not html:
            return {}
        soup = BeautifulSoup(html, "lxml")
        result = {}

        # 正文内容: 优先提取正文容器 artcon，避免误删
        content_div = soup.select_one("div.artcon")
        if not content_div:
            content_div = soup.select_one("div.article-content, div.article-body, div.detail-content")
        if not content_div:
            # 兜底: 使用整个 article 容器，但要清理掉非正文部分
            content_div = soup.select_one("div.article")
            if not content_div:
                content_div = soup.select_one("div.content, div.detail, div.article-content")

        if content_div:
            # 移除标题区域 (防止正文重复标题)
            for sel in [".artitle", ".article-title", ".title"]:
                for el in content_div.select(sel):
                    el.decompose()
            # 仅移除 artinfo 里的 ul (时间/来源列表)，不删整个 artinfo (正文可能嵌套其中)
            if content_div.parent and content_div.parent.select:
                for ul in content_div.parent.select("ul"):
                    ul.decompose()
            # 移除"上一篇/下一篇"导航元素
            for nav_class in ["change", "article-nav", "next-prev", "prev-next", "pn-nav", "pre-next", "fy", "page", "pre-next-article", "article-prev-next"]:
                for el in content_div.select(f"div.{nav_class}, p.{nav_class}, span.{nav_class}, ul.{nav_class}"):
                    el.decompose()
            # 也从父容器移除 change (上一篇/下一篇可能在 content_div 外层)
            parent = content_div.parent
            while parent and parent.name:
                for nav in parent.select("div.change, div.change.clearfix"):
                    nav.decompose()
                break
            # 移除包含"上一篇"、"下一篇"文字的元素
            for el in content_div.find_all(["div", "p", "span", "li", "ul"]):
                text = el.get_text(strip=True)
                if text and ("上一篇" in text or "下一篇" in text or "上一页" in text or "下一页" in text):
                    if len(text) < 200:
                        el.decompose()
            # 移除时间、来源等元信息行（兜底）
            for el in content_div.find_all(["div", "p", "span", "li"]):
                text = el.get_text(strip=True)
                if text and len(text) < 200:
                    if re.match(r"^(时间|发布时间|发布日期|来源|文章来源|作者|编辑|浏览次数|阅读次数|点击次数|发布单位|信息时间)[：:]", text):
                        el.decompose()
                    elif re.search(r"时间[：:].*来源[：:]", text):
                        el.decompose()

            result["content"] = clean_content(content_div)
        else:
            body = soup.select_one("body")
            if body:
                result["content"] = clean_content(body)[:8000]

        text = result.get("content", "")

        # 进一步清理正文中残留的"上一篇/下一篇"、"时间/来源"等行
        if text:
            lines = text.split("\n")
            cleaned_lines = []
            for line in lines:
                stripped = line.strip()
                if not stripped:
                    cleaned_lines.append(line)
                    continue
                # 跳过包含上一篇/下一篇的行
                if ("上一篇" in stripped or "下一篇" in stripped) and len(stripped) < 200:
                    continue
                # 跳过时间/来源行
                if re.match(r"^(时间|发布时间|发布日期|来源|文章来源|作者|编辑|浏览次数|阅读次数|点击次数|发布单位)[：:]", stripped):
                    continue
                if re.search(r"时间[：:].*来源[：:]", stripped) and len(stripped) < 200:
                    continue
                cleaned_lines.append(line)
            result["content"] = "\n".join(cleaned_lines)

        text = result.get("content", "")

        # 发布日期: 优先从 URL 提取，其次从页面元信息提取，最后才从正文提取
        if not result.get("publish_date"):
            # 从 URL 提取 (/html/{col_id}/{YYYY-MM-DD}/content-{id}.html)
            m = re.search(r"/(\d{4}-\d{2}-\d{2})/content-", url)
            if m:
                result["publish_date"] = self._parse_date(m.group(1))
            # 从 meta 标签提取
            if not result.get("publish_date"):
                meta_date = soup.find("meta", attrs={"name": re.compile("pubdate|publish|date", re.I)})
                if meta_date and meta_date.get("content"):
                    result["publish_date"] = self._parse_date(meta_date["content"])
            # 从页面的时间元信息行提取（从原始 soup 中提取，清理前的内容）
            if not result.get("publish_date"):
                for sel in [".artinfo", ".article-info", ".info"]:
                    info_el = soup.select_one(sel)
                    if info_el:
                        info_text = info_el.get_text(strip=True)
                        m = re.search(r"时间[：:]\s*(\d{4}[-/年]\d{1,2}[-/月]\d{1,2})", info_text)
                        if m:
                            result["publish_date"] = self._parse_date(m.group(1))
                            break

        # 从正文中提取字段
        result.update(self._extract_fields(text))

        # 附件
        attachments = self._extract_attachments(soup, url, content_div)
        if attachments:
            result["attachments"] = attachments

        return result

    # ------------------------------------------------------------------
    # 辅助方法
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_date(date_str):
        """解析多种日期格式"""
        if not date_str:
            return None
        date_str = date_str.strip()
        formats = [
            "%Y-%m-%d",
            "%Y/%m/%d",
            "%Y年%m月%d日",
            "%Y.%m.%d",
            "%Y%m%d",
        ]
        for fmt in formats:
            try:
                return datetime.strptime(date_str, fmt).strftime("%Y-%m-%d")
            except ValueError:
                continue
        m = re.search(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", date_str)
        if m:
            try:
                return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
            except ValueError:
                pass
        return None

    def _extract_fields(self, text):
        """从正文提取项目编号、采购单位、代理机构、预算等字段"""
        result = {}
        if not text:
            return result

        # 去除 HTML 标签，避免正则误捕获标签内容
        plain = re.sub(r"<[^>]+>", " ", text)
        plain = re.sub(r"\s+", " ", plain)
        # 规范化字段标签：去掉"招  标  人"这类标签字间的空格（仅当后跟冒号时）
        plain = _normalize_field_labels(plain)

        # 项目编号 (采购文件标号 = 项目编号)
        # 允许编号中间有单个空格 (PDF/HTML 转换导致, 如 "TZZRXMGLZX20260 34")
        if not result.get("project_number"):
            for pat in [
                r"项目编号[：:]\s*([A-Za-z0-9\u4e00-\u9fa5\[\]()\-_/]+(?:\s+[A-Za-z0-9]{1,10}){0,2})",
                r"招标编号[：:]\s*([A-Za-z0-9\u4e00-\u9fa5\[\]()\-_/]+(?:\s+[A-Za-z0-9]{1,10}){0,2})",
                r"采购编号[：:]\s*([A-Za-z0-9\u4e00-\u9fa5\[\]()\-_/]+(?:\s+[A-Za-z0-9]{1,10}){0,2})",
                r"采购文件标号[：:]\s*([A-Za-z0-9\u4e00-\u9fa5\[\]()\-_/]+(?:\s+[A-Za-z0-9]{1,10}){0,2})",
                r"采购文件编号[：:]\s*([A-Za-z0-9\u4e00-\u9fa5\[\]()\-_/]+(?:\s+[A-Za-z0-9]{1,10}){0,2})",
                r"文件编号[：:]\s*([A-Za-z0-9\u4e00-\u9fa5\[\]()\-_/]+(?:\s+[A-Za-z0-9]{1,10}){0,2})",
                r"标段编号[：:]\s*([A-Za-z0-9\u4e00-\u9fa5\[\]()\-_/]+(?:\s+[A-Za-z0-9]{1,10}){0,2})",
            ]:
                m = re.search(pat, plain)
                if m:
                    # 去掉编号中间的空格 (PDF 格式化导致的空格)
                    result["project_number"] = m.group(1).replace(" ", "").strip()[:100]
                    break

        # 采购单位 / 招标人 / 建设单位 / 项目业主
        if not result.get("buyer"):
            for pat in [
                r"(?:采购单位|采购人|招标人|建设单位|项目业主|业主单位|发包人|发包方|建设方|项目法人|委托方)[名称]*[：:]\s*([^\s,，。；;\n]{2,80}?)(?=\s*(?:\d+\s*\.?\s*\d*\s*)?(?:采购人地址|采购单位地址|人地址|单位地址|经办人|联系人|联系电话|办公电话|地址|联系方式|代理机构|代理单位|招标代理|采购代理|项目编号|项目名称|采购方式|预算|$))",
                r"项目业主为\s*([^\s,，。；;\n]{2,80})",
                r"受([^\s,，。；;]{2,60}?)(?:的)?委托",
            ]:
                m = re.search(pat, plain)
                if m:
                    val = m.group(1).strip()
                    if val and len(val) >= 2:
                        result["buyer"] = val[:200]
                    break

        # 代理机构 (兼容"采购代理单位"标签, 允许值含空格和括号)
        if not result.get("agent"):
            for pat in [
                r"(?:采购代理机构|采购代理单位|招标代理机构|代理机构|代理单位)[名称]*[：:]\s*([^,，。；;\n]{2,120}?)(?=\s*(?:\d+\s*\.?\s*\d*\s*)?(?:采购代理单位地址|采购代理机构地址|代理单位地址|代理机构地址|联系人|联系电话|电话|地址|联系方式|项目编号|$))",
                r"受\s+[^\s,，。；;]{2,60}?\s+委托.*?(?:代理机构|招标代理|采购代理单位)[：:]\s*([^,，。；;\n]{2,120})",
            ]:
                m = re.search(pat, plain)
                if m:
                    val = m.group(1).strip()
                    if val and len(val) >= 2:
                        result["agent"] = val[:200]
                    break

        # 采购联系人/电话 (招标人对应的联系人, 在招标人到代理机构之间)
        if not result.get("buyer_contact"):
            # 优先: 联系人+电话组合 (限制在招标人段落内, 不跨越到代理机构)
            m = re.search(
                r"(?:采购单位|采购人|招标人)[：:]\s*(?:(?!代理机构|代理单位).)*?"
                r"联系人[：:]\s*([^\s,，。；;\n]+)\s*"
                r"电\s*话[：:]\s*([0-9\-]+)",
                plain,
            )
            if m:
                result["buyer_contact"] = f"{m.group(1)} {m.group(2)}"[:200]
            else:
                # 仅联系人
                m = re.search(
                    r"(?:采购单位|采购人|招标人)[：:]\s*(?:(?!代理机构|代理单位).)*?"
                    r"联系人[：:]\s*([^\s,，。；;\n]+)",
                    plain,
                )
                if m:
                    result["buyer_contact"] = m.group(1)[:200]

        # 代理机构联系人/电话 (兼容"采购代理单位"标签)
        if not result.get("agent_contact"):
            m = re.search(
                r"(?:招标代理机构|采购代理机构|采购代理单位|代理机构|代理单位)[：:]\s*.*?"
                r"联系人[：:]\s*([^\s,，。；;\n]+)\s*"
                r"电\s*话[：:]\s*([0-9\-]+)",
                plain,
            )
            if m:
                result["agent_contact"] = f"{m.group(1)} {m.group(2)}"[:200]
            else:
                m = re.search(
                    r"(?:招标代理机构|采购代理机构|采购代理单位|代理机构|代理单位)[：:]\s*.*?"
                    r"联系人[：:]\s*([^\s,，。；;\n]+)",
                    plain,
                )
                if m:
                    result["agent_contact"] = m.group(1)[:200]

        # 预算金额 (兼容"预算 ：" 和 "88.00 万元" 数字与单位间有空格)
        if not result.get("budget"):
            for pat in [
                r"预算金额\s*[：:]\s*([0-9.]+\s*万元|[0-9.]+\s*元|[0-9.,]+)",
                r"预算\s*[：:]\s*([0-9.]+\s*万元|[0-9.]+\s*元|[0-9.,]+)",
                r"控制价\s*[：:]\s*([0-9.]+\s*万元|[0-9.]+\s*元|[0-9.,]+)",
            ]:
                m = re.search(pat, plain)
                if m:
                    result["budget"] = m.group(1).strip()[:100]
                    break

        # 采购方式
        if not result.get("bidding_method"):
            m = re.search(r"采购方式[：:]\s*([^\s,，。；;\n<>]{2,20})", plain)
            if m:
                result["bidding_method"] = m.group(1).strip()[:50]

        # 投标截止时间 / 开标时间
        # 业务规则: 响应文件递交截止时间 = 投标截止时间 = 开标时间 = 开启时间
        # 兼容多种标签和日期格式 (含数字间空格: "2026年0 7月16日", "20 26年", "202 6年")
        # 兼容 YYYY-MM-DD 日期格式和 "10 : 0 0" 时间格式
        if not result.get("deadline") or not result.get("open_bid_time"):
            # 日期时间正则 (兼容数字间空格)
            # 年: \d(?:\s?\d){3} 匹配 2026 / 20 26 / 202 6 / 2 0 2 6
            # 月/日/时/分: \d(?:\s?\d)? 匹配 07 / 0 7 / 7 等
            # 支持两种日期格式: "YYYY年MM月DD日" 和 "YYYY-MM-DD"
            _DT = (
                r"("
                # 格式1: YYYY年MM月DD日 HH时MM分
                r"\d(?:\s?\d){3}\s*年\s*\d(?:\s?\d)?\s*月\s*\d(?:\s?\d)?\s*日"
                r"\s*(?:上午|下午|早上)?\s*"
                r"(?:"
                r"\d(?:\s?\d)?\s*[时点](?:\s*\d(?:\s?\d)?\s*分)?\s*整?"
                r"|\d(?:\s?\d)?\s*[:：]\s*\d(?:\s?\d)?"
                r")"
                # 格式2: YYYY-MM-DD HH:MM
                r"|\d(?:\s?\d){3}\s*-\s*\d(?:\s?\d)?\s*-\s*\d(?:\s?\d)?\s*"
                r"(?:上午|下午|早上)?\s*"
                r"(?:"
                r"\d(?:\s?\d)?\s*[时点](?:\s*\d(?:\s?\d)?\s*分)?\s*整?"
                r"|\d(?:\s?\d)?\s*[:：]\s*\d(?:\s?\d)?"
                r")"
                r")"
            )

            # 标签列表 (按优先级排序: 开标时间 > 各种截止时间标签)
            time_labels = [
                "开标时间",
                "响应文件递交截止时间",
                "递交投标文件截止时间",
                "提交投标文件截止时间",
                "投标文件递交的截止时间",
                "投标文件递交截止时间",
                "投标文件递交文件截止时间",
                "投标截止时间",
                "文件递交的截止时间",
                "文件递交截止时间",
                "递交截止时间",
                "截止时间",
            ]

            found_time = None
            for label in time_labels:
                # 标签后允许:
                #   1. 可选括号说明 (如 "开标时间（递交投标文件截止时间）")
                #   2. 可选空格 + : 或 ：或 为 或空格
                #   3. 日期时间
                pat = (
                    re.escape(label)
                    + r"(?:（[^）]*）|\([^)]*\))?"
                    + r"\s*[：:]?\s*为?\s*"
                    + _DT
                )
                m = re.search(pat, plain)
                if m:
                    found_time = m.group(1).strip()
                    break

            # 兜底1: "截止时间为 xxx" 格式 (无冒号, 用"为"连接)
            if not found_time:
                m = re.search(r"截止时间为\s*" + _DT, plain)
                if m:
                    found_time = m.group(1).strip()

            # 兜底2: "于 xxx (北京时间) 前 提交/递交" 格式
            if not found_time:
                m = re.search(
                    r"于\s*" + _DT + r"\s*（?北京时间）?\s*前\s*(?:提交|递交)",
                    plain,
                )
                if m:
                    found_time = m.group(1).strip()

            # 兜底3: "于 xxx 举行开标(评标)会议" 格式 (中标公示中的开标时间)
            if not found_time:
                m = re.search(r"于\s*" + _DT + r"\s*举行开标", plain)
                if m:
                    found_time = m.group(1).strip()

            if found_time:
                # 清理: 去掉所有空格 (上午/下午不受影响)
                cleaned = re.sub(r"\s+", "", found_time)
                if not result.get("deadline"):
                    result["deadline"] = cleaned[:100]
                if not result.get("open_bid_time"):
                    result["open_bid_time"] = cleaned[:100]

        # 中标人 / 成交供应商 / 中标单位 (中标公示栏目)
        # 兼容多种格式:
        #   "中标人：xxx"            (标准)
        #   "中标人 名称：xxx"       (带空格的"名称"标签)
        #   "中标人名称：xxx"        (无空格的"名称"标签)
        #   "中标供应商：xxx"
        #   "成交供应商：xxx"
        #   "成交单位：xxx"
        #   "中标单位名称：xxx"      (中标单位 + 名称)
        #   "供应商名称：xxx"        (供应商 + 名称)
        #   "推荐中标候选人为：xxx"   (推荐中标候选人 + 为)
        #   "中标候选人为：xxx"      (中标候选人 + 为)
        # 后跟: 中标金额 / 中标价 / 地址 / 项目编号 / 联系人 / 金额 / 行尾
        if not result.get("winner"):
            for pat in [
                # 最高优先: 拟定(唯一)供应商(信息) (单一来源采购公告, 招标阶段即确定中标方)
                # 修复: 供应商(?:信息)? 整体可选 (原 供应商信息? 会强制要求 "信" 字)
                # 兼容多种格式:
                #   "拟定唯一供应商： 供应商名称：xxx公司 供应商地址：..."
                #   "拟定的唯一供应商：xxx公司 地址：..."
                #   "拟定唯一供应商信息： 名称：xxx公司 地址：..."
                #   "拟定供应商信息： 1.供应商名称：xxx公司 2.供应商地址：..."
                #   "拟定的唯一供应商： 公司名称：xxx公司； 公司地址：..."
                r"拟定(?:的)?(?:唯一)?供应商(?:信息)?\s*[：:]\s*"
                r"(?:(?:（[^）]*）|[（(]\d+[)）]|\d+[.、])\s*)?"
                r"(?:(?:供应商名称|公司名称|名称)\s*[：:]\s*)?"
                r"([^\s,，。；;\n（(]{2,80}?)"
                r"(?=(?:\s*\d+[.、]\s*|\s*（[^）]*）\s*|[；;]?\s*)"
                r"(?:供应商地址|供应商联系地址|注册地址|公司地址|地址|项目编号|联系人|电话|金额|序号|采用|理由|供应商资格|资格要求|包|$))",
                # 拟定供应商信息 xxx公司 地址为：... (无冒号格式)
                r"拟定(?:的)?(?:唯一)?供应商信息\s+"
                r"(?:(?:供应商名称|公司名称|名称)\s*[：:]\s*)?"
                r"([^\s,，。；;\n（(]{2,80}?)"
                r"(?=\s*(?:供应商地址|供应商联系地址|注册地址|公司地址|地址|地址为|项目编号|联系人|电话|金额|序号|采用|理由|供应商资格|资格要求|包|$))",
                # 拟定供应商为 xxx。 (叙述式格式)
                r"拟定供应商为\s*([^\s,，。；;\n（(]{2,80}?)(?=\s*(?:。|，|,|鉴于|根据|由于|$))",
                # 优先: 明确标签 + "名称" 后缀
                r"中标人\s*名称*[：:]\s*([^\s,，。；;\n]{2,80}?)(?=\s*(?:中标金额|中标价|地址|项目编号|联系人|电话|金额|中标|序号|$))",
                r"中标供应商\s*名称*[：:]\s*([^\s,，。；;\n]{2,80}?)(?=\s*(?:中标金额|中标价|地址|项目编号|联系人|电话|金额|中标|序号|$))",
                r"中标单位\s*名称*[：:]\s*([^\s,，。；;\n]{2,80}?)(?=\s*(?:中标金额|中标价|中标单位地址|地址|项目编号|联系人|电话|金额|序号|$))",
                r"成交供应商\s*名称*[：:]\s*([^\s,，。；;\n]{2,80}?)(?=\s*(?:成交金额|成交价|地址|项目编号|联系人|电话|金额|中标|序号|$))",
                r"成交单位\s*名称*[：:]\s*([^\s,，。；;\n]{2,80}?)(?=\s*(?:成交金额|成交价|地址|项目编号|联系人|电话|金额|中标|序号|$))",
                # 供应商名称: 后跟 供应商联系地址 / 供应商地址 / 成交金额 等
                # 改进: lookahead 增加 注册地址/公司地址/供应商资格/资格要求
                r"供应商\s*名称*[：:]\s*([^\s,，。；;\n]{2,80}?)"
                r"(?=\s*(?:供应商联系地址|供应商地址|注册地址|公司地址|成交金额|中标金额|地址|项目编号|联系人|电话|金额|序号|供应商资格|资格要求|$))",
                # 推荐中标候选人为 / 中标候选人为
                r"推荐中标候选人为[：:]\s*([^\s,，。；;\n]{2,80}?)(?=\s*(?:中标价|中标金额|成交金额|地址|项目编号|联系人|电话|金额|序号|$))",
                r"中标候选人为[：:]\s*([^\s,，。；;\n]{2,80}?)(?=\s*(?:中标价|中标金额|成交金额|地址|项目编号|联系人|电话|金额|序号|$))",
                # 次优先: 仅标签 + 冒号
                r"中标人[：:]\s*([^\s,，。；;\n]{2,80}?)(?=\s*(?:中标金额|中标价|地址|项目编号|联系人|电话|金额|序号|$))",
                r"中标供应商[：:]\s*([^\s,，。；;\n]{2,80}?)(?=\s*(?:中标金额|中标价|地址|项目编号|联系人|电话|金额|序号|$))",
                r"中标单位[：:]\s*([^\s,，。；;\n]{2,80}?)(?=\s*(?:中标金额|中标价|地址|项目编号|联系人|电话|金额|序号|$))",
                r"成交供应商[：:]\s*([^\s,，。；;\n]{2,80}?)(?=\s*(?:成交金额|成交价|地址|项目编号|联系人|电话|金额|序号|$))",
            ]:
                m = re.search(pat, plain)
                if m:
                    val = m.group(1).strip().rstrip(",，;；:：.。")
                    if val and len(val) >= 2:
                        result["winner"] = val[:200]
                        break

        # 兜底1: 表格表头 + 数据行 (无明确标签)
        # 格式: "供应商名称 供应商地址 中标（成交）金额 xxx公司 xxx地址 xxx元"
        # 注意: 后缀不含"有限"(会被"公司"捕获), 避免"xxx有限"被截断
        if not result.get("winner"):
            m = re.search(
                r"供应商名称\s+供应商地址\s+中标[（(]成交[)）]金额\s+"
                r"([^\s,，。；;\n]{2,80}?(?:公司|集团|院|所|处|中心|部|厂|社))",
                plain,
            )
            if m:
                val = m.group(1).strip().rstrip(",，;；:：.。")
                if val and len(val) >= 2:
                    result["winner"] = val[:200]

        # 兜底2: 表格表头 "成交单位名称 成交单位地址 成交金额（元）"
        # 格式: "序号 成交内容 成交单位名称 成交单位地址 成交金额（元）备注 1 xxx xxx xxx 无"
        if not result.get("winner"):
            m = re.search(
                r"成交单位名称\s+成交单位地址\s+成交金额[（(]元[)）]\s*备注?\s*"
                r"\d+\s+[^\s,，。；;\n]{0,80}?\s+"
                r"([^\s,，。；;\n]{2,80}?(?:公司|集团|院|所|处|中心|部|厂|社))",
                plain,
            )
            if m:
                val = m.group(1).strip().rstrip(",，;；:：.。")
                if val and len(val) >= 2:
                    result["winner"] = val[:200]

        # 兜底3: "中标候选人 名次 报价..." 表格, 找名次为"1"的公司
        # 格式: "中标候选人 名次 报价（万元）... xxx公司 1 34.482536 ..."
        if not result.get("winner"):
            m = re.search(
                r"中标候选人\s+名次\s+报价[（(]万元[)）][^。\n]{0,200}?"
                r"([^\s,，。；;\n]{2,80}?(?:公司|集团|院|所|处|中心|部|厂|社))\s+1\s+[\d.]+",
                plain,
            )
            if m:
                val = m.group(1).strip().rstrip(",，;；:：.。")
                if val and len(val) >= 2:
                    result["winner"] = val[:200]

        # 兜底4: "项目名称 中标单位 中标价（元）" 表格
        # 格式: "项目名称 中标 单位 中标价（元） xxx项目 xxx公司 xxx元"
        if not result.get("winner"):
            m = re.search(
                r"项目名称\s+中标\s*单位\s+中标价[（(]元[)）][^。\n]{0,200}?"
                r"([^\s,，。；;\n]{2,80}?(?:公司|集团|院|所|处|中心|部|厂|社))",
                plain,
            )
            if m:
                val = m.group(1).strip().rstrip(",，;；:：.。")
                if val and len(val) >= 2:
                    result["winner"] = val[:200]

        # 中标人联系方式 (中标人后续的 联系人+电话 或 地址)
        # 格式1: 中标人 ... 联系人：xxx 电话：xxx
        # 格式2: 中标人 ... 地址：xxx 联系人：xxx 电话：xxx
        # 格式3: 中标人 名称：xxx 地址：xxx (无联系方式, 仅地址)
        if not result.get("winner_contact"):
            winner = result.get("winner") or ""
            if winner:
                # 优先: 中标人/成交单位 段落内的 联系人+电话 组合
                # 在中标人出现位置之后、下一个招标人/代理机构出现位置之前 查找
                winner_pos = plain.find(winner)
                if winner_pos >= 0:
                    # 截取中标人之后的文本 (到下一段招标人/代理机构为止)
                    tail = plain[winner_pos:winner_pos + 600]
                    # 找到下一个"招标人/代理机构/采购人"边界
                    for boundary in ["招标人", "代理机构", "采购人", "招标代理", "采购代理"]:
                        bp = tail.find(boundary, len(winner))
                        if bp > 0:
                            tail = tail[:bp]
                            break
                    # 联系人 + 电话 组合
                    m = re.search(
                        r"联系人[：:]\s*([^\s,，。；;\n]+)\s*电话[：:]\s*([0-9\-]+)",
                        tail,
                    )
                    if m:
                        result["winner_contact"] = f"{m.group(1)} {m.group(2)}"[:200]
                    else:
                        # 仅电话
                        m = re.search(r"电话[：:]\s*([0-9\-]+)", tail)
                        if m:
                            result["winner_contact"] = m.group(1)[:200]
                        else:
                            # 仅联系人
                            m = re.search(r"联系人[：:]\s*([^\s,，。；;\n]+)", tail)
                            if m:
                                result["winner_contact"] = m.group(1)[:200]
                            else:
                                # 兜底: 中标人地址 (格式: 地址：xxx 或 中标单位地址：xxx)
                                m = re.search(
                                    r"(?:中标单位地址|成交单位地址|供应商地址|地址)[：:]\s*([^\s,，。；;\n]{4,80})",
                                    tail,
                                )
                                if m:
                                    result["winner_contact"] = f"地址: {m.group(1)}"[:200]

        # 中标金额
        # 兼容: "中标金额：xxx元" / "中标价：￥xxx元" / "成交金额：xxx万元" / "小写：xxx"
        if not result.get("win_amount"):
            for pat in [
                r"中标金额[：:]\s*[￥¥]?\s*([0-9.]+万元|[0-9.]+元|[0-9.,]+)",
                r"中标价[格格]?[：:]\s*[￥¥]?\s*([0-9.]+万元|[0-9.]+元|[0-9.,]+)",
                r"成交金额[：:]\s*[￥¥]?\s*([0-9.]+万元|[0-9.]+元|[0-9.,]+)",
                r"成交价[格格]?[：:]\s*[￥¥]?\s*([0-9.]+万元|[0-9.]+元|[0-9.,]+)",
                r"中标\s*价[：:]\s*[￥¥]?\s*([0-9.]+万元|[0-9.]+元|[0-9.,]+)",
                r"小写[：:]\s*([0-9.,]+)",
            ]:
                m = re.search(pat, plain)
                if m:
                    result["win_amount"] = m.group(1).strip()[:100]
                    break

        return result

    def _extract_attachments(self, soup, page_url, content_div=None):
        """提取附件链接"""
        attachments = []
        from urllib.parse import urljoin

        base_dir = page_url
        if base_dir:
            base_dir = base_dir.rsplit("/", 1)[0] + "/"

        def resolve_url(href):
            if href.startswith("http"):
                return href
            elif href.startswith("//"):
                return "https:" + href
            elif href.startswith("/"):
                return "https://www.gsei.com.cn" + href
            elif base_dir:
                return urljoin(base_dir, href)
            else:
                return "https://www.gsei.com.cn/" + href

        ext_pattern = re.compile(r"\.(pdf|docx?|xlsx?|zip|rar|wps|csv|txt|pptx?|jpg|png|gif|bmp)$", re.I)

        search_scope = content_div if content_div else soup

        # 1. 通过文件扩展名匹配
        for a in search_scope.select("a[href]"):
            href = a.get("href", "")
            if not href:
                continue

            is_attachment = False
            file_name = a.get_text(strip=True)

            # 方式1: URL中包含文件扩展名
            if ext_pattern.search(href):
                is_attachment = True

            # 方式2: 链接文字包含"附件"、"下载"等关键词
            if not is_attachment and file_name:
                if any(kw in file_name for kw in ["附件", "下载", "采购文件", "招标文件", "投标文件", "澄清", "补遗", "答疑"]):
                    if len(file_name) < 100:
                        is_attachment = True

            # 方式3: 链接在class包含attachment/file/download的容器中
            if not is_attachment:
                parent = a.find_parent(class_=re.compile("attachment|file|download|fj|enclosure", re.I))
                if parent:
                    is_attachment = True

            if not is_attachment:
                continue

            resolved = resolve_url(href)
            if not resolved:
                continue

            if not file_name:
                file_name = resolved.rsplit("/", 1)[-1].split("?")[0]

            # 去重
            if not any(att["url"] == resolved for att in attachments):
                attachments.append({
                    "name": file_name[:200],
                    "url": resolved,
                })

        # 2. 查找 iframe 中的附件
        for iframe in search_scope.select("iframe[src]"):
            src = iframe.get("src", "")
            if not src:
                continue
            if ext_pattern.search(src):
                resolved = resolve_url(src)
                file_name = src.rsplit("/", 1)[-1].split("?")[0]
                if not any(att["url"] == resolved for att in attachments):
                    attachments.append({
                        "name": file_name[:200],
                        "url": resolved,
                    })

        return attachments
