"""湖北省公共资源交易 hbggzyfwpt.cn 采集器

技术档案 (实测):
  - 工程建设招标公告: POST /jyxxAjax/jsgcZbggNew
    → {"pages": N, "data": [{bulletinName, tenderProjectName, tenderProjectCode,
       bulletinIssueTime, bulletinEndTime, regionCode, industriesTypeCode,
       bulletinContent(HTML!), tenderBulletinGuid}]}
  - 工程建设项目列表: POST /jyxxAjax/jsgcXmxxNew3
    → {"pages": N, "data": [{guid, bidsectionname, tenderprojectcode,
       bidplancontent(HTML!), ...}]}
  - 招标计划列表: POST /jyxxAjax/jsgcXmbaListNew
    → {"pages": N, "data": [{projectType, realFinishDate, projectName, projectGuid}]}
  
  - 反爬: 极弱, POST 空参+分页参数直接返回 JSON, 无频控
  - 详情链接: /jyxx/jsgcXmxxDetail?guid={guid}&isOther=false
  - 代理池: 走基类 self.request() 自动带
"""
import re, time, json, hashlib
from .base import BaseSpider, logger

HB_BASE = "https://www.hbggzyfwpt.cn"

# API 端点列表 (都返回 {"pages": int, "data": [...]})
# POST 参数统一: currentPage=N&pageSize=20
APIS = [
    {
        "url": "/jyxxAjax/jsgcZbggNew",
        "label": "招标公告",
        "field_map": {
            "title": "bulletinName",
            "project_name": "tenderProjectName",
            "project_number": "tenderProjectCode",
            "publish_date": "bulletinIssueTime",   # "20261213113017"
            "content_html": "bulletinContent",
            "item_guid": "tenderBulletinGuid",
        },
    },
    {
        "url": "/jyxxAjax/jsgcXmxxNew3",
        "label": "工程建设项目",
        "field_map": {
            "title": None,  # 需要从 bidplancontent HTML 里抽标题
            "project_name": None,
            "content_html": "bidplancontent",
            "item_guid": "guid",
        },
    },
    {
        "url": "/jyxxAjax/jsgcXmbaListNew",
        "label": "招标计划",
        "field_map": {
            "title": "projectName",
            "content_html": None,  # 这个列表不带正文, 跳过
            "item_guid": "projectGuid",
        },
    },
]


