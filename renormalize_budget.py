"""归一化历史 budget / max_price / win_amount 字段为 '万元' 格式
用法:
    python renormalize_budget.py --dry-run
    python renormalize_budget.py --only-dirty --yes   # 只处理未归一化的 (包含 '元' 或逗号)
    python renormalize_budget.py --all --yes          # 处理所有
    python renormalize_budget.py --field=budget --yes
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
    parser.add_argument("--only-dirty", action="store_true", help="只处理含'元'或逗号或'亿'的未归一化值")
    parser.add_argument("--all", action="store_true", help="处理所有有金额的记录 (覆盖已有值)")
    parser.add_argument("--limit", type=int, default=0, help="最多处理 N 条")
    parser.add_argument("--dry-run", action="store_true", help="只预览, 不写入")
    parser.add_argument("--yes", action="store_true", help="跳过确认")
    args = parser.parse_args()

    fields = [args.field] if args.field else ["budget", "max_price", "win_amount"]

    print("=" * 60)
    print("归一化金额字段为 '万元' 格式")
    print("=" * 60)
    print(f"字段: {fields}, mode={'all' if args.all else 'only-dirty' if args.only_dirty else 'only-dirty(default)'}, dry_run={args.dry_run}")
    print()

    total_updated = 0
    total_unchanged = 0
    total_failed = 0
    total_total = 0

    for field in fields:
        print(f"\n--- 字段: {field} ---")

        # 构造查询
        conditions = [f"{field} IS NOT NULL", f"{field} != ''"]
        if not args.all:
            # dirty: 含元/万/亿/逗号
            conditions.append(f"({field} LIKE '%元%' OR {field} LIKE '%亿%' OR {field} LIKE '%,%' OR {field} REGEXP '[0-9]\\\\.[0-9]')")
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

        if args.dry_run:
            print(f"  [DRY-RUN] 预览前 10 条:")
            for r in rows[:10]:
                new = format_budget_wan(r["val"])
                if new != r["val"]:
                    print(f"    [DRY] #{r['id']:3d} {r['val']!r:30s} -> {new!r}")
                else:
                    print(f"    [=]  #{r['id']:3d} {r['val']!r}")
            continue

        if not args.yes and cnt > 0:
            confirm = input(f"  确认处理 {cnt} 条 {field} 记录? (yes/no): ").strip().lower()
            if confirm not in ("yes", "y"):
                print(f"  跳过 {field}")
                continue

        updated = 0
        unchanged = 0
        failed = 0
        start = time.time()

        for i, r in enumerate(rows):
            if i % 100 == 0 and i > 0:
                elapsed = time.time() - start
                speed = i / elapsed if elapsed > 0 else 0
                print(f"  [{i}/{cnt}] ({speed:.0f} 条/秒)")

            old = r["val"]
            new = format_budget_wan(old)
            if new == old:
                unchanged += 1
                continue
            if not new:
                failed += 1
                continue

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
