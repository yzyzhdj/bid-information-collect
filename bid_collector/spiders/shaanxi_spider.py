# -*- coding: utf-8 -*-
"""陕西省公共资源交易中心 www.sxggzyjy.cn 采集器

技术档案 (实测 2026-12-22):
  - 站点为 Epoint 政务站模板, 列表页 SSR 只是空壳, 数据由 ES 全文检索接口返回
  - 接口: POST https://www.sxggzyjy.cn/inteligentsearch_new/rest/esinteligentsearch/getFullTextDataNew
  - 请求体关键字段:
      cnum="001"              分类前缀 (交易公告)
      pn / rn                 起始行 / 条数 (实测 rn=50 正常, 深翻页 pn=10000 仍可用)
      sort='{"webdate":"0"}'  按发布时间倒序
      time=[{"fieldName":"webdate","startTime":...,"endTime":...}]
      condition=[{"fieldName":"categorynum","equal":"001001001007",
                  "isLike":true,"likeType":2}]   前缀匹配, 用于招标计划专项
  - 响应: {"content": "<JSON 字符串>"} → content.result.records / totalcount
          ⚠️ content 是**字符串**包裹的 JSON, 需要二次 json.loads
  - 记录字段: title / linkurl(相对路径) / webdate / categorynum / categoryname
              / content(固定截断约 500 字) / xiaqucode(地区码)
  - 详情页 SSR 可 requests 直连, 正文容器 #mainContent (class=epoint-article-content)
    个别栏目(如招标计划)正文只有一张图片 → 提取为空, 用列表 content 兜底
  - 反爬: 无, 直接 POST 返回 JSON, 带上 Referer 即可
  - 不加 condition 时会把 005003*(供应商库/施工单位等信用数据) 也返回,
    必须按 categorynum 前缀 001001 过滤, 否则会混入大量非公告数据
"""
import json
import re
from datetime import datetime, timedelta
from urllib.parse import urljoin

import urllib3
from bs4 import BeautifulSoup
from loguru import logger

from bid_collector.spiders.base import BaseSpider, clean_content

urllib3.disable_warnings()   # 本站请求统一 verify=False, 抑制多余警告

SX_BASE = "https://www.sxggzyjy.cn"
SX_SEARCH_API = SX_BASE + "/inteligentsearch_new/rest/esinteligentsearch/getFullTextDataNew"
SX_LIST_REFERER = SX_BASE + "/jydt/001001/trading.html"

PAGE_SIZE = 50          # 实测 rn=50 一次返回 50 条, 无截断
MAX_PAGES_LIMIT = 200

# 招标计划专用分类号 (主信息流中占比仅 ~2%, 单独翻页保证不漏)
PLAN_CATEGORY = "001001001007"
# 交易公告分类前缀
TRADE_PREFIX = "001001"

# 二级栏目名称 (仅用于日志展示, 分类归属以 categoryname 为准)
CATEGORY_L2_NAME = {
    "001001001": "工程建设项目招标投标",
    "001001002": "土地使用权和矿业权出让",
    "001001003": "产权交易",
    "001001004": "政府采购",
    "001001005": "院校教育技术装备采购",
    "001001006": "药品、医用耗材及非免疫规划疫苗",
    "001001007": "碳排放权交易",
    "001001008": "排污权交易",
    "001001009": "林权交易",
    "001001010": "处罚没物处理、涉诉资产拍卖",
    "001001011": "特许经营权交易",
    "001001012": "其他",
    "001001013": "煤炭产能指标交易",
    "001001014": "省天然气合同签订平台",
    "001001015": "科技成果转让",
    "001001016": "预披露信息",
    "001001017": "路演窗口",
    "001001018": "数据交易",
    "001001019": "碳交易服务",
    "001001020": "用能权交易",
    "001001021": "国企采购",
    "001001022": "农村产权交易",
    "001001023": "乙类大型医用设备",
}

# 行政区划码前 4 位 → 城市
CITY_BY_CODE = {
    "6101": "西安市",
    "6102": "铜川市",
    "6103": "宝鸡市",
    "6104": "咸阳市",
    "6105": "渭南市",
    "6106": "延安市",
    "6107": "汉中市",
    "6108": "榆林市",
    "6109": "安康市",
    "6110": "商洛市",
    "6111": "杨凌示范区",
}