class HubeiSpider(BaseSpider):
    """湖北省公共资源电子交易服务系统."""

    name = "湖北公共资源交易"
    source = "湖北省公共资源交易"
    source_url = "https://www.hbggzyfwpt.cn/"

    def __init__(self):
        super().__init__("湖北公共资源交易")
        self.source = "湖北省公共资源交易"
        self.source_url = "https://www.hbggzyfwpt.cn/"
        self.page_size = 20

    # ---------- 抽象方法 ----------
    def parse_list(self, html_or_dict): return []
    def parse_detail(self, html, url): return {}
    def fetch_detail(self, url): return {}
    def fetch_list(self, page=1, **kwargs): return None

    # ---------- 工具 ----------
    @staticmethod
    def _clean_html(html):
        if not html: return ""
        text = re.sub(r'<[^>]+>', '\n', html)
        text = re.sub(r'&nbsp;', ' ', text)
        text = re.sub(r'&#\d+;', '', text)
        text = re.sub(r'\n\s*\n', '\n', text)
        return text.strip()

    @staticmethod
    def _parse_date(s):
        """湖北时间格式 '20261213113017' → '2026-12-13'."""
        if not s or len(s) < 8: return None
        try:
            return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
        except:
            return None

    @staticmethod
    def _region_name(code):
        """regionCode '420000' → 湖北."""
        if not code: return "湖北"
        # 42xxxx 都是湖北
        if code.startswith("42"):
            return "湖北"
        return code

    def _post_api(self, api_url, page=1):
        """POST 调湖北的 AJAX API, 返回 JSON dict 或 None."""
        url = HB_BASE + api_url
        data = f"currentPage={page}&pageSize={self.page_size}"
        headers = {
            "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
            "Referer": HB_BASE + "/jyxx/jsgcXmxx?businessTypeValue=2",
            "X-Requested-With": "XMLHttpRequest",
        }
        text = self.request(url, method="POST", data=data, headers=headers)
        if not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None

    # ---------- 主流程 ----------
    def run(self, max_pages=None, start_date=None, **kwargs):
        if max_pages is None: max_pages = 15
        if max_pages > 50: max_pages = 50

        saved_total = 0
        logger.info(f"[{self.name}] 开始采集, max_pages={max_pages}, 代理={'启用' if self._use_proxy else '未启用'}")

        seen = set()

        for api in APIS:
            label = api["label"]
            url_path = api["url"]
            fm = api["field_map"]

            logger.info(f"[{self.name}] 📂 分类: {label} ({url_path})")
            page = 1
            cat_saved = 0

            while page <= max_pages:
                j = self._post_api(url_path, page)
                if not j:
                    logger.warning(f"[{self.name}] {label} page={page} API 无响应, 跳过此分类")
                    break

                items = j.get("data") or []
                total_pages = j.get("pages", 1)
                if page == 1:
                    logger.info(f"[{self.name}] {label} 共 {total_pages} 页")

                if not items:
                    logger.info(f"[{self.name}] {label} 本页空, 结束此分类")
                    break

                for it in items:
                    # 标题
                    title = ""
                    guid = it.get(fm["item_guid"]) or ""
                    if fm["title"] and fm["title"] in it:
                        title = (it.get(fm["title"]) or "").strip()
                    elif fm["project_name"] and fm["project_name"] in it:
                        title = (it.get(fm["project_name"]) or "").strip()

                    # 特殊处理 jsgcXmxxNew3: 标题在 HTML 里
                    if not title and url_path == "/jyxxAjax/jsgcXmxxNew3":
                        html_content = it.get("bidplancontent", "")
                        # 从 HTML 里抽第一个 <span> 或 <p> 里的文字
                        m = re.search(r'<span[^>]*>([^<]{5,100})</span>', html_content)
                        if m: title = m.group(1).strip()

                    if not title:
                        continue

                    # URL (用 guid 构造)
                    if guid:
                        url = f"{HB_BASE}/jyxx/jsgcXmxxDetail?guid={guid}&isOther=false"
                    else:
                        url = f"{HB_BASE}/jyxx/jsgcXmxxDetail?title={title[:30]}"

                    url_hash = hashlib.sha256(url.encode()).hexdigest()
                    if url_hash in seen: continue
                    seen.add(url_hash)

                    # 正文
                    content = ""
                    if fm.get("content_html") and fm["content_html"] in it:
                        content = self._clean_html(it.get(fm["content_html"]) or "")

                    # 其他字段
                    # jsgcZbggNew 有 bulletinIssueTime "20261213113017"
                    publish_date = self._parse_date(it.get(fm.get("publish_date", "publish_date"), "")) if fm.get("publish_date") else None
                    # jsgcXmbaListNew 有 realFinishDate "2026-12-13" 格式不同
                    if not publish_date:
                        publish_date = it.get("realFinishDate") or None

                    # region
                    region_code = it.get("regionCode") or ""
                    province = self._region_name(region_code)

                    # project_number
                    project_number = it.get("tenderProjectCode") or it.get("tenderprojectcode") or ""

                    bid_data = {
                        "source": self.source,
                        "title": title,
                        "url": url,
                        "province": province,
                        "project_number": project_number,
                        "publish_date": publish_date,
                        "content": content[:50000],
                        "bid_type": label,  # 分类标签
                        # 从 jsgcZbggNew 还能拿到
                        "deadline": self._parse_date(it.get("bulletinEndTime", "")),
                    }

                    try:
                        n = self.save_bid(bid_data)
                        if n > 0:
                            saved_total += 1
                            cat_saved += 1
                            logger.debug(f"[{self.name}] ✓ [{label}] {title[:40]}")
                    except Exception as e:
                        logger.error(f"[{self.name}] 入库异常: {e}")

                # 如果本页返回量 < pageSize, 翻完了
                if len(items) < self.page_size:
                    logger.info(f"[{self.name}] {label} 翻完了 (本页 {len(items)} < {self.page_size})")
                    break
                # 如果到了服务端声明的最后一页
                if page >= total_pages:
                    break

                page += 1
                time.sleep(0.8)

            logger.info(f"[{self.name}] {label} 分类完成, 新增 {cat_saved} 条")

        logger.info(f"[{self.name}] 采集完成, 共保存 {saved_total} 条")
        return saved_total


if __name__ == "__main__":
    spider = HubeiSpider()
    print(f"HAS PLAP IN TASKS (验证): ", end="")
    from bid_collector.web.task_manager import SpiderTaskManager
    tm = SpiderTaskManager()
    print('plap' in tm._tasks)
    print(f"Hubei run result: {spider.run(max_pages=1)} saved")
