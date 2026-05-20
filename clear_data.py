from bid_collector.db.mysql_helper import db_manager
import time

def clear_all_data():
    """清空所有数据"""
    try:
        # 清空bid_info表
        print("正在清空数据库...")
        db_manager.execute("DELETE FROM bid_info")
        print("数据已清空")
        return True
    except Exception as e:
        print(f"清空数据失败: {e}")
        return False
    finally:
        db_manager.close()

if __name__ == "__main__":
    clear_all_data()
