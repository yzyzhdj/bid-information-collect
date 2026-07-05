"""手动添加 buyer_profile / winner_profile 字段到 bid_info 表.

符合硬约束: 表结构变更必须手动执行, 程序启动时不修改 schema.
运行: python add_profile_columns.py
"""
import sys
sys.path.insert(0, ".")
from bid_collector.db.mysql_helper import db_manager


def main():
    cols = db_manager.query_all(
        "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'bid_info' "
        "AND COLUMN_NAME IN ('buyer_profile', 'winner_profile')"
    )
    existing = {r["COLUMN_NAME"] for r in cols} if cols else set()
    print(f"已存在字段: {existing or '无'}")

    ddls = []
    if "buyer_profile" not in existing:
        ddls.append(
            "ALTER TABLE bid_info ADD COLUMN `buyer_profile` LONGTEXT DEFAULT NULL "
            "COMMENT '采购单位概况(DeepSeek补全)' AFTER `buyer_contact`"
        )
    if "winner_profile" not in existing:
        ddls.append(
            "ALTER TABLE bid_info ADD COLUMN `winner_profile` LONGTEXT DEFAULT NULL "
            "COMMENT '中标单位概况(DeepSeek补全)' AFTER `winner_contact`"
        )

    if not ddls:
        print("字段已全部存在, 无需变更")
        return

    for ddl in ddls:
        try:
            db_manager.execute(ddl)
            print(f"执行成功: {ddl}")
        except Exception as e:
            print(f"执行失败: {ddl}\n错误: {e}")

    # 验证
    cols = db_manager.query_all(
        "SELECT COLUMN_NAME, DATA_TYPE, COLUMN_COMMENT "
        "FROM INFORMATION_SCHEMA.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'bid_info' "
        "AND COLUMN_NAME IN ('buyer_profile', 'winner_profile')"
    )
    print("\n=== 验证 ===")
    for r in cols:
        print(f"  {r['COLUMN_NAME']}: {r['DATA_TYPE']} - {r['COLUMN_COMMENT']}")


if __name__ == "__main__":
    main()
