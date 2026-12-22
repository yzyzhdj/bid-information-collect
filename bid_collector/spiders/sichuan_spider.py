"""四川省公共资源交易信息网 ggzyjy.sc.gov.cn 采集器

技术档案 (实测 2026-12-13):
  - ES 全文搜索 API:
    POST https://ggzyjy.sc.gov.cn/inteligentsearch/rest/esinteligentsearch/getFullTextDataNew
    body: {"token":"","pn":0,"rn":20,"sort":"{\"ordernum\":\"\",\"infodatepx\":\"\"}"}
    
  - 返回结构:
    {"result":{"totalcount":3537220, "records":[
      {
        "title": "办案服务中心食材供应商合同",
        "titlenew": "...",
        "linkurl": "/jyxx/002002/002002006/20260611/xxx.html",
        "webdate": "2024-06-18 08:57:00",
        "content": "一、合同编号...（完整正文 500-2000 字！）",
        "categorynum": "002002006",     ← 真实分类号, 动态映射 bid_type
        "syscollectguid": "uuid",
        "syscategory": "001",
        ...
      }
    ]}}
  
  - 反爬: 极弱, POST 空 token+body 直接返回 JSON, 无频控
  - 总量: totalcount=350 万条 (全部分类), 巨大数据源!
  - ⚠️ typepage 参数**被 ES API 完全忽略**! 不管传什么都返回全部分类最新数据
  -   → 解决方案: 只跑一次 typepage="" (空), 从返回的 categorynum 前缀动态分类
  -   categorynum 前缀映射: 002001=工程建设, 002002=政府采购, 002003=土地, 002004=产权
  -                         002005=医疗, 002006=交通, 002010=国企采购
  - content 字段直接带完整正文 — **不需要进详情页**!
  - 列表页 SSR 为空壳模板, 数据全部来自 ES AJAX

  - 代理池: 走基类 self.request() 自动带
"""
import re, time, json, hashlib
from datetime import datetime, timedelta
from .base import BaseSpider, logger

SC_BASE = "https://ggzyjy.sc.gov.cn"
SC_ES_API = "/inteligentsearch/rest/esinteligentsearch/getFullTextDataNew"

# categorynum 前缀 → 分类标签 (ES API 忽略 typepage, 从真实 categorynum 动态映射)
CATEGORY_MAP = {
    "002001": "工程建设",
    "002002": "政府采购",
    "002003": "土地使用权",
    "002004": "产权交易",
    "002005": "医疗采购",
    "002006": "交通工程",
    "002010": "国企采购",
}

# 特殊子分类: 直接决定 bid_type (优先级高于大类前缀)
# 实测 002001009 = 招标计划 (近 60 天 2320 条, 标题均含"招标计划")
SUBCATEGORY_BID_TYPE = {
    "002001009": "招标预告",
}
# 招标计划专项采集的分类 (主 feed 中占比仅 ~1%, 需单独翻页)
PLAN_CATEGORYNUMS = ["002001009"]

PAGE_SIZE = 20


