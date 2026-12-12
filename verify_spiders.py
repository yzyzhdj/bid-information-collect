"""验证所有采集器的采集效果: 字段提取完整度和附件保存覆盖率.

用法:
  python verify_spiders.py              # 检查现有数据
  python verify_spiders.py --run        # 运行采集器采集少量数据后检查
"""
import os
import sys

os.environ.setdefault("PROXY_TOKEN", "test")

from bid_collector.db.mysql_helper import db_manager
from loguru import logger

logger.remove()
logger.add(sys.stderr, format="{time:HH:mm:ss} | {level: <8} | {message}", level="INFO")

# 采集器名称 -> source 字段映射
SPIDER_SOURCES = {
    "ccgp": "中国政府采购网",
    "ccgp_zcfg": "中国政府采购网-政策法规",
    "ggzy": "全国公共资源交易平台",
    "lanzhou": "兰州公共资源交易中心",
    "jiangxi": "江西省公共资源交易平台",
    "qhggzy": "青海省公共资源交易平台",
    "gansu": "甘肃经济信息网",
    "gansu_nh": "甘肃农业信息网",
    "guangdong": "广东省招标投标监管网",
    "anhui": "安徽省公共资源交易中心",
    "fujian": "福建省公共资源交易平台",
}

# 行业资讯存在单独的 news 表
KEY_FIELDS = ["buyer", "agent", "budget", "project_number", "bidding_method",
              "open_bid_time", "deadline", "winner", "content"]
CORE_FIELDS = ["buyer", "agent", "budget", "project_number"]


def check_bid_data():
    """检查 bid_info 表中各采集器的数据质量和附件覆盖."""
    logger.info("=" * 80)
    logger.info("检查 bid_info 表数据质量 (每个采集器最近 200 条)")
    logger.info("=" * 80)

    for spider_name, source in SPIDER_SOURCES.items():
        # 统计总数
        row = db_manager.query_one(
            "SELECT COUNT(*) as cnt FROM bid_info WHERE source = %s", (source,)
        )
        total = row["cnt"] if row else 0

        if total == 0:
            logger.warning(f"[{spider_name}] 无数据 (source={source})")
            continue

        # 最近 200 条的字段填充情况
        rows = db_manager.query_all(
            "SELECT * FROM bid_info WHERE source = %s ORDER BY id DESC LIMIT 200",
            (source,)
        )
        if not rows:
            continue

        sample = len(rows)
        logger.info(f"\n[{spider_name}] source={source}, 总计={total}, 抽样={sample}")

        # 字段填充率
        for field in KEY_FIELDS:
            filled = sum(1 for r in rows if r.get(field) and str(r[field]).strip())
            pct = filled * 100 / sample
            status = "OK" if pct >= 50 else "LOW" if pct >= 20 else "MISSING"
            if pct < 50:
                logger.warning(f"  {field:20s}: {filled}/{sample} ({pct:.0f}%) [{status}]")
            else:
                logger.info(f"  {field:20s}: {filled}/{sample} ({pct:.0f}%) [{status}]")

        # 附件覆盖
        bid_ids = [r["id"] for r in rows]
        if bid_ids:
            placeholders = ",".join(["%s"] * len(bid_ids))
            att_rows = db_manager.query_all(
                f"SELECT bid_id, COUNT(*) as cnt FROM bid_attachment "
                f"WHERE bid_id IN ({placeholders}) GROUP BY bid_id",
                tuple(bid_ids)
            )
            with_att = len(att_rows) if att_rows else 0
            total_att = sum(r["cnt"] for r in att_rows) if att_rows else 0
            pct = with_att * 100 / sample
            status = "OK" if pct >= 10 else "LOW" if pct >= 1 else "NONE"
            logger.info(f"  {'attachments':20s}: {with_att}/{sample} ({pct:.0f}%) [{status}], 共{total_att}个附件")

        # bid_phase / bid_type 填充率
        for field in ["bid_phase", "bid_type", "category", "province"]:
            filled = sum(1 for r in rows if r.get(field) and str(r[field]).strip())
            pct = filled * 100 / sample
            if pct < 80:
                logger.warning(f"  {field:20s}: {filled}/{sample} ({pct:.0f}%)")
            else:
                logger.info(f"  {field:20s}: {filled}/{sample} ({pct:.0f}%)")


def check_industry_news():
    """检查行业资讯表."""
    logger.info("\n" + "=" * 80)
    logger.info("检查 industry_news 表数据质量和附件覆盖")
    logger.info("=" * 80)

    row = db_manager.query_one("SELECT COUNT(*) as cnt FROM industry_news")
    total = row["cnt"] if row else 0
    if total == 0:
        logger.warning("[industry_news] 无数据")
        return

    rows = db_manager.query_all(
        "SELECT * FROM industry_news ORDER BY id DESC LIMIT 200"
    )
    sample = len(rows)
    logger.info(f"[industry_news] 总计={total}, 抽样={sample}")

    for field in ["title", "content", "publish_date", "column_name"]:
        filled = sum(1 for r in rows if r.get(field) and str(r[field]).strip())
        pct = filled * 100 / sample
        logger.info(f"  {field:20s}: {filled}/{sample} ({pct:.0f}%)")

    # 附件覆盖 (行业资讯附件表)
    table_check = db_manager.query_one(
        "SELECT COUNT(*) as cnt FROM information_schema.tables WHERE table_name = 'news_attachment'"
    )
    if table_check and table_check["cnt"] > 0:
        news_ids = [r["id"] for r in rows]
        placeholders = ",".join(["%s"] * len(news_ids))
        att_rows = db_manager.query_all(
            f"SELECT news_id, COUNT(*) as cnt FROM news_attachment "
            f"WHERE news_id IN ({placeholders}) GROUP BY news_id",
            tuple(news_ids)
        )
        with_att = len(att_rows) if att_rows else 0
        total_att = sum(r["cnt"] for r in att_rows) if att_rows else 0
        pct = with_att * 100 / sample
        logger.info(f"  {'attachments':20s}: {with_att}/{sample} ({pct:.0f}%), 共{total_att}个附件")
    else:
        logger.warning("  news_attachment 表不存在")


def run_spiders_sample():
    """运行每个采集器采集少量数据."""
    from bid_collector.main import SPIDERS

    logger.info("\n" + "=" * 80)
    logger.info("运行各采集器采集数据 (max_pages=1, 约20条/爬虫)")
    logger.info("=" * 80)

    for name, spider_cls in SPIDERS.items():
        if name == "industry_news":
            continue  # 行业资讯需要 DeepSeek, 跳过
        logger.info(f"\n[{name}] 开始采集...")
        try:
            spider = spider_cls()
            count = spider.run(max_pages=1)
            logger.info(f"[{name}] 采集完成: {count} 条")
        except Exception as e:
            logger.error(f"[{name}] 采集失败: {e}")


if __name__ == "__main__":
    if "--run" in sys.argv:
        run_spiders_sample()

    check_bid_data()
    check_industry_news()
