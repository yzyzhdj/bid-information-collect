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
    # 3) 关键修复: "采 购 人"/"招 标 人" 字间空格标签 (无冒号) 归一化
    # PDF 转文本/HTML 转换常丢失冒号, 仅靠空白分隔: "采购 人 兰州市..." (id=27285/28006)
    # 关键: 仅当标签后紧跟"机构名称模式" (1-30 个中文字符) 时归一化, 避免误伤正文
    # 例: "采购 人 兰州市智能泊车运营有限公司" -> "采购人 兰州市智能泊车运营有限公司"
    # 例: "招标 人 甘肃省..." -> "招标人 甘肃省..."
    # 注: 后续 buyer 主正则中允许 \s* 与标签值, 所以归一化后仍能正确提取
    spaced_labels = ["采购人", "招标人", "采购单位", "建设单位", "招标单位", "征集人"]
    for label in spaced_labels:
        spaced = r"\s*".join(re.escape(ch) for ch in label)
        # 标签 + 空白 + 中文字符(1-30字, 机构名) - 归一化为紧凑标签
        plain = re.sub(spaced + r"(?=\s+[\u4e00-\u9fa5]{1,30})", label, plain)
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
        # 关键修复: 清理中文字符之间的多余空格 (HTML <span> 标签导致)
        # 例: "受 甘肃珅隆建筑工程有限公司 的委托" -> "受甘肃珅隆建筑工程有限公司的委托" (id=28158)
        # 例: "招标人：文县丹堡镇人民政府 发包方式" -> "招标人：文县丹堡镇人民政府发包方式" (id=665485)
        # 例: "工 期： 120日历天" -> "工期：120日历天"
        plain = re.sub(r"(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])", "", plain)
        # 规范化字段标签：去掉"招  标  人"这类标签字间的空格（仅当后跟冒号时）
        plain = _normalize_field_labels(plain)
        # 关键修复: "标签+值"无空格场景 (id=665434, "招标人漳县三岔镇人民政府联系号码...")
        # 背景: HTML 表格中"招标人"和"漳县..."分别在两个 <td> 中, cleanup 去除中文字符间空格后没有分隔符
        # 解决: 当 buyer/agent 标签后紧跟"中文字符" (且不是子标签"信息"/"资料"/"地址"/"名称") 时, 强制插入空格
        # 例: "招标人漳县三岔镇人民政府联系号码..." -> "招标人 漳县三岔镇人民政府联系号码..."
        # 例: "代理机构甘肃鼎优..." -> "代理机构 甘肃鼎优..."
        # 排除: "采购人信息"/"招标人资料"/"采购人地址"/"采购人名称" (子标签后不带值)
        for _label in [
            "采购人", "招标人", "采购单位", "建设单位", "项目业主", "业主单位",
            "发包人", "发包方", "建设方", "项目法人", "委托方", "配置方",
            "组织单位", "主办单位", "征集人", "招标单位",
            "代理机构", "代理单位", "采购代理单位", "采购代理机构", "招标代理机构",
        ]:
            # 关键修复 (id=665485): 排除列表加入"式"字符, 避免 "发包方" + "式" (即"发包方式") 被错误插入空格
            # 例: "招标人：文县丹堡镇人民政府\n发包方式：公开招标" 在 cleanup 去除中文字符间空格后
            #   变成 "招标人：文县丹堡镇人民政府发包方 式：公开招标" (空格错误插入)
            # 解决: 当 "发包方" 后面是 "式" 时 (组成 "发包方式" 词组), 不应插入空格
            plain = re.sub(
                rf"({re.escape(_label)})(?![信息资料地址名称基本情况式]+)(?=[一-龥])",
                r"\1 ",
                plain,
            )
        # 关键修复: 强制"标签+值+同一标签+联系信息"模式中保留空格 (id=665913)
        # 背景: HTML 表格中两个相邻单元格分别含"招标人"和"广河县卫生健康局",
        #   cleanup 去除中文字符间空格后变成 "招标人广河县卫生健康局招标人", 没有分隔符
        #   导致 buyer 表格型正则 (需要 \s+ 分隔 label 和 value) 无法匹配, 错位到第二 招标人
        # 解决: 在两个相同标签之间强制加空格 (前后都加)
        # 关键: 第二标签后必须跟联系信息 (项目负责人/联系电话/手机/联系人), 才是真正的"标签+值+标签"结构
        #   避免误匹配 id=665636 "供应商若接触采购人数据、采购人客户数据" 这种描述性语句
        #   (其第二 采购人 后跟"客户数据", 不是联系信息)
        for _label in [
            "采购人", "招标人", "采购单位", "建设单位", "项目业主", "业主单位",
            "发包人", "发包方", "建设方", "项目法人", "委托方", "配置方",
            "组织单位", "主办单位", "征集人", "招标单位",
        ]:
            plain = re.sub(
                rf"({re.escape(_label)})([\u4e00-\u9fa5A-Za-z0-9()（）《》、.,.\-\s]{{2,80}})({re.escape(_label)})\s*(?:[（(]?\s*项目负责人|联系电话|联\s*系\s*电\s*话|手\s*机|联系人|地\s*址)",
                r"\1 \2 \3",
                plain,
            )

        # 项目编号 (采购文件标号 = 项目编号)
        # 允许编号中间有单个空格 (PDF/HTML 转换导致, 如 "TZZRXMGLZX20260 34")
        # 关键修复: 标签和冒号之间允许空格, 如 "项目编号 ： ZSHYCG-2026-009" (id=666118)
        if not result.get("project_number"):
            for pat in [
                r"项目编号\s*[：:]\s*([A-Za-z0-9\u4e00-\u9fa5\[\]()\-_/]+(?:\s+[A-Za-z0-9]{1,10}){0,5})",
                r"招标编号\s*[：:]\s*([A-Za-z0-9\u4e00-\u9fa5\[\]()\-_/]+(?:\s+[A-Za-z0-9]{1,10}){0,5})",
                r"采购编号\s*[：:]\s*([A-Za-z0-9\u4e00-\u9fa5\[\]()\-_/]+(?:\s+[A-Za-z0-9]{1,10}){0,5})",
                r"采购文件标号\s*[：:]\s*([A-Za-z0-9\u4e00-\u9fa5\[\]()\-_/]+(?:\s+[A-Za-z0-9]{1,10}){0,5})",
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
            buyer_pats = [
                # 标准: "采购人：xxx" / "招标人：xxx" (允许"采购人信息名 称"/"招标人为"等变体, label 与冒号间允许空格)
                # 关键修复: 子标签 (信息/资料/名称/名 称) 用 \s* 连接, 兼容 "采购人信息 名 称：xxx" 多层标签
                # 关键修复: lookahead 增加 "详细地址" (兼容 "采购人：xxx 详细地址：...")
                # 关键修复: lookahead 排除"数字+地址"模式 (避免 "SPD-08 地址" 中 "08" 误匹配)
                # 关键修复: 字符类允许 "-" (机构名可能含"-"如 SPD-08)
                # 关键修复: lookahead 不含 "公司地址"/"联系地址" (会导致 "xxx有限公司地址：" 截断 "公司")
                #   " 公司" 后缀由下方 cleanup regex 处理
                # 关键修复: lookahead 增加 "二、"/"三、" 等序号 (兼容 "采购人：xxx 二、项目名称：yyy")
                # 关键修复: lookahead 增加 "配置方" 标签 (兼容 "配置方：xxx")
                # 关键修复: lookahead 允许 "；"/";" 分隔符 (兼容 "采购人：xxx； 地址：yyy")
                # 关键修复: 值字符类删除 "："(中文冒号), 防止 "采购人：名 称：xxx" 捕获到 "名 称：xxx" (id=27284/28051/665326/665426/665584)
                # 关键修复: lookahead 增加 "标\s*段\s*[（(]\s*包" 终止词, 防止 buyer 字符类跨过 "标段（包）" 子标签继续匹配 (id=665557)
                # 关键修复: 标签列表增加 "征集人" / "招标单位" (id=27605/27965/28006, 框架协议征集公告常用)
                # 关键修复: lookahead 增加 "发包方式"/"质量标准"/"建设规模"/"建设地点"/"建设内容"/"项目地点"/"项目类型"/"建设地址"
                #   (id=665485 中标结果公示 "招标人：文县丹堡镇人民政府 发包方式：公开招标 质量标准：合格 建设规模：...")
                # 关键修复: lookahead 增加 "计划工期"/"工期要求"/"工期"/"资金来源"/"资金"/"合同期限"/"项目概况"
                # 关键修复: lookahead 增加 "建设地点" 等 (中标结果公示/中标候选人公示常用字段)
                # 关键修复: lookahead 增加 "联系地址"/"联系信息" (id=28243 "采购人： 兰州现代职业学院联系地址：...")
                # 关键修复: lookahead "联系" 必须紧接"地址"/"方式"/"电话"/"人" 等 (避免误伤 "采购人联系" 这类短标签)
                r"(?:采购单位|采购人|招标人|建设单位|项目业主|业主单位|发包人|发包方|建设方|项目法人|委托方|配置方|组织单位|主办单位|征集人|招标单位)(?:\s*(?:信息|资料|基本情况|名称|名\s*称))*?\s*[：:是为]\s*([\u4e00-\u9fa5A-Za-z0-9()（）《》、.,.&&\s\-]{2,80}?)(?=[；;，,\s]*(?:采购人地址|采购单位地址|详细地址|地\s*址|人地址|单位地址|经办人|联系地址|联系信息|联\s*系\s*方\s*式|联\s*系\s*电\s*话|联\s*系\s*人|联系人|联系电话|办公电话|联\s*系\s*号\s*码|联系号码|代理机构联系人|代理机构联系人及号码|联系方式|代理机构|代理单位|招标代理|采购代理|项目编号|项目名称|采购方式|采购预算|预算金额|评标办法|评\s*标\s*办\s*法|报名咨询|业务咨询|报名联系|咨询联系人|报名邮箱|需求人|预算|招标\s*人|发包方式|发包类型|质量标准|建设规模|建设地点|建设内容|建设地址|项目地点|项目类型|计划工期|工期要求|工\s*期|资金来源|资\s*金\s*来\s*源|资金|合同期限|项目概况|（[一二三四五六七八九十]\s*[）)]|\[[一二三四五六七八九十]\s*\]|[一二三四五六七八九十]\s*[、.．]|\d+\s*[.．、]|标\s*段\s*[（(]\s*包|$))",
                # 关键修复: 无冒号紧凑模式 "招标人XXX联系电话" (id=665433/665558/665560/665765/665913)
                # 公告特点: "招标人{机构名}联系电话{电话}" (label-value-label 紧密拼接, 无标点)
                # 关键: 值字符类不含空白/冒号 (防止吃"联系人"/"电话"等)
                # 关键: 终止词必须严格 (label-电话/label-联系人/label-地址/独立"联系电话"/"联系人"/"联系地址") 防止误吃正文
                r"(?:采购人|招标人|采购单位|建设单位|项目业主)([\u4e00-\u9fa5A-Za-z0-9()（）《》、.,.\-]{2,60}?)(?=(?:采购人|招标人|采购单位|建设单位|项目业主)(?:联系)?(?:电\s*话|手\s*机|地\s*址|联\s*系\s*人)|联系地址|联\s*系\s*电\s*话|联\s*系\s*人|联\s*系\s*方\s*式)",
                r"项目业主为\s*([^\s,，。；;\n]{2,80})",
                # 关键修复: "受xxx委托" 模式 (id=28158 中标公示, "受甘肃珅隆建筑工程有限公司的委托")
                # 字符类允许中文字符间空白, 兼容 HTML <span> 标签导致的字间空格
                r"受\s*([\u4e00-\u9fa5A-Za-z0-9()（）《》、.,.\-&\s]{2,60}?)\s*(?:的)?\s*委托",
                # 兜底: "采购人 名称：xxx" / "采购单位名称：xxx" (label 与值中间有"名称")
                # 关键修复: 字符类同样删除 "："(中文冒号)
                r"(?:采购单位|采购人|招标人)(?:信息)?\s*名\s*称[：:]\s*([\u4e00-\u9fa5A-Za-z0-9()（）《》、.,.&&\s\-]{2,80}?)(?=[；;，,\s]*(?:地址|地\s*址|联系方式|$))",
                # 关键修复: 表格型"招标人 兰州市西固区交通服务中心" (无冒号, 纯空白分隔)
                # lookahead: 联系电话|电话|地址|邮编|邮箱|代理机构|代理单位|项目编号|预算|采购方式
                # 关键: lookahead 必须包含"招 标 人"等标签前缀 (防止 buyer 字符类穿越到下一个标签)
                # 关键修复: lookahead 增加"评标办法" (id=666126 表格型, 否则会捕获"供应链管理分公司 评标办法 单项最低价法")
                # 关键修复: 值字符类删除 "："(中文冒号), 防止跨段
                # 关键: 仍用 \s+ 强制要求 label 与 value 间有空格分隔 (id=665913 "label+value+label" 粘连场景
                #   已通过 plain 预处理插入空格解决, 无需放宽此处)
                # 关键修复 (id=665636): 排除 "采购人数据/采购人客户/采购人项目" 等描述性场景
                #   表格型要求 "采购人" 后必须跟"机构名模式" (公司/局/院/中心/学校/单位/医院/委员会/办公室/事务所/研究所/管理处/大学/学院/集团/工厂/银行/合作社/社/会/局/处/站/院/队/村/镇/县/区/厂/校/园/部/室/所/科/股/组/库)
                r"(?:采购单位|采购人|招标人|建设单位)\s+(?![信息资料基本情况名称])(?![数据客户项目标的物业务内容文件合同服务事项信息])([\u4e00-\u9fa5A-Za-z0-9()（）《》、.,.&&\s\-]{2,80}?)(?=\s+(?:联\s*系\s*电\s*话|联\s*系\s*方\s*式|联\s*系\s*人|电\s*话|地\s*址|邮\s*编|邮\s*箱|采\s*购\s*代\s*理|招\s*标\s*代\s*理|代\s*理\s*机\s*构|代\s*理\s*单\s*位|项\s*目\s*编\s*号|预\s*算|采\s*购\s*方\s*式|评\s*标\s*办\s*法|招\s*标\s*人|采\s*购\s*人|采\s*购\s*单\s*位|$)|(?<![一-龥])(?:联\s*系\s*人\s*及\s*电\s*话|联\s*系\s*人\s*及\s*号\s*码|联\s*系\s*号\s*码|联系号码|联系人及电话|联系人及号码|联系电话|$))",
                # 关键修复: "采购人 信息 单位名称：xxx" 格式 (id=1474)
                # 关键修复: 值字符类同样删除 "："(中文冒号)
                r"(?:采\s*购\s*人|招\s*标\s*人|采\s*购\s*单\s*位|建\s*设\s*单\s*位)\s+(?:信\s*息|资\s*料|基\s*本\s*情\s*况)\s+(?:单\s*位\s*名\s*称|名\s*称)\s*[：:]\s*([\u4e00-\u9fa5A-Za-z0-9()（）《》、.,.&&\s\-]{2,80}?)(?=\s*(?:地\s*址|联\s*系\s*人|联\s*系\s*电\s*话|电\s*话|邮\s*编|邮\s*箱|$))",
                # 关键修复: "采购人信息 名 称：xxx" / "招标人信息 名称：xxx" 格式
                # (政府采购标准格式: 1、采购人信息 名 称：xxx 2、采购代理机构信息 名称：xxx)
                # 例: "1、采购人信息： 名 称：甘肃农业大学" (id=27284/665426/665584)
                # 例: "招标人信息： 名称：秦安县和悦居物业管理服务有限公司" (id=28051)
                # 例: "1、采购人信息： 名称： 庆阳市人民医院" (id=665326)
                # 关键: "信息" 与 "名 称" 之间允许 "：" + 空白 嵌套, 不强制要求空白
                r"(?:采购单位|采购人|招标人|建设单位|项目业主|业主单位|发包人|发包方|建设方|项目法人|委托方|配置方|组织单位|主办单位)\s*(?:信\s*息|资\s*料|基\s*本\s*情\s*况)\s*[：:]\s*(?:单\s*位\s*名\s*称|名\s*称)\s*[：:]\s*([\u4e00-\u9fa5A-Za-z0-9()（）《》、.,.&&\s\-]{2,80}?)(?=[；;，,\s]*(?:地\s*址|联\s*系\s*人|联\s*系\s*电\s*话|电\s*话|邮\s*编|邮\s*箱|$))",
                # 关键修复: "采购人信息 名 称：xxx" 变体 (无中间冒号, 标签和"名 称"间是空白)
                # 例: "招标人信息 名称：xxx" (PDF/HTML 转换导致冒号丢失)
                r"(?:采购单位|采购人|招标人|建设单位|项目业主|业主单位|发包人|发包方|建设方|项目法人|委托方|配置方|组织单位|主办单位)\s+(?:信\s*息|资\s*料|基\s*本\s*情\s*况)\s+(?:单\s*位\s*名\s*称|名\s*称)\s*[：:]\s*([\u4e00-\u9fa5A-Za-z0-9()（）《》、.,.&&\s\-]{2,80}?)(?=[；;，,\s]*(?:地\s*址|联\s*系\s*人|联\s*系\s*电\s*话|电\s*话|邮\s*编|邮\s*箱|$))",
                # 关键修复 (id=665575): "采购人信息单位名称：xxx" 无空格无冒号格式
                # PDF/HTML 转换常导致"采购人"+"信息"+"单位名称"标签间空格和冒号都被删除
                # 字符类允许"信息"和"单位名称"间可选空白, 同样适用"信息"+"名称"无"单位"
                r"(?:采购单位|采购人|招标人|建设单位|项目业主|业主单位|发包人|发包方|建设方|项目法人|委托方|配置方|组织单位|主办单位)(?:信\s*息|资\s*料|基\s*本\s*情\s*况)?(?:单\s*位\s*名\s*称|名\s*称)\s*[：:]\s*([\u4e00-\u9fa5A-Za-z0-9()（）《》、.,.&&\s\-]{2,80}?)(?=[；;，,\s]*(?:地\s*址|联\s*系\s*人|联\s*系\s*电\s*话|电\s*话|邮\s*编|邮\s*箱|$))",
            ]
            for pat in buyer_pats:
                m = re.search(pat, plain)
                if m:
                    val = m.group(1).strip()
                    # 关键修复: 清理 buyer 值开头的 "名 称：" / "名称：" / "名  称：" 等子标签残留
                    # (主正则虽然已删除 "：" 中文冒号, 但兜底正则或旧数据 reparse 时仍可能残留)
                    # 例: "名称：甘肃农业大学" -> "甘肃农业大学" (id=27284/28051/665326/665426/665584)
                    # 例: "名 称： 庆阳市人民医院" -> "庆阳市人民医院" (id=665326)
                    val = re.sub(r"^\s*名\s*称\s*[：:]\s*", "", val)
                    # 关键修复: 清理 buyer 值尾部的 "标段（包）..." 等子标签污染
                    # (字符类已限制在 "标段（包）" 前停止, 但旧数据 reparse 仍可能含此污染)
                    # 例: "窑街煤电集团有限公司金河煤矿 标段 （ 包 ） 名称：xxx" -> "窑街煤电集团有限公司金河煤矿" (id=665557)
                    val = re.sub(r"\s+标\s*段\s*[（(]\s*包\s*[)）].*$", "", val)
                    # 关键修复: 清理 buyer 值尾部的 "电话：xxx" / "手机：xxx" 等联系方式污染 (id=28158)
                    # 这种情况: buyer 字符类原本只允许到 "电话" 前停止, 但旧数据 reparse 时 buyer 字段已被污染
                    # 例: "甘肃珅隆建筑工程有限公司电话： 15117277777" -> "甘肃珅隆建筑工程有限公司"
                    val = re.sub(r"\s+(?:联\s*系\s*电\s*话|电\s*话|手\s*机|移\s*动\s*电\s*话|联\s*系\s*方\s*式)\s*[：:].*$", "", val)
                    # 关键修复: 清理 buyer 值中的 "联系号码 xxx 电话" 残留 (id=665434)
                    # 表格型无空格场景: "招标人漳县三岔镇人民政府联系号码李红伟 19193270307" -> "漳县三岔镇人民政府"
                    # "联系号码"后通常直接跟"姓名+电话"(无冒号), 需截断到 "联系号码" 处
                    # 例: "漳县三岔镇人民政府联系号码李红伟 19193270307" 截到"人民政府"处
                    val = re.sub(r"联\s*系\s*号\s*码.*$", "", val)
                    # 关键修复: 截断 buyer 值到第一个子标签前 (id=27836/665471/665538/665558/665765/666015 等)
                    # 表格型无空格场景: "中心联系人及电话何正奎..." 需截断到"中心"处
                    # 例: "永靖县农业技术推广中心联系人及电话何正奎..." -> "永靖县农业技术推广中心"
                    val = re.sub(r"联\s*系\s*人\s*及\s*电\s*话.*$", "", val)
                    val = re.sub(r"联\s*系\s*人\s*及\s*号\s*码.*$", "", val)
                    val = re.sub(r"联\s*系\s*人\s*及\s*号\s*码.*$", "", val)
                    val = re.sub(r"联\s*系\s*号\s*码.*$", "", val)
                    val = re.sub(r"联系人及电话.*$", "", val)
                    val = re.sub(r"联系人及号码.*$", "", val)
                    val = re.sub(r"联系\s*号\s*码.*$", "", val)
                    val = re.sub(r"联系\s*人\s*及\s*号\s*码.*$", "", val)
                    # 关键修复: 截断 "联系电话" 后的内容 (id=665471/665538/665558/665560)
                    # 例: "会宁县水利建设工作站联系电话柴成斌15336084150" -> "会宁县水利建设工作站"
                    val = re.sub(r"联\s*系\s*电\s*话.*$", "", val)
                    # 关键修复: 截断 buyer 值中嵌入的"标签词"残留 (id=665753 "公司+招标人")
                    # 背景: "label+value+label" 模式预处理后, plain 中"value"后跟"另一个label"
                    #   buyer 字符类把"value + 另一个label"都吃进来
                    # 例: "临夏绿璟置业有限责任公司 招标人" -> "临夏绿璟置业有限责任公司"
                    val = re.sub(r"\s*(?:采购人|招标人|采购单位|建设单位|项目业主|业主单位|发包人|发包方|建设方|项目法人|委托方|配置方|组织单位|主办单位|征集人|招标单位)\s*$", "", val)
                    # 关键修复: 清理 buyer 值中嵌入的"电话"/"手机"等标签词
                    # (id=28158 buyer 字符类含"电"/"话"等中文字, 把"电话"两字也吃进 buyer, 如 " 甘肃珅隆建筑工程有限公司 电话")
                    # 截断到第一个常见标签字前的位置
                    # 关键: 只在标签词后跟电话号码/邮箱时截断, 避免误伤 "电话局/电话公司" 等机构名
                    val = re.sub(
                        r"\s+(?:联\s*系\s*电\s*话|电\s*话|手\s*机|移\s*动\s*电\s*话|联\s*系\s*方\s*式|邮\s*箱|邮\s*编|传\s*真|地\s*址)\s+[0-9A-Za-z@\-_/]",
                        " ",
                        val,
                    )
                    # 再次清理可能残留的尾部空白
                    val = val.rstrip()
                    # 关键修复: 清理 buyer 值尾部的 "公司"/"联系" 等误匹配词
                    # 例: "广东省能源集团西北（甘肃）有限公司 公司" -> "广东省能源集团西北（甘肃）有限公司"
                    # 例: "古浪县农业技术推广中心 联系" -> "古浪县农业技术推广中心"
                    # 关键: 兼容无空白情况 "xxx联系" (id=28243/665439/665442/665743/665975, 实际值末尾是"联系"两字)
                    val = re.sub(r"(?:\s+|^)(?:公司|联系|联\s*系)(?=$)", "", val)
                    # 关键修复: 清理 buyer 末尾"重复公司" (id=666113 "...有限公司公司" -> "...有限公司")
                    # 背景: buyer 字符类跨过"公司地址"边界, 把"...有限公司"+"公司"都吃进来
                    #   形成"公司"+"公司"重复
                    # 例: "广东省能源集团西北（甘肃）有限公司公司" -> "广东省能源集团西北（甘肃）有限公司"
                    val = re.sub(r"(公司)(?=公司$)", "", val)
                    val = re.sub(r"\s+(?:二\s*[、.．]|三\s*[、.．]|四\s*[、.．]|五\s*[、.．]|六\s*[、.．]|七\s*[、.．]|八\s*[、.．]|九\s*[、.．]|十\s*[、.．])$", "", val)
                    # 关键修复: 清理 buyer 值中部多余空格 (PDF 转换常见)
                    # 例: "凉州区 松树镇 人民政府" -> "凉州区松树镇人民政府"
                    val = re.sub(r"(?<=[\u4e00-\u9fa5])\s+(?=[\u4e00-\u9fa5])", "", val)
                    # 关键修复 (id=665843): 清理 buyer 值中"自然Xxx"模式错误
                    # HTML 转换错误导致"保护区"被破坏为"自然洮河"等 (字符被替换)
                    # 例: "甘肃洮河国家级自然洮河管护中心" -> "甘肃洮河国家级自然保护区管护中心"
                    # 策略: 检测"国家级"后"自然"开头, 且"自然"后 2-6 字中前 2-4 字与"国家级"前 2-4 字重叠
                    # 解决: 保留"自然"+重叠部分之后, 前面用"保护区"+"自然"+"保留"拼接
                    # 实际: 替换"自然+重叠部分"为"自然+保护区", 保留重叠部分之后内容
                    m_nat = re.search(r"^(.+?国家级)自然(\S{2,6}?)$", val)
                    if m_nat:
                        prefix = m_nat.group(1)  # e.g. "甘肃洮河国家级"
                        prefix_body = prefix[:-3]  # e.g. "甘肃洮河"
                        nat_word = m_nat.group(2)  # e.g. "洮河管护中心"
                        for overlap_len in range(min(len(prefix_body), len(nat_word)), 1, -1):
                            if prefix_body[-overlap_len:] == nat_word[:overlap_len]:
                                # 修复: "自然"+"重叠部分" -> "自然"+"保护区", 保留"重叠部分"之后
                                # 例: "甘肃洮河国家级" + "自然" + "洮河" + "管护中心"
                                #   -> "甘肃洮河国家级" + "自然" + "保护区" + "管护中心"
                                fixed = prefix + "自然" + "保护区" + nat_word[overlap_len:]
                                val = fixed
                                break
                    if val and len(val) >= 2:
                        result["buyer"] = val[:200]
                    break

        # 代理机构 (兼容"采购代理单位"标签, 允许值含空格和括号)
        if not result.get("agent"):
            for pat in [
                # 新格式: "采购代理机构信息 名称：xxx" / "2.采购代理机构信息 名称：xxx"
                # 常见于政府采购格式: 1、采购人... 2.采购代理机构信息 名称：... 3.项目联系方式...
                r"(?:采购代理机构信息|招标代理机构信息)\s*(?:名\s*称|名称)\s*[：:]\s*([^,，。；;\n]{2,120}?)(?=[；;，,\s]*(?:\d+\s*[.．、])?(?:地\s*址|联系人|联系电话|电话|地址|联系方式|电子邮箱|项目联系人|项目联系方式|$))",
                # 关键修复: lookahead 增加 "项目负责人" (兼容 "代理机构：xxx 项目负责人：yyy")
                # 关键修复: lookahead 增加 "详细地址" (兼容 "采购代理机构：xxx 详细地址：...")
                # 关键修复: lookahead 允许 "；"/";" 分隔符
                r"(?:采购代理机构|采购代理单位|招标代理机构|代理机构|代理单位)[名称]*[：:]\s*([^,，。；;\n]{2,120}?)(?=[；;，,\s]*(?:\d+\s*\.?\s*\d*\s*)?(?:采购代理单位地址|采购代理机构地址|代理单位地址|代理机构地址|详细地址|项目负责人|联系人|联系电话|电话|地址|联系方式|项目编号|$))",
                r"受\s+[^\s,，。；;]{2,60}?\s+委托.*?(?:代理机构|招标代理|采购代理单位)[：:]\s*([^,，。；;\n]{2,120})",
            ]:
                m = re.search(pat, plain)
                if m:
                    val = m.group(1).strip()
                    if val and len(val) >= 2:
                        result["agent"] = val[:200]
                    break

        # 采购联系人/电话 (招标人对应的联系人, 在招标人到代理机构之间)
        # 关键修复: 电话标签支持 "电话"/"电 话"/"联系方式"/"联系电话"/"移动电话"/"办公电话"/"手 机"
        # 关键修复: 联系人姓名允许空格 (如"张 经理"/"王旭滨 、史英"), 非贪婪到电话标签
        # 关键修复: 电话标签和冒号间允许空格 (如"联系电话 ：")
        # 关键修复: 电话号码精确匹配手机(11位)/座机(0xx-xxxxxxx), 防止和日期粘连(如"157196167332026年")
        # 关键修复: 支持多号码用 / 或 、 分隔
        # 关键修复: 座机 "-" 后面允许空格 (如"0943- 8811031")
        # 关键修复: 支持无分隔符的连续多号码 (如 "1351946041318993517073" = 两个11位手机号)
        # 关键修复: 支持双横杠 (如 "0933--6468120")
        # 关键修复: 支持6位座机 (如 "0938-722164")
        # 关键修复: 座机贪婪匹配8位会吃掉后续手机号首位"1"，用lookahead约束:
        #   仅当第7/8位后面不是 [3-9]\d{7,8} (手机号去掉首位"1"后的模式) 时才取该位
        # 关键修复: 第8位数字的"匹配前"lookahead必须排除 4位数年+年, 否则会吃掉日期年份
        #   例: "0931-23368722026年7月2日" 不应匹配 "0931-23368722" (错误: 把"2"当座机尾位)
        #   正确: 应只匹配 "0931-2336872" (7位), 然后 "2026年" 被识别为年份
        # 关键: 年份检查必须在 `\d` 之前, 因为 `\d` 之后位置已错过 "2026" 的开头
        # 关键修复: 数字归一化后"0938-6468996 3."被合并为"0938-64689963.", 8位座机贪婪匹配会吃"3"
        #   解决方案: 在8位数字的"匹配后"加一个否定lookahead, 防止紧跟"小数点+结果/公示"等列表项
        _LANDLINE = r"0\d{2,3}[-—–－]*\s*\d{6}(?:\d(?![3-9]\d{7,8}))?(?!\d{4}\s*年|\d{2}\s*月)(?:\d(?![3-9]\d{7,8}))?(?!\.\s*(?:结果|公告|公示|采购|招标|联系|电话|地址|项目|金额|预算|日期|时间|联系人|递交|获取))"
        _PHONE = r"(?:1[3-9]\d{8,9}|" + _LANDLINE + r")(?:(?:\s*[/、]\s*)?(?:1[3-9]\d{8,9}|" + _LANDLINE + r"))*"
        _PHONE_LABEL = r"(?:联系手机|电\s*话|联系方式|联系电话|办公电话|移动电话|手\s*机)\s*[：:]"
        _CONTACT_NAME = r"[^，。；;\n]{1,40}?"

        if not result.get("buyer_contact"):
            # 优先: 联系人+电话组合 (限制在招标人段落内, 不跨越到代理机构)
            # 关键修复: 标签和冒号之间允许空格, 如 "采购人 ： 兰州..." (id=666124)
            # 关键修复: 允许编号前缀 "1.联系人" / "2.联系电话" (id=666123)
            # 关键修复: 联系人姓名不允许包含数字, 防止 "韦工 许工 2." 中的 "2." 渗入 (id=666123)
            # 关键修复: 姓名和电话标签之间允许跳过 "2." 编号 (id=666123)
            m = re.search(
                r"(?:采购单位|采购人|招标人)\s*[：:]\s*(?:(?!代理机构|代理单位|行业主管).)*?"
                r"(?:\d+\s*[.、．])?\s*联系人\s*[：:]\s*([^，。；;\n\d]{1,40}?)[；;，,\s]*"
                r"(?:\d+\s*[.、．])?\s*"
                + _PHONE_LABEL + r"\s*(" + _PHONE + r")",
                plain,
            )
            if m:
                result["buyer_contact"] = f"{m.group(1).strip()} {m.group(2)}"[:200]

        if not result.get("buyer_contact"):
            # 联系人+电话组合 (无采购人前缀, 允许编号前缀, 姓名排除数字)
            m = re.search(
                r"(?:\d+\s*[.、．])?\s*联系人\s*[：:]\s*([^，。；;\n\d]{1,40}?)[；;，,\s]*"
                r"(?:\d+\s*[.、．])?\s*"
                + _PHONE_LABEL + r"\s*(" + _PHONE + r")",
                plain,
            )
            if m:
                result["buyer_contact"] = f"{m.group(1).strip()} {m.group(2)}"[:200]

        if not result.get("buyer_contact"):
            # 关键修复: 表格型"采购单位 xxx 联系人 yyy 联系电话 zzz" (无冒号, 纯空白分隔, id=666126)
            # 标签和值之间只用空格分隔, lookahead 包含"联系电话"/"电话"
            m = re.search(
                r"(?:采购单位|采购人|招标人|建设单位)\s+(?:(?!代理机构|代理单位|行业主管).)*?"
                r"联系人\s+(?![联系电话方式地址邮箱邮编]+)([^，,。；;\s][^，,。；;]{0,20}?)\s+"
                r"(?:联\s*系\s*电\s*话|联\s*系\s*方\s*式|电\s*话|手\s*机|移\s*动\s*电\s*话|办\s*公\s*电\s*话)\s+(" + _PHONE + r")",
                plain,
            )
            if m:
                result["buyer_contact"] = f"{m.group(1).strip()} {m.group(2)}"[:200]

        if not result.get("buyer_contact"):
            # 关键修复: "报名咨询：name phone" 无电话标签, name 后直接跟 phone (id=666134)
            # 例: "报名咨询：张沁冰 17797549180" / "业务咨询：xxx 13812345678"
            # 兼容 label: 报名咨询|业务咨询|报名联系|咨询联系人
            m = re.search(
                r"(?:报名咨询|业务咨询|报名联系|咨询联系人|咨询联系)\s*[：:]\s*(" + _CONTACT_NAME + r")\s*(" + _PHONE + r")",
                plain,
            )
            if m:
                result["buyer_contact"] = f"{m.group(1).strip()} {m.group(2)}"[:200]

        if not result.get("buyer_contact"):
            # 策略1b: 政府采购三段式 "采购人信息 名称：xxx ... 联系人：yyy 联系方式：电话"
            # 先在采购人段落内找 联系人+电话 组合
            buyer_block_match = re.search(
                r"(?:采购人信息|采购单位信息|招标人信息)(.*?)(?=\d+\s*[.．、]\s*采购代理机构信息|\d+\s*[.．、]\s*招标代理机构信息|\d+\s*[.．、]\s*项目联系方式|$)",
                plain, re.DOTALL
            )
            if buyer_block_match:
                block = buyer_block_match.group(1)
                # 1b-a: 联系人 + 电话标签 + 号码
                cm = re.search(
                    r"联系人\s*[：:]\s*(" + _CONTACT_NAME + r")[；;，,\s]*"
                    + _PHONE_LABEL + r"\s*(" + _PHONE + r")",
                    block,
                )
                if cm:
                    result["buyer_contact"] = f"{cm.group(1).strip()} {cm.group(2)}"[:200]
                else:
                    # 1b-b: 联系方式：姓名 电话：号码 (联系方式作联系人标签用)
                    cm = re.search(
                        r"联系方式\s*[：:]\s*(" + _CONTACT_NAME + r")[；;，,\s]*"
                        + _PHONE_LABEL + r"\s*(" + _PHONE + r")",
                        block,
                    )
                    if cm:
                        result["buyer_contact"] = f"{cm.group(1).strip()} {cm.group(2)}"[:200]
                    else:
                        # 1b-c: 只有联系方式+号码 (无联系人标签)
                        cm = re.search(r"联系方式\s*[：:]\s*(" + _PHONE + r")", block)
                        if cm:
                            result["buyer_contact"] = cm.group(1)[:200]

        if not result.get("buyer_contact"):
            # 策略1c: 反向 (电话在联系人前面)
            m = re.search(
                r"(?:采购单位|采购人|招标人)[：:]\s*(?:(?!代理机构|代理单位|行业主管).)*?"
                + _PHONE_LABEL + r"\s*(" + _PHONE + r").*?"
                r"联系人\s*[：:]\s*(" + _CONTACT_NAME + r")",
                plain,
            )
            if m:
                result["buyer_contact"] = f"{m.group(2).strip()} {m.group(1)}"[:200]

        if not result.get("buyer_contact"):
            # 策略1d: 仅联系人 (允许空格, 如"张 经理")
            # 关键: lookahead 包含 "联系" 以排除 "联系电话"/"联系邮箱" 被匹配为姓名
            m = re.search(
                r"(?:采购单位|采购人|招标人)[：:]\s*(?:(?!代理机构|代理单位|行业主管).)*?"
                r"联系人\s*[：:]\s*(" + _CONTACT_NAME + r")"
                r"(?=[；;，,\s]*(?:代理机构|代理单位|地址|电话|联系|邮编|邮箱|$))",
                plain,
            )
            if m:
                result["buyer_contact"] = m.group(1).strip()[:200]

        if not result.get("buyer_contact"):
            # 策略1e0: "联系人：name（phone）" 格式 (电话在括号内)
            # 例: "联系人： 张沁冰（ 17797549180） 张荷之（ 18189450001 ）"
            m = re.search(
                r"(?:采购单位|采购人|招标人)[：:]\s*(?:(?!代理机构|代理单位|行业主管).)*?"
                r"联系人\s*[：:]\s*([\u4e00-\u9fa5]{2,20})\s*[（(]\s*(" + _PHONE + r")\s*[)）]",
                plain,
            )
            if m:
                result["buyer_contact"] = f"{m.group(1).strip()} {m.group(2)}"[:200]

        if not result.get("buyer_contact"):
            # 策略1e: "采购部门联系人：xxx" (非标准标签)
            # 关键: 需要lookahead约束, 否则非贪婪只匹配1个字 (如"段"而非"段老师")
            m = re.search(
                r"采购部门联系人\s*[：:]\s*(" + _CONTACT_NAME + r")"
                r"(?=[；;，,.\s]*(?:电话|联系方式|联系|截止|报名|提交|征集|以上|材料|。|；|;|\n|$))",
                plain,
            )
            if m:
                result["buyer_contact"] = m.group(1).strip()[:200]

        if not result.get("buyer_contact"):
            # 策略1f: "收件人：xxx 联系电话：xxx" (id=666098, 询价公告常见)
            # 例: "收件人： 桑警官       联系电话：0938-6468996"
            m = re.search(
                r"收件人\s*[：:]\s*(" + _CONTACT_NAME + r")[；;，,\s]+"
                + _PHONE_LABEL + r"\s*(" + _PHONE + r")",
                plain,
            )
            if m:
                result["buyer_contact"] = f"{m.group(1).strip()} {m.group(2)}"[:200]

        # 代理机构联系人/电话 (兼容"采购代理单位"标签)
        # 关键修复: 联系人姓名允许空格, 电话精确匹配, 支持反向(电话在前)
        # 关键修复: 支持"采购代理机构信息 名称：... 联系方式：xxx"格式 (政府采购三段式)
        # 关键修复: 支持"项目联系方式 项目联系人：xxx 电话：yyy"格式
        if not result.get("agent_contact"):
            # 策略1: 标准 "代理机构：... 联系人：... 电话：..." 格式
            m = re.search(
                r"(?:招标代理机构|采购代理机构|采购代理单位|代理机构|代理单位)[：:]\s*.*?"
                r"联系人\s*[：:]\s*(" + _CONTACT_NAME + r")[；;，,\s]*"
                + _PHONE_LABEL + r"\s*(" + _PHONE + r")",
                plain,
            )
            if m:
                result["agent_contact"] = f"{m.group(1).strip()} {m.group(2)}"[:200]

        if not result.get("agent_contact"):
            # 策略2: "采购代理机构信息 名称：xxx ... 联系人/联系方式：yyy ... 电话：zzz" (政府采购三段式)
            agent_block_match = re.search(
                r"(?:采购代理机构信息|招标代理机构信息)(.*?)(?=\d+\s*[.．、]\s*项目联系方式|\d+\s*[.．、]\s*质疑|$)",
                plain, re.DOTALL
            )
            if agent_block_match:
                block = agent_block_match.group(1)
                # 2a: 联系人 + 电话标签 + 号码
                cm = re.search(
                    r"联系人\s*[：:]\s*(" + _CONTACT_NAME + r")[；;，,\s]*"
                    + _PHONE_LABEL + r"\s*(" + _PHONE + r")",
                    block,
                )
                if cm:
                    result["agent_contact"] = f"{cm.group(1).strip()} {cm.group(2)}"[:200]
                else:
                    # 2b: 联系方式：姓名 电话：号码 (联系方式作联系人标签用)
                    cm = re.search(
                        r"联系方式\s*[：:]\s*(" + _CONTACT_NAME + r")[；;，,\s]*"
                        + _PHONE_LABEL + r"\s*(" + _PHONE + r")",
                        block,
                    )
                    if cm:
                        result["agent_contact"] = f"{cm.group(1).strip()} {cm.group(2)}"[:200]
                    else:
                        # 2c: 只有联系方式+号码 (无联系人标签)
                        cm = re.search(r"联系方式\s*[：:]\s*(" + _PHONE + r")", block)
                        if cm:
                            result["agent_contact"] = cm.group(1)[:200]

        if not result.get("agent_contact"):
            # 策略3: "项目联系方式 项目联系人：xxx 电话：yyy"
            m = re.search(
                r"项目联系方式.*?项目联系人\s*[：:]\s*(" + _CONTACT_NAME + r")[；;，,\s]*"
                + _PHONE_LABEL + r"?\s*(" + _PHONE + r")",
                plain,
            )
            if m:
                result["agent_contact"] = f"{m.group(1).strip()} {m.group(2)}"[:200]

        if not result.get("agent_contact"):
            # 策略4: 反向 (电话在联系人前面)
            m = re.search(
                r"(?:招标代理机构|采购代理机构|采购代理单位|代理机构|代理单位)[：:]\s*.*?"
                + _PHONE_LABEL + r"\s*(" + _PHONE + r").*?"
                r"联系人\s*[：:]\s*(" + _CONTACT_NAME + r")",
                plain,
            )
            if m:
                result["agent_contact"] = f"{m.group(2).strip()} {m.group(1)}"[:200]

        if not result.get("agent_contact"):
            # 策略4b: "联系人：name（phone）" 格式 (电话在括号内)
            m = re.search(
                r"(?:招标代理机构|采购代理机构|采购代理单位|代理机构|代理单位)[：:]\s*.*?"
                r"联系人\s*[：:]\s*([\u4e00-\u9fa5]{2,20})\s*[（(]\s*(" + _PHONE + r")\s*[)）]",
                plain,
            )
            if m:
                result["agent_contact"] = f"{m.group(1).strip()} {m.group(2)}"[:200]

        if not result.get("agent_contact"):
            # 策略5: 仅联系人 (允许空格)
            # 关键: lookahead 包含 "联系" 以排除 "联系电话"/"联系邮箱" 被匹配为姓名
            m = re.search(
                r"(?:招标代理机构|采购代理机构|采购代理单位|代理机构|代理单位)[：:]\s*.*?"
                r"联系人\s*[：:]\s*(" + _CONTACT_NAME + r")"
                r"(?=[；;，,\s]*(?:地址|电话|联系|邮编|邮箱|$))",
                plain,
            )
            if m:
                result["agent_contact"] = m.group(1).strip()[:200]

        # 清理 agent_contact 中误包含的 "联系人：" 文本
        # 例: "牛旭东 联系人： 李玉哲、周江玥 19896141636" -> "牛旭东 李玉哲、周江玥 19896141636"
        if result.get("agent_contact"):
            result["agent_contact"] = re.sub(r"\s*联系人\s*[：:]\s*", " ", result["agent_contact"]).strip()[:200]

        # 同样清理 buyer_contact 中误包含的 "联系人：" 文本
        if result.get("buyer_contact"):
            result["buyer_contact"] = re.sub(r"\s*联系人\s*[：:]\s*", " ", result["buyer_contact"]).strip()[:200]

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
                # 关键修复: "本项目预算采购金额" 标签 (id=666118)
                r"本项目预算采购金额\s*[：:]\s*([0-9.,]+\s*万\s*元)",
                r"本项目预算采购金额\s*[：:]\s*([0-9.,]+\s*元)",
                r"本项目预算采购金额\s*[：:]\s*([0-9.,]+)",
                # 关键修复: "采购金额" 标签 (id=666118)
                r"采购金额\s*[：:]\s*([0-9.,]+\s*万\s*元)",
                r"采购金额\s*[：:]\s*([0-9.,]+\s*元)",
                r"采购金额\s*[：:]\s*([0-9.,]+)",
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

        # 采购方式 / 评标办法
        # 关键修复: 同时提取"采购方式"和"评标办法"标签 (id=666126 表格型 "评标办法 单项最低价法")
        if not result.get("bidding_method"):
            for pat in [
                # 表格型"评标办法 单项最低价法" (无冒号, 纯空白分隔, id=666126)
                r"评标\s*办\s*法\s+([^\s,，。；;\n<>]{2,30}?)(?=\s+(?:联系人|联系电话|电话|地址|采购方式|预算|项目编号|采购人|招标人|采购单位|项目名称|$))",
                # 标准型"评标办法：xxx"
                r"评标\s*办\s*法\s*[：:是为]\s*([^\s,，。；;\n<>]{2,30}?)(?=[；;，,\s]*(?:联系人|联系电话|电话|地址|采购方式|预算|项目编号|采购人|招标人|采购单位|项目名称|$))",
                r"采购方式\s*[：:]\s*([^\s,，。；;\n<>]{2,20})",
            ]:
                m = re.search(pat, plain)
                if m:
                    val = m.group(1).strip()
                    if val and len(val) >= 2:
                        result["bidding_method"] = val[:50]
                    break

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
            # _DT: 时间可选 (用于时间范围提取, id=666082)
            # _DT_FORCE_TIME: 时间必需 (用于"更正为"等场景, 避免误匹配无时间的第一段)
            _DT_FORCE_TIME = (
                r"("
                r"\d(?:\s?\d){3}\s*年\s*\d(?:\s?\d)?\s*月\s*\d(?:\s?\d)?\s*日"
                r"\s*(?:上\s*午|下\s*午|早\s*上|上午|下午|早上)?\s*"
                r"\d(?:\s?\d)?\s*[时点](?:\s*\d(?:\s?\d)?\s*分)?\s*整?"
                r"|\d(?:\s?\d){3}\s*年\s*\d(?:\s?\d)?\s*月\s*\d(?:\s?\d)?\s*日"
                r"\s*(?:上\s*午|下\s*午|早\s*上|上午|下午|早上)?\s*"
                r"\d(?:\s?\d)?\s*[:：]\s*\d(?:\s?\d)?"
                r"|\d(?:\s?\d){3}\s*-\s*\d(?:\s?\d)?\s*-\s*\d(?:\s?\d)?\s*"
                r"(?:上\s*午|下\s*午|早\s*上|上午|下午|早上)?\s*"
                r"\d(?:\s?\d)?\s*[时点](?:\s*\d(?:\s?\d)?\s*分)?\s*整?"
                r"|\d(?:\s?\d){3}\s*-\s*\d(?:\s?\d)?\s*-\s*\d(?:\s?\d)?\s*"
                r"(?:上\s*午|下\s*午|早\s*上|上午|下午|早上)?\s*"
                r"\d(?:\s?\d)?\s*[:：]\s*\d(?:\s?\d)?"
                r")"
            )
            _DT = (
                r"("
                # 格式1: YYYY年MM月DD日 HH时MM分 (time 可选)
                r"\d(?:\s?\d){3}\s*年\s*\d(?:\s?\d)?\s*月\s*\d(?:\s?\d)?\s*日"
                # 关键修复: 上下午允许中间空格 (PDF/Word 转文本常见 "下 午" / "上 午" 拆分, id=5002)
                r"\s*(?:上\s*午|下\s*午|早\s*上|上午|下午|早上)?\s*"
                # 关键修复: 时间部分改为可选, 兼容 "2026年7月7日" 这种纯日期 (id=666082 时间范围)
                r"(?:"
                r"\d(?:\s?\d)?\s*[时点](?:\s*\d(?:\s?\d)?\s*分)?\s*整?"
                r"|\d(?:\s?\d)?\s*[:：]\s*\d(?:\s?\d)?"
                r")?"
                # 格式2: YYYY-MM-DD HH:MM (time 可选)
                r"|\d(?:\s?\d){3}\s*-\s*\d(?:\s?\d)?\s*-\s*\d(?:\s?\d)?\s*"
                r"(?:上\s*午|下\s*午|早\s*上|上午|下午|早上)?\s*"
                r"(?:"
                r"\d(?:\s?\d)?\s*[时点](?:\s*\d(?:\s?\d)?\s*分)?\s*整?"
                r"|\d(?:\s?\d)?\s*[:：]\s*\d(?:\s?\d)?"
                r")?"
                r")"
            )

            # 标签列表 (按优先级排序: 开标时间 > 各种截止时间标签)
            # 关键修复: 增加"文件获取截止时间"标签 (id=666124, 用户语义: "文件获取截止时间就是开标时间和投标截止时间")
            time_labels = [
                "开标时间",
                "报价截止时间",
                "竞价时间",
                "报名截止时间",
                "报名时间",
                "响应文件递交截止时间",
                "递交投标文件截止时间",
                "提交投标文件截止时间",
                "投标文件递交的截止时间",
                "投标文件递交截止时间",
                "投标文件递交文件截止时间",
                "投标截止时间",
                "文件递交的截止时间",
                "文件递交截止时间",
                "文件获取截止时间",
                "文件下载截止时间",
                "文件发售截止时间",
                "获取截止时间",
                "递交截止时间",
                "截止时间",
            ]

            found_time = None

            # 关键修复: 更正公告中优先提取"更正为"/"现变更为"/"现澄清为" 后的新时间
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
                # 关键: 此处 _DT 保持原状 (时间必需), 避免在多段"更正为"中误匹配无时间的第一段
                #  (id=665725 "更正为：2026-07-17" 是获取文件日期, 非截止时间)
                pat = (
                    re.escape(change_label)
                    + r"\s*[：:为]?\s*"
                    + r"(?:[^\n]{0,30}?)"
                    + _DT_FORCE_TIME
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
                    # 关键: 此处 _DT 仍使用 _DT_FORCE_TIME (时间必需), 避免优先匹配纯日期段
                    #  (id=665398 公告同时有 "开标时间：2026年07月31日" 和 "开标时间：2026年07月31日09:30",
                    #   应优先匹配带时间的更精确版本)
                    pat = (
                        re.escape(label)
                        + r"(?:（[^）]*）|\([^)]*\))?"
                        + r"\s*[：:]?\s*为?\s*"
                        + _DT_FORCE_TIME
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

            # 兜底4: "文件获取/购买/下载/发售 <date1>—<date2>" 窗口型, 提取 end date (id=666124)
            # 例: "1.获取6年7月2日—2026年7月7日18:00。"
            #     "2.文件购买时间：2026年6月25日—2026年6月30日17:00。"
            # 用户语义: 文件获取截止时间即开标时间和投标截止时间
            if not found_time:
                m = re.search(
                    r"(?:文件\s*)?(?:获取|购买|下载|发售|报名)\s*"
                    r"(?:[0-9一二三四五六七八九十]{0,4}\s*年\s*[0-9一二三四五六七八九十]{1,2}\s*月\s*[0-9一二三四五六七八九十]{1,2}\s*日\s*)?"
                    r"[—–\-~～至]\s*"
                    + _DT,
                    plain,
                )
                if m:
                    found_time = m.group(1).strip()

            # 兜底5: "报名时间：即日起至 <date>" / "报名时间：<date>" (id=666134)
            # 例: "报名时间：即日起至2026年7月9日18:00"
            #     "报名时间：2026年7月9日18:00"
            #     "报名时间：2026-07-09 18:00"
            if not found_time:
                m = re.search(
                    r"报名\s*时间\s*[：:]\s*"
                    r"(?:即日起至|自[^\s至]{0,8}至|至)?\s*"
                    + _DT,
                    plain,
                )
                if m:
                    found_time = m.group(1).strip()

            # 兜底6: "时间/期限/时段：<date1>-<date2>" 范围型, 提取 end date (id=666082)
            # 例: "1、时间：2026年7月7日-2026年7月14日" (武威某部医院采购意向公告)
            #     "时间：2026-06-25 09:00 至 2026-06-30 17:00"
            # 用户语义: end date 即开标时间和投标截止时间
            if not found_time:
                m = re.search(
                    r"(?:时间|期限|时段)\s*[：:]\s*"
                    + _DT
                    + r"\s*[-—–－~～至]\s*"
                    + _DT,
                    plain,
                )
                if m:
                    # 取第二个日期 (end date) 作为截止时间
                    found_time = m.group(2).strip()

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
                        r"联系人[：:]\s*([^\s,，。；;\n]+)\s*电话[：:]\s*([0-9\-/]+)",
                        tail,
                    )
                    if m:
                        result["winner_contact"] = f"{m.group(1)} {m.group(2)}"[:200]
                    else:
                        # 仅电话
                        m = re.search(r"电话[：:]\s*([0-9\-/]+)", tail)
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
