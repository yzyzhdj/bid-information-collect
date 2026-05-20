from bid_collector.db.mysql_helper import db_manager
from bid_collector.spiders.ggzy_spider import GgzySpider

spider = GgzySpider()

rows = db_manager.query_all("SELECT id, title, content, transaction_result FROM bid_info WHERE source = %s", ("全国公共资源交易平台",))

db_manager.execute("UPDATE bid_info SET buyer = NULL, buyer_contact = NULL, agent = NULL, agent_contact = NULL, deadline = NULL, budget = NULL, open_bid_time = NULL, bidding_method = NULL, supervisor = NULL WHERE source = %s", ("全国公共资源交易平台",))

updated = 0
for row in rows:
    content = row.get("content", "") or ""
    transaction_result = row.get("transaction_result", "") or ""
    
    text = content
    if transaction_result:
        text = text + "\n" + transaction_result
    
    extracted = spider._extract_from_text(text)
    
    update_fields = {}
    for field in ["buyer", "buyer_contact", "agent", "agent_contact", "deadline", "budget", "open_bid_time", "bidding_method", "supervisor"]:
        if extracted.get(field):
            update_fields[field] = extracted[field]
    
    if update_fields:
        set_clause = ", ".join([f"`{k}` = %s" for k in update_fields.keys()])
        values = list(update_fields.values()) + [row["id"]]
        sql = f"UPDATE bid_info SET {set_clause} WHERE id = %s"
        db_manager.execute(sql, values)
        updated += 1
        print(f"Updated ID {row['id']}: {row['title'][:40]}")
        for k, v in update_fields.items():
            print(f"  {k}: {v}")

print(f"\nTotal updated: {updated}/{len(rows)}")
db_manager.close()
