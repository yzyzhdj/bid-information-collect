"""重新分类所有标讯 (历史数据)
用法:
    python reclassify_category.py --only-empty --dry-run   # 只看会变什么, 不改数据库
    python reclassify_category.py --only-empty --yes       # 实际更新 (默认只处理 category 为空的)
    python reclassify_category.py --all --yes              # 强制重分类所有 (会覆盖已有)
    python reclassify_category.py --source=ggzy --yes      # 只处理某个来源
    python reclassify_category.py --ids=1,2,3 --yes       # 只处理指定 ID
    python reclassify_category.py --limit=50 --yes         # 限制条数
"""
import argparse
import sys
import time
import os

# 把项目根目录加入 sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bid_collector.db.mysql_helper import db_manager
from bid_collector.utils.classifier import (
    classify_bid_category,
    ENGINEERING_KEYWORDS,
    SERVICE_KEYWORDS,
    GOODS_KEYWORDS,
)


def main():
    parser = argparse.ArgumentParser(description="重新分类历史标讯数据")
    parser.add_argument("--source", type=str, default="", help="只处理某个来源 (ccgp/ggzy/lanzhou/jiangxi/qhggzy)")
    parser.add_argument("--ids", type=str, default="", help="只处理指定 ID (逗号分隔)")
    parser.add_argument("--only-empty", action="store_true", help="只处理 category 为空的记录 (默认)")
    parser.add_argument("--all", action="store_true", help="处理所有记录 (覆盖已有 category)")
    parser.add_argument("--limit", type=int, default=0, help="最多处理 N 条")
    parser.add_argument("--dry-run", action="store_true", help="只预览, 不写入数据库")
    parser.add_argument("--yes", action="store_true", help="跳过确认提示")
    args = parser.parse_args()

    if args.all:
        only_empty = False
    else:
        only_empty = True  # 默认只处理空

    print("=" * 60)
    print("重新分类标讯工具")
    print("=" * 60)
    print(f"查询条件: source={args.source or '全部'}, only_empty={only_empty}, limit={args.limit or '无'}, dry_run={args.dry_run}")
    print(f"关键词统计: 工程类 {len(ENGINEERING_KEYWORDS)} / 服务类 {len(SERVICE_KEYWORDS)} / 货物类 {len(GOODS_KEYWORDS)}")
    print()

    # 构建查询
    conditions = []
    params = []
    if args.source:
        conditions.append("source = %s")
        params.append(args.source)
    if args.ids:
        id_list = [int(x.strip()) for x in args.ids.split(",") if x.strip().isdigit()]
        if id_list:
            placeholders = ",".join(["%s"] * len(id_list))
            conditions.append(f"id IN ({placeholders})")
            params.extend(id_list)
    if only_empty:
        conditions.append("(category IS NULL OR category = '')")

    where_clause = ""
    if conditions:
        where_clause = "WHERE " + " AND ".join(conditions)

    # 取记录
    limit_clause = f"LIMIT {args.limit}" if args.limit else ""
    sql = f"SELECT id, source, title, content, bid_type, category FROM bid_info {where_clause} ORDER BY id DESC {limit_clause}"

    rows = db_manager.query_all(sql, tuple(params) if params else None)
    total = len(rows)
    print(f"找到 {total} 条记录待处理")
    if not total:
        print("没有数据, 退出")
        return

    # 预览前 3 条
    print("\n预览前 3 条:")
    for r in rows[:3]:
        old_cat = r.get("category") or "(空)"
        new_cat = classify_bid_category(
            title=r.get("title", ""),
            content=r.get("content", ""),
            bid_type=r.get("bid_type", ""),
        )
        print(f"  #{r['id']} {r['source'][:6]:8s} | {old_cat} -> {new_cat} | {r.get('title','')[:40]}")
    print()

    if args.dry_run:
        print("⚠️  DRY-RUN 模式, 不会写入数据库")
    else:
        # 确认
        if not args.yes:
            confirm = input("确认处理? (yes/no): ").strip().lower()
            if confirm not in ("yes", "y"):
                print("已取消")
                return

    # 处理
    print("开始处理...\n")
    start = time.time()
    stats = {"updated": 0, "same": 0, "empty": 0, "failed": 0, "total": 0}
    cat_dist = {}  # 新分类分布统计

    for i, r in enumerate(rows):
        stats["total"] += 1
        if i % 50 == 0 and i > 0:
            elapsed = time.time() - start
            speed = i / elapsed if elapsed > 0 else 0
            print(f"  [{i}/{total}] 处理中... ({speed:.0f} 条/秒)")

        try:
            old_cat = r.get("category") or ""
            new_cat = classify_bid_category(
                title=r.get("title", ""),
                content=r.get("content", ""),
                bid_type=r.get("bid_type", ""),
            )
            cat_dist[new_cat] = cat_dist.get(new_cat, 0) + 1

            if old_cat == new_cat:
                stats["same"] += 1
                if args.dry_run and i < 5:
                    print(f"  [DRY] #{r['id']} {r['source'][:6]:8s} | = {new_cat} | {r.get('title','')[:50]}")
            elif not new_cat:
                stats["empty"] += 1
            else:
                stats["updated"] += 1
                if not args.dry_run:
                    db_manager.execute(
                        "UPDATE bid_info SET category = %s WHERE id = %s",
                        (new_cat, r["id"]),
                    )
                if i < 20 or args.dry_run:  # 前 20 条都打印
                    print(f"  [{'DRY' if args.dry_run else 'OK '}] #{r['id']} {r['source'][:6]:8s} | {old_cat or '(空)':6s} -> {new_cat} | {r.get('title','')[:50]}")
        except Exception as e:
            stats["failed"] += 1
            print(f"  [ERR] #{r['id']} 失败: {e}")

    elapsed = time.time() - start
    print()
    print("=" * 60)
    print(f"完成! 耗时 {elapsed:.1f}s")
    print(f"  更新: {stats['updated']} 条")
    print(f"  未变: {stats['same']} 条")
    print(f"  空值: {stats['empty']} 条")
    print(f"  失败: {stats['failed']} 条")
    print(f"  总计: {stats['total']} 条")
    print()
    print("新分类分布:")
    for cat, cnt in sorted(cat_dist.items(), key=lambda x: -x[1]):
        print(f"  {cat}: {cnt} 条")
    print()
    if args.dry_run:
        print("⚠️  这是 DRY-RUN 模式, 数据库未修改")
        print("   去掉 --dry-run 并加 --yes 实际更新")
    else:
        print("✅ 已写入数据库")


if __name__ == "__main__":
    main()
