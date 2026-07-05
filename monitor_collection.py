"""监控采集进度, 完成后输出统计结果."""
import sys
import time
import requests
import subprocess

sys.path.insert(0, ".")
from bid_collector.db.mysql_helper import db_manager

API_BASE = "http://localhost:5000"
TOKEN = "Bearer bid_admin_2026_secure_token"
HEADERS = {"Authorization": TOKEN}

def get_status():
    try:
        r = requests.get(f"{API_BASE}/api/admin/collector/tasks", headers=HEADERS, timeout=10)
        tasks = r.json().get("data", {}).get("tasks", [])
        for t in tasks:
            if t.get("name") == "gansu":
                return t
    except Exception as e:
        print(f"获取状态失败: {e}")
    return None

def get_stats():
    """获取当前统计数据."""
    total = db_manager.query_one(
        "SELECT COUNT(*) AS cnt FROM bid_info WHERE source='甘肃经济信息网'"
    )["cnt"]
    if total == 0:
        return None

    zb_total = db_manager.query_one(
        "SELECT COUNT(*) AS cnt FROM bid_info "
        "WHERE source='甘肃经济信息网' AND bid_phase='中标'"
    )["cnt"]

    stats = {"total": total, "zb_total": zb_total}
    for f in ["winner", "winner_contact", "win_amount", "winner_profile", "buyer_profile"]:
        cnt = db_manager.query_one(
            f"SELECT COUNT(*) AS cnt FROM bid_info "
            f"WHERE source='甘肃经济信息网' AND {f} IS NOT NULL AND {f} != ''"
        )["cnt"]
        stats[f] = cnt

    return stats

# 监控循环
print("开始监控采集进度...")
last_collected = 0
stable_count = 0
max_wait = 2400  # 最多等待 40 分钟
waited = 0

while waited < max_wait:
    task = get_status()
    if not task:
        print(f"[{waited}s] 获取任务状态失败, 重试...")
        time.sleep(15)
        waited += 15
        continue

    status = task.get("status")
    collected = task.get("collected", 0)

    if collected != last_collected:
        stable_count = 0
        last_collected = collected
    else:
        stable_count += 1

    # 获取当前统计
    stats = get_stats()
    zb_info = ""
    if stats and stats["zb_total"] > 0:
        zb_info = f" (中标{stats['zb_total']}条, winner={stats['winner']})"

    print(f"[{waited}s] STATUS={status} COLLECTED={collected}{zb_info}")

    # 采集完成
    if status in ("idle", "stopped", "error") and stable_count >= 2:
        print(f"\n采集已结束 (status={status}), 最终采集 {collected} 条")
        break

    time.sleep(30)
    waited += 30

# 输出最终统计
print("\n" + "=" * 60)
print("最终统计结果")
print("=" * 60)

stats = get_stats()
if stats:
    print(f"总记录数: {stats['total']}")
    print(f"中标公告: {stats['zb_total']}")
    print()
    print("字段覆盖率:")
    for f in ["winner", "winner_contact", "win_amount", "winner_profile", "buyer_profile"]:
        cnt = stats[f]
        total = stats["total"]
        pct = (cnt / total * 100) if total else 0
        print(f"  {f:20s}: {cnt:4d} / {total} ({pct:5.1f}%)")

    if stats["zb_total"] > 0:
        print()
        print(f"中标公告字段覆盖率 (共 {stats['zb_total']} 条):")
        for f in ["winner", "winner_contact", "win_amount", "winner_profile"]:
            cnt = stats[f]
            zb = stats["zb_total"]
            pct = (cnt / zb * 100) if zb else 0
            print(f"  {f:20s}: {cnt:4d} / {zb} ({pct:5.1f}%)")

# 输出 winner 样本
print("\n" + "=" * 60)
print("winner 提取样本")
print("=" * 60)
rows = db_manager.query_all(
    "SELECT id, title, winner, winner_contact, win_amount "
    "FROM bid_info "
    "WHERE source='甘肃经济信息网' AND winner IS NOT NULL AND winner != '' "
    "ORDER BY id LIMIT 15"
)
for r in rows:
    print(f"id={r['id']}: {r['title'][:40]}")
    print(f"  winner={r['winner']!r}")
    print(f"  contact={r['winner_contact']!r}")
    print(f"  amount={r['win_amount']!r}")
    # 检查截断
    if r['winner'] and r['winner'].endswith('有限') and not r['winner'].endswith('有限公司'):
        print(f"  *** 截断警告: winner 以'有限'结尾 ***")
    print()
