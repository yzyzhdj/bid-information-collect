"""回填「江西省公共资源交易平台」历史 open_bid_time 缺失的记录

根因: jiangxi_spider 旧正则只匹配 "开启时间/开标时间/磋商时间/谈判时间"
      (4字关键词), 不匹配 "X、开启 [date]" 或 "开启 [date]" 格式
      (2字关键词, 实际项目常见, 例如"五、开启 2026年07月03日 09点00分")

修复策略:
  1. 对所有 source='江西省公共资源交易平台' 且 open_bid_time 为空的记录
  2. 从 content 重抽, 使用与 spider 同步的 5 条正则 (含新加的"开启"格式)
  3. 抽取到则 UPDATE 库, 抽不到保持原状

用法:
    python backfill_jiangxi_open_bid_time.py --dry-run            # 只预览
    python backfill_jiangxi_open_bid_time.py --dry-run --limit=5  # 预览前 5 条
    python backfill_jiangxi_open_bid_time.py --yes                # 实际更新
    python backfill_jiangxi_open_bid_time.py --ids=1,2,3 --yes     # 只处理指定 ID
"""
import argparse
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bid_collector.db.mysql_helper import db_manager


SOURCE_NAME = "江西省公共资源交易平台"

# 与 jiangxi_spider._parse_detail 同步的正则
PATTERNS_OPEN_BID = [
    # 1) 原始 4 关键词 + 分隔符
    r"(?:开标时间|磋商时间|开启时间|谈判时间)[：:\s]+([12]\d{3}[\s\-年/.]\d{1,2}[\s月/.]\d{1,2}\s*日?\s*\d{1,2}\s*[：:点时]\s*\d{1,2}\s*分?)",
    # 2) 提交投标文件截止时间、开标时间和地点
    r"提交投标文件截止时间[、，]开标时间和地点\s*([12]\d{3}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*\d{1,2}\s*点\s*\d{1,2}\s*分?)",
    # 3) "X、提交...截止时间、磋商时间和地点"
    r"[四五六七八九十]、[、\s]*提交(?:\s*响应\s*文件)?\s*截止时间[、，\s\S]{0,30}?([12]\d{3}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*\d{1,2}\s*点\s*\d{1,2}\s*分?)",
    # 4) 新加: "[小节]、开启 2026年X月X日 HH点MM分" (无"时间"二字)
    r"[一二三四五六七八九十]+、[\s\u3000]*开启[\s\u3000]+([12]\d{3}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*\d{1,2}\s*点\s*\d{1,2}\s*分?)",
    # 5) 兜底: "开启 2026年X月X日 HH点MM分" (无"时间"无小节)
    r"开启[\s\u3000]+([12]\d{3}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*\d{1,2}\s*点\s*\d{1,2}\s*分?)",
]

PATTERNS_DEADLINE = [
    r"(?:响应文件(?:提交)?截止时间|提交响应文件截止时间|投标截止时间)[：:]\s*([0-9\-:\s年月日时分点]{8,40})",
    r"提交投标文件截止时间[、，]开标时间和地点\s*([0-9\-:\s年月日时分点]{8,40})",
    r"[四五六七八九十]、[、\s]*提交(?:\s*响应\s*文件)?\s*截止时间[、，\s\S]{0,30}?([12]\d{3}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*\d{1,2}\s*点\s*\d{1,2}\s*分?)",
    r"提交\s*响应\s*文件\s*截止时间.{0,100}?([12]\d{3}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日)",
]


def strip_html(html: str) -> str:
    if not html:
        return ""
    # 去掉 HTML 标签
    s = re.sub(r"<[^>]+>", " ", html)
    # 把全角空格/不间断空格转为普通空格
    s = s.replace("\u3000", " ").replace("\xa0", " ")
    # 多空格压成单空格
    s = re.sub(r"\s+", " ", s)
    return s


def extract_open_bid_time(plain: str) -> str | None:
    for pat in PATTERNS_OPEN_BID:
        m = re.search(pat, plain)
        if m:
            return m.group(1).strip()[:50]
    return None


def extract_deadline(plain: str) -> str | None:
    for pat in PATTERNS_DEADLINE:
        m = re.search(pat, plain)
        if m:
            return m.group(1).strip()[:50]
    return None


