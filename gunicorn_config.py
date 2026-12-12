"""
生产环境 gunicorn 配置

部署: 项目根目录下 gunicorn -c gunicorn_config.py wsgi:app
路径全部动态化, 不再硬编码 /www/wwwroot/...
"""
import multiprocessing
import os

# 项目根目录 (本文件所在目录)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(BASE_DIR, "logs")
os.makedirs(LOG_DIR, exist_ok=True)

# ===== 关键配置 =====
wsgi_app = "wsgi:app"

# 监听地址: 内网 + 公网都监听
# 生产环境建议改成 0.0.0.0:5000 或 127.0.0.1:5000 (前置 nginx 时)
bind = os.getenv("GUNICORN_BIND", "0.0.0.0:5000")

# ===== 并发模型 =====
# 单进程 (1 worker) + 多线程 (32 threads) - 用线程共享内存
# 原因: task_manager._tasks / _realtime_logs 是 in-memory 状态, 多 worker 各自独立
#       会导致前端轮询时状态在 4 个 worker 间跳动 (一会采集一会空闲)
# 单 worker + 32 线程既保留并发, 又让状态共享
# -w 1: 进程数 (1 = 单进程, 状态天然共享)
# -k gthread: 每线程 1 个请求 (适合 IO 密集)
# threads: 线程数 (32 覆盖 11 个 spider + 前端并发)
workers = int(os.getenv("GUNICORN_WORKERS", "1"))
worker_class = os.getenv("GUNICORN_WORKER_CLASS", "gthread")
threads = int(os.getenv("GUNICORN_THREADS", "32"))

# ===== 超时 =====
# 单个请求超过 3600s 强制 kill worker (采集器单轮可能运行数小时, 需留出充足时间)
# 注意: 采集器运行在后台线程, 不受请求超时影响, 但 gunicorn master 仍会监控 worker 响应
# sync worker 的 timeout 是指"从接收请求到返回响应"的时间; gthread worker 中每个线程独立
timeout = 3600
# 客户端空闲连接 keep-alive 5s
keepalive = 5
# worker 优雅重启的最大时间
graceful_timeout = 30

# ===== 进程管理 =====
# preload_app=False: 每个 worker 独立加载 app (避免后台线程在主进程中运行)
# 注意: preload_app=True 会导致 task_manager 单例和后台线程在主进程中初始化,
#       worker fork 后这些线程不在 worker 中, gunicorn master 会认为 worker 无响应而重启
#       由于 workers=1, 单进程模式下 preload_app 没有必要
preload_app = False
# max_requests=0: 禁用 worker 自动重启 (防止后台采集线程被强制终止)
# 由于后台线程(demon=False)会阻止进程退出, max_requests 触发的重启会中断采集任务
# 内存泄漏保护由 systemd Watchdog + 自动重启机制替代
max_requests = 0
max_requests_jitter = 0

# ===== 日志 =====
# 走 stdout/stderr, 由 systemd journal 统一收集 (解决 logs/ 目录权限问题)
accesslog = "-"
errorlog = "-"
loglevel = os.getenv("GUNICORN_LOG_LEVEL", "info")
# access 日志格式
access_log_format = '%(h)s %(l)s %(u)s %(t)s "%(r)s" %(s)s %(b)s "%(f)s" "%(a)s" %(L)s'

# ===== 进程名 (ps/top 显示友好) =====
proc_name = "bid-collector"

# ===== 兼容性 =====
# 允许 settings 模块中可能的同步请求库 (urllib3 兼容性)
forwarded_allow_ips = "*"

# ===== 启动 banner =====
def on_starting(server):
    server.log.info(f"[gunicorn] BASE_DIR = {BASE_DIR}")
    server.log.info(f"[gunicorn] workers = {workers}, threads = {threads}, "
                    f"worker_class = {worker_class}, bind = {bind}")


def post_fork(server, worker):
    server.log.info(f"[gunicorn] Worker {worker.pid} spawned")


def worker_int(worker):
    worker.log.info(f"[gunicorn] Worker {worker.pid} received SIGINT")


def worker_abort(worker):
    worker.log.error(f"[gunicorn] Worker {worker.pid} aborted (timeout)")


def worker_exiting(server, worker):
    """Worker 退出时记录内存使用, 帮助排查 OOM kill"""
    try:
        import resource, os
        rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        rss_mb = rss_kb / 1024
        worker.log.warning(
            f"[gunicorn] Worker {worker.pid} exiting, "
            f"peak RSS={rss_mb:.0f}MB, PID={os.getpid()}"
        )
    except Exception:
        worker.log.warning(f"[gunicorn] Worker {worker.pid} exiting")
