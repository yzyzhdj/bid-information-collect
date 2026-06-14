import pymysql
import threading
from loguru import logger
from bid_collector.config import (
    MYSQL_HOST,
    MYSQL_PORT,
    MYSQL_USER,
    MYSQL_PASSWORD,
    MYSQL_DATABASE,
    MYSQL_CHARSET,
)


class MySQLManager:
    def __init__(self):
        self._local = threading.local()

    def _get_connection(self):
        return pymysql.connect(
            host=MYSQL_HOST,
            port=MYSQL_PORT,
            user=MYSQL_USER,
            password=MYSQL_PASSWORD,
            database=MYSQL_DATABASE,
            charset=MYSQL_CHARSET,
            autocommit=False,
        )

    def get_connection(self):
        conn = getattr(self._local, "connection", None)
        try:
            if conn is None or not conn.open:
                conn = self._get_connection()
                self._local.connection = conn
            return conn
        except pymysql.err.OperationalError:
            conn = self._get_connection()
            self._local.connection = conn
            return conn

    def execute(self, sql, params=None):
        conn = self.get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(sql, params)
                conn.commit()
                return cursor.lastrowid
        except Exception as e:
            conn.rollback()
            logger.error(f"SQL执行失败: {sql}, 错误: {e}")
            raise

    def query_one(self, sql, params=None):
        conn = self.get_connection()
        try:
            with conn.cursor(pymysql.cursors.DictCursor) as cursor:
                cursor.execute(sql, params)
                return cursor.fetchone()
        except Exception as e:
            logger.error(f"SQL查询失败: {sql}, 错误: {e}")
            raise

    def query_all(self, sql, params=None):
        conn = self.get_connection()
        try:
            with conn.cursor(pymysql.cursors.DictCursor) as cursor:
                cursor.execute(sql, params)
                return cursor.fetchall()
        except Exception as e:
            logger.error(f"SQL查询失败: {sql}, 错误: {e}")
            raise

    def execute_many(self, sql, params_list):
        conn = self.get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.executemany(sql, params_list)
                conn.commit()
                return cursor.rowcount
        except Exception as e:
            conn.rollback()
            logger.error(f"SQL批量执行失败: {sql}, 错误: {e}")
            raise

    def close(self):
        conn = getattr(self._local, "connection", None)
        if conn and conn.open:
            conn.close()
            self._local.connection = None


db_manager = MySQLManager()


