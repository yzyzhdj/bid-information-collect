import re
import time
from datetime import datetime
from bs4 import BeautifulSoup
from loguru import logger
from bid_collector.spiders.base import BaseSpider, clean_content
from bid_collector.utils.regions import extract_region


# ====================================================================
# province/city 提取 (甘肃经济信息网专用)
# ====================================================================
# 甘肃区县/乡镇 → 城市映射 (兜底, 当 buyer_address 中只有区县名而无"市"后缀时)
_GANSU_COUNTY_TO_CITY = {
    # 兰州市
    "城关区": "兰州市", "七里河区": "兰州市", "西固区": "兰州市", "安宁区": "兰州市",
    "红古区": "兰州市", "永登县": "兰州市", "皋兰县": "兰州市", "榆中县": "兰州市",
    "兰州新区": "兰州市",
    # 兰州市特殊地名 (窑街=红古区镇名, 海石湾=红古区政府驻地)
    "窑街": "兰州市", "海石湾": "兰州市",
    # 金昌市
    "金川区": "金昌市", "永昌县": "金昌市",
    # 白银市
    "白银区": "白银市", "平川区": "白银市", "靖远县": "白银市", "会宁县": "白银市", "景泰县": "白银市",
    # 天水市
    "秦州区": "天水市", "麦积区": "天水市", "清水县": "天水市", "秦安县": "天水市",
    "甘谷县": "天水市", "武山县": "天水市", "张家川回族自治县": "天水市", "张家川县": "天水市",
    # 武威市
    "凉州区": "武威市", "民勤县": "武威市", "古浪县": "武威市",
    "天祝藏族自治县": "武威市", "武南镇": "武威市",
    # 张掖市
    "甘州区": "张掖市", "肃南裕固族自治县": "张掖市", "民乐县": "张掖市",
    "临泽县": "张掖市", "高台县": "张掖市", "山丹县": "张掖市",
    # 平凉市 (含县级市华亭市)
    "崆峒区": "平凉市", "泾川县": "平凉市", "灵台县": "平凉市", "灵台": "平凉市", "崇信县": "平凉市",
    "华亭市": "平凉市", "华亭县": "平凉市", "庄浪县": "平凉市", "静宁县": "平凉市",
    # 酒泉市
    "肃州区": "酒泉市", "金塔县": "酒泉市", "瓜州县": "酒泉市",
    "肃北蒙古族自治县": "酒泉市", "阿克塞哈萨克族自治县": "酒泉市",
    "敦煌市": "酒泉市", "玉门市": "酒泉市",
    # 庆阳市
    "西峰区": "庆阳市", "庆城县": "庆阳市", "环县": "庆阳市", "华池县": "庆阳市",
    "合水县": "庆阳市", "正宁县": "庆阳市", "宁县": "庆阳市", "镇原县": "庆阳市",
    # 定西市
    "安定区": "定西市", "通渭县": "定西市", "陇西县": "定西市", "渭源县": "定西市",
    "临洮县": "定西市", "漳县": "定西市", "岷县": "定西市",
    # 陇南市
    "武都区": "陇南市", "成县": "陇南市", "文县": "陇南市", "宕昌县": "陇南市",
    "康县": "陇南市", "西和县": "陇南市", "礼县": "陇南市", "两当县": "陇南市", "徽县": "陇南市",
    # 临夏回族自治州 (含县级市临夏市)
    "临夏市": "临夏回族自治州", "临夏县": "临夏回族自治州", "康乐县": "临夏回族自治州",
    "永靖县": "临夏回族自治州", "广河县": "临夏回族自治州", "和政县": "临夏回族自治州",
    "东乡族自治县": "临夏回族自治州", "东乡县": "临夏回族自治州",
    "积石山保安族东乡族撒拉族自治县": "临夏回族自治州",
    # 甘南藏族自治州 (含县级市合作市)
    "合作市": "甘南藏族自治州", "临潭县": "甘南藏族自治州", "卓尼县": "甘南藏族自治州",
    "舟曲县": "甘南藏族自治州", "迭部县": "甘南藏族自治州", "玛曲县": "甘南藏族自治州",
    "碌曲县": "甘南藏族自治州", "夏河县": "甘南藏族自治州",
}

