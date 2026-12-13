"""福建省公共资源交易电子公共服务平台采集器 (https://ggzyfw.fj.gov.cn/).

技术特点:
1. 列表 API: POST /FwPortalApi/Trade/TradeInfo
   - body: {pageNo, pageSize, total, AREACODE, M_PROJECT_TYPE, KIND, GGTYPE, PROTYPE, timeType, BeginTime, EndTime, createTime, ts}
   - KIND: GCJS=工程建设, ZFCG=政府采购
   - GGTYPE: 1=招标公告, 2=变更公告, 3=中标候选人公示, 4=中标结果公告, 5=资格预审公告
   - GGTYPE=1 默认
2. 详情 API: POST /FwPortalApi/Trade/TradeInfoDetail
   - body: {cid, type, name, ts}  (cid 是 M_ID, 不是 id)
3. 正文 API: POST /FwPortalApi/Trade/TradeInfoContent
   - body: {type:1, m_id, ts}
4. 响应 AES-128-CBC-Pkcs7 加密, base64 编码
   - key = "EB444973714E4A40876CE66BE45D5930" (utf-8)
   - iv  = "B5A8904209931867" (utf-8)
5. 签名 portal-sign (请求头): MD5( salt + sorted_concat( params ) )
   - salt = "B3978D054A72A7002063637CCDF6B2E5"
   - sorted_concat: 按 key (大写后) 排序, 然后 key+value 拼接, object/array 用 JSON.stringify
   - 返回小写 hex
"""
import re
import json
import time
import hashlib
import base64
import requests
from datetime import datetime
from urllib.parse import quote, unquote
from bs4 import BeautifulSoup
from loguru import logger
from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad
from bid_collector.spiders.base import (
    BaseSpider,
    clean_content,
    classify_industry,
    _extract_project_number_from_title,
)
from bid_collector.config import REQUEST_DELAY


# ============================================================
# 福建平台加密/签名配置 (从 JS 源码逆向获取, 详见 _fj_sign_test.py)
# ============================================================
FJ_SALT = "B3978D054A72A7002063637CCDF6B2E5"
FJ_AES_KEY = "EB444973714E4A40876CE66BE45D5930"
FJ_AES_IV = "B5A8904209931867"
FJ_BASE_URL = "https://ggzyfw.fj.gov.cn"

# KIND (交易大类) 映射
# 注意: category 必须是 4 个标准值之一 (工程类/服务类/货物类/其他).
# ZFCG (政府采购) 内容杂 (工程/服务/货物均有), 不能预设为具体值, 应交给 AI 分类器
# (基类 base.py: 仅当 category 标准化后仍为"其他"时, 才调用 classify_bid_category 细化)
KIND_CATEGORY = {
    "GCJS": "工程类",  # 工程建设 → 固定工程类
    "ZFCG": "其他",    # 政府采购 → 内容多样, 走 AI 分类 (避免被误判为"货物类")
}

# KIND → bid_phase 默认值
KIND_PHASE = {
    "GCJS": "招标",  # 默认为招标阶段, 详细阶段由 GGTYPE 决定
    "ZFCG": "招标",
}

# GGTYPE (公告小类) → bid_type
GGTYPE_BID_TYPE = {
    "1": "招标公告",      # 招标公告
    "2": "信息变更",      # 变更/更正公告
    "3": "候选人公示",    # 中标候选人公示
    "4": "中标通知",      # 中标结果公告
    "5": "意见征集",      # 资格预审公告
}

# GGTYPE → bid_phase
GGTYPE_PHASE = {
    "1": "招标",   # 招标公告/资格预审 → 招标
    "2": "招标",   # 变更公告 → 招标阶段
    "3": "中标",   # 候选人公示 → 中标阶段
    "4": "中标",   # 中标结果 → 中标阶段
    "5": "招标",   # 资格预审 → 招标阶段
}

# PROTYPE (业务子类) 字典 (按需补充, 列表 API 返回 PROTYPE 字段, 部分有 PROTYPE_TEXT)
# 这里只列常见子类, 后续按 PROTYPE_TEXT 文本匹配


def get_portal_sign(params: dict) -> str:
    """计算 portal-sign 签名.

    步骤:
    1. 删除空值字段 ("" 和 None)
    2. 按 key (大写后) 排序
    3. 拼接: key1 + value1 + key2 + value2 + ...
       (object/array 用 JSON.stringify)
    4. 加 salt 前缀
    5. MD5 哈希, 转小写
    """
    t = {k: v for k, v in params.items() if v != "" and v is not None}
    sorted_keys = sorted(t.keys(), key=lambda x: x.upper())
    n = ""
    for k in sorted_keys:
        v = t[k]
        if isinstance(v, (dict, list)):
            n += k + json.dumps(v, ensure_ascii=False, separators=(",", ":"))
        else:
            n += k + str(v)
    full = FJ_SALT + n
    return hashlib.md5(full.encode("utf-8")).hexdigest().lower()


