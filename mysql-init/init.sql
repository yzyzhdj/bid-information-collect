-- =====================================================================
--  招标信息采集系统 - 数据库初始化脚本
--  数据库: bid_data
--  字符集: utf8mb4 / utf8mb4_unicode_ci (支持 emoji 和生僻字)
--  引擎:   InnoDB (事务支持 + 外键约束)
--  说明:   本脚本是全新初始化; 已有库请使用 migrate_comments_and_cleanup.py
-- =====================================================================

CREATE DATABASE IF NOT EXISTS bid_data CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

USE bid_data;

SET NAMES utf8mb4 COLLATE utf8mb4_unicode_ci;


-- =====================================================================
--  表: bid_info  招标信息主表
--  说明: 存储从各采集器 (CCGP/GGZY/江西/甘肃/青海/CEB等) 抓取到的招标/中标公告
-- =====================================================================
CREATE TABLE IF NOT EXISTS bid_info (
    id              BIGINT UNSIGNED AUTO_INCREMENT  PRIMARY KEY                                          COMMENT '主键ID',

    -- 基础信息
    source          VARCHAR(50)   NOT NULL                                                                COMMENT '数据来源(中国政府采购网/全国公共资源交易平台/...)',
    title           VARCHAR(500)  NOT NULL                                                                COMMENT '公告标题',
    url             VARCHAR(1000) NOT NULL                                                                COMMENT '原始公告链接',
    url_hash        VARCHAR(64)   NOT NULL                                                                COMMENT 'URL SHA-256 哈希(用于去重)',
    project_number  VARCHAR(200)                  DEFAULT NULL                                           COMMENT '项目编号(如 GC-2024-001)',
    publish_date    DATETIME                      DEFAULT NULL                                           COMMENT '公告发布时间',

    -- 采购方/代理方
    buyer           VARCHAR(300)                  DEFAULT NULL                                           COMMENT '采购单位(招标人/采购人)',
    buyer_contact   VARCHAR(300)                  DEFAULT NULL                                           COMMENT '采购人联系人/电话',
    buyer_address   VARCHAR(300)                  DEFAULT NULL                                           COMMENT '采购人地址',
    agent           VARCHAR(300)                  DEFAULT NULL                                           COMMENT '招标代理机构',
    agent_contact   VARCHAR(300)                  DEFAULT NULL                                           COMMENT '代理机构联系人/电话',
    agent_address   VARCHAR(300)                  DEFAULT NULL                                           COMMENT '代理机构地址',

    -- 公告分类
    bid_type        VARCHAR(50)                   DEFAULT NULL                                           COMMENT '公告类型(招标公告/中标公告/中标候选人公示/...)',
    notice_nature   VARCHAR(100)                  DEFAULT NULL                                           COMMENT '公告性质(招标公告/中标结果/成交公示/...)',
    category        VARCHAR(20)                   DEFAULT NULL                                           COMMENT '采购分类(工程类/服务类/货物类/其他)',
    bidding_method  VARCHAR(100)                  DEFAULT NULL                                           COMMENT '招标方式(公开招标/邀请招标/竞争性磋商/竞争性谈判/询价/...)',
    supervisor      VARCHAR(300)                  DEFAULT NULL                                           COMMENT '监管部门(行政监督部门)',

    -- 时间/金额
    deadline        VARCHAR(200)                  DEFAULT NULL                                           COMMENT '投标截止时间(原文保留字符串格式)',
    open_bid_time   VARCHAR(200)                  DEFAULT NULL                                           COMMENT '开标/磋商时间',
    budget          VARCHAR(200)                  DEFAULT NULL                                           COMMENT '预算金额(原文字符串,如 "100.50万元")',
    max_price       VARCHAR(200)                  DEFAULT NULL                                           COMMENT '最高限价',

    -- 中标信息 (仅中标/成交类公告有值)
    winner          VARCHAR(300)                  DEFAULT NULL                                           COMMENT '中标供应商/单位(中标人)',
    win_amount      VARCHAR(200)                  DEFAULT NULL                                           COMMENT '中标(成交)金额(原文字符串)',
    winner_contact  VARCHAR(300)                  DEFAULT NULL                                           COMMENT '中标人联系方式(联系人 + 电话)',

    -- 预留字段 (API 契约要求, 暂未填充)
    industry        VARCHAR(100)                  DEFAULT NULL                                           COMMENT '行业分类(预留)',
    buyer_type      VARCHAR(50)                   DEFAULT NULL                                           COMMENT '采购人类型(预留: 政府采购/企业采购/工程招标)',
    doc_get_time    VARCHAR(200)                  DEFAULT NULL                                           COMMENT '文件获取时间(预留)',

    -- 内容
    content         LONGTEXT                      DEFAULT NULL                                           COMMENT '公告正文(清洗后纯文本)',
    transaction_result LONGTEXT                  DEFAULT NULL                                           COMMENT '成交公示内容(独立 tab 抓取)',

    -- 关联
    parent_id       BIGINT UNSIGNED               DEFAULT NULL                                           COMMENT '关联招标公告ID(中标公告→招标公告)',

    -- 地区
    province        VARCHAR(50)                   DEFAULT NULL                                           COMMENT '省份',
    city            VARCHAR(100)                  DEFAULT NULL                                           COMMENT '城市/地区',

    -- 审计
    created_at      DATETIME   DEFAULT CURRENT_TIMESTAMP                                                COMMENT '采集入库时间',
    updated_at      DATETIME   ON UPDATE CURRENT_TIMESTAMP                                              COMMENT '更新时间',

    -- 索引
    UNIQUE KEY uk_url_hash (url_hash),
    INDEX idx_source (source),
    INDEX idx_bid_type (bid_type),
    INDEX idx_category (category),
    INDEX idx_publish_date (publish_date),
    INDEX idx_buyer (buyer),
    INDEX idx_bidding_method (bidding_method),
    INDEX idx_created_at (created_at),
    INDEX idx_province (province),
    INDEX idx_city (city),
    INDEX idx_parent_id (parent_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
COMMENT='招标信息主表 - 存储各来源的招标/中标公告';


-- =====================================================================
--  表: bid_section  标段/标包信息表
--  说明: 1 个公告可能包含多个标段(分包), 用 bid_id 关联到 bid_info
-- =====================================================================
CREATE TABLE IF NOT EXISTS bid_section (
    id                  BIGINT UNSIGNED AUTO_INCREMENT  PRIMARY KEY                                  COMMENT '主键ID',
    bid_id              BIGINT UNSIGNED   NOT NULL                                                    COMMENT '关联 bid_info.id',

    section_name        VARCHAR(300)                  DEFAULT NULL                                   COMMENT '标段/合同包名称',
    section_number      VARCHAR(100)                  DEFAULT NULL                                   COMMENT '标段编号',
    package_number      VARCHAR(100)                  DEFAULT NULL                                   COMMENT '包号/包编号',
    bid_document        VARCHAR(500)                  DEFAULT NULL                                   COMMENT '招标文件名称或下载链接',
    estimated_price     VARCHAR(200)                  DEFAULT NULL                                   COMMENT '标段合同估算价(万元)',
    section_category    VARCHAR(200)                  DEFAULT NULL                                   COMMENT '标段(包)分类名称',
    bidding_category    VARCHAR(100)                  DEFAULT NULL                                   COMMENT '招标类别',
    qualification       TEXT                          DEFAULT NULL                                   COMMENT '投标人资格条件',
    section_content     TEXT                          DEFAULT NULL                                   COMMENT '标段内容/采购需求',

    created_at          DATETIME   DEFAULT CURRENT_TIMESTAMP                                         COMMENT '创建时间',

    FOREIGN KEY (bid_id) REFERENCES bid_info(id) ON DELETE CASCADE,
    INDEX idx_bid_id (bid_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
COMMENT='标段/标包子表 - 一个公告可能含多个标段';


-- =====================================================================
--  表: bid_attachment  公告附件表
--  说明: 存储公告中包含的附件 (PDF/Word/Excel等)
--        local_path 为空时表示仅外链, 非空时表示已下载到本地
-- =====================================================================
CREATE TABLE IF NOT EXISTS bid_attachment (
    id              BIGINT UNSIGNED AUTO_INCREMENT  PRIMARY KEY                                       COMMENT '主键ID',
    bid_id          BIGINT UNSIGNED   NOT NULL                                                       COMMENT '关联 bid_info.id',

    file_name       VARCHAR(500)      NOT NULL                                                        COMMENT '附件文件名',
    file_type       VARCHAR(50)                    DEFAULT NULL                                       COMMENT '文件扩展名(pdf/doc/xls/zip/...)',
    original_url    VARCHAR(1000)                  DEFAULT NULL                                       COMMENT '原始下载链接',
    local_path      VARCHAR(500)                  DEFAULT NULL                                        COMMENT '本地存储路径(已下载时填写)',
    file_size       BIGINT                         DEFAULT NULL                                       COMMENT '文件大小(字节)',

    created_at      DATETIME   DEFAULT CURRENT_TIMESTAMP                                              COMMENT '创建时间',

    FOREIGN KEY (bid_id) REFERENCES bid_info(id) ON DELETE CASCADE,
    INDEX idx_bid_id (bid_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
COMMENT='公告附件表 - 存储PDF/Word/Excel等附件';


-- =====================================================================
--  表: api_keys  API 密钥表
--  说明: 用于对外提供 RESTful API 时的身份认证
-- =====================================================================
CREATE TABLE IF NOT EXISTS api_keys (
    id              BIGINT UNSIGNED AUTO_INCREMENT  PRIMARY KEY                                       COMMENT '主键ID',
    name            VARCHAR(100)   NOT NULL                                                            COMMENT 'Key名称(便于识别)',
    description     VARCHAR(500)                  DEFAULT NULL                                         COMMENT '用途描述',
    key_hash        VARCHAR(64)    NOT NULL UNIQUE                                                    COMMENT 'API Key SHA-256 哈希(仅存哈希, 不存明文)',
    key_prefix      VARCHAR(20)    NOT NULL                                                            COMMENT 'Key 前8位(展示用, 用于识别)',
    rate_limit      INT            DEFAULT 1000                                                        COMMENT '每小时请求限制次数',
    is_active       TINYINT        DEFAULT 1                                                          COMMENT '是否启用: 1=启用 0=停用',
    expires_at      DATETIME                      DEFAULT NULL                                         COMMENT '过期时间(NULL=永不过期)',

    created_at      DATETIME   DEFAULT CURRENT_TIMESTAMP                                              COMMENT '创建时间',
    updated_at      DATETIME   ON UPDATE CURRENT_TIMESTAMP                                            COMMENT '更新时间',

    INDEX idx_key_hash (key_hash),
    INDEX idx_is_active (is_active)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
COMMENT='API 密钥表 - 对外 RESTful API 身份认证';


-- =====================================================================
--  表: api_request_logs  API 请求日志表
--  说明: 记录每个 API Key 的访问日志, 用于审计和限流
-- =====================================================================
CREATE TABLE IF NOT EXISTS api_request_logs (
    id              BIGINT UNSIGNED AUTO_INCREMENT  PRIMARY KEY                                       COMMENT '主键ID',
    key_id          BIGINT UNSIGNED   NOT NULL                                                        COMMENT '关联 api_keys.id',
    endpoint        VARCHAR(200)                  DEFAULT NULL                                        COMMENT '请求端点(/api/v1/bids)',
    ip_address      VARCHAR(45)                   DEFAULT NULL                                        COMMENT '客户端IP(支持 IPv6)',
    requested_at    DATETIME   DEFAULT CURRENT_TIMESTAMP                                               COMMENT '请求时间',

    FOREIGN KEY (key_id) REFERENCES api_keys(id) ON DELETE CASCADE,
    INDEX idx_key_id (key_id),
    INDEX idx_requested_at (requested_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
COMMENT='API 请求日志表';


-- =====================================================================
--  表: admin_users  管理员用户表
--  说明: 后台管理系统的登录账号
-- =====================================================================
CREATE TABLE IF NOT EXISTS admin_users (
    id              BIGINT UNSIGNED AUTO_INCREMENT  PRIMARY KEY                                       COMMENT '主键ID',
    username        VARCHAR(50)    NOT NULL  UNIQUE                                                   COMMENT '登录用户名',
    password_hash   VARCHAR(64)    NOT NULL                                                            COMMENT '密码 SHA-256 哈希',
    display_name    VARCHAR(100)                  DEFAULT NULL                                        COMMENT '显示名称',
    is_active       TINYINT        NOT NULL  DEFAULT 1                                                COMMENT '是否启用: 1=启用 0=停用',
    last_login_at   DATETIME                      DEFAULT NULL                                        COMMENT '最后登录时间',
    last_login_ip   VARCHAR(45)                   DEFAULT NULL                                        COMMENT '最后登录IP',

    created_at      DATETIME   NOT NULL  DEFAULT CURRENT_TIMESTAMP                                    COMMENT '创建时间',
    updated_at      DATETIME   NOT NULL  DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP        COMMENT '更新时间',

    UNIQUE KEY uk_username (username)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
COMMENT='管理员用户表 - 后台管理系统账号';


-- =====================================================================
--  表: admin_sessions  管理员会话表
--  说明: 存储后台登录后的 session token, 用于免登录访问
-- =====================================================================
CREATE TABLE IF NOT EXISTS admin_sessions (
    id              BIGINT UNSIGNED AUTO_INCREMENT  PRIMARY KEY                                       COMMENT '主键ID',
    token           VARCHAR(64)    NOT NULL  UNIQUE                                                   COMMENT '会话 Token (32字节随机十六进制)',
    username        VARCHAR(50)    NOT NULL                                                            COMMENT '关联用户名',
    created_at      DATETIME       NOT NULL  DEFAULT CURRENT_TIMESTAMP                                COMMENT '会话创建时间',
    expires_at      DATETIME       NOT NULL                                                            COMMENT '会话过期时间',

    UNIQUE KEY uk_token (token),
    KEY idx_expires_at (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
COMMENT='管理员会话表 - session token 存储';


-- =====================================================================
--  初始数据: 演示用 API Key
--  注意: 实际部署时应该删除 demo_key / test_key 并生成新 key
-- =====================================================================
INSERT INTO api_keys (name, description, key_hash, key_prefix, rate_limit, expires_at) VALUES
('demo_key', '演示用API Key', '3a7f5d2e4b8c6a9d1f3e5c7b9a8d6f4e2c0a1b3d5f7h9j0k2l4m6n8p0q2s4u6w8y0', 'bid_demo_a1b2', 1000, NULL);

INSERT INTO api_keys (name, description, key_hash, key_prefix, rate_limit, expires_at) VALUES
('test_key', '测试用API Key', '1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6q7r8s9t0u1v2w3x4y5z6a7b8c9d0e1f2g3h4', 'bid_test_c3d4', 500, NULL);