# 栏目名称 → 公告类型 (按关键词, 顺序即优先级)
CATEGORY_NAME_RULES = [
    (("招标计划", "招标文件预公示", "意向公开", "预披露"), "招标预告"),
    (("候选人",), "候选人公示"),
    (("中标/成交公示", "中标结果", "中标公示", "结果公告", "结果公示",
      "成交公告", "成交结果", "交易结果"), "中标通知"),
    (("流标/终止", "废标", "终止公告"), "废标公告"),
    (("澄清/变更", "变更公告", "更正"), "信息变更"),
    (("合同",), "合同公告"),
    (("采购前公示",), "意见征集"),
    (("履约验收", "中小企业预留", "药械采购", "药品公示", "耗材公示"), "其他公告"),
]

# 招标阶段的公告类型 (其余归中标阶段)
BIDDING_PHASE_TYPES = {"招标预告", "招标公告", "意见征集", "重新招标", "信息变更", "答疑公告"}

# 工程类栏目 (采购分类直接判定为工程类)
ENGINEERING_L2 = {"001001001"}
# 货物/服务类栏目 (允许按标题关键词细分, 其余权益类栏目统一归"其他")
GOODS_SERVICE_L2 = {"001001004", "001001005", "001001006",
                    "001001012", "001001021", "001001023"}

# 采购分类关键词
CATEGORY_KEYWORDS = [
    ("工程类", ["工程", "施工", "建设", "土建", "市政", "房建", "安装", "改造", "装修"]),
    ("服务类", ["服务", "监理", "设计", "咨询", "评估", "维护", "维修", "保养",
                "运营", "审计", "法律", "保险", "检测", "勘察", "物业", "保洁"]),
    ("货物类", ["货物", "设备", "材料", "采购", "物资", "产品", "车辆", "办公",
                "家具", "药品", "耗材", "器械", "仪器", "试剂", "食品"]),
]

# 正文信息提取正则
RE_PROJECT_NO = re.compile(r"项目编号[：:\s]*([A-Za-z0-9\-_（）()／/#]{4,40})")
RE_BUDGET = re.compile(
    r"(?:预算金额|最高限价|招标控制价|采购预算|项目总投资|合同估算价|预算价)"
    r"[^0-9]{0,8}([\d,，.]+\s*(?:万元|元))"
)
RE_DEADLINE = re.compile(
    r"(?:投标截止时间|投标文件递交截止时间|递交投标文件截止时间|响应文件提交截止时间|"
    r"提交响应文件截止时间|报名截止时间|投标文件上传截止时间|截止时间)"
    r"[：:\s]*(\d{4}年\d{1,2}月\d{1,2}日\s*\d{0,2}[时:]\d{0,2}分(?:\d{0,2}秒)?)"
)
# 采购人/招标人: 优先匹配"1.采购人信息 \n 名称：xxx" 这种两行结构
RE_BUYER_SECTION = re.compile(
    r"(?:采购人|招标人|采购单位|招标单位|建设单位|采购机关)(?:信息|名称)?\s*[\n\r\s]*"
    r"名\s*称\s*[：:]\s*([^\n，,。；;：:]{2,40})"
)
RE_BUYER_INLINE = re.compile(
    r"(?:采购人|招标人|建设单位|采购单位|招标单位|采购机关)(?:名称)?"
    r"[（(]?[^)）\n]{0,8}[)）]?[：:]\s*([^\n，,。；;：:]{2,40})"
)
RE_WINNER_SECTION = re.compile(
    r"(?:中标人|中标单位|成交供应商|中标供应商|成交人|成交单位)(?:信息|名称)?\s*[\n\r\s]*"
    r"名\s*称\s*[：:]\s*([^\n，,。；;：:]{2,40})"
)
RE_WINNER_INLINE = re.compile(
    r"(?:中标人|中标单位|成交供应商|中标供应商|成交人|成交单位)(?:名称)?"
    r"[（(]?[^)）\n]{0,8}[)）]?[：:]\s*([^\n，,。；;：:]{2,40})"
)
# 字段值噪声 (正则可能匹配到"名称""信息"这类标题词)
NOISE_VALUES = {"名称", "信息", "地址", "联系方式", "电话", "序号", "备注", "无", "详见"}
RE_WIN_AMOUNT = re.compile(
    r"(?:中标价|中标金额|成交金额|中标（成交）金额|中标\(成交\)金额)"
    r"[^0-9]{0,8}([\d,，.]+\s*(?:万元|元))"
)
RE_REGION_PREFIX = re.compile(r"^【\s*([^】]{2,12}?)\s*】")
RE_ATTACH_EXT = re.compile(r"\.(pdf|docx?|xlsx?|pptx?|zip|rar|7z|wps|et|dps)(\?|$)", re.I)


