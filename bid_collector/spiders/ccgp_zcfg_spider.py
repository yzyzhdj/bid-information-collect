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

文章存入 bid_info 表，source='中国政府采购网-政策法规'，
bid_phase=None（不出现在招标/中标 tab），通过 source 筛选。
"""

import re
from datetime import datetime
from bs4 import BeautifulSoup
from loguru import logger
from bid_collector.spiders.base import BaseSpider, clean_content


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
            url = base_url + f"index_{page - 1}.htm"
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
            # 政策法规栏目可能用其他结构
            list_items = soup.select("ul li a[href*='/zcfg/']")
            list_items = [a.parent for a in list_items if a.parent and a.parent.name == "li"]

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

                # 只采集 /zcfg/ 路径下的文章
                if "/zcfg/" not in href:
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
        # ccgp.gov.cn 附件通常用 .bizDownload 或直接 a 标签
        for a in soup.select("a.bizDownload"):
            href = a.get("href", "")
            if not href:
                continue
            if not href.startswith("http"):
                if href.startswith("/"):
                    href = "https://www.ccgp.gov.cn" + href
                else:
                    href = "https://www.ccgp.gov.cn/" + href
            file_name = a.get_text(strip=True) or href.rsplit("/", 1)[-1]
            attachments.append({
                "file_name": file_name[:200],
                "original_url": href,
            })
        # 通用扩展名识别
        ext_pattern = re.compile(r"\.(pdf|docx?|xlsx?|zip|rar|wps)$", re.I)
        for a in soup.select("a[href]"):
            href = a.get("href", "")
            if ext_pattern.search(href):
                if not href.startswith("http"):
                    if href.startswith("/"):
                        href = "https://www.ccgp.gov.cn" + href
                    else:
                        href = "https://www.ccgp.gov.cn/" + href
                file_name = a.get_text(strip=True) or href.rsplit("/", 1)[-1]
                # 去重
                if not any(att["original_url"] == href for att in attachments):
                    attachments.append({
                        "file_name": file_name[:200],
                        "original_url": href,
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
