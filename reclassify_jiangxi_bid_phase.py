"""修复「江西省公共资源交易平台」历史 bid_phase 错标记录

根因: jiangxi_spider 旧版将 bid_type 设为 "交易公告"/"成交公示",
      被 normalize_bid_type 收敛为 "其他公告", 又被 infer_bid_phase_from_bid_type
      反推为 "中标", 导致 jygg (交易公告/招标阶段) 记录被错标.

修复策略: 对 source='江西省公共资源交易平台' 的记录, 按 notice_nature 反推正确 bid_phase.
  - notice_nature='招标公告' → bid_phase='招标'
  - notice_nature='中标公示' → bid_phase='中标'
  - notice_nature 异常/为空时, 按 title 关键词兜底:
      * 标题含 "中标"/"成交"/"候选人"/"评标" → bid_phase='中标'
      * 标题含 "招标"/"磋商"/"谈判"/"采购" → bid_phase='招标'

用法:
    python reclassify_jiangxi_bid_phase.py --dry-run            # 只预览
    python reclassify_jiangxi_bid_phase.py --dry-run --limit=5  # 预览前 5 条
    python reclassify_jiangxi_bid_phase.py --yes                # 实际更新
    python reclassify_jiangxi_bid_phase.py --ids=1,2,3 --yes   # 只处理指定 ID
"""
import argparse
import os
import re
import sys
import time

# 把项目根目录加入 sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from bid_collector.db.mysql_helper import db_manager


SOURCE_NAME = "江西省公共资源交易平台"

# 标题关键词 (兜底用) - 与 bid_type_helper.normalize_bid_phase 一致
WINNER_KEYWORDS = ("中标", "成交", "候选人", "评标", "中选", "中签")
BIDDER_KEYWORDS = ("招标", "磋商", "谈判", "采购", "询价", "预告", "变更", "澄清")


def infer_bid_phase(notice_nature: str, title: str) -> str:
    """根据 notice_nature + title 推断正确的 bid_phase."""
    nn = (notice_nature or "").strip()

    # 1) 按 notice_nature 推断 (最可靠)
    if nn == "招标公告":
        return "招标"
    if nn in ("中标公示", "中标公告"):
        return "中标"

    # 2) 兜底: 按 title 关键词
    t = title or ""
    for kw in WINNER_KEYWORDS:
        if kw in t:
            return "中标"
    for kw in BIDDER_KEYWORDS:
        if kw in t:
            return "招标"

    # 3) 都没有, 默认招标 (保守)
    return "招标"


def main():
    parser = argparse.ArgumentParser(
        description=f"修复 {SOURCE_NAME} 历史 bid_phase 错标记录"
    )
    parser.add_argument("--ids", type=str, default="", help="只处理指定 ID (逗号分隔)")
    parser.add_argument("--limit", type=int, default=0, help="最多处理 N 条")
    parser.add_argument("--dry-run", action="store_true", help="只预览, 不写入数据库")
    parser.add_argument("--yes", action="store_true", help="跳过确认提示")
    args = parser.parse_args()

    print("=" * 70)
    print(f"修复 [{SOURCE_NAME}] bid_phase 错标")
    print("=" * 70)
    print(f"参数: ids={args.ids or '全部'}, limit={args.limit or '无'}, dry_run={args.dry_run}")
    print()

    # 1. 先看总览: 当前 bid_phase 分布
    print("[1] 当前 bid_phase 分布:")
    rows = db_manager.query_all("""
        SELECT bid_phase, COUNT(*) as cnt
        FROM bid_info WHERE source = %s
        GROUP BY bid_phase ORDER BY cnt DESC
    """, (SOURCE_NAME,))
    for r in rows:
        print(f"    {r['bid_phase'] or '(空)':6s}: {r['cnt']} 条")
    print()

    # 2. 构建查询
    conditions = ["source = %s"]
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
        SELECT id, title, bid_type, notice_nature, bid_phase, publish_date
        FROM bid_info {where_clause} ORDER BY id {limit_clause}
    """

    rows = db_manager.query_all(sql, tuple(params))
    total = len(rows)
    print(f"[2] 待处理: {total} 条")
    if not total:
        print("没有数据, 退出")
        return

    # 3. 推断新 bid_phase
    fixes = []  # (id, old, new, title, notice_nature)
    no_change_count = 0
    for r in rows:
        old_phase = r.get("bid_phase") or ""
        new_phase = infer_bid_phase(r.get("notice_nature", ""), r.get("title", ""))
        if old_phase == new_phase:
            no_change_count += 1
        else:
            fixes.append((r["id"], old_phase, new_phase, r.get("title", ""), r.get("notice_nature", "")))

    print(f"[3] 需要修复: {len(fixes)} 条 (无需修改: {no_change_count} 条)")
    print()

    # 4. 预览
    if fixes:
        print("[4] 预览前 10 条修复:")
        for fid, old, new, title, nn in fixes[:10]:
            old_str = old or "(空)"
            print(f"    #{fid:6d} {old_str:4s} -> {new:4s} | notice={nn or '(空)':8s} | {title[:55]}")
        if len(fixes) > 10:
            print(f"    ... (共 {len(fixes)} 条, 省略)")
        print()

    if args.dry_run:
        print("=" * 70)
        print("⚠️  DRY-RUN 模式, 数据库未修改")
        print("   去掉 --dry-run 并加 --yes 实际更新")
        print("=" * 70)
        return

    # 5. 实际更新
    if not args.yes:
        confirm = input(f"\n确认修复 {len(fixes)} 条? (yes/no): ").strip().lower()
        if confirm not in ("yes", "y"):
            print("已取消")
            return

    print()
    print("[5] 开始更新...")
    start = time.time()
    updated = 0
    failed = 0
    # 优化: 按 new_phase 分组, 用批量 UPDATE 一次提交
    by_phase = {}
    for fid, old, new, title, nn in fixes:
        by_phase.setdefault(new, []).append(fid)

    for new_phase, ids in by_phase.items():
        try:
            placeholders = ",".join(["%s"] * len(ids))
            sql_update = f"UPDATE bid_info SET bid_phase = %s WHERE id IN ({placeholders})"
            db_manager.execute(sql_update, tuple([new_phase] + ids))
            updated += len(ids)
            print(f"    ✅ bid_phase = {new_phase}: 更新 {len(ids)} 条")
        except Exception as e:
            failed += len(ids)
            print(f"    ❌ bid_phase = {new_phase}: 失败 {len(ids)} 条, 错误: {e}")

    elapsed = time.time() - start
    print()
    print("=" * 70)
    print(f"完成! 耗时 {elapsed:.2f}s")
    print(f"  修复: {updated} 条")
    print(f"  失败: {failed} 条")
    print(f"  无需修改: {no_change_count} 条")
    print("=" * 70)

    # 6. 验证
    print()
    print("[6] 修复后 bid_phase 分布:")
    rows = db_manager.query_all("""
        SELECT bid_phase, COUNT(*) as cnt
        FROM bid_info WHERE source = %s
        GROUP BY bid_phase ORDER BY cnt DESC
    """, (SOURCE_NAME,))
    for r in rows:
        print(f"    {r['bid_phase'] or '(空)':6s}: {r['cnt']} 条")


if __name__ == "__main__":
    main()
