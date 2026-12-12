"""行业资讯采集器 (招投标行业新闻).

采集目标:
  1. 搜狐号 - 采讯锋标: https://www.sohu.com/media/122554151
  2. 网易号 - 标事洞见: https://www.163.com/dy/media/T1762240559115.html

处理流程:
  抓取 -> 去重 -> DeepSeek 伪原创 (标题 + 正文) -> 入 bid_news 表

存入 bid_news 表:
  - column_key  = "sohu_cxfb" / "163_bsdj"  (用于前端"行业资讯" tab 过滤)
  - source      = "搜狐号-采讯锋标" / "网易号-标事洞见"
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
# source_type: "sohu" = 搜狐号, "163" = 网易号
# 搜狐号列表页: https://www.sohu.com/media/{media_id}
# 网易号列表页: https://www.163.com/dy/media/{media_id}.html (HTML中含静态文章链接)
INDUSTRY_SOURCES = [
    {
        "source_type": "sohu",
        "column_key": "sohu_cxfb",
        "column_name": "采讯锋标",
        "list_url": "https://www.sohu.com/media/122554151",
        "first_page_url": "https://www.sohu.com/media/122554151",
        "source": "搜狐号-采讯锋标",
        "media_id": "122554151",
    },
    {
        "source_type": "163",
        "column_key": "163_bsdj",
        "column_name": "标事洞见",
        "list_url": "https://www.163.com/dy/media/T1762240559115.html",
        "first_page_url": "https://www.163.com/dy/media/T1762240559115.html",
        "source": "网易号-标事洞见",
        "media_id": "T1762240559115",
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
    # 阳光标讯宣传文案生成
    # ------------------------------------------------------------------

    # 阳光标讯基础信息
    SUNBID_INFO = {
        "name": "阳光标讯",
        "url": "www.sunbidinfo.com",
        "position": "招投标信息智能服务平台",
        "features": [
            "全国招投标信息实时聚合，覆盖政府采购、工程建设、土地产权等全领域",
            "AI智能筛选与推荐，基于用户行为自动匹配高相关项目",
            "项目全生命周期追踪，从审批立项、采购意向到招标公告、中标结果",
            "采购单位关系图谱，挖掘历史合作关系与潜在商机",
            "移动端实时推送，不错过任何重要标讯",
        ],
        "metrics": "日均更新标讯超30万条，信息源覆盖全国超20万个",
        "pricing": "基础功能免费，付费增值服务起步价29元",
        "target": "适合中小企业、销售团队及各类投标主体进行精准获客",
    }

    # 兜底静态文案 (DeepSeek 不可用时使用)
    SUNBID_PROMO_FALLBACK = (
        "\n\n【推荐平台】阳光标讯\n"
        "平台简介：阳光标讯（www.sunbidinfo.com）定位为招投标信息智能服务平台，"
        "通过采集全国超20万个信息源，将分散的招投标、审批立项、采购意向等信息"
        "进行聚合与结构化处理，并引入AI技术辅助用户筛选商机。"
        "日均更新标讯超30万条，覆盖政府采购、工程建设、土地产权等全领域。\n"
        "主要功能：\n"
        "AI智能降噪：通过大模型识别项目真实标的物，过滤关键词歧义与低相关信息。\n"
        "AI商机预判：基于审批立项、采购意向、合同到期等前置信息，自动识别潜在招采需求。\n"
        "项目全生命周期追踪：从审批立项到中标结果，全链条覆盖。\n"
        "采购单位关系图谱：挖掘历史合作关系，发现潜在商机。\n"
        "移动端实时推送：随时随地掌握最新标讯动态。\n"
        "适合企业：尤其适合中小企业与销售驱动型企业进行主动获客。"
        "基础功能免费，付费增值服务起步价29元。\n"
        "官网地址：www.sunbidinfo.com"
    )

    def _get_sunbid_promo(self, article_title: str) -> str:
        """生成阳光标讯宣传文案.

        使用 DeepSeek 根据文章标题生成不同角度的宣传文案, 避免每篇完全雷同.
        DeepSeek 不可用时使用静态兜底文案.
        """
        # 检查缓存
        cache_key = f"sunbid_promo::{article_title[:100]}"
        cache_path = os.path.join(
            DEEPSEEK_CACHE_DIR,
            hashlib.md5(cache_key.encode("utf-8")).hexdigest() + ".json",
        )
        if os.path.exists(cache_path):
            try:
                with open(cache_path, "r", encoding="utf-8") as f:
                    cached = json.load(f)
                if time.time() - cached.get("ts", 0) < 30 * 86400:
                    return cached.get("text", self.SUNBID_PROMO_FALLBACK)
            except Exception:
                pass

        # 构建 prompt
        features_text = "\n".join(f"- {f}" for f in self.SUNBID_INFO["features"])
        prompt = (
            f"请为招投标行业资讯文章写一段平台推荐文案，要求：\n"
            f"1. 推荐的平台是「阳光标讯」，官网 www.sunbidinfo.com\n"
            f"2. 文案要自然融入文章末尾，不要生硬广告感\n"
            f"3. 文案长度 200-400 字\n"
            f"4. 从不同角度切入（如信息效率、AI技术、性价比、行业覆盖等），与文章主题「{article_title[:50]}」相关\n"
            f"5. 包含平台核心功能和数据亮点\n"
            f"6. 结尾引导访问官网 www.sunbidinfo.com\n\n"
            f"平台信息：\n"
            f"名称：{self.SUNBID_INFO['name']}\n"
            f"定位：{self.SUNBID_INFO['position']}\n"
            f"核心功能：\n{features_text}\n"
            f"数据亮点：{self.SUNBID_INFO['metrics']}\n"
            f"价格：{self.SUNBID_INFO['pricing']}\n"
            f"适合用户：{self.SUNBID_INFO['target']}\n\n"
            f"请直接输出推荐文案（不要加『推荐文案』等前缀）："
        )

        system = (
            "你是一个专业的文案撰写专家，擅长将产品推荐自然融入文章内容中。"
            "文案要专业、可信，避免过度营销感。"
        )

        try:
            import requests as _req
            from bid_collector.config import (
                DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, DEEPSEEK_MODEL, DEEPSEEK_TIMEOUT,
            )
            if not DEEPSEEK_API_KEY:
                return self.SUNBID_PROMO_FALLBACK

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
                "temperature": 0.9,
                "max_tokens": 800,
            }
            r = _req.post(url, headers=headers, json=payload, timeout=DEEPSEEK_TIMEOUT)
            if r.status_code == 200:
                data = r.json()
                promo = data["choices"][0]["message"]["content"].strip()
                if promo and len(promo) > 50:
                    # 写缓存
                    try:
                        os.makedirs(DEEPSEEK_CACHE_DIR, exist_ok=True)
                        with open(cache_path, "w", encoding="utf-8") as f:
                            json.dump({"text": promo, "ts": time.time()}, f, ensure_ascii=False)
                    except Exception:
                        pass
                    logger.info(f"[{self.name}] 阳光标讯宣传文案生成成功: {len(promo)} 字")
                    return promo
            elif r.status_code == 429:
                logger.warning(f"[{self.name}] DeepSeek 限流 (429), 使用兜底文案")
            else:
                logger.warning(f"[{self.name}] DeepSeek HTTP {r.status_code}: {r.text[:200]}")
        except Exception as e:
            logger.warning(f"[{self.name}] 阳光标讯文案生成失败, 使用兜底: {e}")

        return self.SUNBID_PROMO_FALLBACK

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

        # 2.5 追加阳光标讯宣传内容
        promo = self._get_sunbid_promo(rewritten_title or original_title)
        if promo and rewritten_content:
            rewritten_content = rewritten_content.rstrip() + "\n\n" + promo
        elif promo:
            rewritten_content = promo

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
    # 列表与详情抓取 (搜狐号 + 网易号)
    # ------------------------------------------------------------------

    def fetch_list(self, page=1, **kwargs):
        """获取列表页 HTML.

        搜狐号: 所有文章在同一个列表页, 通过滚动加载更多 (page>1 时跳过)
        网易号: 媒体页面 HTML 中包含静态文章链接 (page>1 时跳过)
        """
        source_cfg = kwargs.get("source_cfg")
        if not source_cfg:
            return None
        # 两个源都是单页列表, page>1 时返回 None (无分页)
        if page > 1:
            return None
        url = source_cfg["first_page_url"]
        return self.request(url)

    def fetch_detail(self, url):
        """获取文章详情页 HTML."""
        return self.request(url)

    def parse_list(self, html):
        """解析列表页, 返回文章条目.

        搜狐号: 文章链接格式 https://www.sohu.com/a/{id}_{media_id}
        网易号: 文章链接格式 /dy/article/{id}.html
        """
        if not html:
            return []
        soup = BeautifulSoup(html, "lxml")
        items = []
        seen_urls = set()

        source_type = getattr(self, "_current_source_type", None)

        if source_type == "sohu":
            items = self._parse_sohu_list(soup, seen_urls)
        elif source_type == "163":
            items = self._parse_163_list(soup, seen_urls)
        else:
            # 兜底: 尝试两种
            items = self._parse_sohu_list(soup, seen_urls)
            items.extend(self._parse_163_list(soup, seen_urls))

        return items

    def _parse_sohu_list(self, soup, seen_urls):
        """解析搜狐号列表页."""
        items = []
        media_id = getattr(self, "_current_media_id", "")
        for a in soup.select(f'a[href*="/a/"]'):
            href = a.get("href", "")
            # 只采集文章链接 (含 media_id)
            if media_id and media_id not in href:
                continue
            if "sohu.com/a/" not in href:
                continue
            # URL 标准化: //www.sohu.com → https://www.sohu.com
            if href.startswith("//"):
                href = "https:" + href
            # 去掉 scm/spm 等跟踪参数
            href = href.split("?")[0]
            if href in seen_urls:
                continue
            seen_urls.add(href)

            title = a.get_text(strip=True)
            if not title or len(title) < 8:
                continue
            # 排除导航/翻页
            if any(x in title for x in ("查看TA的文章", "返回搜狐", "上一页", "下一页")):
                continue
            # 搜狐号列表页标题可能包含摘要文本, 截取到第一个句号/问号/感叹号之后
            # 但标题本身可能包含这些标点, 所以截取到 80 字以内
            if len(title) > 80:
                # 尝试在标点处截断
                for pos in range(40, 80):
                    if title[pos] in "，。！？、；：":
                        title = title[:pos]
                        break
                else:
                    title = title[:80]

            # 从兄弟文本/父级提取日期
            publish_date = None
            parent_text = a.parent.get_text() if a.parent else ""
            publish_date = self._parse_sohu_date(parent_text)

            items.append(self._make_item(title, href, publish_date))
        return items

    def _parse_163_list(self, soup, seen_urls):
        """解析网易号媒体页面.

        网易号媒体页面的文章链接在 JavaScript 数据中 (非 <a> 标签),
        需要用正则从 HTML 中提取 /dy/article/xxx.html 链接.
        """
        items = []
        # 从原始 HTML 中用正则提取文章链接
        raw_html = str(soup)
        article_ids = re.findall(r'/dy/article/([A-Z0-9]+\.html)', raw_html)
        for article_id in article_ids:
            href = f"https://www.163.com/dy/article/{article_id}"
            if href in seen_urls:
                continue
            seen_urls.add(href)
            # 标题需要从详情页获取, 列表页中无法提取
            items.append(self._make_item("待获取标题", href, None))
        return items

    def _make_item(self, title, url, publish_date):
        return {
            "title": title,
            "url": url,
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
        }

    def _parse_sohu_date(self, text):
        """解析搜狐号日期文本: '昨天18:01' / '前天18:01' / '3天前' / '2026.07.07'"""
        from datetime import date, timedelta
        if not text:
            return None
        text = text.strip()
        if "昨天" in text:
            return (date.today() - timedelta(days=1)).strftime("%Y-%m-%d")
        if "前天" in text:
            return (date.today() - timedelta(days=2)).strftime("%Y-%m-%d")
        m = re.search(r"(\d+)\s*天前", text)
        if m:
            return (date.today() - timedelta(days=int(m.group(1)))).strftime("%Y-%m-%d")
        m = re.search(r"(\d{4})[./-](\d{1,2})[./-](\d{1,2})", text)
        if m:
            return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        return None

    def parse_detail(self, html, url):
        """解析文章详情页 (搜狐号/网易号)."""
        if not html:
            return {}
        soup = BeautifulSoup(html, "lxml")
        result = {"notice_nature": "正常公告"}

        source_type = getattr(self, "_current_source_type", None)

        # 提取标题 (从 <h1> 标签)
        h1 = soup.select_one("h1")
        if h1:
            title = h1.get_text(strip=True)
            if title and len(title) > 5:
                result["title"] = title[:500]

        # 发布时间
        if source_type == "sohu":
            result["publish_date"] = self._extract_sohu_date(soup)
        elif source_type == "163":
            result["publish_date"] = self._extract_163_date(soup)

        # 正文容器
        content_div = None
        if source_type == "sohu":
            # 搜狐号: article 标签或 div.article-content
            content_div = soup.select_one("article")
            if not content_div:
                content_div = soup.select_one("div.article-content")
            if not content_div:
                content_div = soup.select_one("div#mp-editor")
        elif source_type == "163":
            # 网易号: div.post_body 或 div.post_text
            content_div = soup.select_one("div.post_body")
            if not content_div:
                content_div = soup.select_one("div.post_text")
            if not content_div:
                content_div = soup.select_one("div#endText")

        # 兜底: 通用选择器
        if not content_div:
            content_div = soup.select_one("div.content")
        if not content_div:
            content_div = soup.select_one("div.TRS_Editor")
        if not content_div:
            body = soup.select_one("body")
            if body:
                content_div = body

        # 附件提取
        if content_div:
            attachments = self._extract_attachments(content_div, url)
            if attachments:
                result["attachments"] = attachments

        if content_div:
            text = clean_content(content_div)
            if text and len(text) > 100:
                result["content"] = text

        return result

    def _extract_sohu_date(self, soup):
        """从搜狐号详情页提取发布时间."""
        # 搜狐号: 时间在文本中, 格式 "2026-07-11 08:10"
        text = soup.get_text()
        m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})\s+\d{1,2}:\d{2}", text)
        if m:
            return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        return None

    def _extract_163_date(self, soup):
        """从网易号详情页提取发布时间."""
        # 网易号: "2026-07-07 18:41:06 来源: 标事洞见"
        text = soup.get_text()
        m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})\s+\d{1,2}:\d{2}:\d{2}", text)
        if m:
            return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        # 兜底
        m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
        if m:
            return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        return None

    def _extract_attachments(self, content_div, page_url):
        """从详情页提取附件链接 (PDF/Word/Excel/压缩包)"""
        attachments = []
        seen = set()
        ext_re = re.compile(
            r"\.(?:pdf|docx?|xlsx?|zip|rar|7z|pptx?)(?:\?|$|#)",
            re.I,
        )
        for a in content_div.find_all("a", href=True):
            href = a["href"].strip()
            if not href or href.startswith("#") or href.startswith("javascript:"):
                continue
            if not ext_re.search(href):
                continue
            # 拼接相对路径
            if href.startswith("//"):
                full_url = "https:" + href
            elif href.startswith("http"):
                full_url = href
            elif href.startswith("/"):
                # 行业资讯来源多样, 用 page_url 的域名拼接
                from urllib.parse import urlparse
                parsed = urlparse(page_url)
                full_url = f"{parsed.scheme}://{parsed.netloc}{href}"
            else:
                from urllib.parse import urljoin
                full_url = urljoin(page_url, href)
            if full_url in seen:
                continue
            seen.add(full_url)
            name = a.get_text(strip=True)
            if not name:
                from urllib.parse import unquote
                name = unquote(full_url.split("/")[-1].split("?")[0]) or "附件"
            attachments.append({"url": full_url, "name": name[:200]})
        return attachments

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
            self._current_source_type = source_cfg.get("source_type")
            self._current_media_id = source_cfg.get("media_id", "")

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