class ShaanxiSpider(BaseSpider):
    """陕西省公共资源交易中心."""

    name = "陕西公共资源交易"
    source = "陕西省公共资源交易中心"
    source_url = "https://www.sxggzyjy.cn/"

    def __init__(self):
        super().__init__("陕西公共资源交易")
        self.source = "陕西省公共资源交易中心"
        self.source_url = "https://www.sxggzyjy.cn/"
        # 该站无反爬, 直连最稳; 且服务器 CA 根证书不全,
        # 走代理时还会叠加 ProxyError, 因此固定不走代理池 (下方请求统一 verify=False)
        self._use_proxy = False

    # ---------- 抽象方法 (本采集器走搜索 API, 不走基类翻页流程) ----------
    def parse_list(self, html_or_dict): return []
    def parse_detail(self, html, url): return self._parse_detail_html(html, url)
    def fetch_detail(self, url): return {}
    def fetch_list(self, page=1, **kwargs): return None

    # ---------- 接口 ----------
    def _post_search(self, pn, sdt, edt, category=None):
        """调用 ES 全文检索接口.

        Returns:
            (records, totalcount); 失败返回 (None, 0)
        """
        condition = None
        if category:
            condition = [{
                "fieldName": "categorynum",
                "equal": category,
                "notEqual": None,
                "equalList": None,
                "notEqualList": None,
                "isLike": True,
                "likeType": 2,   # 前缀匹配
            }]
        body = {
            "esdsid": "1",
            "token": "",
            "pn": pn,
            "rn": PAGE_SIZE,
            "sdt": sdt,
            "edt": edt,
            "wd": "",
            "inc_wd": "",
            "exc_wd": "",
            "fields": "title",
            "cnum": "001",
            "sort": '{"webdate":"0"}',
            "ssort": "title",
            "cl": 1000,
            "cutIngore": "title;linkurl",
            "terminal": "",
            "condition": condition,
            "time": [{
                "fieldName": "webdate",
                "startTime": sdt,
                "endTime": edt,
                "containStart": True,
                "containEnd": True,
            }],
            "highlights": "title",
            "statistics": None,
            "unionCondition": None,
            "accuracy": "",
            "noParticiple": "1",
            "searchRange": [],
            "isBusiness": "1",
        }
        # verify=False: 服务器 ca-certificates 缺中间 CA, 校验证书会报
        # SSLCertVerificationError(unable to get local issuer certificate)
        text = self.request(SX_SEARCH_API, method="POST", json=body, encoding="utf-8", verify=False)
        if not text:
            return None, 0
        try:
            payload = json.loads(text)
            content = payload.get("content")
            # content 可能是 JSON 字符串, 也可能是对象
            if isinstance(content, str):
                content = json.loads(content) if content else {}
            result = (content or {}).get("result") or {}
            records = result.get("records") or []
            total = int(result.get("totalcount") or 0)
            return records, total
        except (json.JSONDecodeError, TypeError, ValueError) as e:
            logger.warning(f"[{self.name}] 接口返回解析失败: {type(e).__name__}: {str(e)[:120]}")
            return None, 0

    # ---------- 分类映射 ----------
    @staticmethod
    def _map_bid_type(categoryname, title):
        """栏目名/标题 → 标准 bid_type (12 值之一)."""
        cname = (categoryname or "").strip()
        for keywords, bid_type in CATEGORY_NAME_RULES:
            if any(k in cname for k in keywords):
                return bid_type
        # 栏目名未命中 → 按标题关键词兜底
        t = title or ""
        if any(k in t for k in ("招标计划", "招标预公示", "意向公开", "预披露")):
            return "招标预告"
        if "候选人" in t:
            return "候选人公示"
        if any(k in t for k in ("中标", "成交", "结果公示", "结果公告", "中选")):
            return "中标通知"
        if any(k in t for k in ("废标", "流标", "终止")):
            return "废标公告"
        if any(k in t for k in ("变更", "更正", "澄清", "答疑")):
            return "信息变更"
        if "合同" in t:
            return "合同公告"
        # 交易类栏目兜底: 交易公告 → 招标公告, 成交公告 → 中标通知
        if any(k in t for k in ("成交", "出让结果")):
            return "中标通知"
        return "招标公告"

    @staticmethod
    def _map_notice_nature(categoryname, title):
        """栏目名/标题 → 公告性质 (4 值之一)."""
        s = f"{categoryname or ''}{title or ''}"
        if "更正" in s:
            return "更正公告"
        if "澄清" in s or "答疑" in s:
            return "澄清公告"
        if "变更" in s or "延期" in s:
            return "变更公告"
        return "正常公告"

    @staticmethod
    def _map_category(categorynum, title, content):
        """采购分类 (工程类/服务类/货物类/其他).

        标题优先 (正文噪声大), 权益类交易栏目统一归"其他".
        """
        l2 = (categorynum or "")[:9]
        if l2 in ENGINEERING_L2:
            return "工程类"
        for cat, keywords in CATEGORY_KEYWORDS:
            if any(k in (title or "") for k in keywords):
                return cat
        if l2 not in GOODS_SERVICE_L2:
            return "其他"
        text = ShaanxiSpider._html_to_text(content or "")[:300]
        for cat, keywords in CATEGORY_KEYWORDS:
            if any(k in text for k in keywords):
                return cat
        return "其他"

    @staticmethod
    def _html_to_text(html):
        """HTML → 纯文本 (供正则提取字段用, content 本身仍按项目约定存 HTML)."""
        if not html:
            return ""
        text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
        text = re.sub(r"</?(?:p|div|br|tr|td|th|h[1-6]|li|table)[^>]*>", "\n", text, flags=re.I)
        text = re.sub(r"<[^>]+>", "", text)
        from html import unescape
        text = unescape(text)
        text = re.sub(r"[ \t\u00a0]+", " ", text)
        text = re.sub(r"\n\s*\n+", "\n", text)
        return text.strip()

    @staticmethod
    def _extract_city(xiaqucode, title):
        """地区: 优先行政区划码, 其次标题前缀【宝鸡市辖区】."""
        code = (xiaqucode or "").strip()
        if len(code) >= 4:
            city = CITY_BY_CODE.get(code[:4])
            if city:
                return city
        m = RE_REGION_PREFIX.match((title or "").strip())
        if m:
            region = m.group(1)
            region = re.sub(r"(市辖区|市本级|本级|省本级)$", "", region).strip()
            if 2 <= len(region) <= 10:
                return region if region.endswith(("市", "区", "县")) else region + "市"
        return "陕西省"

    # ---------- 详情页 ----------
    def _parse_detail_html(self, html, url):
        """解析详情页: 正文 + 附件."""
        if not html:
            return {}
        soup = BeautifulSoup(html, "lxml")
        node = soup.select_one("#mainContent") or soup.select_one(".epoint-article-content")
        content = clean_content(node) if node else ""
        attachments = []
        if node:
            for a in node.find_all("a", href=True):
                href = (a.get("href") or "").strip()
                if not href or href.startswith("javascript"):
                    continue
                if not (RE_ATTACH_EXT.search(href) or "attachment" in href.lower()
                        or "/uploadfile" in href.lower()):
                    continue
                name = a.get_text(" ", strip=True) or href.rsplit("/", 1)[-1]
                attachments.append({"url": urljoin(SX_BASE, href), "name": name[:120]})
        return {"content": content, "attachments": attachments}

    def _fetch_detail(self, url):
        try:
            html = self.request(url, verify=False)
            if not html:
                return {}
            return self._parse_detail_html(html, url)
        except Exception as e:
            logger.debug(f"[{self.name}] 详情页解析失败 (忽略): {url[:80]}, {e}")
            return {}

    # ---------- 单条处理 ----------
    def _build_bid_data(self, rec, detail_cache=None):
        """接口记录 → bid_data 字典 (不含正文)."""
        title = (rec.get("title") or "").strip()
        if not title or len(title) < 6:
            return None
        linkurl = (rec.get("linkurl") or "").strip()
        if not linkurl:
            return None
        url = linkurl if linkurl.startswith("http") else urljoin(SX_BASE, linkurl)

        categorynum = (rec.get("categorynum") or "").strip()
        categoryname = (rec.get("categoryname") or "").strip()
        webdate = str(rec.get("webdate") or "")[:10]
        if not re.match(r"\d{4}-\d{2}-\d{2}", webdate):
            webdate = ""

        bid_type = self._map_bid_type(categoryname, title)
        bid_phase = "招标" if bid_type in BIDDING_PHASE_TYPES else "中标"
        notice_nature = self._map_notice_nature(categoryname, title)
        list_content = (rec.get("content") or "").strip()

        return {
            "title": title,
            "url": url,
            "publish_date": webdate,
            "bid_type": bid_type,
            "bid_phase": bid_phase,
            "notice_nature": notice_nature,
            "category": self._map_category(categorynum, title, list_content),
            "province": "陕西省",
            "city": self._extract_city(rec.get("xiaqucode"), title),
            "categoryname": categoryname,
            "categorynum": categorynum,
            "_list_content": list_content,
        }

    @staticmethod
    def _fill_from_content(bid_data, content):
        """从正文正则补齐 项目编号/采购人/预算/截止时间/中标人/中标价."""
        if not content:
            return
        # 正文是 HTML, 先转纯文本再匹配, 否则会匹配到 </td> 等标签碎片
        text = ShaanxiSpider._html_to_text(content)
        if not text:
            return
        if not bid_data.get("project_number"):
            m = RE_PROJECT_NO.search(text)
            if m:
                bid_data["project_number"] = m.group(1).strip()
        if not bid_data.get("buyer"):
            m = RE_BUYER_SECTION.search(text) or RE_BUYER_INLINE.search(text)
            if m:
                val = m.group(1).strip(" ：:　")
                if val not in NOISE_VALUES:
                    bid_data["buyer"] = val
        if not bid_data.get("budget"):
            m = RE_BUDGET.search(text)
            if m:
                bid_data["budget"] = m.group(1).strip()
        if not bid_data.get("deadline"):
            m = RE_DEADLINE.search(text)
            if m:
                bid_data["deadline"] = m.group(1).strip()
        if not bid_data.get("winner"):
            m = RE_WINNER_SECTION.search(text) or RE_WINNER_INLINE.search(text)
            if m:
                val = m.group(1).strip(" ：:　")
                if val not in NOISE_VALUES:
                    bid_data["winner"] = val
        if not bid_data.get("win_amount"):
            m = RE_WIN_AMOUNT.search(text)
            if m:
                bid_data["win_amount"] = m.group(1).strip()

    # ---------- 主流程 ----------
    def run(self, max_pages=None, start_date=None, **kwargs):
        if max_pages is None:
            max_pages = 30
        if max_pages > MAX_PAGES_LIMIT:
            max_pages = MAX_PAGES_LIMIT

        if start_date:
            sdt = f"{start_date} 00:00:00"
        else:
            sdt = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%d 00:00:00")
        edt = datetime.now().strftime("%Y-%m-%d 23:59:59")

        logger.info(
            f"[{self.name}] 开始采集, max_pages={max_pages}, 日期 {sdt[:10]}~{edt[:10]}, "
            f"代理={'启用' if self._use_proxy else '未启用'}"
        )

        saved_total = 0
        seen = set()

        # 1) 主信息流 (全部交易公告, 按发布时间倒序)
        saved_total += self._run_feed(max_pages, sdt, edt, seen, category=None, label="主信息流")
        # 2) 招标计划专项 (主信息流占比低, 单独按分类翻页)
        if not self._should_stop():
            saved_total += self._run_feed(max_pages, sdt, edt, seen,
                                          category=PLAN_CATEGORY, label="招标计划专项")

        logger.info(f"[{self.name}] ✅ 本轮采集结束, 新增 {saved_total} 条")
        return saved_total

    def _run_feed(self, max_pages, sdt, edt, seen, category=None, label="主信息流"):
        page = 0
        saved = 0
        total = 0
        while page < max_pages:
            if self._should_stop():
                logger.info(f"[{self.name}] 收到停止信号, 提前结束")
                break
            records, total_count = self._post_search(page * PAGE_SIZE, sdt, edt, category)
            if records is None:
                logger.warning(f"[{self.name}] {label} 第 {page + 1} 页接口无响应, 结束该队列")
                break
            if page == 0:
                total = total_count
                logger.info(f"[{self.name}] 📂 {label}: 共 {total} 条")
            if not records:
                logger.info(f"[{self.name}] {label} 第 {page + 1} 页为空, 结束该队列")
                break

            for rec in records:
                if self._should_stop():
                    break
                catnum = (rec.get("categorynum") or "").strip()
                # 过滤供应商库/信用类数据 (005003*), 只保留交易公告
                if not catnum.startswith(TRADE_PREFIX):
                    continue

                bid_data = self._build_bid_data(rec)
                if not bid_data:
                    continue
                url = bid_data["url"]
                if url in seen:
                    continue
                seen.add(url)

                # 详情页取正文 (列表 content 只有 500 字截断)
                detail = self._fetch_detail(url)
                content = (detail.get("content") or "").strip()
                if not content:
                    content = bid_data.get("_list_content") or ""
                if detail.get("attachments"):
                    bid_data["attachments"] = detail["attachments"]
                bid_data["content"] = content
                bid_data.pop("_list_content", None)
                self._fill_from_content(bid_data, content)

                if self.save_bid(bid_data):
                    saved += 1

            page += 1
            if len(records) < PAGE_SIZE:
                break   # 已到最后一页
        return saved
