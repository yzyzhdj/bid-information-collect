import sys
import argparse
from loguru import logger
from bid_collector.config import LOG_FILE, SCHEDULE_INTERVAL_HOURS
from bid_collector.db.mysql_helper import init_database, db_manager, verify_database_connection
from bid_collector.spiders.ccgp_spider import CcgpSpider
from bid_collector.spiders.ccgp_zcfg_spider import CcgpZcfgSpider
from bid_collector.spiders.ggzy_spider import GgzySpider
from bid_collector.spiders.lanzhou_spider import LanzhouSpider
from bid_collector.spiders.jiangxi_spider import JiangxiSpider
from bid_collector.spiders.qhggzy_spider import QhggzySpider
from bid_collector.spiders.gansu_spider import GansuSpider
from bid_collector.spiders.gansu_nh_spider import GansuNhSpider
from bid_collector.spiders.guangdong_spider import GuangdongSpider
from bid_collector.spiders.industry_news_spider import IndustryNewsSpider
from bid_collector.spiders.anhui_spider import AnhuiSpider
from bid_collector.spiders.fujian_spider import FujianSpider
from bid_collector.spiders.jilin_spider import JilinSpider
from bid_collector.spiders.plap_spider import PlapSpider
from bid_collector.spiders.hubei_spider import HubeiSpider
from bid_collector.spiders.sichuan_spider import SichuanSpider
from bid_collector.spiders.shaanxi_spider import ShaanxiSpider
from bid_collector.spiders.shandong_spider import ShandongSpider
from bid_collector.spiders.china_tower_spider import ChinaTowerSpider
from bid_collector.spiders.china_post_spider import ChinaPostSpider
from bid_collector.spiders.shudao_spider import ShudaoSpider
from bid_collector.spiders.tobacco_spider import TobaccoSpider
from bid_collector.spiders.crecgec_spider import CrecGecSpider
from bid_collector.spiders.sgcc_ecp_spider import SgccEcpSpider
from bid_collector.spiders.ccb_spider import CcbSpider
from bid_collector.spiders.icbc_spider import IcbcSpider
from bid_collector.spiders.abchina_spider import AbchinaSpider
from bid_collector.spiders.cmb_spider import CmbSpider
from bid_collector.spiders.bocom_spider import BocomSpider
from bid_collector.spiders.boc_spider import BocSpider


def setup_logging():
    logger.remove()
    logger.add(
        sys.stderr,
        format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
        level="INFO",
    )
    logger.add(
        LOG_FILE,
        format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {name}:{function}:{line} - {message}",
        level="DEBUG",
        rotation="10 MB",
        retention="30 days",
        encoding="utf-8",
        enqueue=True,  # 多进程/多线程安全
    )


SPIDERS = {
    "ccgp": CcgpSpider,
    "ccgp_zcfg": CcgpZcfgSpider,
    "ggzy": GgzySpider,
    "lanzhou": LanzhouSpider,
    "jiangxi": JiangxiSpider,
    "qhggzy": QhggzySpider,
    "gansu": GansuSpider,
    "gansu_nh": GansuNhSpider,
    "guangdong": GuangdongSpider,
    "industry_news": IndustryNewsSpider,
    "anhui": AnhuiSpider,
    "fujian": FujianSpider,
    "jilin": JilinSpider,
    "plap": PlapSpider,
    "hubei": HubeiSpider,
    "sichuan": SichuanSpider,
    "shaanxi": ShaanxiSpider,
    "shandong": ShandongSpider,
    "china_tower": ChinaTowerSpider,
    "china_post": ChinaPostSpider,
    "shudao": ShudaoSpider,
    "tobacco": TobaccoSpider,
    "crecgec": CrecGecSpider,
    "sgcc_ecp": SgccEcpSpider,
    "ccb": CcbSpider,
    "icbc": IcbcSpider,
    "abchina": AbchinaSpider,
    "cmb": CmbSpider,
    "bocom": BocomSpider,
    "boc": BocSpider,
}


def run_spider(spider_name, max_pages=None, **kwargs):
    """启动单个采集器.

    Args:
        spider_name: 采集器名称 (ccgp/ggzy/fujian/...)
        max_pages: 最大翻页数.
          - None (默认): 不传 max_pages, 让各 spider.run() 自身默认值生效
          - 数字: 强制覆盖 (调试/手动触发用)
    """
    if spider_name not in SPIDERS:
        logger.error(f"未知采集器: {spider_name}, 可选: {list(SPIDERS.keys())}")
        return 0

    spider = SPIDERS[spider_name]()
    try:
        # max_pages=None 时不传 → spider.run() 自己的默认值生效
        # (不能显式传 None, 因为 Python 默认值只在参数缺失时触发)
        if max_pages is None:
            return spider.run(**kwargs)
        return spider.run(max_pages=max_pages, **kwargs)
    except Exception as e:
        logger.error(f"采集器 {spider_name} 运行异常: {e}")
        return 0


