import sys
import hashlib
sys.path.insert(0, r'c:\Users\Administrator\Documents\trae_projects\第二个项目')

from bid_collector.db.mysql_helper import db_manager, init_database

MOCK_API_KEY = "bid_demo_a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6"
MOCK_KEY_HASH = hashlib.sha256(MOCK_API_KEY.encode("utf-8")).hexdigest()
MOCK_KEY_PREFIX = MOCK_API_KEY[:8] + "..." + MOCK_API_KEY[-4:]

init_database()

existing = db_manager.query_one("SELECT * FROM api_keys WHERE key_hash = %s", (MOCK_KEY_HASH,))
if existing:
    print(f"Mock API Key 已存在 (ID: {existing['id']})")
    key_id = existing['id']
else:
    key_id = db_manager.execute(
        "INSERT INTO api_keys (name, description, key_hash, key_prefix, rate_limit, is_active, expires_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        ("演示客户", "用于本地测试的Mock API Key", MOCK_KEY_HASH, MOCK_KEY_PREFIX, 1000, 1, None),
    )
    print(f"Mock API Key 已创建 (ID: {key_id})")

print(f"\n{'='*60}")
print(f"  Mock API Key: {MOCK_API_KEY}")
print(f"  管理员 Token: bid_admin_2026_secure_token")
print(f"{'='*60}")

bid_count = db_manager.query_one("SELECT COUNT(*) as cnt FROM bid_info")["cnt"]
print(f"\n数据库中已有 {bid_count} 条招标信息")

if bid_count == 0:
    print("正在插入 Mock 招标数据...")
    mock_bids = [
        {
            "source": "全国公共资源交易平台",
            "title": "山东省某医院医疗设备采购项目公开招标公告",
            "url": "https://example.com/bid/001",
            "buyer": "山东省立医院",
            "buyer_contact": "张主任 0531-88888001",
            "agent": "山东招标有限公司",
            "agent_contact": "李经理 0531-88888002",
            "deadline": "2026-06-15 09:30:00",
            "budget": "580万元",
            "publish_date": "2026-05-18 10:00:00",
            "bidding_method": "公开招标",
            "supervisor": "山东省财政厅",
            "notice_nature": "招标公告",
            "bid_type": "工程招标",
            "open_bid_time": "2026-06-15 09:30:00",
            "province": "山东",
            "city": "济南",
            "content": "山东省立医院因业务发展需要，现对医疗设备采购项目进行公开招标...",
            "url_hash": hashlib.sha256("bid_001".encode()).hexdigest(),
        },
        {
            "source": "全国公共资源交易平台",
            "title": "济南市历下区教育局信息化设备采购项目",
            "url": "https://example.com/bid/002",
            "buyer": "济南市历下区教育局",
            "buyer_contact": "王科长 0531-88888003",
            "agent": "济南市政府采购中心",
            "agent_contact": "赵主任 0531-88888004",
            "deadline": "2026-06-10 14:00:00",
            "budget": "320万元",
            "publish_date": "2026-05-17 09:00:00",
            "bidding_method": "竞争性磋商",
            "supervisor": "济南市财政局",
            "notice_nature": "采购公告",
            "bid_type": "货物招标",
            "open_bid_time": "2026-06-10 14:00:00",
            "province": "山东",
            "city": "济南",
            "content": "济南市历下区教育局拟采购一批信息化教学设备，包括智慧黑板、投影仪等...",
            "url_hash": hashlib.sha256("bid_002".encode()).hexdigest(),
        },
        {
            "source": "中国政府采购网",
            "title": "北京市朝阳区环卫服务项目中标公告",
            "url": "https://example.com/bid/003",
            "buyer": "北京市朝阳区城市管理综合行政执法局",
            "buyer_contact": "刘主任 010-66666001",
            "agent": "北京中信招标有限公司",
            "agent_contact": "陈经理 010-66666002",
            "deadline": "2026-05-20 10:00:00",
            "budget": "1200万元",
            "publish_date": "2026-05-16 15:30:00",
            "bidding_method": "公开招标",
            "supervisor": "北京市财政局",
            "notice_nature": "中标公告",
            "bid_type": "服务招标",
            "open_bid_time": "2026-05-20 10:00:00",
            "province": "北京",
            "city": "北京",
            "content": "北京市朝阳区环卫服务项目经评标委员会评审，确定中标单位...",
            "url_hash": hashlib.sha256("bid_003".encode()).hexdigest(),
            "winner": "北京环卫集团有限责任公司",
            "win_amount": "1180万元",
        },
        {
            "source": "全国公共资源交易平台",
            "title": "广东省深圳市轨道交通14号线工程施工招标",
            "url": "https://example.com/bid/004",
            "buyer": "深圳市地铁集团有限公司",
            "buyer_contact": "黄总工 0755-99999001",
            "agent": "深圳国际招标有限公司",
            "agent_contact": "吴经理 0755-99999002",
            "deadline": "2026-07-01 09:00:00",
            "budget": "85000万元",
            "publish_date": "2026-05-19 08:00:00",
            "bidding_method": "公开招标",
            "supervisor": "深圳市住房和建设局",
            "notice_nature": "招标公告",
            "bid_type": "工程招标",
            "open_bid_time": "2026-07-01 09:00:00",
            "province": "广东",
            "city": "深圳",
            "content": "深圳市地铁集团有限公司就轨道交通14号线工程施工进行公开招标...",
            "url_hash": hashlib.sha256("bid_004".encode()).hexdigest(),
        },
        {
            "source": "中国政府采购网",
            "title": "上海市浦东新区社区卫生服务中心药品采购项目",
            "url": "https://example.com/bid/005",
            "buyer": "上海市浦东新区卫生健康委员会",
            "buyer_contact": "孙主任 021-77777001",
            "agent": "上海国际招标有限公司",
            "agent_contact": "周经理 021-77777002",
            "deadline": "2026-06-05 15:00:00",
            "budget": "260万元",
            "publish_date": "2026-05-15 11:00:00",
            "bidding_method": "竞争性谈判",
            "supervisor": "上海市浦东新区财政局",
            "notice_nature": "采购公告",
            "bid_type": "货物招标",
            "open_bid_time": "2026-06-05 15:00:00",
            "province": "上海",
            "city": "上海",
            "content": "上海市浦东新区卫生健康委员会拟为辖区内社区卫生服务中心统一采购药品...",
            "url_hash": hashlib.sha256("bid_005".encode()).hexdigest(),
        },
    ]

    for bid in mock_bids:
        try:
            bid_id = db_manager.execute(
                "INSERT INTO bid_info (source, title, url, buyer, buyer_contact, agent, agent_contact, "
                "deadline, budget, publish_date, bidding_method, supervisor, notice_nature, bid_type, "
                "open_bid_time, province, city, content, url_hash, winner, win_amount) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    bid["source"], bid["title"], bid["url"], bid["buyer"], bid["buyer_contact"],
                    bid["agent"], bid["agent_contact"], bid["deadline"], bid["budget"],
                    bid["publish_date"], bid["bidding_method"], bid["supervisor"], bid["notice_nature"],
                    bid["bid_type"], bid["open_bid_time"], bid["province"], bid["city"],
                    bid["content"], bid["url_hash"],
                    bid.get("winner"), bid.get("win_amount"),
                ),
            )
            print(f"  插入: {bid['title'][:30]}... (ID: {bid_id})")
        except Exception as e:
            print(f"  跳过: {bid['title'][:30]}... ({e})")

print("\nMock 数据初始化完成！")
