-- ============================================================
-- 行业资讯功能 - bid_news 表结构扩展
-- 数据库: bid_data
-- 时间:   2026-07-04
-- 用途:   支持"行业资讯"栏目 + 伪原创标记
-- 约束:   本数据库与同机其他程序共享, 此脚本需管理员手动执行
-- ============================================================

USE bid_data;

-- 1. 新增 column_key 索引 (栏目过滤加速)
-- 注: column_key 字段已存在 (VARCHAR 50), 这里只加索引
ALTER TABLE bid_news
  ADD INDEX idx_column_key (column_key);

-- 2. 新增 is_rewritten 字段 (是否经过伪原创处理)
--    0=原始, 1=已伪原创
ALTER TABLE bid_news
  ADD COLUMN is_rewritten TINYINT(1) NOT NULL DEFAULT 0
  COMMENT '是否经过伪原创处理: 0=原始, 1=已伪原创'
  AFTER content;

-- 3. 新增 source_url 字段 (原始来源 URL, 便于溯源)
--    已有 url 字段是详情页 URL, 这里冗余一份原始链接
ALTER TABLE bid_news
  ADD COLUMN source_url VARCHAR(1000) DEFAULT NULL
  COMMENT '原始来源 URL (伪原创后保留原始链接, 便于版权溯源)'
  AFTER url;

-- 4. 新增 tags 字段 (标签, JSON 数组, 便于行业资讯分类)
ALTER TABLE bid_news
  ADD COLUMN tags VARCHAR(500) DEFAULT NULL
  COMMENT '标签 (JSON 数组字符串, 如 ["PPP", "EPC", "绿色建筑"])'
  AFTER is_rewritten;

-- 5. 新增 industry 字段 (所属行业, 便于聚合)
ALTER TABLE bid_news
  ADD COLUMN industry VARCHAR(100) DEFAULT NULL
  COMMENT '所属行业 (如: 工程/服务/货物/科技)'
  AFTER tags;

-- 6. 新增索引: 行业资讯列表按 column_key + publish_date 排序
ALTER TABLE bid_news
  ADD INDEX idx_column_pub (column_key, publish_date);

-- 7. 新增索引: 按 source 过滤
ALTER TABLE bid_news
  ADD INDEX idx_source (source);

-- 8. 验证
SELECT
  COLUMN_NAME, COLUMN_TYPE, COLUMN_DEFAULT, COLUMN_COMMENT
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA = 'bid_data'
  AND TABLE_NAME = 'bid_news'
ORDER BY ORDINAL_POSITION;

SHOW INDEX FROM bid_news;
