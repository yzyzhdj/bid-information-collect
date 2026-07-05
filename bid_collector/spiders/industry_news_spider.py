"""行业资讯采集器 (招投标行业新闻).

采集目标:
  1. 中国政府采购网 - 业界要闻: https://www.ccgp.gov.cn/news/
  2. 中国政府采购网 - 行业资讯: https://www.ccgp.gov.cn/news/cgyw/
  3. 政府采购信息报 (示例) - 政府采购信息网

处理流程:
  抓取 -> 去重 -> DeepSeek 伪原创 (标题 + 正文) -> 入 bid_news 表

存入 bid_news 表:
  - column_key  = "industry_news"  (用于前端"行业资讯" tab 过滤)
  - source      = "中国政府采购网-业界要闻" / 来源站点
  - is_rewritten = 1
  - source_url  = 原始 URL (用于版权溯源)
  - tags        = JSON 数组 (如 ["PPP", "EPC"])
  - industry    = 行业分类

用法:
  # 采集所有栏目 (每栏目最多5页)
  python -m bid_collector.main --spider industry_news

  # 指定页数
  python -m bid_collector.main --spider industry_news --pages 10

  # 禁用伪原创 (只采集, 不调 DeepSeek)
  python -m bid_collector.main --spider industry_news --no-rewrite
"""

import hashlib
import json
import os
import re
import time
from datetime import datetime
from bs4 import BeautifulSoup
from loguru import logger
from bid_collector.spiders.base import BaseSpider, clean_content
from bid_collector.spiders.ccgp_zcfg_spider import CcgpZcfgSpider
from bid_collector.config import (
    DEEPSEEK_ENABLED, DEEPSEEK_CACHE_DIR,
)
from bid_collector.db.mysql_helper import db_manager


# 行业资讯数据源
# (栏目 key, 中文名, 列表 URL 模板, 来源名)
# 模板: 第一页用 first_page_url, 第 N 页 (N>=2) 模板中 {page} 替换为 (N-1)
INDUSTRY_SOURCES = [
    {
        "column_key": "ccgp_zcdt",
        "column_name": "政府采购动态",
        "list_url": "https://www.ccgp.gov.cn/zcdt/index_{page}.htm",
        "first_page_url": "https://www.ccgp.gov.cn/zcdt/",
        "source": "中国政府采购网-政府采购动态",
    },
    {
        "column_key": "ccgp_news",
        "column_name": "新闻头条",
        "list_url": "https://www.ccgp.gov.cn/news/index_{page}.htm",
        "first_page_url": "https://www.ccgp.gov.cn/news/",
        "source": "中国政府采购网-新闻头条",
    },
]