def migrate_bid_info_columns():
    """检查并补齐 bid_info 表所有可能缺失的列，返回迁移报告"""
    import pymysql
    report = {"added": [], "existed": [], "errors": []}

    # 全部需要保证存在的列: (列名, DDL, 注释)
    required_columns = [
        ("winner",         "ALTER TABLE bid_info ADD COLUMN `winner` VARCHAR(300) DEFAULT NULL COMMENT '中标供应商/单位' AFTER `parent_id`",  "中标供应商/单位"),
        ("win_amount",     "ALTER TABLE bid_info ADD COLUMN `win_amount` VARCHAR(200) DEFAULT NULL COMMENT '中标金额' AFTER `winner`",     "中标金额"),
        ("winner_contact", "ALTER TABLE bid_info ADD COLUMN `winner_contact` VARCHAR(300) DEFAULT NULL COMMENT '中标人联系方式' AFTER `win_amount`", "中标人联系方式"),
        ("industry",       "ALTER TABLE bid_info ADD COLUMN `industry` VARCHAR(100) DEFAULT NULL COMMENT '行业' AFTER `winner_contact`",   "行业"),
        ("buyer_type",     "ALTER TABLE bid_info ADD COLUMN `buyer_type` VARCHAR(100) DEFAULT NULL COMMENT '采购人类型' AFTER `industry`", "采购人类型"),
        ("doc_get_time",   "ALTER TABLE bid_info ADD COLUMN `doc_get_time` DATETIME DEFAULT NULL COMMENT '文件获取时间' AFTER `buyer_type`", "文件获取时间"),
        ("buyer_address",  "ALTER TABLE bid_info ADD COLUMN `buyer_address` VARCHAR(300) DEFAULT NULL COMMENT '采购人地址' AFTER `buyer_contact`", "采购人地址"),
        ("agent_address",  "ALTER TABLE bid_info ADD COLUMN `agent_address` VARCHAR(300) DEFAULT NULL COMMENT '代理机构地址' AFTER `agent_contact`", "代理机构地址"),
        ("max_price",      "ALTER TABLE bid_info ADD COLUMN `max_price` VARCHAR(200) DEFAULT NULL COMMENT '最高限价' AFTER `budget`",   "最高限价"),
        ("category",       "ALTER TABLE bid_info ADD COLUMN `category` VARCHAR(20) DEFAULT NULL COMMENT '采购分类(工程类/服务类/货物类/其他)' AFTER `bid_type`",  "采购分类"),
    ]

    conn = None
    try:
        conn = pymysql.connect(
            host=MYSQL_HOST, port=MYSQL_PORT, user=MYSQL_USER,
            password=MYSQL_PASSWORD, database=MYSQL_DATABASE, charset=MYSQL_CHARSET,
        )
        cursor = conn.cursor()
        for col, ddl, comment in required_columns:
            try:
                cursor.execute(
                    "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                    "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'bid_info' AND COLUMN_NAME = %s",
                    (MYSQL_DATABASE, col)
                )
                if cursor.fetchone():
                    report["existed"].append(col)
                else:
                    cursor.execute(ddl)
                    conn.commit()
                    report["added"].append(col)
                    logger.info(f"已添加列: bid_info.{col} ({comment})")
            except Exception as e:
                conn.rollback()
                report["errors"].append(f"{col}: {e}")
                logger.error(f"添加列 {col} 失败: {e}")

        # 检查并补齐其他字段
        for col, ddl in [
            ("parent_id", "ALTER TABLE bid_info ADD COLUMN `parent_id` BIGINT UNSIGNED DEFAULT NULL COMMENT '关联招标信息ID' AFTER `url_hash`"),
        ]:
            try:
                cursor.execute(
                    "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS "
                    "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'bid_info' AND COLUMN_NAME = %s",
                    (MYSQL_DATABASE, col)
                )
                if not cursor.fetchone():
                    cursor.execute(ddl)
                    conn.commit()
                    report["added"].append(col)
            except Exception as e:
                conn.rollback()
                report["errors"].append(f"{col}: {e}")
                logger.error(f"添加列 {col} 失败: {e}")

        # parent_id 索引
        try:
            cursor.execute("SHOW INDEX FROM bid_info WHERE Key_name = 'idx_parent_id'")
            if not cursor.fetchone():
                cursor.execute("ALTER TABLE bid_info ADD KEY `idx_parent_id` (`parent_id`)")
                conn.commit()
                report.setdefault("indexes", []).append("idx_parent_id")
        except Exception as e:
            logger.debug(f"idx_parent_id 索引检查: {e}")

        # category 索引 (用于过滤)
        try:
            cursor.execute("SHOW INDEX FROM bid_info WHERE Key_name = 'idx_category'")
            if not cursor.fetchone():
                cursor.execute("ALTER TABLE bid_info ADD KEY `idx_category` (`category`)")
                conn.commit()
                report.setdefault("indexes", []).append("idx_category")
        except Exception as e:
            logger.debug(f"idx_category 索引检查: {e}")
    except Exception as e:
        report["errors"].append(f"连接失败: {e}")
        logger.error(f"migrate_bid_info_columns 失败: {e}")
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass

    return report


