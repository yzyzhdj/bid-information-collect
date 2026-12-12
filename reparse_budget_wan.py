"""reparse 修复 bid_info.budget 单位 (统一为 'X万元' 格式).

根因: 部分爬虫入库时 budget 提取后未做单位归一化, 导致 190 条历史数据
      存储为 'X元' 格式 (吉林 119 + 甘肃 71).

修复策略:
  1. 找所有 budget LIKE '%元' AND NOT LIKE '%万元' 的记录
  2. 调用 format_budget_wan 转换为 'X万元' 格式
  3. 仅在转换后值与原值不同时更新

用法:
    python reparse_budget_wan.py --dry-run              # 预览全部
    python reparse_budget_wan.py --dry-run --source 吉林省公共资源交易中心  # 单源预览
    python reparse_budget_wan.py --yes --source 吉林省公共资源交易中心   # 实际更新
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bid_collector.db.mysql_helper import db_manager
from bid_collector.utils.extractor import format_budget_wan


def main():
    parser = argparse.ArgumentParser(description="修复 bid_info.budget 单位 (元 -> 万元)")
    parser.add_argument("--source", type=str, default="", help="限定来源 (留空则全量)")
    parser.add_argument("--limit", type=int, default=0, help="最多处理 N 条")
    parser.add_argument("--ids", type=str, default="", help="只处理指定 ID (逗号分隔)")
    parser.add_argument("--dry-run", action="store_true", help="只预览, 不写入数据库")
    parser.add_argument("--yes", action="store_true", help="跳过确认提示")
    args = parser.parse_args()

    print("=" * 70)
    print("修复 bid_info.budget 单位 (统一为 'X万元' 格式)")
    print("=" * 70)
    print(f"参数: source={args.source or '全部'}, ids={args.ids or '无'}, "
          f"limit={args.limit or '无'}, dry_run={args.dry_run}")
    print()

    # 1) 总览
    # 兼容多种非标准格式: X元 / X元整 / X（元） / X(元) / X元 整 等
    # 排除已正确的: X万元 / X亿元 / 大写金额
    conditions = [
        "budget IS NOT NULL",
        "budget != ''",
        # 排除已正确的"X万元"/"X亿元"
        "budget NOT LIKE '%万元'",
        "budget NOT LIKE '%亿元'",
        # 排除大写 (数字开头是汉字"拾玖万"等)
        "budget NOT REGEXP '^[壹贰叁肆伍陆柒捌玖拾佰仟万亿零]+'",
        # 匹配: 含"元"但不以"万元/亿元"结尾, 包括 X元 / X元整 / X（元） / X(元)
        "(budget LIKE '%元' OR budget LIKE '%元整' OR budget LIKE '%（元）' OR budget LIKE '%(元)%')",
    ]
    params = []
    if args.source:
        conditions.append("source = %s")
        params.append(args.source)

    where = " AND ".join(conditions)
    print("[1] 当前 budget 为 'X元' 格式的数据分布:")
    if params:
        overview_sql = f"SELECT source, COUNT(*) AS cnt FROM bid_info WHERE {where} GROUP BY source ORDER BY cnt DESC"
        rows = db_manager.query_all(overview_sql, tuple(params))
        total_sql = f"SELECT COUNT(*) AS cnt FROM bid_info WHERE {where}"
        total_row = db_manager.query_one(total_sql, tuple(params))
    else:
        overview_sql = f"SELECT source, COUNT(*) AS cnt FROM bid_info WHERE {where} GROUP BY source ORDER BY cnt DESC"
        rows = db_manager.query_all(overview_sql)
        total_sql = f"SELECT COUNT(*) AS cnt FROM bid_info WHERE {where}"
        total_row = db_manager.query_one(total_sql)
    if not rows:
        print("  (无)")
    for r in rows:
        print(f"  {r['source']:30s} {r['cnt']:>6d} 条")
    print(f"  {'合计':30s} {total_row['cnt']:>6d} 条")
    print()

    # 2) 构建查询
    query_params = list(params)
    if args.ids:
        id_list = [int(x.strip()) for x in args.ids.split(",") if x.strip().isdigit()]
        if id_list:
            placeholders = ",".join(["%s"] * len(id_list))
            conditions.append(f"id IN ({placeholders})")
            query_params.extend(id_list)

    final_where = " AND ".join(conditions)
    sql = f"SELECT id, source, budget FROM bid_info WHERE {final_where} ORDER BY id"
    if args.limit:
        sql += f" LIMIT {args.limit}"
    if query_params:
        rows = db_manager.query_all(sql, tuple(query_params))
    else:
        rows = db_manager.query_all(sql)
    print(f"[2] 待处理: {len(rows)} 条")
    print()

    if not rows:
        print("没有需要处理的记录")
        return

    # 3) 逐条转换
    fixed = 0
    unchanged = 0
    failed = 0
    sample_changes = []
    for r in rows:
        bid_id = r["id"]
        old_budget = r["budget"]
        try:
            new_budget = format_budget_wan(old_budget)
        except Exception as e:
            print(f"  id={bid_id}: 转换失败: {e} (旧={old_budget!r})")
            failed += 1
            continue
        if not new_budget or new_budget == old_budget:
            unchanged += 1
            continue
        if args.dry_run:
            if len(sample_changes) < 10:
                sample_changes.append(f"  id={bid_id:>6d}  {old_budget!r:30s} -> {new_budget!r}")
            fixed += 1
        else:
            try:
                db_manager.execute(
                    "UPDATE bid_info SET budget = %s WHERE id = %s",
                    (new_budget, bid_id),
                )
                if len(sample_changes) < 10:
                    sample_changes.append(f"  id={bid_id:>6d}  {old_budget!r:30s} -> {new_budget!r}  ✓")
                fixed += 1
            except Exception as e:
                print(f"  id={bid_id}: 更新失败: {e}")
                failed += 1

    if sample_changes:
        print("前 10 条变更预览:")
        for s in sample_changes:
            print(s)
        print()

    print("=" * 70)
    print(f"完成: 修复 {fixed} 条, 不变 {unchanged} 条, 失败 {failed} 条")


if __name__ == "__main__":
    main()
