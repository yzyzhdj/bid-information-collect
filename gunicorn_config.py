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
# 单个请求超过 180s 强制 kill worker (避免 spider 卡死拖垮 worker)
timeout = 180
# 客户端空闲连接 keep-alive 5s
keepalive = 5
# worker 优雅重启的最大时间
graceful_timeout = 30

# ===== 进程管理 =====
# preload_app=True: 主进程先加载 app, 再 fork worker (节省内存 + 早发现 import 错误)
preload_app = True
# worker 超时挂起自动重启 (默认 false, 建议开)
# 注意: 当前 workers=1 单进程模式, max_requests 触发的是 master 重启 (短时中断)
# 调大到 10000 减少重启频率; 长跑爬虫内存稳定, 不需频繁回收
max_requests = 10000        # 每个 worker 处理 10000 个请求后回收 (防内存泄漏)
max_requests_jitter = 500   # 随机抖动, 避免 worker 集中重启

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
