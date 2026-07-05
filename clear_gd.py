"""清理广东省招标投标监管网测试数据."""
import sys
sys.path.insert(0, ".")
from bid_collector.db.mysql_helper import db_manager
n = db_manager.execute("DELETE FROM bid_info WHERE source='广东省招标投标监管网'")
row = db_manager.query_one("SELECT COUNT(*) AS cnt FROM bid_info WHERE source='广东省招标投标监管网'")
sys.stdout.write(f"cleared, remaining={row['cnt']}, lastrowid={n}\n")
sys.stdout.flush()
