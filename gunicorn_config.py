import multiprocessing

bind = "127.0.0.1:5000"
workers = multiprocessing.cpu_count() * 2 + 1
threads = 2
timeout = 180
keepalive = 5
preload_app = True
accesslog = "/www/wwwroot/bid_collector_app/logs/access.log"
errorlog = "/www/wwwroot/bid_collector_app/logs/error.log"
loglevel = "info"
pidfile = "/www/wwwroot/bid_collector_app/logs/gunicorn.pid"
