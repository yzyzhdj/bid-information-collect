"""reparse 修复吉林省 buyer 异常数据 (2-3 字人名误匹配).

根因: jilin_spider 早期版本 _extract_buyer_from_jl 在 zqyjgg (单一来源公示) 类型
      公告中, 因 "采购人" 标签同时出现在两个地方 (一、项目信息段 + 五、联系方式段),
      误捕获"五、联系方式"段下的"1.采购人\\n联 系 人：xxx"中的联系人姓名为 buyer.

      典型错误: id=666343 buyer='吴妍霏' (实际应为 '吉林省公安厅交通管理局')
                id=666342 buyer='王兆勇' (实际应为 '吉林省公安厅...')
      影响: 27 条 zqyjgg + 4 条 fbgg, 总 31 条
      后果: DeepSeek 补全时查"吴妍霏"等人名, 必然查无信息 → buyer_profile 为空

修复策略:
  1. 找所有 buyer 长度 2-3 字 (疑似人名) 的吉林记录
  2. 从 content 重新调用 jilin_spider._extract_buyer_from_jl
  3. 若新值与旧值不同, 写入并触发 DeepSeek 补全 (用同步模式)

用法:
    python reparse_jl_buyer.py --dry-run            # 只预览
    python reparse_jl_buyer.py --dry-run --limit=5  # 预览前 5 条
    python reparse_jl_buyer.py --yes                # 实际更新
"""
import argparse
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bid_collector.db.mysql_helper import db_manager
from bid_collector.spiders.jilin_spider import JilinSpider

SOURCE_NAME = "吉林省公共资源交易中心"

# 模拟 jilin_spider.parse_detail 的 content_text 构造 (与 jilin_spider.py 一致)
def _build_content_text(content_html: str) -> str:
    if not content_html:
        return ""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(content_html, "lxml")

    # 0) 噪声清理
    for sel in ["div.r_links", "div.share", "div.print", "div.toolbar",
                "span.ydcs", "div[class*='share']", "div[class*='tool']"]:
        for el in soup.select(sel):
            el.decompose()
    for tag in soup.find_all(["div", "span", "label", "p"]):
        txt = tag.get_text(strip=True)
        if not txt or len(txt) > 80:
            continue
        if re.fullmatch(r"(?:发布日期[:：]?\S*\s*)?(?:来源[:：]?\s*)?(?:阅读次数[:：]\s*)?(?:字体[:：]?)?(?:分享[:：]?)?(?:\[\s*\])?(?:\s*(?:分享|打印|关闭|字体))*\s*", txt):
            tag.decompose()
            continue
        if txt in ("来源：", "阅读次数：", "字体：", "分享：", "我要打印", "打印", "关闭"):
            tag.decompose()
            continue
        if re.fullmatch(r"发布日期[:：]\s*\d{4}[-/]\d{1,2}[-/]\d{1,2}", txt):
            tag.decompose()
            continue

    text_div = soup.select_one("div.c_main")
    if not text_div or len(text_div.get_text(strip=True)) <= 100:
        text_div = soup.select_one("body")
    if not text_div:
        return ""

    text = text_div.get_text("\n", strip=True)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{2,}", "\n", text).strip()
    text = re.sub(
        r"发布日期[:：]\s*\d{4}[-/]\d{1,2}[-/]\d{1,2}\s*"
        r"(?:来源[:：]\s*)?(?:阅读次数[:：]\s*)?"
        r"(?:字体[:：]?)\s*(?:\[\s*\])?\s*"
        r"(?:分享[:：]?\s*)?", "", text,
    )
    text = re.sub(r"\n?\s*来源[:：]\s*\n", "\n", text)
    text = re.sub(r"\n?\s*阅读次数[:：]\s*\n", "\n", text)
    text = re.sub(r"\n?\s*字体[:：]?\s*(?:\[\s*\])?\s*分享[:：]?\s*\n", "\n", text)
    text = re.sub(r"\n{2,}", "\n", text).strip()
    return text