# 甘肃城市短名 → 完整城市名 (兜底, 当 buyer 含 "白银XX公司"/"兰州XX学院" 时)
# 注意: 短名匹配需限制在 buyer 字段开头, 避免误匹配 "白银时代"/"天水温泉" 等
_GANSU_CITY_SHORTNAMES = {
    "兰州": "兰州市",
    "嘉峪关": "嘉峪关市",
    "金昌": "金昌市",
    "白银": "白银市",
    "天水": "天水市",
    "武威": "武威市",
    "张掖": "张掖市",
    "平凉": "平凉市",
    "酒泉": "酒泉市",
    "庆阳": "庆阳市",
    "定西": "定西市",
    "陇南": "陇南市",
    "临夏": "临夏回族自治州",
    "甘南": "甘南藏族自治州",
    # 特殊企业: 酒钢集团 (酒泉钢铁集团, 总部位于嘉峪关市)
    "酒钢": "嘉峪关市",
}


def _infer_city_from_county(text):
    """从文本中根据甘肃区县名推断所属城市 (兜底逻辑)."""
    if not text:
        return None
    for county, city in _GANSU_COUNTY_TO_CITY.items():
        if county in text:
            return city
    return None


def _infer_city_from_shortname(buyer):
    """从 buyer 字段开头匹配城市短名 (兜底逻辑).

    仅在 buyer 开头匹配 (前 6 字符), 避免误匹配 "白银时代" 等无关词.
    特殊: "酒钢" 关键词可在 buyer 任意位置匹配 (因 buyer 形如 "酒钢集团XX公司").
    例: "白银恒诚机械..." -> "白银市"
        "酒钢集团宏兴公司" -> "嘉峪关市"
    """
    if not buyer:
        return None
    # 仅在 buyer 前 6 字符中匹配 (足够覆盖 "嘉峪关"/"临夏回" 等)
    head = buyer[:6]
    for short, city in _GANSU_CITY_SHORTNAMES.items():
        if short in head:
            return city
    # 特殊: 酒钢集团系列公司 (buyer 可能以 "供应链管理分公司" 开头, 但 title 含 "酒钢")
    if "酒钢" in buyer:
        return "嘉峪关市"
    return None


def _extract_gansu_region(buyer, buyer_address, title=None):
    """甘肃经济信息网专用 region 提取.

    策略:
    1. province 固定为 "甘肃" (甘肃经济信息网, 避免误匹配 "北京时间" 等)
    2. city 优先用 extract_region 在短文本中找 (仅当 province=甘肃 时才取 city)
    3. city 兜底: 区县→城市映射 -> buyer 开头短名映射 -> title 开头短名映射 -> 酒钢特殊匹配

    Args:
        buyer: 采购单位名称
        buyer_address: 采购单位地址
        title: 公告标题 (可选, 用于兜底匹配)
    """
    text = " ".join(filter(None, [buyer or "", buyer_address or "", title or ""]))

    # 1. province 固定为 "甘肃" (甘肃经济信息网)
    province = "甘肃"

    # 2. city 优先用 extract_region 在短文本中找 (仅当 province=甘肃 时才取 city)
    extracted_prov, city = extract_region(text)
    if extracted_prov != "甘肃":
        city = None  # 忽略非甘肃的 city (避免 "北京时间"/"广州市" 等误匹配)

    # 3. city 兜底1: 区县→城市映射
    if not city:
        city = _infer_city_from_county(text)

    # 4. city 兜底2: buyer 开头短名映射 (含酒钢特殊匹配)
    if not city:
        city = _infer_city_from_shortname(buyer)

    # 5. city 兜底3: title 开头短名映射 (覆盖 buyer 为空/省级单位, 但 title 含 "兰州XX"/"白银XX")
    if not city:
        city = _infer_city_from_shortname(title)

    # 6. city 兜底4: title 含 "酒钢" (覆盖 buyer 为 "供应链管理分公司" 等情况)
    if not city and title and "酒钢" in title:
        city = "嘉峪关市"

    return province, city