def main():
    parser = argparse.ArgumentParser(
        description=f"回填 [{SOURCE_NAME}] 历史 open_bid_time 缺失记录"
    )
    parser.add_argument("--ids", type=str, default="", help="只处理指定 ID (逗号分隔)")
    parser.add_argument("--limit", type=int, default=0, help="最多处理 N 条")
    parser.add_argument("--dry-run", action="store_true", help="只预览, 不写入数据库")
    parser.add_argument("--yes", action="store_true", help="跳过确认提示")
    args = parser.parse_args()

    print("=" * 70)
    print(f"回填 [{SOURCE_NAME}] open_bid_time")
    print("=" * 70)
    print(f"参数: ids={args.ids or '全部'}, limit={args.limit or '无'}, dry_run={args.dry_run}")
    print()

    # 1. 先看 open_bid_time 为空的总数
    conditions = [
        "source = %s",
        "(open_bid_time IS NULL OR TRIM(open_bid_time) = '')",
    ]
    params = [SOURCE_NAME]

    if args.ids:
        id_list = [int(x.strip()) for x in args.ids.split(",") if x.strip().isdigit()]
        if id_list:
            placeholders = ",".join(["%s"] * len(id_list))
            conditions.append(f"id IN ({placeholders})")
            params.extend(id_list)

    where_clause = "WHERE " + " AND ".join(conditions)
    limit_clause = f"LIMIT {args.limit}" if args.limit else ""
    sql = f"""
        SELECT id, title, deadline, open_bid_time, content
        FROM bid_info {where_clause} ORDER BY id {limit_clause}
    """

    rows = db_manager.query_all(sql, tuple(params))
    total = len(rows)
    print(f"[1] 待处理 (open_bid_time 为空): {total} 条")
    if not total:
        print("没有数据, 退出")
        return

    # 2. 抽取
    fixes = []  # (id, old, new, title, hit_pattern)
    no_change = []
    for r in rows:
        plain = strip_html(r.get("content", ""))
        new_open = extract_open_bid_time(plain)
        if new_open and new_open != (r.get("open_bid_time") or ""):
            fixes.append((r["id"], r.get("open_bid_time") or "", new_open, r.get("title", ""), "open_bid_time"))
        else:
            no_change.append(r["id"])

    print(f"[2] 可补全: {len(fixes)} 条, 无变化: {len(no_change)} 条")
    print()

    # 3. 预览
    if fixes:
        print("[3] 预览前 10 条:")
        for fid, old, new, title, _ in fixes[:10]:
            w(f"  #{fid:6d} {old!r:25s} -> {new!r:30s} | {title[:55]}")
        if len(fixes) > 10:
            print(f"  ... (共 {len(fixes)} 条)")
        print()

    if args.dry_run:
        print("=" * 70)
        print("DRY-RUN 模式, 数据库未修改")
        print("去掉 --dry-run 并加 --yes 实际更新")
        print("=" * 70)
        return

    if not args.yes:
        confirm = input(f"\n确认更新 {len(fixes)} 条? (yes/no): ").strip().lower()
        if confirm not in ("yes", "y"):
            print("已取消")
            return

    print()
    print("[4] 开始更新...")
    start = time.time()
    updated = 0
    failed = 0
    for fid, old, new, title, _ in fixes:
        try:
            db_manager.execute(
                "UPDATE bid_info SET open_bid_time = %s WHERE id = %s",
                (new, fid),
            )
            updated += 1
        except Exception as e:
            failed += 1
            print(f"    ❌ #{fid}: {e}")

    elapsed = time.time() - start
    print()
    print("=" * 70)
    print(f"完成! 耗时 {elapsed:.2f}s")
    print(f"  修复: {updated} 条")
    print(f"  失败: {failed} 条")
    print(f"  无需修改: {len(no_change)} 条")
    print("=" * 70)

    # 5. 验证
    print()
    print("[5] 验证 - 剩余 open_bid_time 为空的记录数:")
    rows = db_manager.query_all("""
        SELECT COUNT(*) as cnt FROM bid_info
        WHERE source = %s AND (open_bid_time IS NULL OR TRIM(open_bid_time) = '')
    """, (SOURCE_NAME,))
    print(f"    剩余: {rows[0]['cnt']} 条")


if __name__ == "__main__":
    main()
