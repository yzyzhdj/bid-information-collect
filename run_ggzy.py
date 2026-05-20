import sys
sys.path.insert(0, '.')

from bid_collector.spiders.ggzy_spider import GgzySpider

print("=" * 60)
print("开始采集全国公共资源交易平台数据")
print("=" * 60)

spider = GgzySpider()

categories = [
    {"deal_classify": "01", "deal_stage": "0101", "label": "工程建设-招标/资审公告"},
    {"deal_classify": "02", "deal_stage": "0201", "label": "政府采购-招标公告"},
]

total_saved = 0
max_pages = 3

for cat in categories:
    print(f"\n{'='*60}")
    print(f"采集: {cat['label']}")
    print(f"{'='*60}")

    saved = spider.run(max_pages=max_pages, **cat)
    total_saved += saved
    print(f"[完成] {cat['label']}: 保存 {saved} 条")

print(f"\n{'='*60}")
print(f"采集完成! 总计保存 {total_saved} 条数据")
print(f"{'='*60}")