def aes_decrypt(b64_ciphertext: str) -> str:
    """AES-128-CBC-Pkcs7 解密 (与 JS b() 函数一致)."""
    cipher = AES.new(FJ_AES_KEY.encode("utf-8"), AES.MODE_CBC, FJ_AES_IV.encode("utf-8"))
    encrypted = base64.b64decode(b64_ciphertext)
    decrypted = unpad(cipher.decrypt(encrypted), AES.block_size)
    return decrypted.decode("utf-8")


def call_fj_api(path: str, body: dict, session: requests.Session, max_retry: int = 3) -> dict:
    """调用福建平台 API (自动签名 + AES 解密)."""
    last_err = None
    for attempt in range(max_retry):
        body = {**body, "ts": int(time.time() * 1000)}
        sign = get_portal_sign(body)
        headers = {
            "Content-Type": "application/json;charset=UTF-8",
            "Origin": FJ_BASE_URL,
            "Referer": FJ_BASE_URL + "/business/list/",
            "portal-sign": sign,
        }
        try:
            r = session.post(FJ_BASE_URL + path, json=body, headers=headers, timeout=15)
            r.raise_for_status()
            resp = r.json()
            if resp.get("Success") and "Data" in resp and resp["Data"]:
                return json.loads(aes_decrypt(resp["Data"]))
            elif resp.get("Success") and not resp.get("Data"):
                # 解密后是空 (例如没数据)
                return {}
            else:
                logger.warning(f"[Fujian] API 失败: State={resp.get('State')}, Msg={resp.get('Msg', '')[:200]}")
                last_err = resp.get("Msg", "unknown")
        except Exception as e:
            last_err = str(e)[:200]
            logger.warning(f"[Fujian] API 异常 (第{attempt+1}次): {last_err}")
        time.sleep(REQUEST_DELAY * (attempt + 1))
    logger.error(f"[Fujian] API 最终失败: {path} body={body} err={last_err}")
    return {}