def main():
    parser = argparse.ArgumentParser(description=f"修复 {SOURCE_NAME} 历史 buyer 误匹配记录")
    parser.add_argument("--ids", type=str, default="", help="只处理指定 ID (逗号分隔)")
    parser.add_argument("--limit", type=int, default=0, help="最多处理 N 条")
    parser.add_argument("--dry-run", action="store_true", help="只预览, 不写入数据库")
    parser.add_argument("--yes", action="store_true", help="跳过确认提示")
    args = parser.parse_args()

    print("=" * 70)
    print(f"修复 [{SOURCE_NAME}] buyer 误匹配")
    print("=" * 70)
    print(f"参数: ids={args.ids or '全部'}, limit={args.limit or '无'}, dry_run={args.dry_run}")
    print()

    # 1) 总览
    row = db_manager.query_one("""
        SELECT COUNT(*) AS cnt FROM bid_info
        WHERE source = %s AND bid_type = '其他公告'
          AND CHAR_LENGTH(buyer) BETWEEN 2 AND 3
    """, (SOURCE_NAME,))
    print(f"[1] 当前 {SOURCE_NAME} 中 zqyjgg (其他公告) buyer 长度 2-3 字 (疑似联系人姓名误匹配) 共 {row['cnt']} 条")
    print()

    # 2) 构建查询
    conditions = [
        "source = %s",
        "bid_type = '其他公告'",      # 只处理 zqyjgg (其他公告), 废标公告 buyer 实际是经手人
        "CHAR_LENGTH(buyer) BETWEEN 2 AND 3",
    ]
    params = [SOURCE_NAME]
    if args.ids:
        id_list = [int(x.strip()) for x in args.ids.split(",") if x.strip().isdigit()]
        if id_list:
            placeholders = ",".join(["%s"] * len(id_list))
            conditions.append(f"id IN ({placeholders})")
            params.extend(id_list)

    where = " AND ".join(conditions)
    sql = f"SELECT id, content, buyer FROM bid_info WHERE {where} ORDER BY id"
    if args.limit:
        sql += f" LIMIT {args.limit}"
    rows = db_manager.query_all(sql, tuple(params))
    print(f"[2] 待处理: {len(rows)} 条")
    print()

    if not rows:
        print("没有需要处理的记录")
        return

    # 3) 逐条 reparse
    spider = JilinSpider.__new__(JilinSpider)  # 绕过 __init__, 不创建 session
    fixed = 0
    unchanged = 0
    failed = 0
    for r in rows:
        bid_id = r["id"]
        old_buyer = r["buyer"]
        content = r.get("content") or ""
        text = _build_content_text(content)
        if not text:
            print(f"  id={bid_id}: content 为空, 跳过")
            failed += 1
            continue

        new_buyer = spider._extract_buyer_from_jl(text)
        if not new_buyer:
            print(f"  id={bid_id}: 重新提取仍为空 (旧={old_buyer!r})")
            unchanged += 1
            continue

        if new_buyer == old_buyer:
            print(f"  id={bid_id}: 新旧值一致 ({old_buyer!r}), 跳过")
            unchanged += 1
            continue

        if args.dry_run:
            print(f"  id={bid_id}: 旧 {old_buyer!r} -> 新 {new_buyer!r}")
            fixed += 1
        else:
            try:
                db_manager.execute(
                    "UPDATE bid_info SET buyer = %s WHERE id = %s",
                    (new_buyer, bid_id),
                )
                # 同步触发 DeepSeek 补全 (用 sync 模式, 不依赖异步线程)
                try:
                    from bid_collector.spiders.profile_enricher import enrich_bid_record
                    enrich_bid_record(bid_id, async_mode=False)
                except Exception as e:
                    print(f"    [警告] DeepSeek 补全失败: {e}")
                print(f"  id={bid_id}: 旧 {old_buyer!r} -> 新 {new_buyer!r}  ✓")
                fixed += 1
            except Exception as e:
                print(f"  id={bid_id}: 更新失败: {e}")
                failed += 1

    print()
    print("=" * 70)
    print(f"完成: 修复 {fixed} 条, 不变 {unchanged} 条, 失败 {failed} 条")


if __name__ == "__main__":
    main()
