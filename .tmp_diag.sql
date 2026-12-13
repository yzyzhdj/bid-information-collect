-- ============================================================
-- 今日新增为 0 的诊断 SQL (在服务器上执行)
--
-- 用法: mysql -u bid_data -p bid_data < _diag.sql
-- 或:   mysql -u bid_data -p bid_data -e "SELECT ..."
-- ============================================================

-- 1) MySQL 的时区设置 (session + global + 系统时区)
SELECT '--- 时区诊断 ---' AS info;
SELECT @@session.time_zone AS session_tz, @@global.time_zone AS global_tz,
       SYSTEM_VARIABLE_VALUE AS system_tz
FROM performance_schema.global_variables
WHERE VARIABLE_NAME = 'system_time_zone';

-- 2) 今天到底入库了多少 (用 CURDATE 和 DATE(created_at) 对比)
SELECT '--- 今日 vs 昨天 vs 近 3 天 ---' AS info;
SELECT
    DATE(created_at) AS dt,
    COUNT(*) AS cnt
FROM bid_info
WHERE created_at >= DATE_SUB(CURDATE(), INTERVAL 3 DAY)
GROUP BY DATE(created_at)
ORDER BY dt DESC;

-- 3) 最新的 5 条 (看 created_at 实际是什么时间)
SELECT '--- 最新 5 条的 created_at ---' AS info;
SELECT id, source, title, created_at
FROM bid_info
ORDER BY created_at DESC
LIMIT 5;

-- 4) 跨时区判断: 如果 created_at 存的是 UTC 但 CURDATE() 用的是 Asia/Shanghai
--    则 00:00 ~ 08:00 UTC 的记录会被算到"昨天"
SELECT '--- created_at vs 当前服务器时间对比 ---' AS info;
SELECT
    NOW() AS mysql_now,
    CURDATE() AS mysql_today,
    UNIX_TIMESTAMP(NOW()) AS mysql_ts,
    MAX(created_at) AS max_created_at,
    UNIX_TIMESTAMP(MAX(created_at)) AS max_created_ts,
    TIMESTAMPDIFF(HOUR, MAX(created_at), NOW()) AS hour_diff;

-- 5) 最近 24 小时 vs 今日的差异 (如果 MySQL 时区是 UTC, 近 24 小时会有数据但今日为 0)
SELECT '--- 今日 vs 近 24 小时 ---' AS info;
SELECT
    (SELECT COUNT(*) FROM bid_info WHERE DATE(created_at) = CURDATE()) AS today_cnt,
    (SELECT COUNT(*) FROM bid_info WHERE created_at >= DATE_SUB(NOW(), INTERVAL 24 HOUR)) AS last24h_cnt,
    (SELECT COUNT(*) FROM bid_info WHERE created_at >= DATE_SUB(NOW(), INTERVAL 8 HOUR)) AS last8h_cnt;
