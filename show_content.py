import sys
sys.path.insert(0, '.')
from bid_collector.db.mysql_helper import db_manager, init_database

init_database()

bid = db_manager.query_one(
    "SELECT id, title, content FROM bid_info WHERE title LIKE '%临沂第七中学%' LIMIT 1"
)

if bid and bid['content']:
    print(f"完整内容:\n{bid['content']}")
