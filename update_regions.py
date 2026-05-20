
from bid_collector.db.mysql_helper import db_manager, init_database
from bid_collector.utils.regions import extract_region, PROVINCES, CITIES
from loguru import logger

print("开始更新现有数据的地区信息...")

try:
    init_database()

    bids = db_manager.query_all(
        "SELECT id, title, buyer, agent, content FROM bid_info WHERE province IS NULL OR province = '' LIMIT 100"
    )

    if not bids:
        print("[INFO] 没有需要更新的数据")
    else:
        print(f"[INFO] 找到 {len(bids)} 条需要更新的数据")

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

except Exception as e:
    print(f"[ERROR] 更新失败: {e}")
    import traceback
    traceback.print_exc()
