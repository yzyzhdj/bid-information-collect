"""
甘肃能化投招标信息采集器
- 公开招标、邀请招标、谈判采购、寻比采购、竞价采购、单一来源采购
- 6 大类按栏目采集, 每页 10 条, page=1 不带参数, page>=2 带 ?page=N
- 列表: ul.module-list-bd li.module-list-bd-item
- 详情: h1.module-main-title (含<font color=blue>[xxx]</font>xxx[xxx公告])
- 正文: div#infoContentM
- 附件: 嵌在正文中 "附件：<img><a href=...>name</a>"

用法:
  # 采集所有栏目 (每栏目最多 5 页)
  python -m bid_collector.main --spider gansu_nh --pages 5

  # 采集指定栏目
  python -m bid_collector.main --spider gansu_nh --columns gkzb,yqzb --pages 5
"""

import os
import re
import urllib.parse
from datetime import datetime
from bs4 import BeautifulSoup
from loguru import logger
from bid_collector.spiders.base import BaseSpider
from bid_collector.config import ATTACHMENT_EXTENSIONS


class GansuNhSpider(BaseSpider):
    """甘肃能化投招标信息采集器"""

    SOURCE = "甘肃能化投招标信息"

    # 6 大栏目
    COLUMNS = {
        "gkzb":  ("002001", "公开招标",     "招标", "招标公告",   "公开招标"),
        "yqzb":  ("002002", "邀请招标",     "招标", "招标公告",   "邀请招标"),
        "tp":    ("002003", "谈判采购",     "招标", "谈判采购公告", "竞争性谈判"),
        "xb":    ("002004", "寻比采购",     "招标", "询比采购公告", "询比采购"),
        "jj":    ("002005", "竞价采购",     "招标", "竞价采购公告", "竞价采购"),
        "dyly":  ("002006", "单一来源采购", "招标", "直接采购公告", "单一来源"),
    }

    LIST_URLS = {
        key: f"https://www.gsnhcg.com/cgxx/{code}/purchase_info.html"
        for key, (code, _, _, _, _) in COLUMNS.items()
    }

    # 标题后缀 [xxx公告] 映射到 bid_type (若与 COLUMNS 默认不同, 用于覆盖)
    # 形如 [招标公告]/[变更公告]/[中标结果公告]/[中标候选人公示]/[终止公告]/[流标公告] 等
    STAGE_BID_TYPE = {
        "招标公告":       "招标公告",
        "变更公告":       "变更公告",
        "澄清公告":       "澄清公告",
        "更正公告":       "更正公告",
        "中标结果公告":   "中标结果公告",
        "中标候选人公示": "中标候选人公示",
        "中标候选人":     "中标候选人公示",
        "成交结果公告":   "成交结果公告",
        "成交候选人公示": "成交候选人公示",
        "谈判采购公告":   "谈判采购公告",
        "询比采购公告":   "询比采购公告",
        "竞价采购公告":   "竞价采购公告",
        "直接采购公告":   "直接采购公告",
        "终止公告":       "终止公告",
        "流标公告":       "流标公告",
        "废标公告":       "废标公告",
    }

    # 阶段对应 bid_phase
    STAGE_BID_PHASE = {
        "招标公告":        "招标",
        "谈判采购公告":    "招标",
        "询比采购公告":    "招标",
        "竞价采购公告":    "招标",
        "直接采购公告":    "招标",
        "变更公告":        "招标",
        "澄清公告":        "招标",
        "更正公告":        "招标",
        "中标候选人公示":  "中标",
        "中标候选人":      "中标",
        "成交候选人公示":  "中标",
        "中标结果公告":    "中标",
        "成交结果公告":    "中标",
        "终止公告":        "终止",
        "流标公告":        "终止",
        "废标公告":        "终止",
    }

    def __init__(self):
        super().__init__(self.SOURCE)
        self._current_column = None
        # 关闭 SSL 验证 (该网站证书链有问题, 已在 request 内部 verify 兼容)
        self.session.verify = False
        # 抑制 urllib3 InsecureRequestWarning
        import warnings
        warnings.filterwarnings("ignore", message="Unverified HTTPS request")

    # ------------------------------------------------------------------
    # 4 个抽象方法实现
    # ------------------------------------------------------------------

    def fetch_list(self, page=1, **kwargs):
        """获取列表页 HTML
        分页机制: /cgxx/{code}/purchase_info.html (第1页), /cgxx/{code}/N.html (第N页)
        """
        column = kwargs.get("column", self._current_column)
        if not column:
            column = list(self.LIST_URLS.keys())[0]
        col_info = self.COLUMNS.get(column)
        if not col_info:
            logger.error(f"[{self.name}] 未知栏目: {column}")
            return None
        code = col_info[0]
        if page <= 1:
            url = f"https://www.gsnhcg.com/cgxx/{code}/purchase_info.html"
        else:
            url = f"https://www.gsnhcg.com/cgxx/{code}/{page}.html"
        # 该网站用 HTTPS 证书链有问题, 强制 verify=False
        return self.request(url, verify=False)

    def fetch_detail(self, url):
        if url and not url.startswith("http"):
            url = "https://www.gsnhcg.com" + url
        return self.request(url, verify=False)

    def parse_list(self, html):
        """解析列表页, 返回条目列表"""
        if not html:
            return []
        soup = BeautifulSoup(html, "lxml")
        ul = soup.select_one("ul.module-list-bd")
        if not ul:
            return []
        items = []
        for li in ul.select("li.module-list-bd-item"):
            try:
                a = li.select_one("a.module-list-bd-link")
                if not a:
                    continue
                href = a.get("href", "").strip()
                if not href:
                    continue
                if not href.startswith("http"):
                    href = "https://www.gsnhcg.com" + href
                # 仅保留 /cgxx/.../xxxgsmt.html 真实文章链接, 排除栏目导航
                if "gsmt.html" not in href:
                    continue
                # 标题
                title_el = li.select_one("p.module-list-bd-text.col-2")
                if not title_el:
                    continue
                title_raw = title_el.get_text(strip=True)
                if not title_raw or len(title_raw) < 4:
                    continue
                # 日期
                date_el = li.select_one("p.module-list-bd-text.col-5")
                date_str = date_el.get_text(strip=True) if date_el else None
                publish_date = self._parse_date(date_str)
                items.append({
                    "url": href,
                    "title": title_raw,
                    "publish_date": publish_date,
                    "date_str": date_str,
                })
            except Exception as e:
                logger.debug(f"[{self.name}] 列表项解析失败: {e}")
                continue
        return items

    def parse_detail(self, html, url):
        """解析详情页, 返回结构化字段"""
        if not html:
            return None
        soup = BeautifulSoup(html, "lxml")

        # 标题: h1.module-main-title (含 <font color=blue>[公开招标]</font>xxx[变更公告])
        title_el = soup.select_one("h1.module-main-title")
        if title_el:
            # 移除 <font> 标签, 保留文本
            for font in title_el.find_all("font"):
                # 保留 font 内的文本, 但删除 font 标签
                pass  # get_text() 默认会拿到所有文本, 无需处理
            title_raw = title_el.get_text(strip=True)
        else:
            title_raw = ""

        # 解析阶段 (从标题中 [xxx公告] 提取) + 栏目前缀
        stage, title_clean = self._parse_title(title_raw)

        # 发布时间
        publish_date = None
        info_li = soup.select("li.module-main-info")
        if info_li:
            first_text = info_li[0].get_text(strip=True)
            m = re.search(r"(\d{4}[-/]\d{1,2}[-/]\d{1,2})", first_text)
            if m:
                publish_date = self._parse_date(m.group(1))
        # 兜底: 从正文 / 标题后缀 / URL 中提取
        if not publish_date:
            # 标题末尾的 YYYY-MM-DD
            m = re.search(r"(\d{4}[-/]\d{1,2}[-/]\d{1,2})", title_raw or "")
            if m:
                publish_date = self._parse_date(m.group(1))
        if not publish_date and url:
            m = re.search(r"/(\d{4})(\d{2})(\d{2})/", url)
            if m:
                publish_date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"

        # 正文: div#infoContentM
        content_el = soup.select_one("div#infoContentM")
        content = ""
        if content_el:
            content = content_el.get_text("\n", strip=True)
            # 清理空行
            content = re.sub(r"\n{3,}", "\n\n", content).strip()
            if len(content) > 50000:
                content = content[:50000]

        # 字段抽取 (招标编号、招标人、代理机构、联系人、电话、开标时间、中标单位、中标金额等)
        fields = self._extract_fields(content, title_clean or title_raw, stage)

        # 附件: 嵌在正文中 "附件：<img><a href=...>name</a>"  或段落中所有 rar/zip/doc/xls/pdf 链接
        attachments = self._extract_attachments(soup, url)

        result = {
            "title": title_clean or title_raw,
            "title_raw": title_raw,
            "url": url,
            "publish_date": publish_date,
            "content": content,
            "source": self.SOURCE,
        }
        result.update(fields)
        if attachments:
            result["attachments"] = attachments

        # 字段名映射: 内部使用的字段名 → 数据库标准字段名
        # 关键修复: save_bid 用 BID_INFO_FIELDS 标准字段名 (buyer_contact/agent_contact/buyer_address)
        # _extract_fields 返回的 contact_person/contact_phone/address 需要映射过去
        contact_parts = []
        if fields.get("contact_person"):
            contact_parts.append(fields["contact_person"].strip())
        if fields.get("contact_phone"):
            contact_parts.append(fields["contact_phone"].strip())
        if contact_parts:
            result["buyer_contact"] = " ".join(contact_parts)[:200]
        if fields.get("address"):
            result["buyer_address"] = fields["address"][:200]
        if fields.get("contact_email"):
            result["buyer_email"] = fields["contact_email"][:200]
        return result

    # ------------------------------------------------------------------
    # 字段抽取
    # ------------------------------------------------------------------

    def _extract_fields(self, content, title, stage):
        """从正文 + 标题中抽取关键字段"""
        result = {
            "project_number": None,
            "platform_number": None,
            "buyer": None,
            "agent": None,
            "budget": None,
            "deadline": None,
            "open_bid_time": None,
            "winner": None,
            "winner_amount": None,
            "contact_person": None,
            "contact_phone": None,
            "contact_email": None,
            "address": None,
            "bidding_method": None,
        }

        if not content:
            return result

        # 把可能跨行/有空格的内容清理一下
        text_clean = re.sub(r"[ \t\xa0\u3000]+", "", content)
        # 进一步: 把换行符也去掉 (这样多行内容能匹配到), 后续如果需要再恢复
        text_collapsed = re.sub(r"\s+", "", text_clean)

        # 项目编号 (招标编号)
        for pat in [
            r"招标编号[：:]\s*([A-Za-z0-9][A-Za-z0-9\-_#/]{3,40}?)(?=\s|$|\n|标段|平台)",
            r"项目编号[：:]\s*([A-Za-z0-9][A-Za-z0-9\-_#/]{3,40}?)(?=\s|$|\n|标段|平台)",
            r"采购编号[：:]\s*([A-Za-z0-9][A-Za-z0-9\-_#/]{3,40}?)(?=\s|$|\n|标段|平台)",
        ]:
            m = re.search(pat, text_clean)
            if m:
                result["project_number"] = m.group(1).strip()
                break

        # 平台交易编号
        m = re.search(r"平台交易编号[：:]\s*([A-Za-z0-9][A-Za-z0-9\-_#/]{3,40}?)(?=\s|$|\n)", text_clean)
        if m:
            result["platform_number"] = m.group(1).strip()

        # 招标人 / 采购人 / 项目业主 / 采购单位
        # 关键: 跨行匹配 (用 [\s\S]{2,200}? 而非 [^\n]), 避免换行截断
        # 截断点: 地址/联系人/电话/邮编/邮箱/"项目已具备"/"资金来源"/"地点"/"交货" 等
        STOP_AT_BUYER = r"(?:地\s*址|地\s*点|联\s*系\s*人|联\s*系\s*电\s*话|联系电话|办公电话|招\s*标\s*代\s*理|招\s*标\s*联\s*系\s*电\s*话|采\s*购\s*代\s*理|采\s*购\s*方\s*式|招\s*标\s*方\s*式|交\s*货|项\s*目\s*地\s*点|标\s*段\s*包\s*号|资\s*金\s*来\s*源|邮\s*编|邮\s*箱|E\s*-|email|\d+\s*[、，,。])"
        for pat in [
            r"招\s*标\s*人[：:]\s*([\s\S]{2,160}?)(?=\s*(?:地\s*址|地\s*点|联\s*系\s*人|联\s*系\s*电\s*话|联系电话|办公电话|招\s*标\s*代\s*理|招\s*标\s*联\s*系\s*电\s*话|采\s*购\s*代\s*理|采\s*购\s*方\s*式|招\s*标\s*方\s*式|交\s*货|项\s*目\s*地\s*点|标\s*段|资\s*金\s*来\s*源|邮\s*编|邮\s*箱|\d+\s*[、，,。]|\n\s*\n|$))",
            r"采\s*购\s*人[：:]\s*([\s\S]{2,160}?)(?=\s*(?:地\s*址|地\s*点|联\s*系\s*人|联\s*系\s*电\s*话|联系电话|办公电话|招\s*标\s*代\s*理|采\s*购\s*代\s*理|采\s*购\s*方\s*式|招\s*标\s*方\s*式|交\s*货|项\s*目\s*地\s*点|标\s*段|资\s*金\s*来\s*源|邮\s*编|邮\s*箱|\d+\s*[、，,。]|\n\s*\n|$))",
            r"采\s*购\s*单\s*位[／/]?\s*采\s*购\s*人[：:]\s*([\s\S]{2,160}?)(?=\s*(?:地\s*址|地\s*点|联\s*系\s*人|联\s*系\s*电\s*话|联系电话|办公电话|招\s*标\s*代\s*理|采\s*购\s*代\s*理|采\s*购\s*方\s*式|招\s*标\s*方\s*式|交\s*货|项\s*目\s*地\s*点|标\s*段|资\s*金\s*来\s*源|邮\s*编|邮\s*箱|\d+\s*[、，,。]|\n\s*\n|$))",
            # 无冒号模式: "招标人\n公司名\n联系电话" (中候选人公示)
            # 提取: 从"招标人"后第一个非空字符开始, 到下一个"招标人"/"联系电话"/"电话"/"招标代理"前
            r"招\s*标\s*人\s*[\n]\s*([\u4e00-\u9fa5（()][\s\S]{2,160}?)(?=\s*(?:招\s*标\s*人|招\s*标\s*代\s*理|联\s*系\s*人|联\s*系\s*电\s*话|电\s*话|招\s*标\s*联\s*系\s*电\s*话|\n\s*\n|$))",
            r"采\s*购\s*人\s*[\n]\s*([\u4e00-\u9fa5（()][\s\S]{2,160}?)(?=\s*(?:招\s*标\s*人|招\s*标\s*代\s*理|采\s*购\s*代\s*理|联\s*系\s*人|电\s*话|\n\s*\n|$))",
        ]:
            m = re.search(pat, text_clean)
            if m:
                val = m.group(1).strip()
                # 去掉所有空白字符
                val_clean = re.sub(r"\s+", "", val)
                # 排除明显截断 (单字, 如 "窑")
                if len(val_clean) < 4:
                    continue
                # 长度上限
                if len(val_clean) > 80:
                    continue
                # 排除明显错误的: 含"为"+"项目"
                if "为" in val_clean and "项目" in val_clean:
                    # 可能是"项目业主（采购人）为xxx"
                    # 尝试以"为"作为开始标记
                    after = re.split(r"为", val_clean, maxsplit=1)
                    if len(after) == 2 and len(after[1].strip()) >= 4 and len(after[1].strip()) <= 80:
                        val_clean = after[1].strip()
                # 清理尾部序号: "四、"/"一、"/数字+顿号 等
                val_clean = re.sub(r"[\d一二三四五六七八九十]+\s*[、，,。]\s*$", "", val_clean).strip()
                # 清理尾部"四、成交结果"等残留
                val_clean = re.sub(r"(四|五|六|七|八|九|十)[、，].*$", "", val_clean).strip()
                # 再次校验长度
                if len(val_clean) < 4:
                    continue
                if len(val_clean) > 80:
                    continue
                result["buyer"] = val_clean
                break

        # 代理机构 (截断点必须包含"采购人电话"/"采购人"以避免被 phone 污染)
        for pat in [
            r"招\s*标\s*代\s*理\s*机\s*构[：:]\s*([\s\S]{2,160}?)(?=\s*(?:地\s*址|联\s*系\s*人|联系电话|办公电话|邮\s*编|邮\s*箱|采\s*购\s*人|招\s*标\s*人|\n\s*\n|$))",
            r"采\s*购\s*代\s*理\s*机\s*构[：:]\s*([\s\S]{2,160}?)(?=\s*(?:地\s*址|联\s*系\s*人|联系电话|办公电话|邮\s*编|邮\s*箱|采\s*购\s*人|招\s*标\s*人|\n\s*\n|$))",
            r"(?:招\s*标\s*代\s*理|采\s*购\s*代\s*理)\s*机\s*构\s*(?:名\s*称)?[：:]\s*([\s\S]{2,160}?)(?=\s*(?:地\s*址|联\s*系\s*人|联系电话|办公电话|邮\s*编|邮\s*箱|采\s*购\s*人|招\s*标\s*人|\n\s*\n|$))",
        ]:
            m = re.search(pat, text_clean)
            if m:
                val = m.group(1).strip()
                val_clean = re.sub(r"\s+", "", val)
                # 排除错误截断: 含"采购人电话"/"采购人："
                if "采购人电话" in val_clean or "采购人：" in val_clean:
                    val_clean = re.split(r"(?:采购人电话|采购人[：:])", val_clean, maxsplit=1)[0].strip()
                # 排除"空代理机构"模式: 实际抓到的是"联系人:电话:"标签 (jj 栏目常见)
                # 表现为: val_clean 以"联系人"或"电话"开头, 后面跟"："+ 公司名
                if re.match(r"^(联系人|电话|联系人电话|地址|邮编|邮箱|采\s*购\s*人|招\s*标\s*人)[：:]", val_clean):
                    continue
                if len(val_clean) >= 4 and len(val_clean) <= 80:
                    result["agent"] = val_clean
                    break

        # 预算 / 控制价 / 最高限价
        for pat in [
            r"(?:预算金额|控制价|最高限价|拦标价|预算)[：:]\s*([\d.,]+)\s*([万千]?元|元)",
            r"(?:预算金额|控制价|最高限价)[（(]([^）)]+)[）)]\s*[：:]\s*([\d.,]+)\s*([万千]?元|元)",
        ]:
            m = re.search(pat, content)
            if m:
                if len(m.groups()) == 2:
                    amount, unit = m.group(1), m.group(2)
                else:
                    amount, unit = m.group(2), m.group(3)
                result["budget"] = f"{amount}{unit}"
                break

        # 开标时间/截止时间
        # 关键: 时间格式兼容 HH时MM分 和 HH:MM 两种写法
        # 关键修复: 竞价采购中"竞价开始时间"=开标时间, "竞价截止时间"=投标截止, 不可混淆
        for pat in [
            r"开标时间[：:]\s*([0-9]{4}年[0-9]{1,2}月[0-9]{1,2}日[0-9]{0,2}[:：时][0-9]{0,2}分?(?:\s*[0-9]{0,2}秒)?)",
            r"网上开标时间[：:]\s*([0-9]{4}年[0-9]{1,2}月[0-9]{1,2}日[0-9]{0,2}[:：时][0-9]{0,2}分?(?:\s*[0-9]{0,2}秒)?)",
            # 甘肃能化投特有: 竞价开始时间 = 开标时间
            r"竞价开始时间[：:]?\s*([0-9]{4}年[0-9]{1,2}月[0-9]{1,2}日[0-9]{0,2}[:：时][0-9]{0,2}分?)",
            r"竞价报名开始时间[：:]?\s*([0-9]{4}年[0-9]{1,2}月[0-9]{1,2}日[0-9]{0,2}[:：时][0-9]{0,2}分?)",
        ]:
            m = re.search(pat, content)
            if m:
                result["open_bid_time"] = m.group(1).strip()
                break

        # 截止时间 (投标截止/竞价截止/竞价报名截止)
        # 关键修复: 区分 deadline (截止) 和 open_bid_time (开标/开始)
        # 业务规则: 优先选 "截止" 标签; 缺截止时回退到开标时间 (在 save_bid 中)
        for pat in [
            r"投标截止时间[：:]\s*([0-9]{4}年[0-9]{1,2}月[0-9]{1,2}日[0-9]{0,2}[:：时][0-9]{0,2}分?(?:\s*[0-9]{0,2}秒)?)",
            r"竞价截止时间[：:]?\s*([0-9]{4}年[0-9]{1,2}月[0-9]{1,2}日[0-9]{0,2}[:：时][0-9]{0,2}分?)",
            r"竞价报名截止时间[：:]?\s*([0-9]{4}年[0-9]{1,2}月[0-9]{1,2}日[0-9]{0,2}[:：时][0-9]{0,2}分?)",
        ]:
            m = re.search(pat, content)
            if m:
                result["deadline"] = m.group(1).strip()
                break

        # 中标人 / 中标单位 / 成交人 / 成交单位
        for pat in [
            (r"中\s*标\s*人[：:]\s*([\s\S]{2,160}?)(?=\s*(?:地\s*址|联\s*系\s*人|联系电话|金\s*额|标\s*段\s*号|标\s*段\s*名\s*称|\n\s*\n|$))", ["中标价格", "中标单价", "中标金额", "中标人", "中标公示", "中标结果"]),
            (r"中\s*标\s*单\s*位[：:]\s*([\s\S]{2,160}?)(?=\s*(?:地\s*址|联\s*系\s*人|联系电话|金\s*额|标\s*段\s*号|标\s*段\s*名\s*称|\n\s*\n|$))", ["中标价格", "中标单价", "中标金额", "中标单位"]),
            (r"中\s*标\s*候\s*选\s*人[：:]\s*([\s\S]{2,160}?)(?=\s*(?:地\s*址|联\s*系\s*人|联系电话|\n\s*\n|$))", []),
            (r"第\s*一\s*中\s*标\s*候\s*选\s*人[：:]\s*([\s\S]{2,160}?)(?=\s*(?:地\s*址|联\s*系\s*人|联系电话|\n\s*\n|$))", []),
            (r"成\s*交\s*人[：:]\s*([\s\S]{2,160}?)(?=\s*(?:地\s*址|联\s*系\s*人|联系电话|金\s*额|\n\s*\n|$))", ["成交价格", "成交金额", "成交标准", "成交人", "成交公示", "成交结果"]),
            (r"成\s*交\s*单\s*位[：:]\s*([\s\S]{2,160}?)(?=\s*(?:地\s*址|联\s*系\s*人|联系电话|金\s*额|\n\s*\n|$))", ["成交价格", "成交金额", "成交标准", "成交单位"]),
            (r"成\s*交\s*供\s*应\s*商\s*名\s*称[：:]\s*([\s\S]{2,160}?)(?=\s*(?:地\s*址|联\s*系\s*人|联系电话|成\s*交\s*总\s*价|\n\s*\n|$))", ["成交价格", "成交金额", "成交标准"]),
            (r"拟成交人[：:]\s*([\s\S]{2,160}?)(?=\s*(?:地\s*址|联\s*系\s*人|联系电话|\n\s*\n|$))", ["成交价格", "成交金额", "成交标准"]),
        ]:
            regex, blacklist = pat
            m = re.search(regex, text_clean)
            if m:
                val = m.group(1).strip()
                val_clean = re.sub(r"\s+", "", val)
                if any(b in val_clean for b in blacklist):
                    continue
                if val_clean and len(val_clean) >= 2 and len(val_clean) <= 80:
                    result["winner"] = val_clean
                    break

        # 表格型中标结果/中标候选人公示/成交结果单位 (无明显 : 后字段)
        # 模式A: "中标单位" 作为表头列, 后面跟着公司名
        # 模式B: "中标候选人名称" 作为表头列, 后面是"排序 1" + 公司名
        # 模式C: "成交结果单位\n公司名：金额"
        if not result["winner"]:
            # 公司名正则: 以中文开头 + 含公司/厂/集团/中心/事务所/医院/学校/局/院/部/队/店/商行 等后缀
            company_re = r"([\u4e00-\u9fa5][\u4e00-\u9fa5（）()A-Za-z0-9·\-]{2,50}(?:公司|厂|集团|中心|研究所|事务所|医院|学校|局|院|部|队|店|商行|厂矿))"
            # 排除: 项目名/工程名/批次等
            EXCLUDE_KW = ("项目", "工程", "批次", "标段", "采购", "计划", "物资", "明细表", "明细", "公告", "公示", "情况说明", "需求", "预算", "方案", "合同")
            # 排除子单位后缀 (矿/分厂/医院/学校)
            SUBUNIT_SUFFIX = r"^[\u4e00-\u9fa5A-Za-z0-9]{0,15}(?:矿|分厂|分公司|医院|学校|站|队|处|所|部)$"
            # 优先: 找最后一个"中标单位"/"中标候选人名称"等表头位置, 之后第一个公司名
            for header in ["中标单位", "中标候选人名称", "中标候选人信息", "中标候选人消息", "中标人名称", "成交单位", "成交人名称", "成交结果单位", "成交供应商"]:
                positions = [mm.start() for mm in re.finditer(header, text_clean)]
                if not positions:
                    continue
                # 取最后一个表头位置 (避免正文其他位置误匹配)
                pos = positions[-1]
                # 取表头后 800 字符窗口
                window = text_clean[pos + len(header):pos + len(header) + 800]
                # 跳过平台编号 (GCTC-xxx / GCTC_xxx 等)
                # 同时跳过纯数字+元 (金额行)
                scanned = []
                for line in window.split("\n"):
                    line_clean = re.sub(r"\s+", "", line)
                    if not line_clean:
                        continue
                    # 跳过 GCTC-xxx 平台编号
                    if re.match(r"^GCTC[\-_A-Z0-9]+$", line_clean, re.I):
                        continue
                    # 跳过纯金额 (123.45 / 12345.67元 / 12345.67元)
                    if re.match(r"^[\d.,]+\s*(元|万元)?$", line_clean):
                        scanned.append(("amount", line_clean))
                        continue
                    # 跳过表头说明 (含"金额"/"元"等)
                    if "金额" in line_clean or re.search(r"^\([\u4e00-\u9fa5]+\)$", line_clean):
                        continue
                    # 跳过序号 ("1"/"2"/"3"/"001"等)
                    if re.match(r"^[\d]{1,4}$", line_clean):
                        continue
                    # 跳过包含 buyer 字段的行 (避免与 buyer 重复)
                    if result.get("buyer") and result["buyer"] in line_clean:
                        scanned.append(("other", line_clean))
                        continue
                    # 匹配公司名
                    m = re.search(company_re, line_clean)
                    if m:
                        candidate = m.group(1)
                        # 截取到 candidate 后的剩余部分, 检查是否含 EXCLUDE_KW
                        tail = line_clean[m.end():]
                        if any(kw in tail for kw in EXCLUDE_KW):
                            # 比如"甘肃能化股份有限公司靖煤能源有限公司安全生产项目" - 公司名后紧跟"项目"
                            scanned.append(("other", line_clean))
                            continue
                        # tail 是子单位后缀 (金河煤矿/分公司) - 跳过
                        if re.match(SUBUNIT_SUFFIX, tail):
                            scanned.append(("other", line_clean))
                            continue
                        if 4 <= len(candidate) <= 50:
                            scanned.append(("company", candidate))
                            break
                    scanned.append(("other", line_clean))
                # 取首个 company 候选
                for kind, val in scanned:
                    if kind == "company":
                        result["winner"] = val
                        break
                if result["winner"]:
                    break
            # 备选: "成交结果单位\n公司名：金额"  (tp 模式)
            if not result["winner"]:
                m = re.search(r"成\s*交\s*结\s*果\s*单\s*位\s*\n([\s\S]{2,200}?)(?=\n|$)", text_clean)
                if m:
                    block = m.group(1)
                    cm = re.search(company_re, block)
                    if cm:
                        cand = cm.group(1)
                        if not any(kw in cand for kw in EXCLUDE_KW):
                            result["winner"] = cand

        # 表格型中标金额 (无"中标金额"前缀, 数字直接出现在 winner 之后)
        if not result["winner_amount"] and result["winner"]:
            # 找 winner 在 text_clean 中位置, 之后找第一个金额
            wpos = text_clean.find(result["winner"])
            if wpos >= 0:
                after = text_clean[wpos + len(result["winner"]):wpos + len(result["winner"]) + 200]
                # 优先匹配: 数字 + 元/万元
                m = re.search(r"([\d,]+(?:\.\d{1,2})?)\s*(元|万元)", after)
                if m:
                    try:
                        val = float(m.group(1).replace(",", ""))
                        if val >= 1.0:
                            result["winner_amount"] = f"{m.group(1)}{m.group(2)}"
                    except ValueError:
                        pass
                else:
                    # 备选: 表格型 - 纯数字 (有2位小数, 不带单位)
                    m = re.search(r"([\d,]{3,}\.\d{2})", after)
                    if m:
                        try:
                            val = float(m.group(1).replace(",", ""))
                            if val >= 100.0:
                                result["winner_amount"] = f"{m.group(1)}元"
                        except ValueError:
                            pass

        # 中标金额 / 成交金额
        for pat in [
            r"中\s*标\s*金\s*额[：:]?\s*([\d.,]+)\s*([万千]?元)",
            r"成\s*交\s*金\s*额[：:]?\s*([\d.,]+)\s*([万千]?元)",
            r"成\s*交\s*总\s*价\s*[：:]?\s*([\d.,]+)\s*([万千]?元)",
        ]:
            m = re.search(pat, text_clean)
            if m:
                result["winner_amount"] = f"{m.group(1)}{m.group(2)}"
                break

        # 联系人 (scoped to buyer section, not any "联系人" in text)
        # 关键修复: 限定到"采购人/招标人"到"代理机构/答疑"之间, 避免抓到其他段落的联系人
        # 例如"三、答疑"段中"联系人:张磊"会被误抓
        contact_section = self._extract_buyer_section(text_clean)
        if contact_section:
            # 兼容"招标联系人"/"联系人"+"联系电话/电话/报名联系电话"组合
            # 关键: lookahead 必须包含"答疑联系人", 防止 contact_section 中"答疑联系人:张磊"被错误合并
            m = re.search(
                r"(?:招\s*标\s*联\s*系\s*人|联\s*系\s*人|采\s*购\s*联\s*系\s*人)[：:]\s*([\s\S]{1,60}?)"
                r"(?=\s*(?:电\s*话|联\s*系\s*电\s*话|报\s*名\s*联\s*系\s*电\s*话|答\s*疑\s*联\s*系\s*电\s*话|答\s*疑\s*联\s*系\s*人|招\s*标\s*联\s*系\s*电\s*话|地\s*址|邮\s*编|邮\s*箱|\n\s*\n|$))",
                contact_section,
            )
            if m:
                person = re.sub(r"\s+", "", m.group(1))
                # 截掉"女士/先生"标签
                cleaned = re.sub(r"(?:女士|先生)", "", person).strip("，,。 ")
                if cleaned and len(cleaned) <= 30:
                    result["contact_person"] = cleaned

        # 联系电话 (scoped to buyer section)
        if contact_section:
            # 优先: "报名联系电话" / "招标联系电话" / "联系电话" 标签
            m = re.search(
                r"(?:报\s*名\s*联\s*系\s*电\s*话|招\s*标\s*联\s*系\s*电\s*话|联\s*系\s*电\s*话|联\s*系\s*方\s*式|电\s*话|办\s*公\s*电\s*话|手\s*机|移\s*动\s*电\s*话)[：:]?\s*"
                r"([0-9\-\s]{7,30}?)(?=\s*(?:答\s*疑\s*联\s*系\s*电\s*话|电\s*子\s*信\s*箱|电\s*子\s*邮\s*件|邮\s*箱|E\s*-|email|地\s*址|邮\s*编|\n\s*\n|$))",
                contact_section,
            )
            if m:
                phone = re.sub(r"\s+", "", m.group(1))
                if len(phone) >= 7:
                    result["contact_phone"] = phone[:30]

        # 邮箱 (从整篇 content 找 - 一般不会冲突)
        m = re.search(r"[\w\.\-]+@[\w\.\-]+\.[A-Za-z]{2,}", content)
        if m:
            result["contact_email"] = m.group(0).strip()

        # 地址 (scoped to buyer section, 防止污染)
        if contact_section:
            m = re.search(
                r"地\s*址[：:]\s*([\s\S]{2,80}?)(?=\s*(?:招\s*标\s*联\s*系\s*人|采\s*购\s*联\s*系\s*人|联\s*系\s*人|报\s*名\s*联\s*系\s*电\s*话|联\s*系\s*电\s*话|邮\s*编|邮\s*箱|电\s*子\s*信\s*箱|答\s*疑\s*联\s*系\s*人|\n\s*\n|$))",
                contact_section,
            )
            if m:
                addr = m.group(1)
                # 清理换行/制表/零宽
                addr = re.sub(r"[\n\r\t\u200c\u200b\u200d\ufeff]+", "", addr)
                # 清理所有空白
                addr = re.sub(r"\s+", "", addr)
                if 2 <= len(addr) <= 80:
                    result["address"] = addr

        # 采购方式 (从栏目推断, 不再从正文)
        if self._current_column and self._current_column in self.COLUMNS:
            col_method = self.COLUMNS[self._current_column][4]
            if col_method:
                result["bidding_method"] = col_method

        return result

    def _extract_buyer_section(self, text_clean):
        """从清洗后的文本中提取"采购人/招标人"段 (在"招标代理机构"之前),
        用于限制联系人/电话/地址的提取范围, 避免抓到答疑/无关段落的联系人.

        关键: 段落截止点必须选"答疑联系电话"(最晚的Q&A标签), 这样"报名联系电话"(买方的)
        才能被包含进来. 若截止点选"答疑联系人"(更早), 则会漏掉"报名联系电话".

        Returns: 段落字符串 (str) 或 None
        """
        if not text_clean:
            return None
        # 关键修复: 找"采购人/招标人/项目业主"标签, 然后截到"招标代理机构"或"答疑联系电话"或"行业主管部门"
        # 兼容常见标签 (允许中间有空格)
        m = re.search(
            r"(?:采\s*购\s*人|招\s*标\s*人|采\s*购\s*单\s*位|项\s*目\s*业\s*主|建\s*设\s*单\s*位|发\s*包\s*人|业\s*主)[：:]",
            text_clean,
        )
        if not m:
            return None
        start = m.start()
        # 关键: 截止点必须选"答疑联系电话"作为优先 (它出现得最晚, 但能包含"报名联系电话")
        # 如果有"答疑联系电话" → 用它作为截止点 (覆盖了"答疑联系人"和"报名联系电话")
        # 如果没有"答疑联系电话" → 才退而求其次用"答疑联系人"作为截止点
        end_m = None
        for end_pat in [
            r"答\s*疑\s*联\s*系\s*电\s*话",   # 最晚 (优先)
            r"答\s*疑\s*联\s*系\s*人",       # 中等
            r"招\s*标\s*代\s*理\s*机\s*构",  # 没有 Q&A 但有代理
            r"采\s*购\s*代\s*理\s*机\s*构",
            r"代\s*理\s*机\s*构",
            r"行\s*业\s*主\s*管\s*部\s*门",
            r"纪\s*检\s*监\s*察",
            r"公\s*告\s*附\s*件",
        ]:
            em = re.search(end_pat, text_clean[start:])
            if em:
                if end_m is None or em.start() > end_m.start():
                    end_m = em
        if end_m:
            return text_clean[start:start + end_m.start()]
        # 兜底: 截到 250 字符 (足够包含"采购人"到"报名联系电话")
        return text_clean[start:start + 250]

    def _parse_title(self, title_raw):
        """从标题中提取阶段 ([xxx公告]) 和清理后标题.

        清理规则:
        1. 提取首个匹配的阶段标签 (如 [招标公告]/[中标结果公告]) 到 stages_found
        2. 移除所有方括号内容 (包括栏目前缀 [gkzb]/[公开招标]/[竞争性磋商] 等)
        3. 保留真实标题文字

        Returns:
            (stage, title_clean) - stage 是阶段名(如"招标公告"), title_clean 是不含阶段后缀的标题
        """
        if not title_raw:
            return None, title_raw

        # 匹配 [xxx] 的内容 (允许嵌套以外的任意字符)
        bracket_re = re.compile(r"\[([^\[\]]+)\]")
        stages_found = []
        for m in bracket_re.finditer(title_raw):
            seg = m.group(1).strip()
            if seg in self.STAGE_BID_TYPE:
                stages_found.append(seg)

        # 主体阶段 = 第一个匹配的 stage
        stage = stages_found[0] if stages_found else None

        # 移除所有方括号内容 (包括栏目前缀 [gkzb]、[公开招标]、[竞争性磋商]、[重发公告] 等)
        # 这是关键: 不再做白名单过滤, 直接清空, 避免残留
        title_clean = bracket_re.sub("", title_raw)
        # 兜底: 处理全角方括号【】
        title_clean = re.sub(r"【[^【】]*】", "", title_clean)
        # 清理多余空白
        title_clean = re.sub(r"\s+", " ", title_clean).strip()
        return stage, title_clean

    def _extract_attachments(self, soup, page_url):
        """提取附件链接.

        附件的几种存在形式:
        1. 嵌在正文 <p> 中: "附件：<img><a href="/TPFrame/.../xxx.rar">name</a>"
        2. 单独段落中的 <a href="...rar|zip|docx?|xlsx?|pdf">...</a>
        """
        from urllib.parse import urljoin
        # 解析 base url (不带文件名, 含目录)
        parsed = urllib.parse.urlparse(page_url)
        base_dir = f"{parsed.scheme}://{parsed.netloc}{os.path.dirname(parsed.path)}/"

        attachments = []
        seen = set()

        def _resolve(href):
            if not href:
                return None
            if href.startswith("http"):
                return href
            if href.startswith("//"):
                return "https:" + href
            if href.startswith("/"):
                return "https://www.gsnhcg.com" + href
            return urljoin(base_dir, href)

        # 1. 优先: 正文中"附件："段
        content_el = soup.select_one("div#infoContentM")
        if content_el:
            for a in content_el.select("a"):
                href = a.get("href", "").strip()
                text = a.get_text(strip=True)
                if not href or not text:
                    continue
                # 排除"我要投标"/"查看"等导航链接
                if not re.search(r"\.(?:rar|zip|docx?|xlsx?|pdf|png|jpg|jpeg|bmp|gif|7z|tar|gz|ceb|ofd)(?:\?|$|#)", href, re.I):
                    continue
                full = _resolve(href)
                if full and full not in seen:
                    seen.add(full)
                    attachments.append({"name": text, "url": full})
            # 兜底: 找所有 href 含 /TPFrame/ 或 /uploadfile/ 的链接
            if not attachments:
                for a in content_el.select("a"):
                    href = a.get("href", "").strip()
                    if "/TPFrame/" in href or "/uploadfile/" in href or "/attach" in href.lower():
                        full = _resolve(href)
                        text = a.get_text(strip=True) or os.path.basename(urllib.parse.urlparse(href).path)
                        if full and full not in seen:
                            seen.add(full)
                            attachments.append({"name": text, "url": full})

        # 2. 兜底: enclosure-list (虽然基本没有, 但保留)
        for u in soup.select("ul.enclosure-list"):
            for li in u.select("li"):
                a = li.select_one("a")
                if not a:
                    continue
                href = a.get("href", "").strip()
                text = a.get_text(strip=True) or os.path.basename(urllib.parse.urlparse(href).path)
                full = _resolve(href)
                if full and full not in seen:
                    seen.add(full)
                    attachments.append({"name": text, "url": full})

        return attachments

    # ------------------------------------------------------------------
    # 辅助
    # ------------------------------------------------------------------

    def _parse_date(self, s):
        if not s:
            return None
        s = str(s).strip()
        s = re.sub(r"[/年.]+", "-", s)
        s = s.replace("月", "-").replace("日", "").replace("号", "")
        m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
        if not m:
            return None
        try:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if 2000 <= y <= 2099 and 1 <= mo <= 12 and 1 <= d <= 31:
                return f"{y:04d}-{mo:02d}-{d:02d}"
        except Exception:
            return None
        return None

    def build_bid_data(self, list_item, detail_data):
        """整合列表项 + 详情数据, 生成完整的 bid_data 字典 (送 save_bid)."""
        data = dict(detail_data) if detail_data else {}
        # 列表项 URL/日期覆盖 (但不要覆盖详情解析出的 cleaned title)
        if list_item.get("url"):
            data["url"] = list_item["url"]
        if list_item.get("publish_date") and not data.get("publish_date"):
            data["publish_date"] = list_item["publish_date"]
        # 标题: 优先用 detail 解析出的 cleaned title, 缺失才用 list
        if not data.get("title") or data["title"] == data.get("title_raw"):
            data["title"] = list_item.get("title", data.get("title", ""))
        # 阶段: 优先用 detail 中的, 缺失从原始标题解析
        raw_title = data.get("title_raw") or list_item.get("title", "")
        stage, _ = self._parse_title(raw_title)
        if stage:
            data["bid_type"] = self.STAGE_BID_TYPE.get(stage, data.get("bid_type"))
            data["bid_phase"] = self.STAGE_BID_PHASE.get(stage, data.get("bid_phase"))
        # 栏目 -> bid_type / bidding_method 兜底
        if self._current_column and self._current_column in self.COLUMNS:
            _, col_name, phase_default, type_default, method_default = self.COLUMNS[self._current_column]
            data.setdefault("bid_phase", phase_default)
            data.setdefault("bid_type", type_default)
            data.setdefault("bidding_method", method_default)
        return data

    # ------------------------------------------------------------------
    # 主循环: 逐栏目 + 逐页
    # ------------------------------------------------------------------

    def run(self, max_pages=5, start_date=None, **kwargs):
        """
        逐栏目采集。

        kwargs:
            columns: 指定栏目 key 列表 (逗号分隔字符串或列表)
        """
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

        logger.info(f"[{self.name}] 开始采集, 共 {len(columns)} 个栏目: {', '.join(self.COLUMNS[c][1] for c in columns)}")

        total_saved = 0
        for i, column_key in enumerate(columns, 1):
            if self._should_stop():
                logger.info(f"[{self.name}] 收到停止信号, 终止采集")
                break

            column_name = self.COLUMNS[column_key][1]
            self._current_column = column_key
            logger.info(f"[{self.name}] ({i}/{len(columns)}) 栏目: {column_name} ({column_key})")

            kwargs["column"] = column_key
            try:
                saved = self._run_single_column(max_pages=max_pages, start_date=start_date, **kwargs)
                total_saved += saved
                logger.info(f"[{self.name}] 栏目 {column_name} 完成, 本次保存 {saved} 条")
            except Exception as e:
                logger.error(f"[{self.name}] 栏目 {column_name} 采集失败: {e}")
                import traceback
                logger.debug(traceback.format_exc())
                continue

        logger.info(f"[{self.name}] 全部栏目采集完成, 共保存 {total_saved} 条")
        return total_saved

    def _run_single_column(self, max_pages=5, start_date=None, **kwargs):
        """单栏目多页采集 (不复用 base.run 因为已经做了多栏目外层)."""
        from datetime import date as _date, datetime as _dt
        cutoff_date = None
        if start_date:
            if isinstance(start_date, _date):
                cutoff_date = start_date
            else:
                try:
                    cutoff_date = _dt.strptime(str(start_date)[:10], "%Y-%m-%d").date()
                except (ValueError, TypeError):
                    cutoff_date = None
        cutoff_str = cutoff_date.isoformat() if cutoff_date else "-"
        logger.info(f"[{self.name}] 栏目 {self.COLUMNS[self._current_column][1]} 开始采集, 最大 {max_pages} 页, 起始日期: {cutoff_str}")

        total_saved = 0
        for page in range(1, max_pages + 1):
            if self._should_stop():
                break
            logger.info(f"[{self.name}] 栏目 {self.COLUMNS[self._current_column][1]} 第 {page} 页")
            html = self.fetch_list(page=page, **kwargs)
            if not html:
                logger.warning(f"[{self.name}] 第 {page} 页获取失败, 跳过")
                continue
            items = self.parse_list(html)
            logger.info(f"[{self.name}] 第 {page} 页解析到 {len(items)} 条")

            # 日期过滤
            if cutoff_date and items:
                kept = []
                for it in items:
                    pub = it.get("publish_date")
                    if pub:
                        try:
                            d = _dt.strptime(pub, "%Y-%m-%d").date()
                            if d < cutoff_date:
                                continue
                        except ValueError:
                            pass
                    kept.append(it)
                items = kept

            for it in items:
                if self._should_stop():
                    break
                url = it.get("url")
                if not url:
                    continue
                detail_html = self.fetch_detail(url)
                if not detail_html:
                    logger.warning(f"[{self.name}] 详情获取失败: {url}")
                    continue
                detail_data = self.parse_detail(detail_html, url)
                if not detail_data:
                    continue
                bid_data = self.build_bid_data(it, detail_data)
                # 标记栏目
                bid_data["category_tag"] = self.COLUMNS[self._current_column][1]
                # 入库
                if self.save_bid(bid_data):
                    total_saved += 1
                import time as _t
                _t.sleep(0.3)

        return total_saved
