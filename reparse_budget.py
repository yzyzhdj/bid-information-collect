"""重新解析 bid_info 历史数据的 budget 字段
- 读取 content 字段
- 用新的统一提取器重新提取 budget
- 重新提取后: 与旧值对比, 写入更精确的值 (或非空时跳过)
- 支持 --source 过滤 / --only-empty (仅处理 budget 为空的) / --limit / --dry-run
- 实时打印进度
"""
import sys
import time
import argparse
from datetime import datetime

sys.path.insert(0, "e:/bid-information-collect")

from bid_collector.db.mysql_helper import db_manager
from bid_collector.utils.extractor import extract_budget_from_text, BUDGET_KEYS_LIST

BANNER = "=" * 60

# 空/无效值判断
EMPTY_VALUES = {"", None, "-", "—", "无", "/", "暂无", "无数据"}


def is_empty(v):
    if v is None:
        return True
    s = str(v).strip()
    return not s or s in EMPTY_VALUES


def fetch_bids(source=None, only_empty=True, limit=None, ids=None):
    """查询需要 re-parse 的 bid_info 记录"""
    sql = "SELECT id, source, title, budget, content FROM bid_info WHERE 1=1"
    params = []
    if ids:
        sql += f" AND id IN ({','.join(['%s'] * len(ids))})"
        params.extend(ids)
    if source:
        sql += " AND source = %s"
        params.append(source)
    if only_empty:
        sql += " AND (budget IS NULL OR budget = '' OR budget IN ('-', '—', '无', '/', '暂无', '无数据'))"
    sql += " ORDER BY id DESC"
    if limit:
        sql += f" LIMIT {int(limit)}"
    return db_manager.query_all(sql, params) if params else db_manager.query_all(sql)


def update_budget(bid_id, new_budget, dry_run=False):
    if dry_run:
        return True
    sql = "UPDATE bid_info SET budget = %s WHERE id = %s"
    return db_manager.execute(sql, (new_budget, bid_id))


def truncate(s, n=80):
    s = str(s or "")
    return s[:n] + "..." if len(s) > n else s


def main():
    parser = argparse.ArgumentParser(
        description="重新解析 bid_info.budget 字段",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  # 预览所有 budget 为空的记录将提取什么 (不写库)
  python reparse_budget.py --only-empty --dry-run

  # 实际写入: 只处理 budget 为空的记录
  python reparse_budget.py --only-empty

  # 重新解析某来源的所有记录 (覆盖原有 budget)
  python reparse_budget.py --source=ccgp

  # 指定 ID 处理
  python reparse_budget.py --ids=100,200,300

  # 限制条数
  python reparse_budget.py --limit=100
        """,
    )
    parser.add_argument("--source", type=str, help="只处理指定来源的标讯 (ccgp/ggzy/lanzhou/jiangxi/qhggzy)")
    parser.add_argument("--ids", type=str, help="指定 id 列表, 逗号分隔")
    parser.add_argument("--limit", type=int, help="限制处理条数")
    parser.add_argument("--only-empty", action="store_true", default=True, help="只处理 budget 为空的记录 (默认)")
    parser.add_argument("--all", dest="only_empty", action="store_false", help="处理所有记录, 覆盖已有 budget")
    parser.add_argument("--dry-run", action="store_true", help="预览, 不写库")
    parser.add_argument("--yes", action="store_true", help="跳过确认")
    args = parser.parse_args()

    print(BANNER)
    print("🔧 重新解析 budget 字段")
    print(BANNER)

    # 1) 查询需要处理的记录
    ids = None
    if args.ids:
        try:
            ids = [int(x.strip()) for x in args.ids.split(",") if x.strip()]
        except ValueError:
            print("❌ --ids 格式错误, 应该是逗号分隔的整数")
            return 1

    print(f"📊 查询条件: source={args.source or '全部'}, only_empty={args.only_empty}, "
          f"limit={args.limit or '无'}, dry_run={args.dry_run}")

    rows = fetch_bids(source=args.source, only_empty=args.only_empty, limit=args.limit, ids=ids)
    if not rows:
        print("✅ 没有需要处理的记录")
        return 0

    print(f"🔍 找到 {len(rows)} 条记录待处理")
    if not args.dry_run and not args.yes:
        print(f"\n⚠️  即将更新 {len(rows)} 条记录的 budget 字段, 确认吗? (输入 YES 继续)")
        confirm = input().strip()
        if confirm != "YES":
            print("❌ 已取消")
            return 0

    # 2) 逐条处理
    updated = 0
    unchanged = 0
    failed = 0
    no_match = 0
    t0 = time.time()
    for i, row in enumerate(rows, 1):
        bid_id = row["id"]
        title = truncate(row.get("title"), 50)
        old_budget = row.get("budget")
        content = row.get("content") or ""
        source = row.get("source")

        new_budget = extract_budget_from_text(content)

        # 进度
        if i % 50 == 0 or i == 1 or i == len(rows):
            print(f"  [{i}/{len(rows)}] 处理中...")

        if new_budget is None:
            no_match += 1
            continue

        if not is_empty(old_budget) and str(old_budget).strip() == new_budget:
            unchanged += 1
            continue

        ok = update_budget(bid_id, new_budget, dry_run=args.dry_run)
        if ok:
            updated += 1
            # 实时打印更新
            prefix = "[DRY]" if args.dry_run else "[UPD]"
            old_str = "(空)" if is_empty(old_budget) else old_budget
            print(f"  {prefix} #{bid_id} {source:8s} {title}")
            print(f"        budget: {old_str} -> {new_budget}")
        else:
            failed += 1
            print(f"  ❌ #{bid_id} 更新失败")

    elapsed = time.time() - t0
    print()
    print(BANNER)
    print(f"✅ 完成! 耗时 {elapsed:.1f}s")
    print(f"  📝 更新: {updated} 条")
    print(f"  ⏭️  已是新值: {unchanged} 条")
    print(f"  ❓ 无匹配: {no_match} 条")
    print(f"  ❌ 失败: {failed} 条")
    print(f"  📊 总计: {len(rows)} 条")
    if args.dry_run:
        print()
        print("⚠️  这是 DRY RUN 模式, 没有任何修改写入数据库")
        print("   去掉 --dry-run 参数并加 --yes 以实际更新")
    print(BANNER)
    return 0


if __name__ == "__main__":
    sys.exit(main())