def init_database():
    conn = pymysql.connect(
        host=MYSQL_HOST,
        port=MYSQL_PORT,
        user=MYSQL_USER,
        password=MYSQL_PASSWORD,
        charset=MYSQL_CHARSET,
    )
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                f"CREATE DATABASE IF NOT EXISTS `{MYSQL_DATABASE}` "
                f"DEFAULT CHARACTER SET {MYSQL_CHARSET} "
                f"DEFAULT COLLATE {MYSQL_CHARSET}_unicode_ci"
            )
        conn.commit()
        logger.info(f"数据库 {MYSQL_DATABASE} 已就绪")
    finally:
        conn.close()

    conn = db_manager.get_connection()
    try:
        with conn.cursor() as cursor:
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS `bid_info` (
                    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
                    `source` VARCHAR(50) NOT NULL COMMENT '数据来源',
                    `title` VARCHAR(500) NOT NULL COMMENT '公告标题',
                    `url` VARCHAR(1000) NOT NULL COMMENT '原始链接',
                    `buyer` VARCHAR(300) DEFAULT NULL COMMENT '采购单位',
                    `buyer_contact` VARCHAR(300) DEFAULT NULL COMMENT '采购联系人/联系电话',
                    `agent` VARCHAR(300) DEFAULT NULL COMMENT '招标代理机构',
                    `agent_contact` VARCHAR(300) DEFAULT NULL COMMENT '代理联系人/联系电话',
                    `deadline` VARCHAR(200) DEFAULT NULL COMMENT '投标截止日期',
                    `budget` VARCHAR(200) DEFAULT NULL COMMENT '预算金额',
                    `publish_date` DATETIME DEFAULT NULL COMMENT '发布时间',
                    `bidding_method` VARCHAR(100) DEFAULT NULL COMMENT '招标方式',
                    `supervisor` VARCHAR(300) DEFAULT NULL COMMENT '监管部门',
                    `notice_nature` VARCHAR(100) DEFAULT NULL COMMENT '公告性质',
                    `bid_type` VARCHAR(50) DEFAULT NULL COMMENT '公告类型',
                    `category` VARCHAR(20) DEFAULT NULL COMMENT '采购分类(工程类/服务类/货物类/其他)',
                    `open_bid_time` VARCHAR(200) DEFAULT NULL COMMENT '开标时间',
                    `province` VARCHAR(50) DEFAULT NULL COMMENT '省份',
                    `city` VARCHAR(100) DEFAULT NULL COMMENT '城市',
                    `project_number` VARCHAR(200) DEFAULT NULL COMMENT '项目编号',
                    `content` LONGTEXT DEFAULT NULL COMMENT '公告内容',
                    `transaction_result` LONGTEXT DEFAULT NULL COMMENT '成交公示',
                    `url_hash` VARCHAR(64) NOT NULL COMMENT 'URL哈希(去重)',
                    `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '采集时间',
                    `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
                    PRIMARY KEY (`id`),
                    UNIQUE KEY `uk_url_hash` (`url_hash`),
                    KEY `idx_source` (`source`),
                    KEY `idx_bid_type` (`bid_type`),
                    KEY `idx_category` (`category`),
                    KEY `idx_publish_date` (`publish_date`),
                    KEY `idx_buyer` (`buyer`(191)),
                    KEY `idx_bidding_method` (`bidding_method`),
                    KEY `idx_created_at` (`created_at`),
                    KEY `idx_province` (`province`),
                    KEY `idx_city` (`city`)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                COMMENT='招标信息表'
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS `bid_section` (
                    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
                    `bid_id` BIGINT UNSIGNED NOT NULL COMMENT '关联招标信息ID',
                    `section_name` VARCHAR(300) DEFAULT NULL COMMENT '标段名称',
                    `section_number` VARCHAR(100) DEFAULT NULL COMMENT '标段编号',
                    `package_number` VARCHAR(100) DEFAULT NULL COMMENT '包编号',
                    `bid_document` VARCHAR(500) DEFAULT NULL COMMENT '招标文件',
                    `estimated_price` VARCHAR(200) DEFAULT NULL COMMENT '标段合同估算价(万元)',
                    `section_category` VARCHAR(200) DEFAULT NULL COMMENT '标段(包)分类名称',
                    `bidding_category` VARCHAR(100) DEFAULT NULL COMMENT '招标类别',
                    `qualification` TEXT DEFAULT NULL COMMENT '投标人资格条件',
                    `section_content` TEXT DEFAULT NULL COMMENT '标段内容',
                    `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
                    PRIMARY KEY (`id`),
                    KEY `idx_bid_id` (`bid_id`),
                    CONSTRAINT `fk_bid_section_bid_id` FOREIGN KEY (`bid_id`) REFERENCES `bid_info` (`id`) ON DELETE CASCADE
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                COMMENT='标段信息表'
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS `bid_attachment` (
                    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
                    `bid_id` BIGINT UNSIGNED NOT NULL COMMENT '关联招标信息ID',
                    `file_name` VARCHAR(500) NOT NULL COMMENT '文件名',
                    `original_url` VARCHAR(1000) DEFAULT NULL COMMENT '原始下载链接',
                    `local_path` VARCHAR(500) DEFAULT NULL COMMENT '本地存储路径',
                    `file_size` BIGINT DEFAULT NULL COMMENT '文件大小(字节)',
                    `file_type` VARCHAR(50) DEFAULT NULL COMMENT '文件类型',
                    `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
                    PRIMARY KEY (`id`),
                    KEY `idx_bid_id` (`bid_id`),
                    CONSTRAINT `fk_bid_attachment_bid_id` FOREIGN KEY (`bid_id`) REFERENCES `bid_info` (`id`) ON DELETE CASCADE
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                COMMENT='附件信息表'
            """)
            conn.commit()
            logger.info("数据表 bid_info, bid_section, bid_attachment 已就绪")

            cursor.execute("SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'bid_info' AND COLUMN_NAME = 'parent_id'", (MYSQL_DATABASE,))
            if not cursor.fetchone():
                cursor.execute("ALTER TABLE bid_info ADD COLUMN `parent_id` BIGINT UNSIGNED DEFAULT NULL COMMENT '关联招标信息ID(中标公告关联招标公告)' AFTER `url_hash`")
                cursor.execute("ALTER TABLE bid_info ADD KEY `idx_parent_id` (`parent_id`)")
                conn.commit()
                logger.info("已添加 parent_id 字段")

            cursor.execute("SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'bid_info' AND COLUMN_NAME = 'winner'", (MYSQL_DATABASE,))
            if not cursor.fetchone():
                cursor.execute("ALTER TABLE bid_info ADD COLUMN `winner` VARCHAR(300) DEFAULT NULL COMMENT '中标供应商/单位' AFTER `parent_id`")
                cursor.execute("ALTER TABLE bid_info ADD COLUMN `win_amount` VARCHAR(200) DEFAULT NULL COMMENT '中标金额' AFTER `winner`")
                cursor.execute("ALTER TABLE bid_info ADD COLUMN `winner_contact` VARCHAR(300) DEFAULT NULL COMMENT '中标人联系方式' AFTER `win_amount`")
                conn.commit()
                logger.info("已添加 winner, win_amount, winner_contact 字段")
            # 兼容老数据库: buyer_address/agent_address/max_price
            for col, ddl in [
                ("buyer_address", "ALTER TABLE bid_info ADD COLUMN `buyer_address` VARCHAR(300) DEFAULT NULL COMMENT '采购人地址' AFTER `buyer_contact`"),
                ("agent_address", "ALTER TABLE bid_info ADD COLUMN `agent_address` VARCHAR(300) DEFAULT NULL COMMENT '代理机构地址' AFTER `agent_contact`"),
                ("max_price", "ALTER TABLE bid_info ADD COLUMN `max_price` VARCHAR(200) DEFAULT NULL COMMENT '最高限价' AFTER `budget`"),
            ]:
                cursor.execute("SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'bid_info' AND COLUMN_NAME = %s", (MYSQL_DATABASE, col))
                if not cursor.fetchone():
                    cursor.execute(ddl)
                    conn.commit()
                    logger.info(f"已添加 {col} 字段")

            cursor.execute("SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'bid_info' AND COLUMN_NAME = 'project_number'", (MYSQL_DATABASE,))
            if not cursor.fetchone():
                cursor.execute("ALTER TABLE bid_info ADD COLUMN `project_number` VARCHAR(200) DEFAULT NULL COMMENT '项目编号' AFTER `city`")
                conn.commit()
                logger.info("已添加 project_number 字段")

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS `api_keys` (
                    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
                    `name` VARCHAR(100) NOT NULL COMMENT 'Key名称',
                    `description` VARCHAR(500) DEFAULT NULL COMMENT '描述',
                    `key_hash` VARCHAR(64) NOT NULL COMMENT 'API Key哈希',
                    `key_prefix` VARCHAR(20) NOT NULL COMMENT 'Key前缀(展示用)',
                    `rate_limit` INT NOT NULL DEFAULT 1000 COMMENT '每小时请求限制',
                    `is_active` TINYINT NOT NULL DEFAULT 1 COMMENT '是否启用',
                    `expires_at` DATETIME DEFAULT NULL COMMENT '过期时间',
                    `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
                    `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
                    PRIMARY KEY (`id`),
                    UNIQUE KEY `uk_key_hash` (`key_hash`),
                    KEY `idx_is_active` (`is_active`),
                    KEY `idx_created_at` (`created_at`)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                COMMENT='API密钥表'
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS `api_request_logs` (
                    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
                    `key_id` BIGINT UNSIGNED NOT NULL COMMENT '关联API Key ID',
                    `endpoint` VARCHAR(200) DEFAULT NULL COMMENT '请求端点',
                    `ip_address` VARCHAR(45) DEFAULT NULL COMMENT '请求IP',
                    `requested_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '请求时间',
                    PRIMARY KEY (`id`),
                    KEY `idx_key_id` (`key_id`),
                    KEY `idx_requested_at` (`requested_at`),
                    CONSTRAINT `fk_api_request_logs_key_id` FOREIGN KEY (`key_id`) REFERENCES `api_keys` (`id`) ON DELETE CASCADE
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                COMMENT='API请求日志表'
            """)
            conn.commit()
            logger.info("数据表 api_keys, api_request_logs 已就绪")

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS `admin_users` (
                    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
                    `username` VARCHAR(50) NOT NULL COMMENT '用户名',
                    `password_hash` VARCHAR(64) NOT NULL COMMENT '密码哈希',
                    `display_name` VARCHAR(100) DEFAULT NULL COMMENT '显示名称',
                    `is_active` TINYINT NOT NULL DEFAULT 1 COMMENT '是否启用',
                    `last_login_at` DATETIME DEFAULT NULL COMMENT '最后登录时间',
                    `last_login_ip` VARCHAR(45) DEFAULT NULL COMMENT '最后登录IP',
                    `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
                    `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
                    PRIMARY KEY (`id`),
                    UNIQUE KEY `uk_username` (`username`)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                COMMENT='管理员用户表'
            """)
            conn.commit()
            logger.info("数据表 admin_users 已就绪")

            cursor.execute("SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'bid_info' AND COLUMN_NAME = 'correction_content'", (MYSQL_DATABASE,))
            if not cursor.fetchone():
                cursor.execute("ALTER TABLE bid_info ADD COLUMN `correction_content` LONGTEXT DEFAULT NULL COMMENT '更正公告内容' AFTER `transaction_result`")
                conn.commit()
                logger.info("已添加 correction_content 字段")
            
            cursor.execute("SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'bid_info' AND COLUMN_NAME = 'open_bid_record'", (MYSQL_DATABASE,))
            if not cursor.fetchone():
                cursor.execute("ALTER TABLE bid_info ADD COLUMN `open_bid_record` LONGTEXT DEFAULT NULL COMMENT '开标记录' AFTER `correction_content`")
                conn.commit()
                logger.info("已添加 open_bid_record 字段")

            # 补齐 winner/buyer_address/agent_address/max_price/industry/buyer_type/doc_get_time 等字段
            migrate_report = migrate_bid_info_columns()
            if migrate_report.get("added"):
                logger.info(f"自动补齐 bid_info 列: {migrate_report['added']}")
    finally:
        pass
