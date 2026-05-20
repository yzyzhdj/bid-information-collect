import sys
import time
from loguru import logger
from bid_collector.config import REQUEST_DELAY
from bid_collector.db.mysql_helper import init_database, db_manager
from bid_collector.spiders.ggzy_spider import GgzySpider


def setup_logging():
    logger.remove()
    logger.add(
        sys.stderr,
        format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
        level="INFO",
    )


def collect_ggzy_10_records():
    """采集公共资源交易平台的10条数据"""
    setup_logging()
    init_database()
    
    logger.info("开始采集公共资源交易平台的10条数据...")
    
    spider = GgzySpider()
    total_saved = 0
    max_records = 10
    
    page = 1
    while total_saved < max_records:
        logger.info(f"正在采集第 {page} 页...")
        html = spider.fetch_list(page=page)
        if not html:
            logger.warning(f"第 {page} 页获取失败, 跳过")
            page += 1
            continue

        items = spider.parse_list(html)
        if not items:
            logger.info(f"第 {page} 页无数据, 停止采集")
            break

        for item in items:
            if total_saved >= max_records:
                break
                
            item_title = item.get("title", "")
            if "国土成交" in item_title:
                logger.info(f"跳过国土成交类型: {item_title[:30]}")
                continue
                
            try:
                logger.info(f"正在采集 ({total_saved + 1}/{max_records}): {item['title'][:40]}...")
                detail_html = spider.fetch_detail(item["url"])
                if detail_html:
                    detail = spider.parse_detail(detail_html, item["url"])
                    records = detail.get("_records", [])
                    if not records:
                        detail_content = detail.get("content", "")
                        if not detail_content or len(detail_content.strip()) < 20:
                            logger.info(f"公告内容为空，跳过: {item_title[:30]}")
                            continue
                        item.update(detail)
                        if spider.save_bid(item):
                            total_saved += 1
                            logger.info(f"已保存 {total_saved}/{max_records} 条")
                    else:
                        for record in records:
                            if total_saved >= max_records:
                                break
                            merged = dict(item)
                            merged.update(record)
                            if "title" not in record or not record["title"]:
                                merged["title"] = item.get("title", "")
                            if spider.save_bid(merged):
                                total_saved += 1
                                logger.info(f"已保存 {total_saved}/{max_records} 条")
            except Exception as e:
                logger.error(f"处理失败: {item.get('title', '')[:30]}, 错误: {e}")
            time.sleep(REQUEST_DELAY)
            
            if total_saved >= max_records:
                break

        page += 1
        time.sleep(REQUEST_DELAY)

    logger.info(f"采集完成, 共保存 {total_saved} 条数据")
    db_manager.close()
    return total_saved


if __name__ == "__main__":
    collect_ggzy_10_records()
