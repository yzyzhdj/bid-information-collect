"""四川省公共资源交易信息网 ggzyjy.sc.gov.cn 采集器

技术档案 (实测 2026-12-13):
  - ES 全文搜索 API:
    POST https://ggzyjy.sc.gov.cn/inteligentsearch/rest/esinteligentsearch/getFullTextDataNew
    body: {"token":"","pn":0,"rn":20,"sdt":"","edt":"","wd":"","sort":"{\"ordernum\":\"\",\"infodatepx\":\"\"}","typepage":"002001"}
    
  - 返回结构:
    {"result":{"totalcount":3537220, "categorys":[...], "records":[
      {
        "title": "办案服务中心食材供应商合同",
        "titlenew": "...",
        "linkurl": "/jyxx/002002/002002006/20260611/xxx.html",
        "webdate": "2024-06-18 08:57:00",
        "content": "一、合同编号...（完整正文 500-2000 字！）",
        "categorynum": "002002006",
        "syscollectguid": "uuid",
        "syscategory": "001",
        ...
      }
    ]}}
  
  - 反爬: 极弱, POST 空 token+body 直接返回 JSON, 无频控
  - 总量: totalcount=350 万条 (全部分类), 巨大数据源!
  - typepage 分类: 002001=工程建设, 002002=政府采购, 002003=土地, 002004=产权
                  002005=医疗, 002006=交通
  - content 字段直接带完整正文 — **不需要进详情页**!
  - 详情页: /jyxx/{categorynum[:6]}/{categorynum}/{YYYYMMDD}/{syscollectguid}.html
  - 列表页 SSR 为空壳模板, 数据全部来自 ES AJAX

  - 代理池: 走基类 self.request() 自动带
"""
import re, time, json, hashlib
from .base import BaseSpider, logger

SC_BASE = "https://ggzyjy.sc.gov.cn"
SC_ES_API = "/inteligentsearch/rest/esinteligentsearch/getFullTextDataNew"

# typepage 分类 (和 categorynum 前缀对应)
TYPEPAGES = [
    {"typepage": "002001", "label": "工程建设", "prefix": "002001"},
    {"typepage": "002002", "label": "政府采购", "prefix": "002002"},
    {"typepage": "002003", "label": "土地使用权", "prefix": "002003"},
    {"typepage": "002004", "label": "产权交易", "prefix": "002004"},
    {"typepage": "002005", "label": "医疗采购", "prefix": "002005"},
    {"typepage": "002006", "label": "交通工程", "prefix": "002006"},
]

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

    def _post_es(self, typepage, pn=0):
        """POST 调四川 ES 搜索 API, 返回 records 列表 或 None."""
        url = SC_BASE + SC_ES_API
        body = {
            "token": "",
            "pn": pn,           # 从 0 开始!
            "rn": PAGE_SIZE,
            "sdt": "",          # 开始日期
            "edt": "",          # 结束日期
            "wd": "",           # 关键词
            "inc_wd": "",
            "exc_wd": "",
            "fields": "",
            "cnum": "",
            "sort": '{"ordernum":"","infodatepx":""}',
            "ssort": "",
            "clue": False,
            "medium": "",
            "searchfrom": "",
            "time": "",
            "strut": "",
            "timeq": "",
            "timetype": "",
            "cate": "",
            "typepage": typepage,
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

    # ---------- 主流程 ----------
    def run(self, max_pages=None, start_date=None, **kwargs):
        if max_pages is None: max_pages = 30
        if max_pages > 100: max_pages = 100

        saved_total = 0
        logger.info(f"[{self.name}] 开始采集, max_pages={max_pages}, 代理={'启用' if self._use_proxy else '未启用'}")

        seen = set()

        for tp in TYPEPAGES:
            typepage = tp["typepage"]
            label = tp["label"]
            logger.info(f"[{self.name}] 📂 分类: {label} (typepage={typepage})")

            pn = 0       # ES API 从 0 开始
            cat_saved = 0
            first_total = None

            while pn < max_pages:
                records, total = self._post_es(typepage, pn)
                if records is None:
                    logger.warning(f"[{self.name}] {label} pn={pn} API 无响应, 跳过此分类")
                    break

                if first_total is None:
                    first_total = total
                    logger.info(f"[{self.name}] {label} totalcount={total}, 预计 {min(total // PAGE_SIZE + 1, max_pages)} 页")

                if not records:
                    logger.info(f"[{self.name}] {label} pn={pn} 返回空, 结束此分类")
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
                    # content 里可能有 HTML 标签, 清理一下
                    if content and ('<' in content and '>' in content):
                        content = re.sub(r'<[^>]+>', '\n', content)
                        content = re.sub(r'&nbsp;', ' ', content)
                        content = re.sub(r'\n\s*\n', '\n', content).strip()

                    # 日期
                    publish_date = self._parse_date(it.get("webdate") or "")

                    # 分类号 → bid_type 映射
                    categorynum = it.get("categorynum") or ""
                    cat_label = label  # 默认用 typepage 对应的 label

                    # 项目编号
                    project_number = self._extract_project_number(title, content)

                    # 采购人
                    buyer = self._extract_buyer(content)

                    bid_data = {
                        "source": self.source,
                        "title": title,
                        "url": url,
                        "province": "四川",
                        "city": "",     # ES API 没给城市, content 里可能有
                        "project_number": project_number,
                        "publish_date": publish_date,
                        "buyer": buyer,
                        "content": content[:50000],
                        "bid_type": cat_label,
                    }

                    try:
                        n = self.save_bid(bid_data)
                        if n > 0:
                            saved_total += 1
                            cat_saved += 1
                            logger.debug(f"[{self.name}] ✓ [{label}] {title[:45]}")
                    except Exception as e:
                        logger.error(f"[{self.name}] 入库异常: {e}")

                # 本页条数 < PAGE_SIZE → 翻完
                if len(records) < PAGE_SIZE:
                    logger.info(f"[{self.name}] {label} 翻完了 (本页 {len(records)} < {PAGE_SIZE})")
                    break

                pn += 1
                time.sleep(0.6)

            logger.info(f"[{self.name}] {label} 分类完成, 新增 {cat_saved} 条")

        logger.info(f"[{self.name}] 采集完成, 共保存 {saved_total} 条")
        return saved_total


if __name__ == "__main__":
    spider = SichuanSpider()
    print(f"Sichuan run (max_pages=1):")
    spider.run(max_pages=1)