class FujianSpider(BaseSpider):
    """福建省公共资源交易电子公共服务平台采集器."""

    SOURCE = "福建省公共资源交易电子公共服务平台"
    BASE_URL = FJ_BASE_URL

    # 列表 API 默认参数
    # 注意: 原先这里硬编码了 BeginTime/EndTime (2026-01-04 ~ 2026-07-04),
    # 每次 run() 都用这个过期范围去查 API, 永远返回老数据.
    # 改成由 fetch_list() 里动态计算最近 180 天, timeType 留空让 API
    # 忽略默认值, 只尊重我们显式传的 BeginTime/EndTime.
    DEFAULT_BODY = {
        "pageNo": 1,
        "pageSize": 20,
        "total": 0,
        "AREACODE": "",
        "M_PROJECT_TYPE": "",
        "KIND": "GCJS",
        "GGTYPE": "1",  # 默认招标公告
        "PROTYPE": "",
        "timeType": "",
        "BeginTime": "",
        "EndTime": "",
        "createTime": "",
    }

    def __init__(self):
        super().__init__(self.SOURCE)
        self._session = None

    def _get_session(self) -> requests.Session:
        if self._session is None:
            self._session = requests.Session()
            self._session.headers.update({
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                              "AppleWebKit/537.36 (KHTML, like Gecko) "
                              "Chrome/120.0.0.0 Safari/537.36",
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            })
        return self._session

    # ------------------------------------------------------------------
    # 4 个抽象方法实现
    # ------------------------------------------------------------------

    def run(self, max_pages=1, start_date=None, kinds=None, ggtypes=None, **kwargs):
        """统一采集入口 - 按 KIND×GGTYPE 组合遍历.

        默认采集范围 (方案B):
        - KIND: GCJS (工程建设), ZFCG (政府采购)  2 个大类
        - GGTYPE: 1 招标公告, 2 变更公告, 3 中标候选人公示, 4 中标结果公告, 5 资格预审公告  5 个子类
        合计 2 × 5 = 10 个组合, 每个组合最多 max_pages 页.

        Args:
            max_pages: 每个组合最多采集页数
            start_date: 起始日期 ('YYYY-MM-DD' 或 datetime.date), 早于此日期的公告跳过
            kinds: KIND 列表, 默认 ["GCJS", "ZFCG"]
            ggtypes: GGTYPE 列表, 默认 ["1", "2", "3", "4", "5"]
        """
        from datetime import date as _date, datetime as _dt
        cutoff_date = None
        if start_date:
            if isinstance(start_date, _date):
                cutoff_date = start_date
            else:
                try:
                    cutoff_date = _dt.strptime(str(start_date)[:10], "%Y-%m-%d").date()
                except (ValueError, TypeError):
                    logger.warning(f"[{self.name}] start_date 格式无效: {start_date!r}, 忽略")
                    cutoff_date = None
        cutoff_str = cutoff_date.isoformat() if cutoff_date else "-"

        if kinds is None:
            kinds = ["GCJS", "ZFCG"]
        if ggtypes is None:
            ggtypes = ["1", "2", "3", "4", "5"]

        kind_name_map = {"GCJS": "工程建设", "ZFCG": "政府采购"}
        ggtype_name_map = {
            "1": "招标公告", "2": "变更公告", "3": "中标候选人公示",
            "4": "中标结果公告", "5": "资格预审公告",
        }

        logger.info(
            f"[{self.name}] 开始采集, 起始日期: {cutoff_str}, "
            f"大类={kinds}, 子类={ggtypes}, 每组合最大页数={max_pages}"
        )
        total_saved = 0
        for kind in kinds:
            for ggtype in ggtypes:
                if self._should_stop():
                    logger.info(f"[{self.name}] 收到停止信号, 中断采集")
                    return total_saved
                kind_label = kind_name_map.get(kind, kind)
                gg_label = ggtype_name_map.get(ggtype, ggtype)
                logger.info(f"[{self.name}] === [{kind_label}/{gg_label}] 开始采集 ===")

                # 透传其他 kwargs (排除 kind/ggtype, 这两个单独传)
                inner_kwargs = {k: v for k, v in kwargs.items() if k not in ("kind", "ggtype")}

                saved = self._run_one_combo(
                    max_pages=max_pages,
                    cutoff_date=cutoff_date,
                    cutoff_str=cutoff_str,
                    kind=kind,
                    ggtype=ggtype,
                    **inner_kwargs,
                )
                total_saved += saved
                logger.info(
                    f"[{self.name}] [{kind_label}/{gg_label}] 完成, 本组合保存 {saved} 条"
                )

        logger.info(f"[{self.name}] 采集完成, 共保存 {total_saved} 条")
        return total_saved

    def _run_one_combo(self, max_pages, cutoff_date, cutoff_str, kind, ggtype, **kwargs):
        """采集单个 KIND×GGTYPE 组合. 返回该组合保存条数."""
        from datetime import datetime as _dt2
        total_saved = 0
        for page in range(1, max_pages + 1):
            if self._should_stop():
                break
            logger.info(f"[{self.name}] 第 {page} 页...")
            html = self.fetch_list(
                page=page,
                start_date=cutoff_date,
                kind=kind,
                ggtype=ggtype,
                **kwargs,
            )
            if not html:
                logger.warning(f"[{self.name}] 第 {page} 页获取失败, 跳过")
                continue

            items = self.parse_list(html)
            if isinstance(items, dict) and items.get("__rate_limited__"):
                logger.warning(f"[{self.name}] 第 {page} 页被限流, 跳过本组合剩余页")
                break
            if not items:
                logger.info(f"[{self.name}] 第 {page} 页无数据, 停止该组合")
                break

            # 日期 post-filter (兜底)
            if cutoff_date:
                filtered = self._filter_by_date(items, cutoff_date)
                dropped = len(items) - len(filtered)
                if dropped:
                    logger.info(f"[{self.name}] 第 {page} 页日期过滤: 丢弃 {dropped} 条 (< {cutoff_str})")
                items = filtered
                if not items:
                    # 整页都早于 cutoff_date → 后续页大概率也早, 提前结束该组合
                    logger.info(f"[{self.name}] 第 {page} 页已全部早于 {cutoff_str}, 停止该组合")
                    break

            for item in items:
                if self._should_stop():
                    break

                item_title = item.get("title", "")
                if "国土成交" in item_title:
                    logger.info(f"[{self.name}] 跳过国土成交类型: {item_title[:30]}")
                    continue
                skip, reason = self._should_skip_item(item)
                if skip:
                    logger.info(f"[{self.name}] 过滤跳过: {reason}")
                    continue
                try:
                    detail_html = self.fetch_detail(item["url"])
                    if detail_html:
                        detail = self.parse_detail(detail_html, item["url"])
                        # 详情阶段补齐 kind/ggtype (parse_detail 已从 url 解析, 但保险起见显式覆盖)
                        detail["kind"] = kind
                        detail["ggtype"] = ggtype
                        # publish_date 兜底: 详情 API 可能无 BEGIN_DATE, 回退到列表 API 的 publish_date
                        if not detail.get("publish_date") and item.get("publish_date"):
                            detail["publish_date"] = item["publish_date"]
                            logger.debug(
                                f"[{self.name}] publish_date 兜底=列表API: {item['publish_date']!r} "
                                f"(项目: {item.get('title', '')[:30]})"
                            )
                        records = detail.get("_records", [])
                        if not records:
                            detail_content = detail.get("content", "")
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
                                rec_text = merged.get("content", "") or merged.get("description", "")
                                skip3, reason3 = self._should_skip_item(merged, detail_text=rec_text)
                                if skip3:
                                    logger.info(f"[{self.name}] 过滤跳过: {reason3}")
                                    continue
                                if self.save_bid(merged):
                                    total_saved += 1
                    time.sleep(REQUEST_DELAY)
                except Exception as e:
                    logger.error(
                        f"[{self.name}] 处理失败: {item.get('title', '')[:30]}, 错误: {e}"
                    )

            time.sleep(REQUEST_DELAY)
        return total_saved

    def fetch_list(self, page=1, **kwargs):
        """返回 list JSON 字符串 (伪装 HTML 接口约定, 实际是 JSON).

        kwargs 支持: kind, ggtype, protype, days, start_date, end_date
        """
        session = self._get_session()
        body = dict(self.DEFAULT_BODY)
        body["pageNo"] = page
        body["KIND"] = kwargs.get("kind", body["KIND"])
        body["GGTYPE"] = kwargs.get("ggtype", body["GGTYPE"])
        body["PROTYPE"] = kwargs.get("protype", body["PROTYPE"])

        # 时间范围: 优先用显式传的 start_date/end_date, 否则用 days 天, 默认 180 天
        from datetime import timedelta
        end = datetime.now()
        if kwargs.get("start_date") and kwargs.get("end_date"):
            # 显式指定具体日期
            body["BeginTime"] = kwargs["start_date"]
            body["EndTime"] = kwargs["end_date"]
        else:
            days = int(kwargs.get("days", 180))
            start = end - timedelta(days=days)
            body["BeginTime"] = start.strftime("%Y-%m-%d 00:00:00")
            body["EndTime"] = end.strftime("%Y-%m-%d 23:59:59")

        # timeType 清空: 上面已经显式传了 BeginTime/EndTime,
        # API 会优先用这两个值, 设 timeType 反而可能干扰范围.
        body["timeType"] = ""

        try:
            data = call_fj_api("/FwPortalApi/Trade/TradeInfo", body, session)
            if not data:
                return ""
            return json.dumps(data, ensure_ascii=False)
        except Exception as e:
            logger.error(f"[{self.name}] fetch_list page={page} 失败: {e}")
            return ""

    def parse_list(self, html):
        """解析列表 JSON, 返回 items.

        每条 item 至少包含: url, title, source, project_number, publish_date, bid_phase, bid_type, kind, ggtype
        """
        if not html:
            return []
        try:
            data = json.loads(html)
        except Exception:
            return []
        if not data or not data.get("Table"):
            return []

        items = []
        for row in data["Table"]:
            try:
                mid = row.get("M_ID")
                if not mid:
                    continue
                kind = row.get("KIND", "GCJS")
                ggtype = row.get("GGTYPE", "1")
                title = row.get("NAME", "").strip()
                if not title:
                    continue

                # 详情 URL (用于去重 + 跳转)
                # 附带 kind + ggtype, 便于详情阶段从 url 解析
                detail_url = (
                    f"{FJ_BASE_URL}/business/detail"
                    f"?cid={mid}&type={kind}&ggtype={ggtype}&name={quote(title, safe='')}"
                )

                publish_date = row.get("TM1", "") or row.get("M_TM", "")
                if publish_date:
                    # 2026-07-03 22:30:39 → 2026-07-03
                    publish_date = re.sub(r"\s.*$", "", publish_date)

                item = {
                    "url": detail_url,
                    "title": title,
                    "source": self.SOURCE,
                    "publish_date": publish_date,
                    "bid_phase": GGTYPE_PHASE.get(ggtype, "招标"),
                    "bid_type": GGTYPE_BID_TYPE.get(ggtype, "招标公告"),
                    "kind": kind,
                    "ggtype": ggtype,
                    "category": KIND_CATEGORY.get(kind, "其他类"),
                    "city": row.get("AREANAME", ""),
                    "platform": row.get("PLATFORM_NAME", ""),
                    "m_id": mid,
                    # 列表阶段没有 project_number, 详情阶段会回填
                }

                # 行业 (industry) 自动归类
                item["industry"] = classify_industry(title)

                items.append(item)
            except Exception as e:
                logger.warning(f"[{self.name}] parse_list 单条解析失败: {e}")
                continue
        return items

    def fetch_detail(self, url):
        """返回 详情 + 正文 合并的 JSON 字符串.

        福建详情分 2 个 API:
        - TradeInfoDetail: BaseInfo (招标人/代理/项目编号/时间), Nodes
        - TradeInfoContent: Contents (HTML 正文)
        """
        session = self._get_session()
        try:
            parsed_qs = {}
            if "?" in url:
                from urllib.parse import urlparse, parse_qs
                parsed_qs = parse_qs(urlparse(url).query)
            cid = parsed_qs.get("cid", [""])[0]
            kind = parsed_qs.get("type", ["GCJS"])[0]
            name = parsed_qs.get("name", ["test"])[0]
            if not cid:
                logger.error(f"[{self.name}] fetch_detail 缺 cid: {url}")
                return ""
            # 1. 详情
            detail = call_fj_api(
                "/FwPortalApi/Trade/TradeInfoDetail",
                {"cid": cid, "type": kind, "name": name},
                session,
            )
            # 2. 正文
            content = call_fj_api(
                "/FwPortalApi/Trade/TradeInfoContent",
                {"type": 1, "m_id": cid},
                session,
            )
            # 合并
            merged = {
                "url": url,
                "BaseInfo": detail.get("BaseInfo", {}) if detail else {},
                "Nodes": detail.get("Nodes", []) if detail else [],
                "Contents": content.get("Contents", "") if content else "",
            }
            return json.dumps(merged, ensure_ascii=False)
        except Exception as e:
            logger.error(f"[{self.name}] fetch_detail 失败: {url}, {e}")
            return ""

    def parse_detail(self, html, url):
        """解析详情+正文, 返回标准 bid_info dict.

        关键差异:
        - GCJS: BaseInfo 有完整字段 (TENDER_PROJECT_NAME, TENDERER_NAME ...),
                Nodes 包含附件, Contents 是正文 HTML
        - ZFCG: BaseInfo 几乎全空, PurchaseAnnounce/DealAnnounce/Contract/Correction
                子结构 Count=0, 所有内容仅来自 Contents (正文 API)
                → 需从 url.name 和 content 兜底提取 title / project_number / buyer /
                  agent / budget / deadline 等关键字段
        """
        if not html:
            return None
        try:
            data = json.loads(html)
        except Exception:
            return None

        base = data.get("BaseInfo", {})
        nodes = data.get("Nodes", [])
        content_html = data.get("Contents", "")

        if not base and not content_html:
            return None

        # bid_phase / bid_type: 从列表 item 继承, 或从 url 解析
        from urllib.parse import urlparse, parse_qs
        qs = parse_qs(urlparse(url).query)
        kind = qs.get("type", ["GCJS"])[0]
        ggtype = qs.get("ggtype", ["1"])[0]
        url_name = qs.get("name", [""])[0]  # url 里的 name 参数 (已 url 编码)
        bid_phase = GGTYPE_PHASE.get(ggtype, "招标")
        bid_type = GGTYPE_BID_TYPE.get(ggtype, "招标公告")

        # 正文 (HTML → 纯文本)
        # 关键: 先用 clean_content 清理 HTML 树 (移除 <style>块/Word CSS class/style 属性),
        #       再 get_text 转纯文本, 避免 Word CSS 噪声污染 content
        content = ""
        if content_html:
            try:
                soup = BeautifulSoup(content_html, "lxml")
                cleaned_html = clean_content(soup)
                content = BeautifulSoup(cleaned_html, "lxml").get_text("\n", strip=True)
            except Exception:
                content = re.sub(r"<[^>]+>", "", content_html)

        # ============================================================
        # 按 KIND 分支: GCJS 从 BaseInfo 提取, ZFCG 从 content 兜底
        # ============================================================
        if kind == "ZFCG":
            return self._parse_zfcg_detail(
                base=base,
                content=content,
                content_html=content_html,
                url=url,
                url_name=url_name,
                kind=kind,
                ggtype=ggtype,
                bid_phase=bid_phase,
                bid_type=bid_type,
            )

        # ---------- GCJS 路径 (原逻辑) ----------
        # 项目编号 (用于 parent_id 关联)
        project_number = base.get("TENDER_PROJECT_CODE", "")

        # 项目名称
        title = base.get("TENDER_PROJECT_NAME", "") or base.get("NOTICE_NAME", "")

        # 招标人 (采购人) / 代理
        buyer = base.get("TENDERER_NAME", "").strip()
        agent = base.get("TENDER_AGENCY_NAME", "").strip()

        # 金额
        # CONTRACT_RECKON_PRICE 是合同估算价, 但实际单位不统一 (有的是万元, 有的是元)
        # 启发式判断: 价格 > 1000000 (100万) 时极可能是元, 否则按万元处理
        price = base.get("CONTRACT_RECKON_PRICE", 0)
        budget = ""
        if price and price > 0:
            try:
                price = float(price)
            except (TypeError, ValueError):
                price = 0
            if price > 100000:
                # 看起来是元, 转换为万元
                price_wan = price / 10000
                budget = f"{price_wan:.2f}万元"
            else:
                budget = f"{price}万元"

        # 时间
        publish_date = (base.get("M_TM", "") or base.get("BEGIN_DATE", ""))
        if publish_date:
            publish_date = re.sub(r"\s.*$", "", publish_date).replace("/", "-")

        deadline = base.get("DOC_GET_END_TIME", "")
        if deadline:
            deadline = re.sub(r"\s.*$", "", deadline)

        open_bid_time = base.get("BID_OPEN_TIME", "")
        if open_bid_time:
            open_bid_time = re.sub(r"\s.*$", "", open_bid_time)

        # 招标方式: TENDER_MODE 是代码 (1=公开招标)
        tender_mode_code = base.get("TENDER_MODE", "")
        bidding_method_map = {"1": "公开招标", "2": "邀请招标", "3": "竞争性谈判",
                              "4": "询价采购", "5": "单一来源", "6": "竞争性磋商"}
        bidding_method = bidding_method_map.get(tender_mode_code, "")

        # 平台/地区
        platform = base.get("PLATFORM_CODE_NAME", "")
        area = base.get("AREANAME", "")
        type_name = base.get("TENDER_PROJECT_TYPE_NAME", "")

        # 提取附件 (从 Nodes.Children[].Attachment)
        attachments = []
        for n in nodes:
            for c in n.get("Children", []):
                att = c.get("Attachment")
                if att and isinstance(att, list):
                    for a in att:
                        url_a = a.get("URL") or a.get("url") or ""
                        name_a = a.get("NAME") or a.get("name") or unquote(url_a.split("/")[-1]) or "附件"
                        if url_a and any(url_a.lower().endswith(ext) for ext in [".pdf", ".doc", ".docx", ".xls", ".xlsx", ".zip", ".rar", ".7z", ".ppt", ".pptx"]):
                            attachments.append({"url": url_a, "name": name_a})

        # 正文提取联系人/联系方式 (复用 base 工具)
        contact_info = self._extract_contact_info(content) if content else {}

        result = {
            "title": title,
            "url": url,
            "source": self.SOURCE,
            "publish_date": publish_date,
            "project_number": project_number,
            "bid_phase": bid_phase,
            "bid_type": bid_type,
            "category": KIND_CATEGORY.get(kind, "其他类"),
            "city": area,
            "province": "福建",
            "buyer": buyer,
            "agent": agent,
            "budget": budget,
            "max_price": budget,  # 业务规则 3: 最高投标限价 = 预算金额
            "deadline": deadline,
            "open_bid_time": open_bid_time,
            "bidding_method": bidding_method,
            "industry": classify_industry(title, content),
            "content": content,
            # 联系人 (从正文提取)
            "buyer_contact": contact_info.get("buyer_contact", ""),
            "buyer_address": contact_info.get("buyer_address", ""),
            "agent_contact": contact_info.get("agent_contact", ""),
            "agent_address": contact_info.get("agent_address", ""),
        }

        if attachments:
            result["attachments"] = attachments

        return result

    def _parse_zfcg_detail(self, base, content, content_html, url, url_name,
                           kind, ggtype, bid_phase, bid_type):
        """ZFCG (政府采购) 详情专用解析.

        ZFCG 数据特点 (与 GCJS 不同):
        1. BaseInfo 字段大多为空 (ProjectName/ProjectCode/PlatformText)
        2. 详情 API 的 PurchaseAnnounce/DealAnnounce/Contract/CorrectionItem
           子结构 Count=0, Data=[]
        3. 正文 API (Contents) 有内容, 但**与列表 API 的标题/项目严重错配**:
           经验证 cid 206296/65029 等是 GCJS 项目的 cid, 被错误列在 ZFCG 招3/招4
           列表里, 其 content 是 GCJS 项目的内容
        4. 唯一可靠的字段来源是 url.name (列表 API 真实标题) 和 content 自身的特征

        提取策略:
        - title:  url.name (URL 解码, 列表 API 真实标题, 可信)
        - project_number: 尝试从 url.name / content 提取 (content 错配时可能不准)
        - buyer/agent/budget: 不从错配的 content 提取, 留空 (避免提取错误信息)
        - deadline/open_bid_time: 尝试从 content 提取
        - content: 保留, 用户可参考
        - bid_phase/bid_type: 从 ggtype 推断
        """
        # ---------- 1. title 兜底链 ----------
        title = ""
        if url_name:
            title = unquote(url_name).strip()
        if not title and content:
            # 尝试从 content 抓"项目名称"行
            m = re.search(r"(?:项目名称|标讯名称|公告名称|标项名称)[：:\s]+([^\n]+)", content)
            if m:
                title = m.group(1).strip()[:200]
        if not title and content:
            # 最后兜底: content 第一行 (通常是大标题如"招标公告")
            first_line = content.split("\n", 1)[0].strip()
            if first_line and len(first_line) <= 200 and "公告" in first_line:
                title = first_line

        # ---------- 2. project_number 兜底 (从 content 提取) ----------
        # 先用 title 提取 (更可信)
        project_number = ""
        if title:
            project_number = _extract_project_number_from_title(title) or ""
        # 错配检测: 如果 content 含 GCJS 特征, 不从 content 提取
        _GCJS_MISMATCH_PROBE_PATTERNS = [
            r"招标编号[：:]\s*[A-Za-z0-9]",
            r"答疑(?:纪要)?(?:及补充通知)?",
            r"补充通知[（(]?一[）)]?",
            r"补遗(?:文件)?",
            r"澄清(?:文件)?",
            r"控制价(?:说明|文件|清单)?",
            r"(?<!供应)投标人(?:问题|疑问|回复|资格)",
        ]
        content_mismatched = bool(content) and any(
            re.search(p, content) for p in _GCJS_MISMATCH_PROBE_PATTERNS
        )
        if not project_number and content and not content_mismatched:
            # 政府采购常用标签: 项目编号/采购编号/招标编号/项目代码
            m = re.search(
                r"(?:项目编号|采购编号|招标编号|项目代码|项目登记号|标段编号|包号)"
                r"[：:\s]*\s*"
                r"([A-Za-z0-9][A-Za-z0-9\-_#/]{3,60}?)"
                r"(?=\s|[。;,，；：:、()（）]|$)",
                content,
            )
            if m:
                val = m.group(1).strip().rstrip(",，;；:：.。 ")
                if val and re.search(r"\d", val) and 3 <= len(val) <= 80:
                    project_number = val

        # 检测 content 是否错配 (cid 实际是 GCJS 项目的, 但被错误列入 ZFCG 列表)
        # GCJS 错配特征 (任一命中即视为错配):
        # - "招标编号:"  (ZFCG 用"采购编号"或"项目编号")
        # - "答疑"/"补充通知"/"补遗"/"澄清" (GCJS 变更公告特征)
        # - "控制价" (ZFCG 用"最高限价"/"预算")
        # - "投标人"/"潜在投标人" 出现在正文 (ZFCG 用"供应商"/"响应人")
        _GCJS_MISMATCH_PATTERNS = [
            r"招标编号[：:]\s*[A-Za-z0-9]",
            r"答疑(?:纪要)?(?:及补充通知)?",
            r"补充通知[（(]?一[）)]?",
            r"补遗(?:文件)?",
            r"澄清(?:文件)?",
            r"控制价(?:说明|文件|清单)?",
            r"(?<!供应)投标人(?:问题|疑问|回复|资格)",
        ]
        content_mismatched = bool(content) and any(
            re.search(p, content) for p in _GCJS_MISMATCH_PATTERNS
        )

        # ---------- 3. buyer 兜底 (从 content 提取) ----------
        # 注意: ZFCG content 经常错配 (cid 是 GCJS 项目的), 提取会得到 GCJS 错配信息
        # 策略: 检测到错配则放弃 buyer 提取
        buyer = ""
        if content and not content_mismatched:
            buyer = self._extract_field_from_content(
                content,
                labels=[
                    "采购人", "采购单位", "招标人", "项目业主", "建设单位",
                    "业主单位", "项目法人单位", "发包人", "发包方", "建设方",
                    "项目法人", "委托方",
                ],
            )

        # ---------- 4. agent 兜底 (从 content 提取) ----------
        agent = ""
        if content and not content_mismatched:
            agent = self._extract_field_from_content(
                content,
                labels=[
                    "采购代理机构", "代理机构", "招标代理机构", "代理单位",
                    "采购代理", "招标代理",
                ],
            )

        # ---------- 5. budget 兜底 (从 content 提取) ----------
        # 同理, GCJS 错配时金额 (控制价) 不是 ZFCG 采购预算, 不提取
        budget = ""
        if content and not content_mismatched:
            # 政府采购常见标签: 预算金额/项目总金额/最高限价/采购预算
            m = re.search(
                r"(?:预算金额|项目预算|采购预算|预算价|项目总预算|总预算|最高限价|最高投标限价)"
                r"[（(]?[^）)]*[）)]?"
                r"[：:\s]+"
                r"([\d,，.]+\.?\d*)\s*"
                r"(万元|元|人民币)",
                content,
            )
            if m:
                amt_str = m.group(1).replace(",", "").replace("，", "")
                unit = m.group(2)
                try:
                    amt = float(amt_str)
                except ValueError:
                    amt = 0
                if amt > 0:
                    if unit == "元":
                        budget = f"{amt / 10000:.2f}万元"
                    else:  # 万元
                        budget = f"{amt:.2f}万元"
            # 2) 兜底: "金额:xxx元" / "总价:xxx元"
            if not budget:
                m = re.search(r"(?:金额|总价|合计)[：:]\s*([\d,，.]+\.?\d*)\s*(万元|元)", content)
                if m:
                    amt_str = m.group(1).replace(",", "").replace("，", "")
                    unit = m.group(2)
                    try:
                        amt = float(amt_str)
                    except ValueError:
                        amt = 0
                    if amt > 0:
                        if unit == "元":
                            budget = f"{amt / 10000:.2f}万元"
                        else:
                            budget = f"{amt:.2f}万元"

        # ---------- 6. 时间字段兜底 ----------
        publish_date = base.get("M_TM", "") or base.get("BEGIN_DATE", "")
        if publish_date:
            publish_date = re.sub(r"\s.*$", "", publish_date).replace("/", "-")

        deadline = base.get("DOC_GET_END_TIME", "")
        if deadline:
            deadline = re.sub(r"\s.*$", "", deadline)

        open_bid_time = base.get("BID_OPEN_TIME", "")
        if open_bid_time:
            open_bid_time = re.sub(r"\s.*$", "", open_bid_time)

        # 从 content 兜底提取 deadline / open_bid_time
        if content and not deadline:
            # 投标截止时间 / 递交截止时间 / 响应文件递交截止时间
            m = re.search(
                r"(?:投标截止时间|投标文件递交截止时间|递交投标文件截止时间|响应文件递交截止时间|"
                r"文件递交截止时间|递交截止时间|报价截止时间|开标时间)"
                r"[：:\s]+"
                r"(\d{4}[-/.年]\s*\d{1,2}[-/.月]\s*\d{1,2}日?(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?)",
                content,
            )
            if m:
                d = re.sub(r"\s+", " ", m.group(1)).replace("年", "-").replace("月", "-").replace("日", "")
                d = re.sub(r"-+", "-", d).strip().rstrip("-")
                if re.match(r"^\d{4}-\d{1,2}-\d{1,2}", d):
                    deadline = re.split(r"\s+", d)[0]

        if content and not open_bid_time:
            # 开标时间 (在政府采购公告中通常与截止时间相同或稍后)
            m = re.search(
                r"开标时间[：:\s]+"
                r"(\d{4}[-/.年]\s*\d{1,2}[-/.月]\s*\d{1,2}日?(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?)",
                content,
            )
            if m:
                d = re.sub(r"\s+", " ", m.group(1)).replace("年", "-").replace("月", "-").replace("日", "")
                d = re.sub(r"-+", "-", d).strip().rstrip("-")
                if re.match(r"^\d{4}-\d{1,2}-\d{1,2}", d):
                    open_bid_time = re.split(r"\s+", d)[0]

        # ---------- 7. 附件 (从 content_html 提取 a 标签) ----------
        attachments = []
        if content_html:
            try:
                soup = BeautifulSoup(content_html, "lxml")
                for a in soup.find_all("a"):
                    href = a.get("href", "")
                    text = a.get_text(strip=True)
                    if href and any(
                        href.lower().endswith(ext) for ext in
                        [".pdf", ".doc", ".docx", ".xls", ".xlsx", ".zip", ".rar", ".7z", ".ppt", ".pptx"]
                    ):
                        # 拼接相对路径
                        if href.startswith("//"):
                            full_url = "https:" + href
                        elif href.startswith("/"):
                            full_url = FJ_BASE_URL + href
                        elif not href.startswith("http"):
                            full_url = FJ_BASE_URL + "/" + href
                        else:
                            full_url = href
                        name_a = text or unquote(full_url.split("/")[-1]) or "附件"
                        attachments.append({"url": full_url, "name": name_a})
            except Exception:
                pass

        # ---------- 8. 联系人 (错配时跳过避免污染) ----------
        contact_info = {}
        if content and not content_mismatched:
            contact_info = self._extract_contact_info(content)

        result = {
            "title": title,
            "url": url,
            "source": self.SOURCE,
            "publish_date": publish_date,
            "project_number": project_number,
            "bid_phase": bid_phase,
            "bid_type": bid_type,
            "category": KIND_CATEGORY.get(kind, "其他"),
            "city": base.get("AREANAME", "") or "",
            "province": "福建",
            "buyer": buyer,
            "agent": agent,
            "budget": budget,
            "max_price": budget,  # 业务规则 3: 最高投标限价 = 预算金额
            "deadline": deadline,
            "open_bid_time": open_bid_time,
            "bidding_method": "",  # ZFCG 详情 API 不返回, 留空
            "industry": classify_industry(title, content) if (title or content) else "",
            "content": content,
            # 联系人 (从正文提取)
            "buyer_contact": contact_info.get("buyer_contact", ""),
            "buyer_address": contact_info.get("buyer_address", ""),
            "agent_contact": contact_info.get("agent_contact", ""),
            "agent_address": contact_info.get("agent_address", ""),
        }

        if attachments:
            result["attachments"] = attachments

        # 错配标识 (辅助标志, 不入库, 但方便日志和后续处理)
        if content_mismatched:
            result["_content_mismatched"] = True
            logger.debug(
                f"[{self.name}] ZFCG content 疑似错配 (GCJS特征): "
                f"title={title[:30]} url.cid={url_name[:20]}"
            )

        return result

    def _extract_field_from_content(self, content: str, labels: list) -> str:
        """从 content 中按 label 列表提取字段值.

        策略:
        1. 找第一个匹配的 label
        2. 抓 label 后的值, 一直到行末或下一个明显的标签/句号
        3. 自动去除值末尾的标点

        Args:
            content: 正文字符串
            labels: 候选标签列表 (按优先级排序)

        Returns:
            提取的字段值, 失败返回 ""
        """
        if not content:
            return ""
        for label in labels:
            # 匹配 "label:xxx" 或 "label xxx" 或 "label：xxx"
            # 值到行末 / 句号 / 下一个 label 前
            pattern = (
                re.escape(label)
                + r"[：:\s]+"
                + r"([^\n]+)"  # 抓一整行
            )
            m = re.search(pattern, content)
            if m:
                val = m.group(1).strip()
                # 清理: 去尾部标点
                val = re.sub(r"[。;,，；：:、\s]+$", "", val)
                # 限制长度, 避免抓到一长段
                if len(val) > 100:
                    val = val[:100]
                if val and len(val) >= 2:
                    return val
        return ""

    def _extract_contact_info(self, content: str) -> dict:
        """从正文提取联系人和地址 (复用 base 通用方法)."""
        result = {}
        if not content:
            return result
        # 联系人 (手机/座机)
        phones = re.findall(r"1[3-9]\d{9}", content)
        if phones:
            result["buyer_contact"] = phones[0]
            if len(phones) > 1:
                result["agent_contact"] = phones[1]
        # 地址
        addr_match = re.search(r"(联系)?地址[：:]\s*([^\n]+)", content)
        if addr_match:
            addr = addr_match.group(2).strip()
            # 截断过长
            if len(addr) > 100:
                addr = addr[:100]
            result["buyer_address"] = addr
        return result
