"""
中国政府采购网 - 政策法规栏目文章采集器

采集 https://www.ccgp.gov.cn/zcfg/ 下的政策法规文章，
按条法类别(tflb)的子栏目逐栏采集。

用法:
  # 采集所有栏目 (每栏目最多5页)
  python -m bid_collector.main --spider ccgp_zcfg

  # 采集指定栏目
  python -m bid_collector.main --spider ccgp_zcfg --columns zcgnl,jnhb

  # 指定页数
  python -m bid_collector.main --spider ccgp_zcfg --pages 10

文章存入 bid_news 表（独立于 bid_info），source='中国政府采购网-政策法规'，
通过 url_hash 去重。
"""

import hashlib
import os
import re
from datetime import datetime
from bs4 import BeautifulSoup
from loguru import logger
from bid_collector.spiders.base import BaseSpider, clean_content
from bid_collector.db.mysql_helper import db_manager
from bid_collector.config import ATTACHMENT_EXTENSIONS


class CcgpZcfgSpider(BaseSpider):
    """中国政府采购网 - 政策法规栏目采集器"""

    SOURCE = "中国政府采购网-政策法规"

    # 条法类别子栏目 (key: URL slug, value: 栏目中文名)
    COLUMNS = {
        "cgztl":    "采购主体类",
        # "cgzx":   "采购中心",        # 0 篇，跳过
        "dljg":     "代理机构",
        "pbzj":     "评审专家",
        "gys":      "供应商",
        "zcgnl":    "政策功能类",
        "jnhb":     "节能环保",
        "zxqy":     "中小企业",
        "zcgnlqt":  "政策功能类-其他",
        "jyxtl":    "交易系统类",
        "cgjh":     "采购计划",
        "xxtj":     "信息统计",
        "xmcg":     "项目采购",
        "jyxtlqt":  "交易系统类-其他",
        "cgfsl":    "采购方式类",
        "gkzb":     "公开招标",
        "jzxtp":    "竞争性磋商",
        "dyly":     "单一来源",
        "fzbcg":    "非招标采购",
        "cgfslqt":  "采购方式类-其他",
        "qtwjl":    "其他文件类",
        "xxgk":     "信息公开",
        "cgml":     "采购目录",
        "xxhjs":    "信息化建设",
        "xzcf":     "行政处罚",
        "ggzy":     "公共资源",
    }

    LIST_URLS = {key: f"https://www.ccgp.gov.cn/zcfg/tflb/{key}/" for key in COLUMNS}

    def __init__(self):
        super().__init__(self.SOURCE)
        self._current_column = None

    # ------------------------------------------------------------------
    # 重写 save_bid: 存入 bid_news 表 (而非 bid_info)
    # ------------------------------------------------------------------

    def save_bid(self, bid_data):
        """将政策法规文章存入 bid_news 表 (而非 bid_info)。

        字段映射:
            bid_data["title"]           -> bid_news.title
            bid_data["url"]             -> bid_news.url
            bid_data["publish_date"]    -> bid_news.publish_date
            bid_data["project_number"]  -> bid_news.doc_number (发文字号)
            bid_data["buyer"]           -> bid_news.issuing_authority (发布机关)
            bid_data["content"]         -> bid_news.content
            self.SOURCE                 -> bid_news.source
            self._current_column        -> bid_news.column_key / column_name
        """
        import hashlib
        from bid_collector.spiders.base import _decode_html_entities, _strip_junk_meta, has_html_in_title, clean_title

        url = bid_data.get("url", "")
        if not url:
            logger.warning(f"[{self.name}] URL 为空, 跳过")
            return False

        url_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()

        # 去重: 检查 bid_news 是否已存在 (URL 或发文字号)
        doc_number = bid_data.get("project_number")
        existing = db_manager.query_one(
            "SELECT id FROM bid_news WHERE url_hash = %s", (url_hash,)
        )
        if existing:
            logger.debug(f"[{self.name}] 跳过已存在(URL): {bid_data.get('title', '')[:30]}")
            return False
        if doc_number:
            existing_by_doc = db_manager.query_one(
                "SELECT id FROM bid_news WHERE doc_number = %s", (doc_number,)
            )
            if existing_by_doc:
                logger.debug(f"[{self.name}] 跳过已存在(发文字号): {bid_data.get('title', '')[:30]}")
                return False

        # 清理标题
        title = bid_data.get("title", "")
        if has_html_in_title(title):
            cleaned = clean_title(title)
            if cleaned and 4 <= len(cleaned) <= 500:
                title = cleaned
                bid_data["title"] = title

        # 清理正文 HTML 实体
        content = bid_data.get("content", "")
        if content:
            content = _decode_html_entities(content)
            content = _strip_junk_meta(content)

        # 栏目信息
        column_key = self._current_column
        column_name = self.COLUMNS.get(column_key, "")

        # 构造插入参数
        sql = (
            "INSERT INTO bid_news "
            "(source, column_key, column_name, title, url, publish_date, "
            "doc_number, content, url_hash) "
            "VALUES (%(source)s, %(column_key)s, %(column_name)s, %(title)s, "
            "%(url)s, %(publish_date)s, %(doc_number)s, %(content)s, %(url_hash)s)"
        )
        params = {
            "source": self.SOURCE,
            "column_key": column_key,
            "column_name": column_name,
            "title": title[:500] if title else None,
            "url": url[:1000],
            "publish_date": bid_data.get("publish_date"),
            "doc_number": doc_number,
            "content": content,
            "url_hash": url_hash,
        }

        news_id = db_manager.execute(sql, params)

        # 保存附件到 bid_news_attachment
        attachments = bid_data.get("attachments", [])
        if attachments and news_id:
            self._save_news_attachments(news_id, attachments)

        logger.info(f"[{self.name}] 保存文章: {title[:50]}")
        return True

    def _save_news_attachments(self, news_id, attachments):
        """保存附件链接到 bid_news_attachment 表"""
        saved_count = 0
        for att in attachments:
            original_url = att.get("original_url", "") or att.get("url", "")
            file_name = att.get("file_name", "") or att.get("name", "")
            if not original_url:
                continue
            if not file_name:
                file_name = original_url.split("/")[-1].split("?")[0] or "link"

            ext = os.path.splitext(file_name)[1].lower()
            if ext and ext not in ATTACHMENT_EXTENSIONS:
                continue
            file_type = ext.lstrip(".") if ext else None

            sql = (
                "INSERT INTO bid_news_attachment "
                "(news_id, file_name, file_type, original_url) "
                "VALUES (%(news_id)s, %(file_name)s, %(file_type)s, %(original_url)s)"
            )
            params = {
                "news_id": news_id,
                "file_name": file_name[:500],
                "file_type": file_type,
                "original_url": original_url[:1000],
            }
            try:
                db_manager.execute(sql, params)
                saved_count += 1
            except Exception as e:
                logger.error(f"[{self.name}] 保存附件记录失败: {file_name}, 错误: {e}")
        if saved_count:
            logger.debug(f"[{self.name}] 保存 {saved_count} 个附件链接")

    # ------------------------------------------------------------------
    # 4 个抽象方法实现
    # ------------------------------------------------------------------

    def fetch_list(self, page=1, **kwargs):
        """获取列表页 HTML"""
        column = kwargs.get("column", self._current_column)
        if not column:
            column = list(self.LIST_URLS.keys())[0]
        base_url = self.LIST_URLS.get(column)
        if not base_url:
            logger.error(f"[{self.name}] 未知栏目: {column}")
            return None
        if page == 1:
            url = base_url
        else:
            url = base_url + f"?page={page}"
        return self.request(url)

    def fetch_detail(self, url):
        """获取文章详情页 HTML"""
        if url and not url.startswith("http"):
            url = "https://www.ccgp.gov.cn" + url.lstrip("./")
        return self.request(url)

    def parse_list(self, html):
        """解析列表页，返回文章条目列表"""
        if not html:
            return []
        soup = BeautifulSoup(html, "lxml")
        items = []

        # ccgp.gov.cn 列表页多种选择器兼容
        list_items = soup.select("ul.c_list_bid li")
        if not list_items:
            list_items = soup.select("ul.vT_z_list li, ul.vF_z_list li")
        if not list_items:
            list_items = soup.select("li.vT_z_list_line01")
        if not list_items:
            list_items = soup.select("ul.c_list_zcfg li")
        if not list_items:
            list_items = soup.select("div.vF_detail_relcontent_lst li")

        column_name = self.COLUMNS.get(self._current_column, "")

        for li in list_items:
            try:
                a_tag = li.select_one("a")
                if not a_tag:
                    continue
                title = a_tag.get_text(strip=True)
                if not title or len(title) < 4:
                    continue

                href = a_tag.get("href", "")
                if not href:
                    continue
                if not href.startswith("http"):
                    if href.startswith("./"):
                        base_url = self.LIST_URLS.get(self._current_column, "")
                        href = base_url + href.lstrip("./")
                    elif href.startswith("/"):
                        href = "https://www.ccgp.gov.cn" + href
                    else:
                        base_url = self.LIST_URLS.get(self._current_column, "")
                        href = base_url + href

                # 排除栏目导航链接（../开头的）
                if href.startswith("../") and "../tflb/" not in href:
                    continue

                # 提取日期
                publish_date = None
                ems = li.select("em")
                for em in ems:
                    parsed = self._parse_date(em.get_text(strip=True))
                    if parsed:
                        publish_date = parsed
                        break
                # 兜底: 从 li 文本中正则提取日期
                if not publish_date:
                    li_text = li.get_text()
                    m = re.search(r"(\d{4}[-/]\d{1,2}[-/]\d{1,2})", li_text)
                    if m:
                        parsed = self._parse_date(m.group(1))
                        if parsed:
                            publish_date = parsed

                # 提取发文字号
                doc_number = None
                li_text = li.get_text(separator=" ")
                # 去掉标题部分，剩下的文本中找发文字号
                remaining = li_text.replace(title, "", 1).strip()
                # 常见发文字号格式: 财库〔2026〕8号, 财办库[2024]275号, 国办发〔2024〕33号
                m = re.search(
                    r"([\u4e00-\u9fa5]{2,8}[\[\〔]\d{4}[\]\〕]\d+号)",
                    remaining,
                )
                if m:
                    doc_number = m.group(1)
                elif remaining and remaining != "无" and len(remaining) < 50:
                    # 可能是简短发文字号
                    doc_number = remaining.strip()

                items.append({
                    "title": title,
                    "url": href,
                    "publish_date": publish_date,
                    "bid_type": None,          # 让 set_bid_type_category 自动推断
                    "bid_phase": None,          # 文章不属于招标/中标阶段
                    "project_number": doc_number,  # 发文字号存入 project_number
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
        """解析文章详情页"""
        if not html:
            return {}
        soup = BeautifulSoup(html, "lxml")
        result = {"notice_nature": "正常公告"}

        # 发布日期
        pub_date_meta = soup.select_one("meta[name='PubDate']")
        if pub_date_meta:
            date_text = pub_date_meta.get("content", "")
            parsed = self._parse_date(date_text)
            if parsed:
                result["publish_date"] = parsed

        # 正文内容 - ccgp.gov.cn 标准正文容器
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
            # 兜底: 取 body 中最大的文本块
            body = soup.select_one("body")
            if body:
                content_div = body

        if content_div:
            result["content"] = clean_content(content_div)

        # 从正文中提取发文字号 (如果列表页没提取到)
        text = result.get("content", "")
        if text:
            if not result.get("project_number"):
                m = re.search(
                    r"([\u4e00-\u9fa5]{2,8}[\[\〔]\d{4}[\]\〕]\d+号)",
                    text[:500],
                )
                if m:
                    result["project_number"] = m.group(1)

            # 提取发布机关 (从"来源："标记)
            m = re.search(r"来源[：:]\s*([^\s【\[]+)", text[:300])
            if m:
                issuing_authority = m.group(1).strip()
                if len(issuing_authority) < 50:
                    result["buyer"] = issuing_authority

        # 附件提取
        attachments = self._extract_attachments(soup, url)
        if attachments:
            result["attachments"] = attachments

        return result

    # ------------------------------------------------------------------
    # 自定义 run: 逐栏目遍历
    # ------------------------------------------------------------------

    def run(self, max_pages=5, start_date=None, **kwargs):
        """
        逐栏目采集政策法规文章。

        kwargs:
            columns: 指定栏目 key 列表 (逗号分隔字符串或列表)
        """
        # 解析 columns 参数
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
                     f"{', '.join(self.COLUMNS[c] for c in columns)}")

        total_saved = 0
        for i, column_key in enumerate(columns, 1):
            if self._should_stop():
                logger.info(f"[{self.name}] 收到停止信号，终止采集")
                break

            column_name = self.COLUMNS[column_key]
            self._current_column = column_key
            logger.info(f"[{self.name}] ({i}/{len(columns)}) 栏目: {column_name} ({column_key})")

            kwargs["column"] = column_key
            try:
                saved = super().run(max_pages=max_pages, start_date=start_date, **kwargs)
                total_saved += saved
                logger.info(f"[{self.name}] 栏目 {column_name} 完成, 本次保存 {saved} 篇")
            except Exception as e:
                logger.error(f"[{self.name}] 栏目 {column_name} 采集失败: {e}")
                continue

        logger.info(f"[{self.name}] 全部栏目采集完成, 共保存 {total_saved} 篇文章")
        return total_saved

    # ------------------------------------------------------------------
    # 辅助方法
    # ------------------------------------------------------------------

    def _extract_attachments(self, soup, page_url):
        """提取附件链接"""
        attachments = []
        # 解析详情页的基础 URL (用于拼接相对路径的附件)
        # 详情页 URL 形如: https://www.ccgp.gov.cn/zcfg/mof/202412/t20241202_23762110.htm
        # 附件实际路径形如: https://www.ccgp.gov.cn/zcfg/mof/202412/W020241202550749289202.pdf
        from urllib.parse import urljoin
        base_dir = page_url
        if base_dir:
            # 去掉文件名,只保留目录
            base_dir = base_dir.rsplit("/", 1)[0] + "/"

        def _resolve(href):
            if not href:
                return None
            # 先处理 // 开头的协议相对 URL (例如 //download.ccgp.gov.cn/xxx)
            if href.startswith("//"):
                # 直接补 https: 前缀, 避免被拼到 https://www.ccgp.gov.cn 后
                return "https:" + href
            if href.startswith("http"):
                return href
            if href.startswith("/download.ccgp.gov.cn"):
                return "https:" + href
            if href.startswith("/"):
                return "https://www.ccgp.gov.cn" + href
            # 相对路径: 优先基于详情页目录拼接
            if base_dir:
                return urljoin(base_dir, href)
            return "https://www.ccgp.gov.cn/" + href

        # ccgp.gov.cn 附件通常用 .bizDownload 或直接 a 标签
        for a in soup.select("a.bizDownload"):
            href = a.get("href", "")
            resolved = _resolve(href)
            if not resolved:
                continue
            file_name = a.get_text(strip=True) or resolved.rsplit("/", 1)[-1]
            attachments.append({
                "file_name": file_name[:200],
                "original_url": resolved,
            })
        # 通用扩展名识别
        ext_pattern = re.compile(r"\.(pdf|docx?|xlsx?|zip|rar|7z|pptx?|wps|et|dps|csv|txt)(?:\?|$|#)", re.I)
        for a in soup.select("a[href]"):
            href = a.get("href", "")
            if ext_pattern.search(href):
                resolved = _resolve(href)
                if not resolved:
                    continue
                file_name = a.get_text(strip=True) or resolved.rsplit("/", 1)[-1]
                # 去重
                if not any(att["original_url"] == resolved for att in attachments):
                    attachments.append({
                        "file_name": file_name[:200],
                        "original_url": resolved,
                    })
        return attachments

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
        # 正则兜底
        m = re.search(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", date_str)
        if m:
            try:
                return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
            except ValueError:
                pass
        return None