class IndustryNewsSpider(BaseSpider):
    """行业资讯采集器 (含 DeepSeek 伪原创)."""

    # 注入基础元数据, BaseSpider.save_bid 会用
    SOURCE = "行业资讯"

    def __init__(self, enable_rewrite: bool = True):
        super().__init__(self.SOURCE)
        self._current_source = None
        self._current_column = None
        self.enable_rewrite = enable_rewrite and DEEPSEEK_ENABLED

    # ------------------------------------------------------------------
    # DeepSeek 伪原创
    # ------------------------------------------------------------------

    def _call_rewrite(self, text: str, kind: str = "content") -> str:
        """调用 DeepSeek 改写文本.

        kind: "title" | "content" | "summary"
        返回: 改写后的文本, 失败/禁用时返回原文
        """
        if not self.enable_rewrite or not text or len(text) < 30:
            return text

        # 检查缓存
        cache_key = f"rewrite::{kind}::{text[:200]}"
        cache_path = os.path.join(
            DEEPSEEK_CACHE_DIR,
            hashlib.md5(cache_key.encode("utf-8")).hexdigest() + ".json",
        )
        if os.path.exists(cache_path):
            try:
                with open(cache_path, "r", encoding="utf-8") as f:
                    cached = json.load(f)
                # 30 天过期
                if time.time() - cached.get("ts", 0) < 30 * 86400:
                    return cached.get("text", text)
            except Exception:
                pass

        # 构建 prompt
        if kind == "title":
            prompt = (
                f"请将以下新闻标题改写为原创版本, 要求:\n"
                f"1. 保持核心意思不变\n"
                f"2. 调整句式结构, 替换部分同义词\n"
                f"3. 长度相近 (15-50 字)\n"
                f"4. 不要加引号或前缀\n\n"
                f"原标题: {text}\n\n"
                f"改写后:"
            )
        else:  # content / summary
            prompt = (
                f"请将以下新闻正文改写为原创版本, 要求:\n"
                f"1. 保持核心事实、数据、时间不变\n"
                f"2. 调整段落结构, 改写句子表达\n"
                f"3. 适当使用同义词替换\n"
                f"4. 篇幅基本不变 (±20%)\n"
                f"5. 不要添加原文中没有的内容\n"
                f"6. 保持新闻报道的客观语气\n\n"
                f"原文:\n{text}\n\n"
                f"改写后:"
            )

        system = (
            "你是一个专业的新闻编辑, 擅长在保留核心信息的前提下对文本进行原创性改写. "
            "请确保改写后的文本是原创的、不与原文逐字重复, 但所有关键事实、数据、时间、人名都应保留."
        )

        # 调用 DeepSeek
        try:
            import requests
            from bid_collector.config import (
                DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, DEEPSEEK_MODEL, DEEPSEEK_TIMEOUT,
            )
            if not DEEPSEEK_API_KEY:
                return text
            url = f"{DEEPSEEK_BASE_URL.rstrip('/')}/chat/completions"
            headers = {
                "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
                "Content-Type": "application/json",
            }
            payload = {
                "model": DEEPSEEK_MODEL,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.8,  # 稍高温度, 改写更有变化
                "max_tokens": 4000 if kind == "content" else 200,
            }
            r = requests.post(url, headers=headers, json=payload, timeout=DEEPSEEK_TIMEOUT)
            if r.status_code == 200:
                data = r.json()
                rewritten = data["choices"][0]["message"]["content"].strip()
                # 去掉常见前缀 (改写后:, 原创: 等)
                rewritten = re.sub(r"^(改写后[：:]\s*|原创[：:]\s*)", "", rewritten)
                # 去掉可能的多余引号
                rewritten = rewritten.strip('"').strip("「").strip("」")
                if rewritten and len(rewritten) > 20:
                    # 写缓存
                    try:
                        os.makedirs(DEEPSEEK_CACHE_DIR, exist_ok=True)
                        with open(cache_path, "w", encoding="utf-8") as f:
                            json.dump({"text": rewritten, "ts": time.time()}, f, ensure_ascii=False)
                    except Exception:
                        pass
                    logger.info(f"[{self.name}] 伪原创成功 ({kind}): {len(text)} -> {len(rewritten)} 字符")
                    return rewritten
            elif r.status_code == 429:
                logger.warning(f"[{self.name}] DeepSeek 限流 (429), 跳过伪原创")
            else:
                logger.warning(f"[{self.name}] DeepSeek HTTP {r.status_code}: {r.text[:200]}")
        except requests.exceptions.Timeout:
            logger.warning(f"[{self.name}] DeepSeek 超时, 跳过伪原创")
        except Exception as e:
            logger.error(f"[{self.name}] DeepSeek 调用异常: {e}")
        return text

    # ------------------------------------------------------------------
    # 重写 save_bid: 存到 bid_news 表
    # ------------------------------------------------------------------

    def save_bid(self, bid_data):
        """保存行业资讯文章到 bid_news 表, 入库前先做伪原创处理."""
        url = bid_data.get("url", "")
        if not url:
            logger.warning(f"[{self.name}] URL 为空, 跳过")
            return False

        # 1. 抓取原始数据
        original_title = bid_data.get("title", "")
        original_content = bid_data.get("content", "")
        source_url = url

        # 2. 伪原创处理
        rewritten_title = original_title
        rewritten_content = original_content
        if self.enable_rewrite:
            rewritten_title = self._call_rewrite(original_title, "title")
            # 避免重复改写没有变化的标题
            if rewritten_title == original_title:
                rewritten_title = original_title
            if original_content:
                rewritten_content = self._call_rewrite(original_content, "content")

        # 3. 去重: URL 哈希
        url_hash = hashlib.sha256(source_url.encode("utf-8")).hexdigest()
        existing = db_manager.query_one(
            "SELECT id FROM bid_news WHERE url_hash = %s", (url_hash,)
        )
        if existing:
            logger.debug(f"[{self.name}] 跳过已存在(URL): {original_title[:30]}")
            return False

        # 4. 标签提取 (从改写后的标题/正文提取关键词)
        tags = self._extract_tags(rewritten_title + " " + rewritten_content[:500])

        # 5. 行业分类
        industry = self._classify_industry(rewritten_title + " " + rewritten_content[:300])

        # 6. 写入数据库
        sql = (
            "INSERT INTO bid_news "
            "(source, column_key, column_name, title, url, source_url, "
            "publish_date, content, url_hash, is_rewritten, tags, industry) "
            "VALUES (%(source)s, %(column_key)s, %(column_name)s, %(title)s, "
            "%(url)s, %(source_url)s, %(publish_date)s, %(content)s, "
            "%(url_hash)s, %(is_rewritten)s, %(tags)s, %(industry)s)"
        )
        params = {
            "source": self._current_source or self.SOURCE,
            "column_key": self._current_column or "industry_news",
            "column_name": self._current_column_name or "行业资讯",
            "title": rewritten_title[:500] if rewritten_title else None,
            "url": source_url[:1000],
            "source_url": source_url[:1000],  # 同一来源; 如果是从 RSS 跳转, 这里保留原始
            "publish_date": bid_data.get("publish_date"),
            "content": rewritten_content,
            "url_hash": url_hash,
            "is_rewritten": 1 if self.enable_rewrite else 0,
            "tags": json.dumps(tags, ensure_ascii=False) if tags else None,
            "industry": industry,
        }
        try:
            news_id = db_manager.execute(sql, params)
        except Exception as e:
            # 字段不存在时 (migration 未执行), 降级到原 schema
            if "Unknown column" in str(e):
                logger.warning(f"[{self.name}] 检测到 schema 未升级, 降级到原字段 (请执行 sql/migration_20260704_industry_news.sql)")
                sql_basic = (
                    "INSERT INTO bid_news "
                    "(source, column_key, column_name, title, url, "
                    "publish_date, content, url_hash) "
                    "VALUES (%(source)s, %(column_key)s, %(column_name)s, %(title)s, "
                    "%(url)s, %(publish_date)s, %(content)s, %(url_hash)s)"
                )
                params_basic = {
                    "source": params["source"],
                    "column_key": params["column_key"],
                    "column_name": params["column_name"],
                    "title": params["title"],
                    "url": params["url"],
                    "publish_date": params["publish_date"],
                    "content": params["content"],
                    "url_hash": params["url_hash"],
                }
                news_id = db_manager.execute(sql_basic, params_basic)
            else:
                raise

        # 7. 附件
        attachments = bid_data.get("attachments", [])
        if attachments and news_id:
            self._save_news_attachments(news_id, attachments)

        logger.info(
            f"[{self.name}] 保存文章: [{params['column_name']}] "
            f"{rewritten_title[:40]}{' (伪原创)' if self.enable_rewrite else ''}"
        )
        return True

    def _save_news_attachments(self, news_id, attachments):
        """复用 ccgp_zcfg 的附件保存逻辑."""
        spider = CcgpZcfgSpider()
        spider._save_news_attachments(news_id, attachments)

    # ------------------------------------------------------------------
    # 标签与行业分类
    # ------------------------------------------------------------------

    # 行业资讯常见关键词 -> 标签
    KEYWORD_TAGS = {
        "PPP": ["PPP", "政府和社会资本合作", "公私合营"],
        "EPC": ["EPC", "工程总承包", "设计施工总承包"],
        "BIM": ["BIM", "建筑信息模型"],
        "绿色建筑": ["绿色建筑", "装配式", "低碳", "节能"],
        "电子招投标": ["电子招投标", "电子化", "全流程电子化", "不见面开标"],
        "政府采购法": ["政府采购法", "87号令", "94号令", "政府采购需求管理办法"],
        "评审专家": ["评审专家", "评标专家", "专家库"],
        "代理机构": ["代理机构", "采购代理", "集采机构"],
        "投诉处理": ["投诉", "举报", "监督检查", "行政处罚"],
        "营商环境": ["营商环境", "优化营商", "公平竞争"],
        "中小企业": ["中小企业", "小微企业", "普惠金融"],
        "国产化": ["国产化", "信创", "自主创新", "国产软件"],
        "乡村振兴": ["乡村振兴", "扶贫", "三农", "农业"],
        "医疗卫生": ["医院", "医疗设备", "医疗器械", "卫生"],
        "教育装备": ["学校", "教育", "教学装备", "高校"],
    }

    INDUSTRY_KEYWORDS = {
        "工程": ["工程", "建设", "施工", "建筑", "EPC", "PPP", "设计", "监理", "勘察", "装修", "市政", "公路", "桥梁"],
        "服务": ["服务", "咨询", "代理", "审计", "评估", "法律", "管理", "运营", "维护", "物业", "保洁"],
        "货物": ["采购", "设备", "电脑", "打印机", "空调", "家具", "办公用品", "耗材", "软件", "硬件"],
        "科技": ["信息化", "智慧", "数字", "大数据", "AI", "人工智能", "云平台", "系统集成", "软件开发", "网络安全"],
    }

    def _extract_tags(self, text: str) -> list:
        """从文本中提取标签."""
        if not text:
            return []
        tags = []
        for tag, keywords in self.KEYWORD_TAGS.items():
            for kw in keywords:
                if kw in text:
                    tags.append(tag)
                    break
        return tags[:5]  # 最多 5 个标签

    def _classify_industry(self, text: str) -> str:
        """根据关键词分类行业."""
        if not text:
            return None
        scores = {}
        for industry, keywords in self.INDUSTRY_KEYWORDS.items():
            score = sum(1 for kw in keywords if kw in text)
            if score > 0:
                scores[industry] = score
        if not scores:
            return None
        return max(scores, key=scores.get)

    # ------------------------------------------------------------------
    # 列表与详情抓取 (ccgp 新闻栏目)
    # ------------------------------------------------------------------

    def fetch_list(self, page=1, **kwargs):
        """获取列表页 HTML.

        ccgp 分页: page=1 用 first_page_url,
                   page=2 → index_1.htm, page=3 → index_2.htm, ...
        """
        source_cfg = kwargs.get("source_cfg")
        if not source_cfg:
            return None
        if page == 1:
            url = source_cfg["first_page_url"]
        else:
            url = source_cfg["list_url"].format(page=page - 1)
        return self.request(url)

    def fetch_detail(self, url):
        """获取文章详情页 HTML."""
        if url and not url.startswith("http"):
            if url.startswith("./"):
                # 相对于当前 first_page_url 解析
                base = "https://www.ccgp.gov.cn"
                # ./202607/t20260703_xxx.htm → /zcdt/202607/t20260703_xxx.htm
                if "/zcdt/" in (self._current_source or "") or self._current_column == "ccgp_zcdt":
                    url = "https://www.ccgp.gov.cn/zcdt/" + url.lstrip("./")
                else:
                    url = "https://www.ccgp.gov.cn/news/" + url.lstrip("./")
            elif url.startswith("/"):
                url = "https://www.ccgp.gov.cn" + url
        return self.request(url)

    def parse_list(self, html):
        """解析列表页, 返回文章条目.

        ccgp 列表页特点:
        - 链接是 <a href="./202607/t20260703_xxx.htm"> 形式
        - 日期可以从 URL 的 tYYYYMMDD_ 提取
        """
        if not html:
            return []
        soup = BeautifulSoup(html, "lxml")
        items = []
        seen_urls = set()

        # ccgp 列表所有文章链接都带 t20 模式 (t + YYYYMMDD_ + id.htm)
        for a in soup.select('a[href*="/t20"]'):
            try:
                title = a.get_text(strip=True)
                if not title or len(title) < 6:
                    continue
                # 排除导航链接 (栏目切换等)
                if '上一页' in title or '下一页' in title or title in ('首页', '1', '2', '3', '4', '5'):
                    continue
                href = a.get('href', '')
                if not href:
                    continue

                # URL 标准化
                if href.startswith('./'):
                    # ./202607/t20260703_xxx.htm
                    if self._current_column == 'ccgp_zcdt':
                        href = 'https://www.ccgp.gov.cn/zcdt/' + href.lstrip('./')
                    else:
                        href = 'https://www.ccgp.gov.cn/news/' + href.lstrip('./')
                elif not href.startswith('http'):
                    if href.startswith('/'):
                        href = 'https://www.ccgp.gov.cn' + href
                    else:
                        href = 'https://www.ccgp.gov.cn/' + href

                # 去重 (同一 URL 出现多次)
                if href in seen_urls:
                    continue
                seen_urls.add(href)

                # 从 URL 提取日期: t20260703_xxx.htm → 2026-07-03
                publish_date = None
                m = re.search(r'/t(\d{4})(\d{2})(\d{2})_', href)
                if m:
                    publish_date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
                # 兜底: 链接旁边的文本
                if not publish_date:
                    parent_text = a.parent.get_text() if a.parent else ''
                    m = re.search(r'(\d{4})[-/](\d{1,2})[-/](\d{1,2})', parent_text)
                    if m:
                        publish_date = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"

                items.append({
                    "title": title,
                    "url": href,
                    "publish_date": publish_date,
                    "bid_type": None,
                    "bid_phase": None,
                    "project_number": None,
                    "buyer": None,
                    "buyer_contact": None,
                    "agent": None,
                    "agent_contact": None,
                    "deadline": None,
                    "budget": None,
                    "bidding_method": None,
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
        """解析文章详情页."""
        if not html:
            return {}
        soup = BeautifulSoup(html, "lxml")
        result = {"notice_nature": "正常公告"}

        # 发布时间
        pub_date_meta = soup.select_one("meta[name='PubDate']")
        if pub_date_meta:
            parsed = self._parse_date(pub_date_meta.get("content", ""))
            if parsed:
                result["publish_date"] = parsed

        # 正文容器
        content_div = soup.select_one("div.vF_detail_content")
        if not content_div:
            content_div = soup.select_one("div.vT_z_main")
        if not content_div:
            content_div = soup.select_one("div.vF_z_main")
        if not content_div:
            content_div = soup.select_one("div.article-content")
        if not content_div:
            content_div = soup.select_one("div.TRS_Editor")
        if not content_div:
            content_div = soup.select_one("div.content")
        if not content_div:
            body = soup.select_one("body")
            if body:
                content_div = body

        if content_div:
            text = clean_content(content_div)
            if text and len(text) > 100:
                result["content"] = text

        return result

    @staticmethod
    def _parse_date(date_str):
        """解析多种日期格式 (复用 ccgp_zcfg 的逻辑)."""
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

    # ------------------------------------------------------------------
    # 自定义 run: 遍历所有数据源
    # ------------------------------------------------------------------

    def run(self, max_pages=5, start_date=None, **kwargs):
        """遍历所有行业资讯数据源."""
        # 解析 --no-rewrite 参数
        no_rewrite = kwargs.get("no_rewrite", False)
        if no_rewrite:
            self.enable_rewrite = False
            logger.info(f"[{self.name}] 伪原创已禁用 (--no-rewrite)")

        total_saved = 0
        for i, source_cfg in enumerate(INDUSTRY_SOURCES, 1):
            if self._should_stop():
                logger.info(f"[{self.name}] 收到停止信号, 终止采集")
                break

            self._current_source = source_cfg["source"]
            self._current_column = source_cfg["column_key"]
            self._current_column_name = source_cfg["column_name"]

            logger.info(
                f"[{self.name}] ({i}/{len(INDUSTRY_SOURCES)}) "
                f"开始采集: {source_cfg['column_name']} ({source_cfg['column_key']})"
            )

            kwargs["source_cfg"] = source_cfg
            try:
                saved = super().run(max_pages=max_pages, start_date=start_date, **kwargs)
                total_saved += saved
                logger.info(
                    f"[{self.name}] 栏目 {source_cfg['column_name']} 完成, "
                    f"本次保存 {saved} 篇"
                )
            except Exception as e:
                logger.error(f"[{self.name}] 栏目 {source_cfg['column_name']} 采集失败: {e}")
                continue

        logger.info(
            f"[{self.name}] 全部行业资讯采集完成, "
            f"共保存 {total_saved} 篇"
            f"{' (含 DeepSeek 伪原创)' if self.enable_rewrite else ''}"
        )
        return total_saved
