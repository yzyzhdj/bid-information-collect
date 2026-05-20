
from bid_collector.db.mysql_helper import db_manager, init_database
from bid_collector.utils.regions import extract_region, PROVINCES, CITIES
from loguru import logger

print("重新提取所有数据的地区信息...")

try:
    init_database()

    bids = db_manager.query_all(
        "SELECT id, title, buyer, agent, content FROM bid_info LIMIT 200"
    )

    print(f"[INFO] 共找到 {len(bids)} 条数据")

    updated_count = 0
    for bid in bids:
        bid_id = bid['id']
        priority_fields = [bid.get('buyer'), bid.get('agent')]
        text = f"{bid.get('title', '')} {bid.get('content', '')}"

        province, city = extract_region(text, priority_fields)

        if province or city:
            db_manager.execute(
                "UPDATE bid_info SET province = %s, city = %s WHERE id = %s",
                (province, city, bid_id)
            )
            updated_count += 1
            print(f"[OK] ID {bid_id}: {province or 'N/A'} - {city or 'N/A'}")

    print(f"\n[OK] 更新完成，共更新 {updated_count} 条数据")

    stats = db_manager.query_one(
        "SELECT COUNT(*) as total, SUM(CASE WHEN province IS NOT NULL AND province != '' THEN 1 ELSE 0 END) as with_province FROM bid_info"
    )
    print(f"[INFO] 统计: 总共 {stats['total']} 条数据，其中 {stats['with_province']} 条有省份信息")

    province_stats = db_manager.query_all(
        "SELECT province, COUNT(*) as cnt FROM bid_info WHERE province IS NOT NULL GROUP BY province ORDER BY cnt DESC"
    )
    print(f"\n[INFO] 各省份统计:")
    for p in province_stats:
        print(f"  {p['province']}: {p['cnt']}条")

except Exception as e:
    print(f"[ERROR] 更新失败: {e}")
    import traceback
    traceback.print_exc()
