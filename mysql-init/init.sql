CREATE DATABASE IF NOT EXISTS bid_data CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

USE bid_data;

SET NAMES utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS bid_info (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    source VARCHAR(50) NOT NULL,
    title VARCHAR(500) NOT NULL,
    url VARCHAR(1000) NOT NULL,
    buyer VARCHAR(300),
    buyer_contact VARCHAR(300),
    agent VARCHAR(300),
    agent_contact VARCHAR(300),
    deadline VARCHAR(200),
    budget VARCHAR(200),
    publish_date DATETIME,
    bidding_method VARCHAR(100),
    supervisor VARCHAR(300),
    notice_nature VARCHAR(100),
    bid_type VARCHAR(50),
    open_bid_time VARCHAR(200),
    province VARCHAR(50),
    city VARCHAR(100),
    content LONGTEXT,
    transaction_result LONGTEXT,
    correction_content LONGTEXT,
    open_bid_record LONGTEXT,
    url_hash VARCHAR(64) NOT NULL UNIQUE,
    parent_id BIGINT UNSIGNED,
    winner VARCHAR(300),
    win_amount VARCHAR(200),
    project_number VARCHAR(100) COMMENT '项目编号',
    tender_number VARCHAR(100) COMMENT '招标文件编号',
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_source (source),
    INDEX idx_bid_type (bid_type),
    INDEX idx_publish_date (publish_date),
    INDEX idx_buyer (buyer),
    INDEX idx_bidding_method (bidding_method),
    INDEX idx_created_at (created_at),
    INDEX idx_province (province),
    INDEX idx_city (city),
    INDEX idx_parent_id (parent_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS bid_section (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    bid_id BIGINT UNSIGNED NOT NULL,
    section_name VARCHAR(300),
    section_number VARCHAR(100),
    package_number VARCHAR(100),
    bid_document VARCHAR(500),
    estimated_price VARCHAR(200),
    section_category VARCHAR(200),
    bidding_category VARCHAR(100),
    qualification TEXT,
    section_content TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (bid_id) REFERENCES bid_info(id) ON DELETE CASCADE,
    INDEX idx_bid_id (bid_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS bid_attachment (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    bid_id BIGINT UNSIGNED NOT NULL,
    file_name VARCHAR(500) NOT NULL,
    original_url VARCHAR(1000),
    local_path VARCHAR(500),
    file_size BIGINT,
    file_type VARCHAR(50),
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (bid_id) REFERENCES bid_info(id) ON DELETE CASCADE,
    INDEX idx_bid_id (bid_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS api_keys (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    description VARCHAR(500),
    key_hash VARCHAR(64) NOT NULL UNIQUE,
    key_prefix VARCHAR(20) NOT NULL,
    rate_limit INT DEFAULT 1000,
    is_active TINYINT DEFAULT 1,
    expires_at DATETIME,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME ON UPDATE CURRENT_TIMESTAMP,
    INDEX idx_key_hash (key_hash),
    INDEX idx_is_active (is_active)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS api_request_logs (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    key_id BIGINT UNSIGNED NOT NULL,
    endpoint VARCHAR(200),
    ip_address VARCHAR(45),
    requested_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (key_id) REFERENCES api_keys(id) ON DELETE CASCADE,
    INDEX idx_key_id (key_id),
    INDEX idx_requested_at (requested_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS admin_users (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    username VARCHAR(50) NOT NULL,
    password_hash VARCHAR(64) NOT NULL,
    display_name VARCHAR(100),
    is_active TINYINT DEFAULT 1,
    last_login_at DATETIME,
    last_login_ip VARCHAR(45),
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME ON UPDATE CURRENT_TIMESTAMP,
    UNIQUE KEY uk_username (username)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS admin_sessions (
    id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    token VARCHAR(64) NOT NULL,
    username VARCHAR(50) NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at DATETIME NOT NULL,
    UNIQUE KEY uk_token (token),
    KEY idx_expires_at (expires_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

INSERT INTO api_keys (name, description, key_hash, key_prefix, rate_limit, expires_at) VALUES
('demo_key', '演示用API Key', '3a7f5d2e4b8c6a9d1f3e5c7b9a8d6f4e2c0a1b3d5f7h9j0k2l4m6n8p0q2s4u6w8y0', 'bid_demo_a1b2', 1000, NULL);

INSERT INTO api_keys (name, description, key_hash, key_prefix, rate_limit, expires_at) VALUES
('test_key', '测试用API Key', '1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6q7r8s9t0u1v2w3x4y5z6a7b8c9d0e1f2g3h4', 'bid_test_c3d4', 500, NULL);