def run_all(max_pages=None):
    total = 0
    for name in SPIDERS:
        logger.info(f"{'=' * 50}")
        logger.info(f"开始运行采集器: {name}")
        count = run_spider(name, max_pages=max_pages)
        total += count
        logger.info(f"采集器 {name} 完成, 采集 {count} 条")
    logger.info(f"所有采集器运行完成, 共采集 {total} 条")
    return total


def run_scheduled():
    from apscheduler.schedulers.blocking import BlockingScheduler

    scheduler = BlockingScheduler()
    scheduler.add_job(
        run_all,
        "interval",
        hours=SCHEDULE_INTERVAL_HOURS,
        id="bid_collect_job",
        name="招标信息定时采集",
    )
    logger.info(f"定时任务已启动, 每 {SCHEDULE_INTERVAL_HOURS} 小时执行一次")
    try:
        run_all(max_pages=3)
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("定时任务已停止")


def backfill_ccgp_attachments(attachment_id=None, limit=100):
    """回填已采集的政采网附件，仅更新真实下载成功的记录。"""
    sql = """
        SELECT id, bid_id, file_name, original_url
        FROM bid_attachment
        WHERE original_url LIKE 'http://download.ccgp.gov.cn/%%'
          AND (local_path IS NULL OR local_path = '')
    """
    params = []
    if attachment_id:
        sql += " AND id = %s"
        params.append(attachment_id)
    sql += " ORDER BY id DESC LIMIT %s"
    params.append(max(1, min(limit, 1000)))
    rows = db_manager.query_all(sql, tuple(params))

    spider = CcgpSpider()
    updated = 0
    for row in rows:
        local_path, file_size = spider.download_attachment(
            row["original_url"], row["bid_id"], row["file_name"]
        )
        if not local_path:
            logger.warning(f"附件回填失败: id={row['id']}, {row['file_name']}")
            continue
        try:
            db_manager.execute(
                "UPDATE bid_attachment SET local_path = %s, file_size = %s WHERE id = %s",
                (local_path, file_size, row["id"]),
            )
            updated += 1
            logger.info(f"附件回填成功: id={row['id']}, local_path={local_path}")
        except Exception as e:
            logger.error(f"附件回填入库失败: id={row['id']}, {e}")
    return updated


def main():
    parser = argparse.ArgumentParser(description="招标信息采集系统")
    parser.add_argument(
        "--spider",
        type=str,
        default=None,
        choices=list(SPIDERS.keys()),
        help="指定采集器 (ccgp/ccgp_zcfg/ggzy/lanzhou/jiangxi/qhggzy), 不指定则运行全部",
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=5,
        help="每个采集器采集的最大页数 (默认5)",
    )
    parser.add_argument(
        "--columns",
        type=str,
        default=None,
        help="ccgp_zcfg 专用: 指定栏目(逗号分隔), 如 zcgnl,jnhb; 不指定则采集全部栏目",
    )
    parser.add_argument(
        "--schedule",
        action="store_true",
        help="启用定时采集模式",
    )
    parser.add_argument(
        "--no-rewrite",
        action="store_true",
        help="industry_news 专用: 禁用 DeepSeek 伪原创, 只采集不处理",
    )
    parser.add_argument(
        "--init-db",
        action="store_true",
        help="仅初始化数据库",
    )
    parser.add_argument("--download-attachments", action="store_true", help="回填已采集的政采网附件到本地存储")
    parser.add_argument("--attachment-id", type=int, default=None, help="仅回填指定附件ID")
    parser.add_argument("--attachment-limit", type=int, default=100, help="单次最多回填附件数，默认100")
    args = parser.parse_args()

    setup_logging()
    logger.info("招标信息采集系统启动")

    if args.init_db:
        # 显式触发: 才允许修改表结构 (新增列/索引)
        init_database()
        logger.info("数据库初始化完成")
        return

    # 正常启动: 仅做连通性检查, 不修改任何表结构
    # (此数据库与同机其他程序共享, 重启时严禁自动改表)
    if not verify_database_connection():
        logger.error("数据库连接失败, 程序退出")
        sys.exit(1)

    if args.download_attachments:
        updated = backfill_ccgp_attachments(args.attachment_id, args.attachment_limit)
        logger.info(f"政采网附件回填完成，成功更新 {updated} 条")
        return

    if args.schedule:
        run_scheduled()
    elif args.spider:
        kwargs = {}
        if args.columns:
            kwargs["columns"] = args.columns
        if args.no_rewrite:
            kwargs["no_rewrite"] = True
        run_spider(args.spider, max_pages=args.pages, **kwargs)
    else:
        run_all(max_pages=args.pages)

    db_manager.close()
    logger.info("招标信息采集系统结束")


if __name__ == "__main__":
    main()
