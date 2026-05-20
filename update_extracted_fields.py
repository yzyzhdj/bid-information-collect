import sys
sys.path.insert(0, '.')
from bid_collector.db.mysql_helper import db_manager, init_database
from bid_collector.spiders.ggzy_spider import GgzySpider

init_database()

spider = GgzySpider()

print("=== 更新现有数据的提取字段 ===")
print("正在查询数据库...")

bids = db_manager.query_all(
    "SELECT id, content FROM bid_info WHERE source = '全国公共资源交易平台'"
)

print(f"共找到 {len(bids)} 条ggzy数据")

updated_count = 0
for bid in bids:
    bid_id = bid["id"]
    content = bid["content"]
    
    if content:
        extracted = spider._extract_from_text(content)
        
        updates = []
        params = []
        
        if extracted.get("buyer"):
            updates.append("buyer = %s")
            params.append(extracted["buyer"])
        if extracted.get("buyer_contact"):
            updates.append("buyer_contact = %s")
            params.append(extracted["buyer_contact"])
        if extracted.get("agent"):
            updates.append("agent = %s")
            params.append(extracted["agent"])
        if extracted.get("agent_contact"):
            updates.append("agent_contact = %s")
            params.append(extracted["agent_contact"])
        if extracted.get("budget"):
            updates.append("budget = %s")
            params.append(extracted["budget"])
        if extracted.get("deadline"):
            updates.append("deadline = %s")
            params.append(extracted["deadline"])
        if extracted.get("open_bid_time"):
            updates.append("open_bid_time = %s")
            params.append(extracted["open_bid_time"])
        if extracted.get("bidding_method"):
            updates.append("bidding_method = %s")
            params.append(extracted["bidding_method"])
        if extracted.get("supervisor"):
            updates.append("supervisor = %s")
            params.append(extracted["supervisor"])
        
        if updates:
            params.append(bid_id)
            sql = f"UPDATE bid_info SET {', '.join(updates)} WHERE id = %s"
            db_manager.execute(sql, tuple(params))
            updated_count += 1
            print(f"更新 ID {bid_id}: {len(updates)} 个字段")

print(f"\n[完成] 共更新 {updated_count} 条数据")
