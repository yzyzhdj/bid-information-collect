from bid_collector.db.mysql_helper import db_manager, init_database

print("Adding new columns to bid_info...")

try:
    init_database()

    check_columns = db_manager.query_all("SHOW COLUMNS FROM bid_info LIKE 'correction_content'")
    if not check_columns:
        db_manager.execute("ALTER TABLE bid_info ADD COLUMN correction_content LONGTEXT DEFAULT NULL COMMENT '更正事项内容'")
        print("[OK] correction_content column added")
    else:
        print("[INFO] correction_content column exists")

    check_columns = db_manager.query_all("SHOW COLUMNS FROM bid_info LIKE 'open_bid_record'")
    if not check_columns:
        db_manager.execute("ALTER TABLE bid_info ADD COLUMN open_bid_record LONGTEXT DEFAULT NULL COMMENT '开标记录'")
        print("[OK] open_bid_record column added")
    else:
        print("[INFO] open_bid_record column exists")

    print("\n[OK] Migration complete!")
except Exception as e:
    print(f"[ERROR] Migration failed: {e}")
    import traceback
    traceback.print_exc()
