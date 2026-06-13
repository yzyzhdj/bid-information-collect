import threading
import time
from datetime import datetime
from loguru import logger
from bid_collector.db.mysql_helper import db_manager


class SpiderTaskManager:
    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._initialized = True
        self._tasks = {}
        self._stop_events = {}
        self._scheduler_thread = None
        self._scheduler_running = False
        self._scheduler_interval = 4
        self._task_history = []
        self._tasks_lock = threading.Lock()
        self._scheduler_lock = threading.Lock()
        self._realtime_logs = []
        self._logs_lock = threading.Lock()
        self._init_tasks()

    def _init_tasks(self):
        spider_configs = [
            {
                "name": "ccgp",
                "label": "中国政府采购网",
                "description": "采集中国政府采购网的招标公告和中标公告",
            },
            {
                "name": "ceb",
                "label": "中国招标投标公共服务平台",
                "description": "采集中国招标投标公共服务平台的招标信息",
            },
            {
                "name": "ggzy",
                "label": "全国公共资源交易平台",
                "description": "采集全国公共资源交易平台的招标信息",
            },
            {
                "name": "lanzhou",
                "label": "兰州市公共资源交易中心",
                "description": "采集兰州市公共资源交易中心的招标计划",
            },
            {
                "name": "jiangxi",
                "label": "江西省公共资源交易平台",
                "description": "采集江西省公共资源交易平台的交易公告和成交公示",
            },
        ]
        for cfg in spider_configs:
            self._tasks[cfg["name"]] = {
                "name": cfg["name"],
                "label": cfg["label"],
                "description": cfg["description"],
                "status": "idle",
                "progress": None,
                "started_at": None,
                "finished_at": None,
                "collected": 0,
                "error": None,
                "thread": None,
            }
            self._stop_events[cfg["name"]] = threading.Event()

    def get_all_tasks(self):
        with self._tasks_lock:
            result = []
            for name, task in self._tasks.items():
                result.append({
                    "name": task["name"],
                    "label": task["label"],
                    "description": task["description"],
                    "status": task["status"],
                    "progress": task["progress"],
                    "started_at": task["started_at"].isoformat() if task["started_at"] else None,
                    "finished_at": task["finished_at"].isoformat() if task["finished_at"] else None,
                    "collected": task["collected"],
                    "error": task["error"],
                })
        return result

    def get_task(self, name):
        with self._tasks_lock:
            task = self._tasks.get(name)
            if not task:
                return None
            return {
                "name": task["name"],
                "label": task["label"],
                "description": task["description"],
                "status": task["status"],
                "progress": task["progress"],
                "started_at": task["started_at"].isoformat() if task["started_at"] else None,
                "finished_at": task["finished_at"].isoformat() if task["finished_at"] else None,
                "collected": task["collected"],
                "error": task["error"],
            }

    def start_task(self, name, max_pages=5):
        with self._tasks_lock:
            task = self._tasks.get(name)
            if not task:
                return False, f"未知采集器: {name}"

            if task["status"] == "running":
                return False, f"采集器 {task['label']} 正在运行中"

            self._stop_events[name].clear()

            task["status"] = "running"
            task["progress"] = "初始化中..."
            task["started_at"] = datetime.now()
            task["finished_at"] = None
            task["collected"] = 0
            task["error"] = None

            thread = threading.Thread(
                target=self._run_spider,
                args=(name, max_pages),
                daemon=True,
            )
            task["thread"] = thread
            thread.start()
            return True, f"采集器 {task['label']} 已启动"

    def start_all(self, max_pages=5):
        results = []
        for name in self._tasks:
            ok, msg = self.start_task(name, max_pages)
            results.append({"name": name, "success": ok, "message": msg})
            if ok:
                time.sleep(0.5)
        return results

    def stop_task(self, name):
        with self._tasks_lock:
            task = self._tasks.get(name)
            if not name:
                return False, f"未知采集器: {name}"

            if task["status"] != "running":
                return False, f"采集器 {task['label']} 未在运行"

            self._stop_events[name].set()
            task["status"] = "stopping"
            task["progress"] = "正在停止..."
            return True, f"正在停止采集器 {task['label']}"

    def should_stop(self, name):
        return self._stop_events.get(name, threading.Event()).is_set()

    def get_scheduler_status(self):
        return {
            "running": self._scheduler_running,
            "interval_hours": self._scheduler_interval,
            "next_run": self._get_next_run_time(),
        }

    def start_scheduler(self, interval_hours=4):
        if self._scheduler_running:
            return False, "定时任务已在运行"

        self._scheduler_interval = interval_hours
        self._scheduler_running = True
        self._scheduler_thread = threading.Thread(
            target=self._scheduler_loop,
            daemon=True,
        )
        self._scheduler_thread.start()
        return True, f"定时任务已启动，每 {interval_hours} 小时执行一次"

    def stop_scheduler(self):
        if not self._scheduler_running:
            return False, "定时任务未在运行"

        self._scheduler_running = False
        return True, "定时任务已停止"

    def _scheduler_loop(self):
        logger.info(f"定时采集启动，间隔 {self._scheduler_interval} 小时")
        self.start_all(max_pages=3)

        while self._scheduler_running:
            time.sleep(60)
            next_run = self._get_next_run_time()
            if next_run and datetime.now() >= next_run:
                logger.info("定时任务触发采集")
                self.start_all(max_pages=3)
                self._task_history.append({
                    "triggered_at": datetime.now().isoformat(),
                    "type": "scheduled",
                })

    def _get_next_run_time(self):
        if not self._scheduler_running:
            return None
        running_tasks = [t for t in self._tasks.values() if t["started_at"]]
        if not running_tasks:
            return datetime.now().isoformat()
        latest_start = max(t["started_at"] for t in running_tasks if t["started_at"])
        from datetime import timedelta
        next_time = latest_start + timedelta(hours=self._scheduler_interval)
        return next_time.isoformat()

    def _run_spider(self, name, max_pages):
        with self._tasks_lock:
            task = self._tasks.get(name)
            if not task:
                return

        try:
            from bid_collector.main import SPIDERS

            spider_cls = SPIDERS.get(name)
            if not spider_cls:
                with self._tasks_lock:
                    task["status"] = "error"
                    task["error"] = f"未找到采集器类: {name}"
                self.add_log(name, f"错误: 未找到采集器类 {name}", "error")
                return

            spider = spider_cls()
            spider.stop_check = lambda: self.should_stop(name)

            original_save = spider.save_bid
            collected = [0]

            def counting_save(bid_data):
                if self.should_stop(name):
                    return False
                result = original_save(bid_data)
                if result:
                    collected[0] += 1
                    with self._tasks_lock:
                        task["collected"] = collected[0]
                        task["progress"] = f"已采集 {collected[0]} 条"
                    if collected[0] % 10 == 0:
                        self.add_log(name, f"已采集 {collected[0]} 条数据...", "info")
                return result

            spider.save_bid = counting_save

            with self._tasks_lock:
                task["progress"] = f"开始采集 (最多 {max_pages} 页)"

            self.add_log(name, f"开始采集，预计最多 {max_pages} 页", "info")

            count = spider.run(max_pages=max_pages)

            with self._tasks_lock:
                if self.should_stop(name):
                    task["status"] = "stopped"
                    task["progress"] = f"已停止 (采集 {count} 条)"
                else:
                    task["status"] = "completed"
                    task["progress"] = f"完成 (共 {count} 条)"

                task["collected"] = count
                task["finished_at"] = datetime.now()

                self._task_history.append({
                    "spider": name,
                    "label": task["label"],
                    "started_at": task["started_at"].isoformat() if task["started_at"] else None,
                    "finished_at": task["finished_at"].isoformat(),
                    "collected": count,
                    "status": task["status"],
                })

            self.add_log(name, f"采集完成，共 {count} 条", "success")
            logger.info(f"采集器 {task['label']} 完成, 采集 {count} 条")

        except Exception as e:
            with self._tasks_lock:
                task["status"] = "error"
                task["error"] = str(e)
                task["finished_at"] = datetime.now()
            self.add_log(name, f"采集异常: {str(e)}", "error")
            logger.error(f"采集器 {name} 运行异常: {e}")

    def get_history(self, limit=50):
        return self._task_history[-limit:]

    def add_log(self, spider_name, message, level="info"):
        with self._logs_lock:
            log_entry = {
                "time": datetime.now().isoformat(),
                "spider": spider_name,
                "level": level,
                "message": message
            }
            self._realtime_logs.append(log_entry)
            if len(self._realtime_logs) > 200:
                self._realtime_logs = self._realtime_logs[-200:]

    def get_realtime_logs(self, limit=50):
        with self._logs_lock:
            return self._realtime_logs[-limit:]

    def clear_logs(self):
        with self._logs_lock:
            self._realtime_logs.clear()


task_manager = SpiderTaskManager()
