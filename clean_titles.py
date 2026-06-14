"""修复历史数据中 title 字段残留的 HTML 标签
用法:
    python clean_titles.py --dry-run
    python clean_titles.py --yes
    python clean_titles.py --ids=12,34 --yes
"""
import argparse
import os
import sys
import re

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bid_collector.db.mysql_helper import db_manager
from bid_collector.spiders.base import clean_title, has_html_in_title
from bid_collector.utils.classifier import classify_bid_category


def main():
    parser = argparse.ArgumentParser(description="清理 title 中的 HTML 标签")
    parser.add_argument("--ids", type=str, default="", help="指定 ID 列表 (逗号分隔)")
    parser.add_argument("--limit", type=int, default=0, help="最多处理 N 条")
    parser.add_argument("--dry-run", action="store_true", help="只预览")
    parser.add_argument("--yes", action="store_true", help="跳过确认")
    args = parser.parse_args()

    print("=" * 60)
    print("修复 title 中的 HTML 标签")
    print("=" * 60)

    # 查找含 HTML 的记录
    conditions = [
        "title LIKE '%<%' AND title LIKE '%>%'",
    ]
    if args.ids:
        ids = [int(x.strip()) for x in args.ids.split(",") if x.strip()]
        conditions.append(f"id IN ({','.join(map(str, ids))})")

    where = "WHERE " + " OR ".join(conditions)
    limit = f"LIMIT {args.limit}" if args.limit else ""
    sql = f"SELECT id, title, source FROM bid_info {where} ORDER BY id DESC {limit}"

    rows = db_manager.query_all(sql)
    cnt = len(rows)
    print(f"找到 {cnt} 条含 HTML 的 title")
    if cnt == 0:
        return

    if args.dry_run:
        print("\n[DRY-RUN] 预览前 10 条:")
        for r in rows[:10]:
            cleaned = clean_title(r["title"])
            mark = "OK" if cleaned and 4 <= len(cleaned) <= 200 else "DEL"
            print(f"  [{mark}] #{r['id']:3d} ({r['source'][:20]})")
            print(f"        OLD: {r['title'][:80]}")
            print(f"        NEW: {cleaned[:80] if cleaned else '(删除)'}")
        return

    if not args.yes and cnt > 0:
        confirm = input(f"\n确认处理 {cnt} 条? (yes/no): ").strip().lower()
        if confirm not in ("yes", "y"):
            print("已取消")
            return

    # 实际修复
    updated = 0
    deleted = 0
    failed = 0

    for r in rows:
        old_title = r["title"]
        cleaned = clean_title(old_title)
        if cleaned and 4 <= len(cleaned) <= 200:
            # 重新分类 (因为标题变了)
            try:
                new_cat = classify_bid_category(title=cleaned, content="", bid_type="", industry="", buyer_type="")
            except Exception:
                new_cat = "其他"
            try:
                db_manager.execute(
                    "UPDATE bid_info SET title = %s, category = %s WHERE id = %s",
                    (cleaned, new_cat, r["id"]),
                )
                updated += 1
                if updated <= 3 or updated % 20 == 0:
                    print(f"  [OK] #{r['id']:3d} -> {cleaned[:60]}")
            except Exception as e:
                failed += 1
                print(f"  [ERR] #{r['id']} {e}")
        else:
            # 清理后无效 -> 删除记录
            try:
                db_manager.execute("DELETE FROM bid_info WHERE id = %s", (r["id"],))
                deleted += 1
                print(f"  [DEL] #{r['id']:3d} 清理后无效 (原 title: {old_title[:60]})")
            except Exception as e:
                failed += 1
                print(f"  [ERR] #{r['id']} 删除失败: {e}")

    print("\n" + "=" * 60)
    print(f"完成! 更新 {updated} 条, 删除 {deleted} 条, 失败 {failed} 条")
    if args.dry_run:
        print("(DRY-RUN 模式)")


if __name__ == "__main__":
    main()
