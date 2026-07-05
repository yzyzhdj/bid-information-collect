"""清空 bid_info / bid_section / bid_attachment 表数据."""
import sys
sys.path.insert(0, ".")
from bid_collector.db.mysql_helper import db_manager


def main():
    # 关闭外键检查, TRUNCATE 后重新开启
    db_manager.execute("SET FOREIGN_KEY_CHECKS=0")
    db_manager.execute("TRUNCATE TABLE bid_attachment")
    db_manager.execute("TRUNCATE TABLE bid_section")
    db_manager.execute("TRUNCATE TABLE bid_info")
    db_manager.execute("SET FOREIGN_KEY_CHECKS=1")
    # 验证
    for t in ("bid_info", "bid_section", "bid_attachment"):
        row = db_manager.query_one(f"SELECT COUNT(*) AS cnt FROM {t}")
        print(f"{t}: {row['cnt']} 条")
    print("数据已清空")


if __name__ == "__main__":
    main()
