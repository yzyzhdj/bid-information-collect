
from bid_collector.db.mysql_helper import db_manager, init_database
from loguru import logger

print("正在添加地区字段到数据库...")

try:
    init_database()
    
    # 检查列是否已存在
    check_columns = db_manager.query_all(
        "SHOW COLUMNS FROM bid_info LIKE 'province'"
    )
    
    if not check_columns:
        # 添加 province 列
        db_manager.execute(
            "ALTER TABLE bid_info ADD COLUMN province VARCHAR(50) DEFAULT NULL COMMENT '省份'"
        )
        print("[OK] province 列已添加")
    else:
        print("[INFO] province 列已存在")
    
    # 检查 city 列
    check_columns = db_manager.query_all(
        "SHOW COLUMNS FROM bid_info LIKE 'city'"
    )
    
    if not check_columns:
        # 添加 city 列
        db_manager.execute(
            "ALTER TABLE bid_info ADD COLUMN city VARCHAR(100) DEFAULT NULL COMMENT '城市'"
        )
        print("[OK] city 列已添加")
    else:
        print("[INFO] city 列已存在")
    
    # 添加索引
    try:
        db_manager.execute(
            "CREATE INDEX idx_province ON bid_info(province)"
        )
        print("[OK] idx_province 索引已添加")
    except Exception as e:
        if "Duplicate key name" in str(e):
            print("[INFO] idx_province 索引已存在")
        else:
            raise
    
    try:
        db_manager.execute(
            "CREATE INDEX idx_city ON bid_info(city)"
        )
        print("[OK] idx_city 索引已添加")
    except Exception as e:
        if "Duplicate key name" in str(e):
            print("[INFO] idx_city 索引已存在")
        else:
            raise
    
    print("\n[OK] 数据库迁移成功！")
    
except Exception as e:
    print(f"[ERROR] 迁移失败: {e}")
    import traceback
    traceback.print_exc()

