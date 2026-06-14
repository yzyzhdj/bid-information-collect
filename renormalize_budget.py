"""归一化历史 budget / max_price / win_amount 字段为 '万元' 格式
智能检测: 自动跳过已经格式化正确的记录, 只更新'格式会变化'的
用法:
    python renormalize_budget.py --dry-run
    python renormalize_budget.py --yes              # 只更新会变化的 (推荐)
    python renormalize_budget.py --all --yes        # 强制处理所有
    python renormalize_budget.py --field=budget --yes
    python renormalize_budget.py --limit=50 --dry-run
"""
import argparse
import sys
import time
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bid_collector.db.mysql_helper import db_manager
from bid_collector.utils.extractor import format_budget_wan


def main():
    parser = argparse.ArgumentParser(description="归一化金额字段为万元格式")
    parser.add_argument("--field", type=str, default="", help="只处理指定字段 (budget/max_price/win_amount)")
    parser.add_argument("--all", action="store_true", help="强制处理所有 (覆盖已有值)")
    parser.add_argument("--limit", type=int, default=0, help="最多处理 N 条")
    parser.add_argument("--dry-run", action="store_true", help="只预览, 不写入")
    parser.add_argument("--yes", action="store_true", help="跳过确认")
    args = parser.parse_args()

    fields = [args.field] if args.field else ["budget", "max_price", "win_amount"]

    print("=" * 60)
    print("归一化金额字段为 '万元' 格式")
    print("=" * 60)
    print(f"字段: {fields}, 模式: {'all(强制)' if args.all else '智能(只更新会变化的)'}, dry_run={args.dry_run}")
    print()

    total_updated = 0
    total_unchanged = 0
    total_failed = 0
    total_total = 0

    for field in fields:
        print(f"\n--- 字段: {field} ---")

        # 构造查询: 默认筛选所有有值的, 然后在 Python 中判断是否需要归一化
        conditions = [f"{field} IS NOT NULL", f"{field} != ''"]
        where_clause = "WHERE " + " AND ".join(conditions)
        limit_clause = f"LIMIT {args.limit}" if args.limit else ""
        sql = f"SELECT id, {field} AS val FROM bid_info {where_clause} ORDER BY id DESC {limit_clause}"

        rows = db_manager.query_all(sql)
        cnt = len(rows)
        if cnt == 0:
            print(f"  (无待处理记录)")
            continue
        print(f"  找到 {cnt} 条")
        total_total += cnt

        # 先在 Python 中筛选"会变化的"记录, 避免无谓的 UPDATE
        dirty_rows = []
        for r in rows:
            new = format_budget_wan(r["val"])
            if new and new != r["val"]:
                dirty_rows.append((r, new))
        dirty_cnt = len(dirty_rows)
        print(f"  扫描 {cnt} 条, 待更新 {dirty_cnt} 条 (格式会变化的)")
        total_total += dirty_cnt

        if args.dry_run:
            if not dirty_rows:
                print(f"  (无待更新记录)")
                continue
            print(f"  [DRY-RUN] 预览前 10 条:")
            for r, new in dirty_rows[:10]:
                print(f"    [DRY] #{r['id']:3d} {r['val']!r:30s} -> {new!r}")
            if dirty_cnt > 10:
                print(f"    ... 还有 {dirty_cnt - 10} 条")
            continue

        if not args.yes and dirty_cnt > 0:
            confirm = input(f"  确认更新 {dirty_cnt} 条 {field} 记录? (yes/no): ").strip().lower()
            if confirm not in ("yes", "y"):
                print(f"  跳过 {field}")
                continue

        updated = 0
        failed = 0
        start = time.time()

        for i, (r, new) in enumerate(dirty_rows):
            if i % 100 == 0 and i > 0:
                elapsed = time.time() - start
                speed = i / elapsed if elapsed > 0 else 0
                print(f"  [{i}/{dirty_cnt}] ({speed:.0f} 条/秒)")

            old = r["val"]
            try:
                db_manager.execute(
                    f"UPDATE bid_info SET {field} = %s WHERE id = %s",
                    (new, r["id"]),
                )
                updated += 1
                if updated <= 5 or i % 50 == 0:
                    print(f"  [OK] #{r['id']:3d} {old!r:30s} -> {new!r}")
            except Exception as e:
                failed += 1
                print(f"  [ERR] #{r['id']} 失败: {e}")

        elapsed = time.time() - start
        unchanged = cnt - updated
        print(f"  完成 {field}: {updated} 更新 / {unchanged} 未变 / {failed} 失败 / 耗时 {elapsed:.1f}s")
        total_updated += updated
        total_unchanged += unchanged
        total_failed += failed

    print("\n" + "=" * 60)
    print(f"全部完成! 总计: {total_total} 条")
    print(f"  更新: {total_updated}")
    print(f"  未变: {total_unchanged}")
    print(f"  失败: {total_failed}")
    if args.dry_run:
        print("\n⚠️  DRY-RUN 模式, 数据库未修改")
    else:
        print("\n✅ 已写入数据库")


if __name__ == "__main__":
    main()