def _normalize_field_labels(plain):
    """规范化字段标签：去掉"招  标  人"这类标签字间的空格.

    仅当标签后跟冒号时才规范化, 避免误伤正文中的正常文字.
    例: "招  标  人：陇南市实验小学" -> "招标人：陇南市实验小学"
    """
    if not plain:
        return plain
    # 1) 数字内空格归一化: "95 .00" / "1 800.00" / "1 , 800.00" -> "95.00" / "1800.00"
    #    例: "预算金额： 95 .00 （万元）" 中"95"和".00"间有空格
    #    例: "预算金额： 21. 6 万元" 中"21. 6"有空格 (id=1224)
    import re as _re
    plain = _re.sub(r"(\d)\s+\.(\s*\d)", r"\1.\2", plain)
    plain = _re.sub(r"(\d\.)\s+(\d)", r"\1\2", plain)  # "21. 6" -> "21.6"
    plain = _re.sub(r"(\d)\s+,", r"\1,", plain)
    # 1.5) 关键修复: 数字间单空格归一化 (gansu PDF 常见)
    #   例: "预算金额： 3 0万元" -> "预算金额： 30万元" (id=1458)
    #   例: "预算： 5 0.72 万元" -> "预算： 50.72万元" (id=1200)
    #   例: "预算： 9 7.00万元" -> "预算： 97.00万元" (id=1090)
    #   反复归一化直到无更多匹配, 上限 20 轮防止意外长链 (避免误伤"2026 年 6 月"等)
    for _ in range(20):
        new_plain = _re.sub(r"(\d)\s+(?=\d)", r"\1", plain)
        if new_plain == plain:
            break
        plain = new_plain
    # 1.6) 关键修复: "数字 + 空格 + 单位" 归一化 (gansu PDF 常见)
    #   例: "99.6 0万元" -> "99.60万元" (id=125) 已在 1.5 阶段处理
    #   例: "515 元" -> "515元" (id=1206) 需进一步归一化
    #   例: "44.68 万元" -> "44.68万元" (id=1177) 需进一步归一化
    #   例: "9.00 万元" -> "9.00万元" (id=130) 需进一步归一化
    plain = _re.sub(r"([0-9.,]+)\s+(万\s*元|万元|万|元)\b", r"\1\2", plain)
    # 2) 单位内空格归一化: "万 元" / "元 整" -> "万元" / "元整" (gansu 站点常插入空格)
    plain = plain.replace("万 元", "万元").replace("万  元", "万元")
    plain = plain.replace("元 整", "元整").replace("万 整", "万整")
    # 2.5) 关键修复: "95.00（万元）"/"95.00(万元)" 括号单位归一化为 "95.00万元"
    #   避免 format_budget_wan 误处理 (括号单位不在 _BUDGET_UNIT_PATTERN 中, 会按"元"处理)
    plain = _re.sub(r"([0-9.,]+)\s*[（(]\s*(万元|万|元)\s*[)）]", r"\1\2", plain)
    labels = [
        "招标人", "采购人", "采购单位", "建设单位", "项目业主", "业主单位",
        "发包人", "发包方", "建设方", "项目法人", "委托方",
        "联系人", "联系电话", "电话", "传真", "办公电话",
        "招标代理机构", "采购代理机构", "采购代理单位", "代理机构", "代理单位",
        "项目编号", "招标编号", "采购编号", "采购文件标号", "采购文件编号",
        "文件编号", "标段编号", "项目名称",
        "预算金额", "预算", "控制价", "采购方式",
        "开标时间", "投标截止时间", "中标人", "中标候选人", "中标供应商", "第一中标候选人",
        "中标金额", "中标价格", "地址", "联系方式", "经办人",
        "拟定唯一供应商", "拟定供应商", "供应商名称", "供应商地址",
        "公司名称", "公司地址",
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
        # 正则兜底: 清除残留的"上一篇：xxx 下一篇：xxx"导航文本
        if text:
            text = re.sub(r"上一篇[：:][^\n]{0,200}", "", text)
            text = re.sub(r"下一篇[：:][^\n]{0,200}", "", text)
            text = re.sub(r"\n{3,}", "\n\n", text).strip()
            result["content"] = text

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

        # 从正文中提取字段 (传入从页面提取的标题, 用于 province/city 兜底匹配)
        page_title = ""
        try:
            title_el = soup.select_one("h1, h2, .artitle, .article-title, .title, .bt")
            if title_el:
                page_title = title_el.get_text(strip=True)
        except Exception:
            pass
        result.update(self._extract_fields(text, page_title))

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

    def _extract_fields(self, text, title=None):
        """从正文提取项目编号、采购单位、代理机构、预算等字段.

        Args:
            text: cleaned content (HTML 已清理)
            title: 公告标题 (可选, 用于 province/city 兜底匹配)
        """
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
                # 标准: "采购人：xxx" / "招标人：xxx" (允许"采购人信息名 称"/"招标人为"等变体, label 与冒号间允许空格)
                # 关键修复: 子标签 (信息/资料/名称/名 称) 用 \s* 连接, 兼容 "采购人信息 名 称：xxx" 多层标签
                # 关键修复: lookahead 增加 "详细地址" (兼容 "采购人：xxx 详细地址：...")
                # 关键修复: lookahead 排除"数字+地址"模式 (避免 "SPD-08 地址" 中 "08" 误匹配)
                # 关键修复: 字符类允许 "-" (机构名可能含"-"如 SPD-08)
                r"(?:采购单位|采购人|招标人|建设单位|项目业主|业主单位|发包人|发包方|建设方|项目法人|委托方)(?:\s*(?:信息|资料|基本情况|名称|名\s*称))*?\s*[：:是为]\s*([\u4e00-\u9fa5A-Za-z0-9()（）《》、.,.:：&\s\-]{2,80}?)(?=\s*(?:采购人地址|采购单位地址|详细地址|地\s*址|人地址|单位地址|经办人|联系人|联系电话|办公电话|地址|联系方式|代理机构|代理单位|招标代理|采购代理|项目编号|项目名称|采购方式|预算|招标\s*人|$))",
                r"项目业主为\s*([^\s,，。；;\n]{2,80})",
                r"受([^\s,，。；;]{2,60}?)(?:的)?委托",
                # 兜底: "采购人 名称：xxx" / "采购单位名称：xxx" (label 与值中间有"名称")
                r"(?:采购单位|采购人|招标人)(?:信息)?\s*名\s*称[：:]\s*([\u4e00-\u9fa5A-Za-z0-9()（）《》、.,.:：&\s\-]{2,80}?)(?=\s*(?:地址|地\s*址|联系方式|$))",
                # 关键修复: 表格型"招标人 兰州市西固区交通服务中心" (无冒号, 纯空白分隔)
                # lookahead: 联系电话|电话|地址|邮编|邮箱|代理机构|代理单位|项目编号|预算|采购方式
                # 关键: lookahead 必须包含"招 标 人"等标签前缀 (防止 buyer 字符类穿越到下一个标签)
                r"(?:采购单位|采购人|招标人|建设单位)\s+(?![信息资料基本情况名称])([\u4e00-\u9fa5A-Za-z0-9()（）《》、.,.:：&\s\-]{2,80}?)(?=\s+(?:联\s*系\s*电\s*话|联\s*系\s*方\s*式|联\s*系\s*人|电\s*话|地\s*址|邮\s*编|邮\s*箱|采\s*购\s*代\s*理|招\s*标\s*代\s*理|代\s*理\s*机\s*构|代\s*理\s*单\s*位|项\s*目\s*编\s*号|预\s*算|采\s*购\s*方\s*式|招\s*标\s*人|采\s*购\s*人|采\s*购\s*单\s*位|$))",
                # 关键修复: "采购人 信息 单位名称：xxx" 格式 (id=1474)
                r"(?:采\s*购\s*人|招\s*标\s*人|采\s*购\s*单\s*位|建\s*设\s*单\s*位)\s+(?:信\s*息|资\s*料|基\s*本\s*情\s*况)\s+(?:单\s*位\s*名\s*称|名\s*称)\s*[：:]\s*([\u4e00-\u9fa5A-Za-z0-9()（）《》、.,.:：&\s\-]{2,80}?)(?=\s*(?:地\s*址|联\s*系\s*人|联\s*系\s*电\s*话|电\s*话|邮\s*编|邮\s*箱|$))",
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
                # 关键修复: lookahead 增加 "详细地址" (兼容 "采购代理机构：xxx 详细地址：...")
                r"(?:采购代理机构|采购代理单位|招标代理机构|代理机构|代理单位)[名称]*[：:]\s*([^,，。；;\n]{2,120}?)(?=\s*(?:\d+\s*\.?\s*\d*\s*)?(?:采购代理单位地址|采购代理机构地址|代理单位地址|代理机构地址|详细地址|联系人|联系电话|电话|地址|联系方式|项目编号|$))",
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

        # 采购人/采购单位 地址 (buyer_address)
        # 关键修复: 地址值中常含空格 (如"嘉峪关东路 42 号"), 字符类必须允许空白
        # 关键修复: lookahead 必须包含"联 系 人"等带空格的标签 (归一化后变成"联系人")
        if not result.get("buyer_address"):
            for pat in [
                # 标准: "采购人地址：xxx" / "采购单位地址：xxx" / "地  址：xxx"
                # 关键修复: lookahead 必须包含"招 标 代 理 机 构"等带空格的标签 (gansu 常见)
                # 关键修复: lookahead 必须包含 "招标代理机构" (id=1503 等场景)
                # 关键修复: 字符类 [^\n,，。；;] 允许空白 (地址中常含空格)
                r"(?:采购人地址|采购单位地址|招标人地址|建设单位地址|地\s*址)\s*[：:]\s*([^\n,，。；;]{4,200}?)(?=\s*(?:采购单位|采购人|招标人|招\s*标\s*代\s*理|采\s*购\s*代\s*理|采\s*购\s*代\s*理\s*机\s*构|招\s*标\s*代\s*理\s*机\s*构|代\s*理\s*机\s*构|代\s*理\s*单\s*位|联\s*系\s*人|联\s*系\s*方\s*式|联\s*系\s*电\s*话|联\s*系\s*地\s*址|电\s*话|邮\s*编|邮\s*箱|项\s*目\s*编\s*号|项\s*目\s*联\s*系\s*人|$))",
                # 复合: "采购人信息 名 称：xxx 地 址：yyy ..." (从"地 址"到下一个标签为止)
                r"(?:采购人|采购单位|招标人)(?:信息)?\s*地\s*址[：:]\s*([^\n,，。；;]{4,200}?)(?=\s*(?:采购单位|采购人|招\s*标\s*代\s*理|采\s*购\s*代\s*理|代\s*理\s*机\s*构|联系方式|联系地址|项目编号|$))",
                # 兜底: 单独的"地址"标签, 必须在"采购人/采购单位/招标人"或联系方式信息块中
                # 关键: 要求前面有"采购人"等前缀, 避免误抓正文中的"联系地址"等
                r"(?:采\s*购\s*人|采\s*购\s*单\s*位|招\s*标\s*人|建\s*设\s*单\s*位)\s*[：:是为]\s*[^\n,，。；;]{2,80}?\s+地\s*址\s*[：:]\s*([^\n,，。；;]{4,200}?)(?=\s*(?:联\s*系\s*人|联\s*系\s*方\s*式|联\s*系\s*电\s*话|电\s*话|邮\s*编|邮\s*箱|招\s*标\s*代\s*理|采\s*购\s*代\s*理|代\s*理\s*机\s*构|代\s*理\s*单\s*位|项\s*目\s*编\s*号|项\s*目\s*联\s*系\s*人|$))",
            ]:
                m = re.search(pat, plain)
                if m:
                    val = m.group(1).strip()
                    if val and len(val) >= 4 and val not in ("/", "-", "无", "/", "—"):
                        result["buyer_address"] = val[:200]
                    break

        # 预算金额 (兼容多种格式: "88.00 万元"/"95.00(万元)"/"55.396万 元"/"￥1800400元"/"人民币壹佰捌拾万元整"/"总投资：128万元")
        if not result.get("budget"):
            for pat in [
                # 关键修复: 更正公告中优先"采购预算 更正 为 xx万元" 模式 (id=1491)
                r"采\s*购\s*预\s*算\s*更\s*正\s*为\s*([0-9.,]+\s*万\s*元)",
                r"采\s*购\s*预\s*算\s*更\s*正\s*为\s*([0-9.,]+\s*元)",
                r"采\s*购\s*预\s*算\s*更\s*正\s*为\s*([0-9.,]+)",
                # 关键修复: 表格型"预算金额(万元)"列头 + 行末数字 (id=1474)
                # 必须跳过中间的非数字列(品目名称/数量等), 找到行末大数字
                # 关键: 单位来自表头, 数字来自行末
                r"预算金额\s*[（(]\s*万元\s*[）)]\s*(?:[^\n]{0,200}?)([0-9]{2,}[0-9.,]*)\s*(?:[^\d]|$)",
                # 关键修复: 表格型"品目预算(元)" + 行末数字 (id=1497/1496)
                r"品目预算\s*[（(]\s*元\s*[）)]\s*(?:[^\n]{0,200}?)([0-9]{3,}[0-9.,]*)\s*(?:[^\d]|$)",
                # 优先: 数字+括号单位 (如 "95.00(万元)" / "95.00（万元）")
                r"预算金额\s*[：:]\s*([0-9.,]+\s*[（(]\s*万元\s*[）)])",
                r"预算金额\s*[：:]\s*([0-9.,]+\s*[（(]\s*元\s*[）)])",
                # 甘肃特有: "55.396万 元" (万和元中间也有空格, 整词)
                r"预算金额\s*[：:]\s*([0-9.,]+\s*万\s*元)",
                r"预算金额\s*[：:]\s*([0-9.,]+\s*万\s*元\s*整?)",
                # 标准: 数字+空格单位
                r"预算金额\s*[：:]\s*([0-9.,]+\s*万元)",
                r"预算金额\s*[：:]\s*([0-9.,]+\s*元)",
                # ¥前缀的元 (兼容 ¥44.68 万元 / ¥44.68 元)
                r"预算金额\s*[：:]\s*[￥¥]\s*([0-9.,]+\s*万\s*元)",
                r"预算金额\s*[：:]\s*[￥¥]\s*([0-9.,]+\s*万元)",
                r"预算金额\s*[：:]\s*[￥¥]\s*([0-9.,]+\s*元)",
                r"预算金额\s*[：:]\s*[￥¥]\s*([0-9.,]+)",
                # 大写金额 (人民币壹佰捌拾万元整)
                r"预算金额\s*[：:]\s*人民币[^\d]{1,40}?([一二三四五六七八九十百千万零两壹贰叁肆伍陆柒捌玖拾佰仟万亿]+)\s*元",
                # 兜底: 纯数字
                r"预算金额\s*[：:]\s*([0-9.,]+)",
                r"预算\s*[：:]\s*([0-9.,]+\s*[（(]?\s*万元\s*[）)]?)",
                r"预算\s*[：:]\s*([0-9.,]+\s*元\s*整?)",
                r"预算\s*[：:]\s*([0-9.,]+\s*万元)",
                r"预算\s*[：:]\s*([0-9.,]+\s*元)",
                r"控制价\s*[：:]\s*([0-9.,]+\s*[（(]?\s*万元\s*[）)]?)",
                r"控制价\s*[：:]\s*([0-9.,]+\s*元)",
                r"最高限价\s*[：:]\s*([0-9.,]+\s*万\s*元)",
                r"最高限价\s*[：:]\s*([0-9.,]+\s*万元)",
                r"最高限价\s*[：:]\s*[￥¥]\s*([0-9.,]+\s*万\s*元)",
                r"最高限价\s*[：:]\s*[￥¥]\s*([0-9.,]+\s*万元)",
                r"最高限价\s*[：:]\s*[￥¥]\s*([0-9.,]+\s*元)",
                # 总投资 / 项目总投资 / 投资额 (甘肃工程类公告常以"总投资"作为预算锚点)
                # 兼容多种格式: "总投资：50.0万元" / "总投资311.23万元" / "项目总投资：xx万元"
                r"(?:项目总投资|概算总投资|工程总投资|项目投资估算|投资额|总投资)\s*[：:]?\s*([0-9.,]+\s*万元)",
                r"(?:项目总投资|概算总投资|工程总投资|项目投资估算|投资额|总投资)\s*[：:]?\s*([0-9.,]+\s*元)",
                # 兜底: 总投资紧跟数字 (允许无单位, 走 base 归一化)
                r"(?:项目总投资|概算总投资|工程总投资|项目投资估算|投资额|总投资)\s*[：:]?\s*([0-9.,]+)",
            ]:
                m = re.search(pat, plain)
                if m:
                    val = m.group(1).strip()
                    # 包含"万元"或"元"单位, 直接用; 纯数字走 base 归一化
                    if re.search(r"(万|元)", val):
                        result["budget"] = val[:100]
                    else:
                        # 表格型预算补充单位 (id=1474: 20 -> 20万元; id=1497: 19900 -> 19900元)
                        if pat.startswith(r"预算金额\s*[（(]\s*万元"):
                            result["budget"] = val + "万元"
                        elif pat.startswith(r"品目预算\s*[（(]\s*元"):
                            result["budget"] = val + "元"
                        else:
                            result["budget"] = val[:100]  # 交给 base 归一化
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
        # 关键修复: 更正公告中优先提取"更正为"/"现变更为"/"现澄清为"后的新时间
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

            # 关键修复: 更正公告中优先提取"更正为"/"现变更为"/"现澄清为"/"统一变更为" 后的新时间
            for change_label in [
                "更正为",
                "现更正为",
                "现变更为",
                "统一变更为",
                "现澄清为",
                "变更为",
                "澄清为",
                "更改为",
            ]:
                # 模式1: "更正为：xxx 时间"
                # 模式2: "更正为 投标截止时间和开标时间：xxx 时间"
                # lookahead 必须包含时间标签, 但允许中间有"投标截止时间和开标时间"等
                pat = (
                    re.escape(change_label)
                    + r"\s*[：:为]?\s*"
                    + r"(?:[^\n]{0,30}?)"
                    + _DT
                )
                m = re.search(pat, plain)
                if m:
                    found_time = m.group(1).strip()
                    break

            # 标准提取: 遍历标签列表
            if not found_time:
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
                # 关键修复: 中标候选人: (无"为") + 第1/第一中标候选人: 格式 (id=973, id=971)
                r"(?:第\s*[1一]\s*)?中标候选人\s*[：:]\s*([^\s,，。；;\n]{2,80}?)(?=\s*(?:第\s*[2-9一二三四五六七八九十]\s*中标|提出异议|公示期|招标|采购代理|项目编号|联系人|电话|金额|$))",
                # 关键修复: 公司名称: 格式 (id=970 成交公告)
                r"公司名称\s*[：:]\s*([^\s,，。；;\n]{2,80}?)(?=\s*(?:公司地址|注册地址|成交价|成交金额|中标价|地址|项目编号|联系人|电话|金额|$))",
                # 关键修复: 拟成交人/拟成交供应商
                r"拟成交(?:人|供应商|单位)\s*[：:为]?\s*([^\s,，。；;\n]{2,80}?)(?=\s*(?:拟成交金额|成交金额|地址|项目编号|联系人|电话|金额|公示|$))",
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

        # province/city 提取 (甘肃经济信息网专用)
        # 文本 = buyer + buyer_address + title (不含 content, 避免 "北京时间" 等误匹配)
        # province 固定为 "甘肃", city 用 extract_region + 区县映射 + 短名映射兜底
        try:
            province, city = _extract_gansu_region(
                result.get("buyer"),
                result.get("buyer_address"),
                title,
            )
            if province:
                result["province"] = province
            if city:
                result["city"] = city
        except Exception as e:
            logger.debug(f"[{self.name if hasattr(self, 'name') else 'GansuSpider'}] province/city 提取失败: {e}")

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
