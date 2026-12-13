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



def _fix_bid_info_timestamps(cursor):
    """
    自愈 bid_info 表的 created_at / updated_at 列.

    历史上某些版本的建表语句没有给这两个列加
    NOT NULL DEFAULT CURRENT_TIMESTAMP, 导致爬虫 INSERT 时
    (不传 created_at, 期望走 DEFAULT) 全部存成 NULL.
    CREATE TABLE IF NOT EXISTS 不会修复已存在的表结构,
    所以这里显式检查并 ALTER.

    幂等: 列定义正确时不做任何事.
    """
    try:
        cursor.execute(
            """
            SELECT COLUMN_NAME, IS_NULLABLE, COLUMN_DEFAULT, EXTRA
            FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'bid_info'
              AND COLUMN_NAME IN ('created_at', 'updated_at')
            """,
            (MYSQL_DATABASE,),
        )
        col_info = {row[0]: row for row in cursor.fetchall()}

        alters = []

        created = col_info.get("created_at")
        if created:
            # 理想: NOT NULL + DEFAULT CURRENT_TIMESTAMP
            need_fix = (
                created[1] == "YES"                     # IS_NULLABLE
                or created[2] is None                    # COLUMN_DEFAULT 为 NULL
                or "CURRENT_TIMESTAMP" not in str(created[2])
            )
            if need_fix:
                alters.append(
                    "MODIFY COLUMN created_at DATETIME NOT NULL "
                    "DEFAULT CURRENT_TIMESTAMP COMMENT '采集入库时间'"
                )

        updated = col_info.get("updated_at")
        if updated:
            need_fix = (
                updated[1] == "YES"
                or updated[2] is None
                or "CURRENT_TIMESTAMP" not in str(updated[2])
                or "ON UPDATE CURRENT_TIMESTAMP" not in str(updated[3]).upper()
            )
            if need_fix:
                alters.append(
                    "MODIFY COLUMN updated_at DATETIME NOT NULL "
                    "DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP "
                    "COMMENT '更新时间'"
                )

        if alters:
            # 关键: 先回填历史 NULL 数据, 再加 NOT NULL + DEFAULT.
            # 否则 ALTER TABLE ... MODIFY COLUMN ... NOT NULL
            # 会因现有数据含 NULL 而报 ERROR 1265 Data truncated.
            nulls_before = 0
            cursor.execute("SELECT COUNT(*) FROM bid_info WHERE created_at IS NULL OR updated_at IS NULL")
            row = cursor.fetchone()
            nulls_before = int(row[0]) if row else 0

            if nulls_before > 0:
                logger.warning(
                    f"[表结构自愈] 检测到 {nulls_before} 行时间戳为 NULL, 先回填再改表结构"
                )
                cursor.execute(
                    """
                    UPDATE bid_info
                    SET created_at = COALESCE(publish_date, NOW())
                    WHERE created_at IS NULL
                    """
                )
                cursor.execute(
                    """
                    UPDATE bid_info
                    SET updated_at = COALESCE(created_at, NOW())
                    WHERE updated_at IS NULL
                    """
                )

            sql = f"ALTER TABLE bid_info {', '.join(alters)}"
            logger.warning(
                f"[表结构自愈] bid_info 时间戳列定义偏离, 执行: {sql}"
            )
            cursor.execute(sql)
            logger.info("[表结构自愈] bid_info 时间戳列已修复, 历史数据已回填")
        else:
            logger.debug("[表结构自愈] bid_info 时间戳列定义正常, 跳过")

    except Exception as e:
        # 自愈失败不阻断初始化流程 (可能是 information_schema 权限问题等)
        logger.warning(f"[表结构自愈] bid_info 修复失败 (忽略): {e}")



