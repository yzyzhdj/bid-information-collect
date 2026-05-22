-- 添加项目编号和招标文件编号字段
-- 执行: mysql -u root -p bid_data < migration_add_numbers.sql

ALTER TABLE bid_info
ADD COLUMN project_number VARCHAR(100) COMMENT '项目编号' AFTER win_amount,
ADD COLUMN tender_number VARCHAR(100) COMMENT '招标文件编号' AFTER project_number,
ADD INDEX idx_project_number (project_number),
ADD INDEX idx_tender_number (tender_number);
