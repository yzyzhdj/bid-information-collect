# -*- coding: utf-8 -*-
"""
清空所有标讯信息
==============
自动检测数据库中存在的表，只清空存在的表。

使用：
  python clear_all_bids.py                  # 默认清理（需要二次确认）
  python clear_all_bids.py --yes             # 跳过确认直接清理
  python clear_all_bids.py --keep-attachments  # 只清 bid_info，保留附件
  python clear_all_bids.py --keep-bid-info   # 只清附件和分段
  python clear_all_bids.py --source=ccgp     # 只清指定来源
"""
import sys
import io
import argparse
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

from loguru import logger
from bid_collector.db.mysql_helper import db_manager


# 候选表 (按清空优先级)
CANDIDATE_TABLES = [
    ("bid_attachment", "标讯附件"),
    ("bid_section",    "标讯分段"),
    ("bid_info",       "标讯主表"),
    ("bid_field",      "标讯字段"),
    ("bid_log",        "任务日志"),
]


def get_existing_tables():
    """获取数据库中存在的所有表名"""
    try:
        rows = db_manager.query_all("SHOW TABLES")
        return {list(r.values())[0] for r in rows}
    except Exception as e:
        logger.error(f"获取表列表失败: {e}")
        return set()


def get_counts(existing_tables):
    """获取每张候选表的当前记录数（不存在的表跳过）"""
    counts = {}
    for t, label in CANDIDATE_TABLES:
        if t not in existing_tables:
            continue
        try:
            r = db_manager.query_one(f"SELECT COUNT(*) AS cnt FROM `{t}`")
            counts[t] = (r['cnt'] if r else 0, label)
        except Exception as e:
            counts[t] = (f"错误: {e}", label)
    return counts


_existing_cache = None
def table_exists(t):
    """检查表是否存在 (带缓存)"""
    global _existing_cache
    if _existing_cache is None:
        _existing_cache = get_existing_tables()
    return t in _existing_cache


def safe_delete(t, where_clause=None, params=None):
    """安全的 DELETE，返回删除条数"""
    if not table_exists(t):
        return 0
    sql = f"DELETE FROM `{t}`"
    if where_clause:
        sql += f" WHERE {where_clause}"
    try:
        return db_manager.execute(sql, tuple(params) if params else None), None
        # execute() 在 INSERT 时返回 lastrowid, DELETE/UPDATE 时返回 0
        # 用 query_all 取 rowcount 不准确, 改用直接执行 + 查询验证
    except Exception as e:
        return f"失败: {e}"


def safe_delete_count(t, where_clause=None, params=None):
    """安全的 DELETE，返回删除条数 (精确)"""
    if not table_exists(t):
        return 0
    # 先取原行数
    if where_clause:
        count_sql = f"SELECT COUNT(*) AS cnt FROM `{t}` WHERE {where_clause}"
        r = db_manager.query_one(count_sql, tuple(params) if params else None)
        original_count = r['cnt'] if r else 0
    else:
        r = db_manager.query_one(f"SELECT COUNT(*) AS cnt FROM `{t}`")
        original_count = r['cnt'] if r else 0
    if original_count == 0:
        return 0
    # 执行删除
    sql = f"DELETE FROM `{t}`"
    if where_clause:
        sql += f" WHERE {where_clause}"
    try:
        db_manager.execute(sql, tuple(params) if params else None)
        return original_count
    except Exception as e:
        return f"失败: {e}"


def safe_alter(t, sql):
    if not table_exists(t):
        return False
    try:
        db_manager.execute(sql)
        return True
    except Exception:
        return False


def clear_tables(keep_bid_info=False, keep_attachments=False, source=None):
    """清空表，返回清理的条数"""
    cleared = {}

    # 1. 附件
    if not keep_attachments and table_exists("bid_attachment"):
        if source and not keep_bid_info:
            n = safe_delete_count("bid_attachment",
                                  "bid_id IN (SELECT id FROM bid_info WHERE source = %s)",
                                  (source,))
            cleared["bid_attachment(by_source)"] = n
        else:
            n = safe_delete_count("bid_attachment")
            cleared["bid_attachment"] = n

    # 2. 分段
    if table_exists("bid_section"):
        n = safe_delete_count("bid_section")
        cleared["bid_section"] = n

    # 3. 字段
    if table_exists("bid_field"):
        n = safe_delete_count("bid_field")
        cleared["bid_field"] = n

    # 4. 标讯主表
    if not keep_bid_info and table_exists("bid_info"):
        if source:
            n = safe_delete_count("bid_info", "source = %s", (source,))
        else:
            n = safe_delete_count("bid_info")
        cleared["bid_info"] = n

    # 5. 任务日志
    if table_exists("bid_log"):
        n = safe_delete_count("bid_log")
        cleared["bid_log"] = n

    # 重置自增 ID
    safe_alter("bid_info", "ALTER TABLE bid_info AUTO_INCREMENT = 1")
    safe_alter("bid_attachment", "ALTER TABLE bid_attachment AUTO_INCREMENT = 1")
    safe_alter("bid_section", "ALTER TABLE bid_section AUTO_INCREMENT = 1")
    safe_alter("bid_field", "ALTER TABLE bid_field AUTO_INCREMENT = 1")

    return cleared


def main():
    parser = argparse.ArgumentParser(description="清空所有标讯信息")
    parser.add_argument("--yes", action="store_true", help="跳过确认直接执行")
    parser.add_argument("--keep-attachments", action="store_true", help="只清标讯，保留附件")
    parser.add_argument("--keep-bid-info", action="store_true", help="只清附件/分段，保留标讯")
    parser.add_argument("--source", type=str, default=None, help="只清指定来源 (如 ccgp/ggzy/lanzhou/jiangxi)")
    args = parser.parse_args()

    if args.keep_attachments and args.keep_bid_info:
        print("❌ --keep-attachments 和 --keep-bid-info 不能同时使用")
        sys.exit(1)

    print("=" * 60)
    print("🗑️  清空标讯信息工具")
    print("=" * 60)

    existing = get_existing_tables()
    print()
    print(f"📊 当前数据库状态 (共 {len(existing)} 张表):")
    counts = get_counts(existing)
    for t, (c, label) in counts.items():
        print(f"   {t:25s} {label:10s} {c:>10} 条")

    print()
    print("🔧 清理范围:")
    if args.source:
        print(f"   仅清理来源: {args.source}")
    if args.keep_attachments:
        print(f"   保留附件 (只清 bid_info + 分段)")
    if args.keep_bid_info:
        print(f"   保留标讯 (只清附件 + 分段)")
    if not args.keep_attachments and not args.keep_bid_info and not args.source:
        print(f"   ⚠️  全部清空")

    if not args.yes:
        print()
        print("⚠️  此操作不可恢复！")
        confirm = input("确认执行清空吗？输入 YES 继续: ")
        if confirm.strip() != "YES":
            print("已取消。")
            sys.exit(0)

    print()
    print("🚀 开始清理...")
    cleared = clear_tables(
        keep_bid_info=args.keep_bid_info,
        keep_attachments=args.keep_attachments,
        source=args.source,
    )

    print()
    print("✅ 清理结果:")
    for t, n in cleared.items():
        if isinstance(n, int):
            print(f"   {t:35s} {n:>10} 条")
        else:
            print(f"   {t:35s} {n}")

    # 重新查询清理后状态
    print()
    print("📊 清理后数据库状态:")
    counts = get_counts(existing)
    for t, (c, label) in counts.items():
        print(f"   {t:25s} {label:10s} {c:>10} 条")


if __name__ == "__main__":
    main()