class MySQLManager:
    def __init__(self):
        self._local = threading.local()
        # 服务启动时执行一次表结构自愈 (幂等, 失败不阻断).
        # 这样不依赖 --init-db 参数, 任何部署方式都能自动修正历史遗留问题.
        try:
            conn = self._get_connection()
            try:
                with conn.cursor() as cursor:
                    _fix_bid_info_timestamps(cursor)
                conn.commit()
            finally:
                conn.close()
        except Exception as e:
            logger.warning(f"[表结构自愈] 启动时执行失败 (忽略): {e}")

    def _get_connection(self):
        return pymysql.connect(
            host=MYSQL_HOST,
            port=MYSQL_PORT,
            user=MYSQL_USER,
            password=MYSQL_PASSWORD,
            database=MYSQL_DATABASE,
            charset=MYSQL_CHARSET,
            autocommit=False,
            # 固定会话时区为北京时间 (+08:00), 不跟随 MySQL daemon 默认值.
            # 注意: pymysql 原生连接没有 time_zone 参数 (那是 SQLAlchemy 的),
            # 必须用 init_command 在每次连接建立后执行 SET time_zone.
            # 腾讯云 CentOS 7 镜像默认 MySQL daemon 时区是 UTC,
            # 而 DATETIME 类型不存时区信息, CURRENT_TIMESTAMP / CURDATE()
            # 都走会话时区。写和查询都显式对齐到 +08:00, 避免今日新增统计错位。
            init_command="SET time_zone = '+08:00'",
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

        # 复合索引: 用于 _resolve_parent_id 高效查找同项目 root
        #   WHERE project_number=X AND source=Y AND parent_id IS NULL ORDER BY id ASC LIMIT 1
        #   使用复合索引避免 filesort + 覆盖索引 (无需回表)
        #   性能: 1000 次查询 ≈ 0.82ms/次
        # 容错: 即使 SHOW INDEX 因元数据异常查不到, ADD KEY 失败 (Duplicate key) 也不应阻塞
        try:
            try:
                cursor.execute("SHOW INDEX FROM bid_info WHERE Key_name = 'idx_proj_src_parent'")
                exists = cursor.fetchone() is not None
            except Exception:
                exists = False  # 查询异常, 尝试创建 (失败也无所谓)
            if not exists:
                try:
                    cursor.execute(
                        "ALTER TABLE bid_info ADD KEY `idx_proj_src_parent` "
                        "(`project_number`, `source`, `parent_id`)"
                    )
                    conn.commit()
                    report.setdefault("indexes", []).append("idx_proj_src_parent")
                except Exception as e:
                    # 1061: Duplicate key name (索引已存在) - 静默忽略
                    if "1061" in str(e) or "Duplicate" in str(e):
                        logger.debug(f"idx_proj_src_parent 索引已存在, 跳过")
                    else:
                        raise
        except Exception as e:
            logger.debug(f"idx_proj_src_parent 索引检查: {e}")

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


def verify_database_connection():
    """安全地验证数据库连接 (不修改任何表结构).

    适用于: 程序启动时的连通性检查, 不影响线上 schema.
    """
    try:
        conn = pymysql.connect(
            host=MYSQL_HOST, port=MYSQL_PORT, user=MYSQL_USER,
            password=MYSQL_PASSWORD, database=MYSQL_DATABASE, charset=MYSQL_CHARSET,
            connect_timeout=5,
        )
        with conn.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        conn.close()
        logger.info(f"数据库连接正常: {MYSQL_HOST}:{MYSQL_PORT}/{MYSQL_DATABASE}")
        return True
    except Exception as e:
        logger.error(f"数据库连接失败: {e}")
        return False


def init_database():
    """手动初始化/迁移数据库 (只应由 --init-db 显式触发).

    WARNING: 此函数会修改 bid_info 表结构 (新增列/索引).
             严禁在程序正常启动时自动调用, 否则会影响同库其他程序.
    """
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
            # -------- 表结构自愈: 修复历史遗留的列定义 --------
            # 生产环境实测: CREATE TABLE IF NOT EXISTS 对已存在的表不会修改列定义,
            # 导致 created_at / updated_at 缺少 DEFAULT CURRENT_TIMESTAMP,
            # 爬虫 INSERT 不传这些列时变成 NULL → "今日新增" 永远是 0.
            # 这里显式检查 information_schema, 发现偏离就 ALTER 回来.
            _fix_bid_info_timestamps(cursor)
            # ------------------------------------------------

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS `bid_info` (
                    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '主键ID',
                    `source` VARCHAR(50) NOT NULL COMMENT '数据来源(中国政府采购网/全国公共资源交易平台/...)',
                    `title` VARCHAR(500) NOT NULL COMMENT '公告标题',
                    `url` VARCHAR(1000) NOT NULL COMMENT '原始公告链接',
                    `buyer` VARCHAR(300) DEFAULT NULL COMMENT '采购单位(招标人/采购人)',
                    `buyer_contact` VARCHAR(300) DEFAULT NULL COMMENT '采购人联系人/电话',
                    `buyer_address` VARCHAR(300) DEFAULT NULL COMMENT '采购人地址',
                    `agent` VARCHAR(300) DEFAULT NULL COMMENT '招标代理机构',
                    `agent_contact` VARCHAR(300) DEFAULT NULL COMMENT '代理机构联系人/电话',
                    `agent_address` VARCHAR(300) DEFAULT NULL COMMENT '代理机构地址',
                    `deadline` VARCHAR(200) DEFAULT NULL COMMENT '投标截止时间(原文保留字符串格式)',
                    `budget` VARCHAR(200) DEFAULT NULL COMMENT '预算金额(原文字符串)',
                    `max_price` VARCHAR(200) DEFAULT NULL COMMENT '最高限价',
                    `publish_date` DATETIME DEFAULT NULL COMMENT '公告发布时间',
                    `bidding_method` VARCHAR(100) DEFAULT NULL COMMENT '招标方式(公开招标/邀请招标/...)',
                    `notice_nature` VARCHAR(100) DEFAULT NULL COMMENT '公告性质(招标公告/中标结果/...)',
                    `bid_type` VARCHAR(50) DEFAULT NULL COMMENT '公告类型(招标公告/中标公告/中标候选人公示/...)',
                    `category` VARCHAR(20) DEFAULT NULL COMMENT '采购分类(工程类/服务类/货物类/其他)',
                    `open_bid_time` VARCHAR(200) DEFAULT NULL COMMENT '开标/磋商时间',
                    `province` VARCHAR(50) DEFAULT NULL COMMENT '省份',
                    `city` VARCHAR(100) DEFAULT NULL COMMENT '城市/地区',
                    `project_number` VARCHAR(200) DEFAULT NULL COMMENT '项目编号',
                    `bid_phase` VARCHAR(20) DEFAULT '招标' COMMENT '业务阶段(招标/中标)',
                    `content` LONGTEXT DEFAULT NULL COMMENT '公告正文(清洗后纯文本)',
                    `transaction_result` LONGTEXT DEFAULT NULL COMMENT '成交公示内容(独立 tab 抓取)',
                    `url_hash` VARCHAR(64) NOT NULL COMMENT 'URL SHA-256 哈希(用于去重)',
                    `parent_id` BIGINT UNSIGNED DEFAULT NULL COMMENT '关联招标公告ID(中标公告→招标公告)',
                    `winner` VARCHAR(300) DEFAULT NULL COMMENT '中标供应商/单位(中标人)',
                    `win_amount` VARCHAR(200) DEFAULT NULL COMMENT '中标(成交)金额(原文字符串)',
                    `winner_contact` VARCHAR(300) DEFAULT NULL COMMENT '中标人联系方式(联系人 + 电话)',
                    `industry` VARCHAR(100) DEFAULT NULL COMMENT '行业分类(预留)',
                    `buyer_type` VARCHAR(50) DEFAULT NULL COMMENT '采购人类型(预留)',
                    `doc_get_time` VARCHAR(200) DEFAULT NULL COMMENT '文件获取时间(预留)',
                    `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '采集入库时间',
                    `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
                    PRIMARY KEY (`id`),
                    UNIQUE KEY `uk_url_hash` (`url_hash`),
                    KEY `idx_source` (`source`),
                    KEY `idx_bid_type` (`bid_type`),
                    KEY `idx_category` (`category`),
                    KEY `idx_publish_date` (`publish_date`),
                    KEY `idx_buyer` (`buyer`),
                    KEY `idx_bidding_method` (`bidding_method`),
                    KEY `idx_created_at` (`created_at`),
                    KEY `idx_proj_src_parent` (`project_number`, `source`, `parent_id`),
                    KEY `idx_province` (`province`),
                    KEY `idx_city` (`city`),
                    KEY `idx_parent_id` (`parent_id`),
                    KEY `idx_bid_phase` (`bid_phase`)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                COMMENT='招标信息主表 - 存储各来源的招标/中标公告'
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS `bid_section` (
                    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '主键ID',
                    `bid_id` BIGINT UNSIGNED NOT NULL COMMENT '关联 bid_info.id',
                    `section_name` VARCHAR(300) DEFAULT NULL COMMENT '标段/合同包名称',
                    `section_number` VARCHAR(100) DEFAULT NULL COMMENT '标段编号',
                    `package_number` VARCHAR(100) DEFAULT NULL COMMENT '包号/包编号',
                    `bid_document` VARCHAR(500) DEFAULT NULL COMMENT '招标文件名称或下载链接',
                    `estimated_price` VARCHAR(200) DEFAULT NULL COMMENT '标段合同估算价(万元)',
                    `section_category` VARCHAR(200) DEFAULT NULL COMMENT '标段(包)分类名称',
                    `bidding_category` VARCHAR(100) DEFAULT NULL COMMENT '招标类别',
                    `qualification` TEXT DEFAULT NULL COMMENT '投标人资格条件',
                    `section_content` TEXT DEFAULT NULL COMMENT '标段内容/采购需求',
                    `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
                    PRIMARY KEY (`id`),
                    KEY `idx_bid_id` (`bid_id`),
                    CONSTRAINT `fk_bid_section_bid_id` FOREIGN KEY (`bid_id`) REFERENCES `bid_info` (`id`) ON DELETE CASCADE
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                COMMENT='标段/标包子表 - 一个公告可能含多个标段'
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS `bid_attachment` (
                    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '主键ID',
                    `bid_id` BIGINT UNSIGNED NOT NULL COMMENT '关联 bid_info.id',
                    `file_name` VARCHAR(500) NOT NULL COMMENT '附件文件名',
                    `file_type` VARCHAR(50) DEFAULT NULL COMMENT '文件扩展名(pdf/doc/xls/zip/...)',
                    `original_url` VARCHAR(1000) DEFAULT NULL COMMENT '原始下载链接',
                    `local_path` VARCHAR(500) DEFAULT NULL COMMENT '本地存储路径(已下载时填写)',
                    `file_size` BIGINT DEFAULT NULL COMMENT '文件大小(字节)',
                    `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
                    PRIMARY KEY (`id`),
                    KEY `idx_bid_id` (`bid_id`),
                    CONSTRAINT `fk_bid_attachment_bid_id` FOREIGN KEY (`bid_id`) REFERENCES `bid_info` (`id`) ON DELETE CASCADE
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                COMMENT='公告附件表 - 存储PDF/Word/Excel等附件'
            """)
            conn.commit()
            logger.info("数据表 bid_info, bid_section, bid_attachment 已就绪")

            cursor.execute("SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'bid_info' AND COLUMN_NAME = 'parent_id'", (MYSQL_DATABASE,))
            if not cursor.fetchone():
                cursor.execute("ALTER TABLE bid_info ADD COLUMN `parent_id` BIGINT UNSIGNED DEFAULT NULL COMMENT '关联招标公告ID(中标公告关联招标公告)' AFTER `url_hash`")
                cursor.execute("ALTER TABLE bid_info ADD KEY `idx_parent_id` (`parent_id`)")
                conn.commit()
                logger.info("已添加 parent_id 字段")

            # 复合索引 idx_proj_src_parent: 用于 _resolve_parent_id 高效查找
            # 容错: 即使 SHOW INDEX 查不到 (元数据异常), ADD KEY 失败 (Duplicate) 静默忽略
            try:
                try:
                    cursor.execute("SHOW INDEX FROM bid_info WHERE Key_name = 'idx_proj_src_parent'")
                    exists = cursor.fetchone() is not None
                except Exception:
                    exists = False
                if not exists:
                    try:
                        cursor.execute(
                            "ALTER TABLE bid_info ADD KEY `idx_proj_src_parent` "
                            "(`project_number`, `source`, `parent_id`)"
                        )
                        conn.commit()
                        logger.info("已添加 idx_proj_src_parent 复合索引")
                    except Exception as e:
                        if "1061" in str(e) or "Duplicate" in str(e):
                            logger.debug("idx_proj_src_parent 已存在, 跳过")
                        else:
                            raise
            except Exception as e:
                logger.debug(f"idx_proj_src_parent 索引检查: {e}")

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

            # bid_phase 字段迁移 (2026-06-19: 引入 2 级分类)
            cursor.execute("SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'bid_info' AND COLUMN_NAME = 'bid_phase'", (MYSQL_DATABASE,))
            if not cursor.fetchone():
                cursor.execute("ALTER TABLE bid_info ADD COLUMN `bid_phase` VARCHAR(20) DEFAULT '招标' COMMENT '业务阶段(招标/中标)' AFTER `bid_type`")
                try:
                    cursor.execute("ALTER TABLE bid_info ADD KEY `idx_bid_phase` (`bid_phase`)")
                except Exception:
                    pass
                conn.commit()
                logger.info("已添加 bid_phase 字段 + idx_bid_phase 索引")

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS `api_keys` (
                    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '主键ID',
                    `name` VARCHAR(100) NOT NULL COMMENT 'Key名称(便于识别)',
                    `description` VARCHAR(500) DEFAULT NULL COMMENT '用途描述',
                    `key_hash` VARCHAR(64) NOT NULL COMMENT 'API Key SHA-256 哈希(仅存哈希, 不存明文)',
                    `key_prefix` VARCHAR(20) NOT NULL COMMENT 'Key 前8位(展示用, 用于识别)',
                    `rate_limit` INT NOT NULL DEFAULT 1000 COMMENT '每小时请求限制次数',
                    `is_active` TINYINT NOT NULL DEFAULT 1 COMMENT '是否启用: 1=启用 0=停用',
                    `expires_at` DATETIME DEFAULT NULL COMMENT '过期时间(NULL=永不过期)',
                    `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
                    `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
                    PRIMARY KEY (`id`),
                    UNIQUE KEY `uk_key_hash` (`key_hash`),
                    KEY `idx_is_active` (`is_active`),
                    KEY `idx_created_at` (`created_at`)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                COMMENT='API 密钥表 - 对外 RESTful API 身份认证'
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS `api_request_logs` (
                    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '主键ID',
                    `key_id` BIGINT UNSIGNED NOT NULL COMMENT '关联 api_keys.id',
                    `endpoint` VARCHAR(200) DEFAULT NULL COMMENT '请求端点(/api/v1/bids)',
                    `ip_address` VARCHAR(45) DEFAULT NULL COMMENT '客户端IP(支持 IPv6)',
                    `requested_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '请求时间',
                    PRIMARY KEY (`id`),
                    KEY `idx_key_id` (`key_id`),
                    KEY `idx_requested_at` (`requested_at`),
                    CONSTRAINT `fk_api_request_logs_key_id` FOREIGN KEY (`key_id`) REFERENCES `api_keys` (`id`) ON DELETE CASCADE
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                COMMENT='API 请求日志表'
            """)
            conn.commit()
            logger.info("数据表 api_keys, api_request_logs 已就绪")

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS `admin_users` (
                    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '主键ID',
                    `username` VARCHAR(50) NOT NULL COMMENT '登录用户名',
                    `password_hash` VARCHAR(64) NOT NULL COMMENT '密码 SHA-256 哈希',
                    `display_name` VARCHAR(100) DEFAULT NULL COMMENT '显示名称',
                    `is_active` TINYINT NOT NULL DEFAULT 1 COMMENT '是否启用: 1=启用 0=停用',
                    `last_login_at` DATETIME DEFAULT NULL COMMENT '最后登录时间',
                    `last_login_ip` VARCHAR(45) DEFAULT NULL COMMENT '最后登录IP',
                    `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
                    `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
                    PRIMARY KEY (`id`),
                    UNIQUE KEY `uk_username` (`username`)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                COMMENT='管理员用户表 - 后台管理系统账号'
            """)
            conn.commit()
            logger.info("数据表 admin_users 已就绪")

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS `admin_sessions` (
                    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '主键ID',
                    `token` VARCHAR(64) NOT NULL COMMENT '会话 Token (32字节随机十六进制)',
                    `username` VARCHAR(50) NOT NULL COMMENT '关联用户名',
                    `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '会话创建时间',
                    `expires_at` DATETIME NOT NULL COMMENT '会话过期时间',
                    PRIMARY KEY (`id`),
                    UNIQUE KEY `uk_token` (`token`),
                    KEY `idx_expires_at` (`expires_at`)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                COMMENT='管理员会话表 - session token 存储'
            """)
            conn.commit()
            logger.info("数据表 admin_sessions 已就绪")

            # ========== 政策法规文章表 ==========
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS `bid_news` (
                    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '主键ID',
                    `source` VARCHAR(50) NOT NULL COMMENT '数据来源',
                    `column_key` VARCHAR(50) DEFAULT NULL COMMENT '栏目key',
                    `column_name` VARCHAR(100) DEFAULT NULL COMMENT '栏目中文名',
                    `title` VARCHAR(500) NOT NULL COMMENT '文章标题',
                    `url` VARCHAR(1000) NOT NULL COMMENT '文章链接',
                    `publish_date` DATETIME DEFAULT NULL COMMENT '发布日期',
                    `doc_number` VARCHAR(200) DEFAULT NULL COMMENT '发文字号',
                    `issuing_authority` VARCHAR(300) DEFAULT NULL COMMENT '发布机关',
                    `content` LONGTEXT DEFAULT NULL COMMENT '文章正文(清洗后HTML)',
                    `url_hash` VARCHAR(64) NOT NULL COMMENT 'URL SHA-256 哈希(用于去重)',
                    `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '采集入库时间',
                    `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP COMMENT '更新时间',
                    PRIMARY KEY (`id`),
                    UNIQUE KEY `uk_url_hash` (`url_hash`),
                    KEY `idx_source` (`source`),
                    KEY `idx_column` (`column_key`),
                    KEY `idx_publish_date` (`publish_date`),
                    KEY `idx_created_at` (`created_at`)
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                COMMENT='政策法规文章表 - 存储政策法规栏目文章'
            """)
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS `bid_news_attachment` (
                    `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT '主键ID',
                    `news_id` BIGINT UNSIGNED NOT NULL COMMENT '关联 bid_news.id',
                    `file_name` VARCHAR(500) NOT NULL COMMENT '附件文件名',
                    `file_type` VARCHAR(50) DEFAULT NULL COMMENT '文件扩展名(pdf/doc/xls/zip/...)',
                    `original_url` VARCHAR(1000) DEFAULT NULL COMMENT '原始下载链接',
                    `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间',
                    PRIMARY KEY (`id`),
                    KEY `idx_news_id` (`news_id`),
                    CONSTRAINT `fk_bid_news_att_news_id` FOREIGN KEY (`news_id`) REFERENCES `bid_news` (`id`) ON DELETE CASCADE
                ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
                COMMENT='政策法规文章附件表'
            """)
            conn.commit()
            logger.info("数据表 bid_news, bid_news_attachment 已就绪")

            # 补齐 winner/buyer_address/agent_address/max_price/industry/buyer_type/doc_get_time 等字段
            migrate_report = migrate_bid_info_columns()
            if migrate_report.get("added"):
                logger.info(f"自动补齐 bid_info 列: {migrate_report['added']}")

            # NOTE: 已废弃字段 correction_content / open_bid_record 不再自动删除.
            # 原因: 此数据库与同机其他程序共享, 任意删列可能破坏对方的数据契约.
            # 如确实需要清理, 请管理员手动执行:
            #   ALTER TABLE bid_info DROP COLUMN `correction_content`;
            #   ALTER TABLE bid_info DROP COLUMN `open_bid_record`;
    finally:
        pass