class SichuanSpider(BaseSpider):
    """四川省公共资源交易信息网."""

    name = "四川公共资源交易"
    source = "四川省公共资源交易"
    source_url = "https://ggzyjy.sc.gov.cn/"

    def __init__(self):
        super().__init__("四川公共资源交易")
        self.source = "四川省公共资源交易"
        self.source_url = "https://ggzyjy.sc.gov.cn/"

    # ---------- 抽象方法 ----------
    def parse_list(self, html_or_dict): return []
    def parse_detail(self, html, url): return {}
    def fetch_detail(self, url): return {}
    def fetch_list(self, page=1, **kwargs): return None

    # ---------- 工具 ----------
    @staticmethod
    def _parse_date(s):
        """webdate '2024-06-18 08:57:00' → '2024-06-18'."""
        if not s: return None
        try:
            return s[:10] if len(s) >= 10 else s
        except:
            return None

    @staticmethod
    def _extract_project_number(title, content):
        """从标题或正文抽项目编号 (类似 2026-JTRUC-F4015 / SC-2024-001 / XJ-ZFCG-2026-015)."""
        # 模式 1: 标题里的括号编号
        m = re.search(r'[（(]([A-Z0-9\-]{4,20})[)）]', title or "")
        if m: return m.group(1)
        # 模式 2: 正文里的项目编号
        if content:
            m = re.search(r'项目编号[：:]\s*([A-Z0-9\-]{4,20})', content)
            if m: return m.group(1)
            m = re.search(r'(SC|Sichuan|四川)[-\s]*(招标|采购|工程)[-\s]*(\d{4})[-\s]*(\d+)', content)
            if m: return f"{m.group(1)}-{m.group(3)}-{m.group(4)}"
        return ""

    @staticmethod
    def _extract_buyer(content):
        """从正文抽采购人/招标人."""
        if not content: return ""
        # 采购人(甲方): XXX
        m = re.search(r'采购人[（(]甲方[)）][：:]\s*([^\n，,。;；]{4,30})', content)
        if m: return m.group(1).strip()
        m = re.search(r'招标人[（(]甲方[)）][：:]\s*([^\n，,。;；]{4,30})', content)
        if m: return m.group(1).strip()
        m = re.search(r'采购人[：:]\s*([^\n，,。;；]{4,30})', content)
        if m: return m.group(1).strip()
        m = re.search(r'招标人[：:]\s*([^\n，,。;；]{4,30})', content)
        if m: return m.group(1).strip()
        # 合同甲方
        m = re.search(r'甲方[：:]\s*([^\n，,。;；]{4,30})', content)
        if m: return m.group(1).strip()
        return ""

    def _post_es(self, pn=0, sdt="", edt="", catnums=None):
        """POST 调四川 ES 搜索 API, 返回 (records, totalcount).
        
        ⚠️ typepage/sort 参数被服务器忽略, 但 sdt/edt 日期范围**生效**!
        必须传 sdt/edt 才能拿到最新公告, 否则返回 2024 年老合同数据.
        catnums: 传 categorynum 列表时按分类过滤 (招标计划专项采集用)
        """
        url = SC_BASE + SC_ES_API
        body = {
            "token": "",
            "pn": pn,
            "rn": PAGE_SIZE,
            "sdt": sdt,
            "edt": edt,
            "wd": "",
            "inc_wd": "",
            "exc_wd": "",
            "fields": "",
            "cnum": "",
            "sort": '{"ordernum":"","infodatepx":""}',  # 被忽略, 保留原样
            "ssort": "",
            "clue": False,
            "medium": "",
            "searchfrom": "",
            "time": "",
            "strut": "",
            "timeq": "",
            "timetype": "",
            "cate": "",
            "typepage": "",     # 服务器忽略, 随便传
            "upurl": "",
            "area": "",
            "industrial": "",
            "purpose": "",
            "apply": "",
            "agent": "",
            "buyer": "",
            "invest": "",
            "lng": "",
            "lat": "",
            "approve": "",
            "code": "",
            "brand": "",
            "model": "",
            "unit": "",
            "num": "",
            "price": "",
            "totals": "",
            "clauses": "",
            "prefer": "",
            "guarantee": "",
            "pay": "",
            "delivery": "",
            "indate": "",
            "pick": "",
            "min": "",
            "max": "",
            "total": "",
            "start": "",
            "end": "",
            "amount": "",
            "key": "",
            "duty": "",
            "order": "",
            "other": "",
            "linkman": "",
            "phone": "",
            "email": "",
            "fax": "",
            "post": "",
            "org": "",
            "address": "",
            "rule": "",
            "scope": "",
            "standard": "",
            "qual": "",
            "pays": "",
            "safe": "",
            "report": "",
            "channel": "",
            "note": "",
            "file": "",
            "files": "",
            "summary": "",
        }
        if catnums:
            body["unionCondition"] = [{
                "fieldName": "categorynum",
                "equal": None,
                "equalList": list(catnums),
                "notEqual": None,
                "notEqualList": None,
            }]
        text = self.request(url, method="POST", json=body, verify=False)
        if not text:
            return None, 0
        try:
            j = json.loads(text)
            result = j.get("result", {})
            records = result.get("records", []) or []
            total = result.get("totalcount", 0) or 0
            return records, int(total)
        except json.JSONDecodeError:
            return None, 0

    @staticmethod
    def _category_label(categorynum):
        """从 categorynum 前缀动态映射分类标签 (比硬编码 typepage 准确)."""
        if not categorynum: return "其他"
        # 招标计划等特殊子分类优先 (002001009 -> 招标预告)
        if categorynum in SUBCATEGORY_BID_TYPE:
            return SUBCATEGORY_BID_TYPE[categorynum]
        prefix = categorynum[:6]   # 002002006 → 002002
        return CATEGORY_MAP.get(prefix, f"其他({prefix})")

    # ---------- 主流程 ----------
    def run(self, max_pages=None, start_date=None, **kwargs):
        if max_pages is None: max_pages = 30
        if max_pages > 100: max_pages = 100

        # 计算日期范围: 默认最近 14 天 (ES API 必须传 sdt/edt 才能拿到最新数据!)
        if start_date:
            sdt = f"{start_date} 00:00:00"
        else:
            sdt = (datetime.now() - timedelta(days=14)).strftime("%Y-%m-%d 00:00:00")
        edt = datetime.now().strftime("%Y-%m-%d 23:59:59")

        saved_total = 0
        cat_counts = {}   # 各分类计数 (动态)
        logger.info(f"[{self.name}] 开始采集, max_pages={max_pages}, 代理={'启用' if self._use_proxy else '未启用'}")
        logger.info(f"[{self.name}] 🔍 日期范围: {sdt[:10]} ~ {edt[:10]} (ES API 必须传 sdt/edt)")

        seen = set()
        # 两轮: 主信息流 + 招标计划专项 (002001009 在主 feed 中占比仅 ~1%, 必须单独按分类翻页)
        for catnums in (None, PLAN_CATEGORYNUMS):
            pn = 0
            first_total = None
            if catnums:
                logger.info(f"[{self.name}] 🔍 招标计划专项采集, 分类={catnums}")

            while pn < max_pages:
                records, total = self._post_es(pn, sdt=sdt, edt=edt, catnums=catnums)
                if records is None:
                    logger.warning(f"[{self.name}] pn={pn} API 无响应, 结束")
                    break

                if first_total is None:
                    first_total = total
                    logger.info(f"[{self.name}] ES totalcount={total}, 翻 {max_pages} 页 = {max_pages * PAGE_SIZE} 条")

                if not records:
                    logger.info(f"[{self.name}] pn={pn} 返回空, 结束")
                    break

                for it in records:
                    title = (it.get("title") or it.get("titlenew") or "").strip()
                    if not title:
                        continue

                    linkurl = it.get("linkurl") or ""
                    if linkurl:
                        url = SC_BASE + linkurl
                    else:
                        sysguid = it.get("syscollectguid") or hashlib.md5(title.encode()).hexdigest()
                        url = f"{SC_BASE}/jyxx/es-proxy/{sysguid}.html"

                    url_hash = hashlib.sha256(url.encode()).hexdigest()
                    if url_hash in seen: continue
                    seen.add(url_hash)

                    # content — ES API 直接给完整正文!
                    content = it.get("content") or ""
                    if content and ('<' in content and '>' in content):
                        content = re.sub(r'<[^>]+>', '\n', content)
                        content = re.sub(r'&nbsp;', ' ', content)
                        content = re.sub(r'\n\s*\n', '\n', content).strip()

                    publish_date = self._parse_date(it.get("webdate") or "")
                    categorynum = it.get("categorynum") or ""
                    bid_type = self._category_label(categorynum)

                    project_number = self._extract_project_number(title, content)
                    buyer = self._extract_buyer(content)

                    bid_data = {
                        "source": self.source,
                        "title": title,
                        "url": url,
                        "province": "四川",
                        "city": "",
                        "project_number": project_number,
                        "publish_date": publish_date,
                        "buyer": buyer,
                        "content": content[:50000],
                        "bid_type": bid_type,
                    }

                    try:
                        n = self.save_bid(bid_data)
                        if n > 0:
                            saved_total += 1
                            cat_counts[bid_type] = cat_counts.get(bid_type, 0) + 1
                            logger.debug(f"[{self.name}] ✓ [{bid_type}] {title[:45]}")
                    except Exception as e:
                        logger.error(f"[{self.name}] 入库异常: {e}")

                if len(records) < PAGE_SIZE:
                    logger.info(f"[{self.name}] 翻完了 (本页 {len(records)} < {PAGE_SIZE})")
                    break

                pn += 1
                time.sleep(0.5)

        # 汇总各分类
        cat_summary = ", ".join(f"{k}:{v}" for k, v in sorted(cat_counts.items()))
        logger.info(f"[{self.name}] 采集完成, 共保存 {saved_total} 条 (分类: {cat_summary})")
        return saved_total


if __name__ == "__main__":
    spider = SichuanSpider()
    print(f"Sichuan run (max_pages=1):")
    spider.run(max_pages=1)
