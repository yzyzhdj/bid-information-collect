#!/bin/bash
# 采集器健康检查脚本 (部署到 /opt/scripts/check_bid_collector.sh, 由 crontab 定时调用)
# 代理池健康接口返回非 200 时自动重启服务并邮件告警
RESP=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:5000/api/admin/collector/proxy/health)
if [ "$RESP" != "200" ]; then
    sudo systemctl restart bid-collector
    echo "[$(date)] bid-collector 异常 ($RESP), 已自动重启" | mail -s "alert" 592568992@qq.com
fi
