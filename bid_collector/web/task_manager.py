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
        self._scheduler_interval_minutes = 240  # 默认 4 小时 = 240 分钟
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
            {
                "name": "qhggzy",
                "label": "青海省公共资源交易平台",
                "description": "采集青海省公共资源交易平台的招标公告和政府采购公告",
            },
            {
                "name": "ccgp_zcfg",
                "label": "中国政府采购网-政策法规",
                "description": "采集中国政府采购网政策法规栏目文章，按栏目逐栏采集",
            },
            {
                "name": "gansu",
                "label": "甘肃经济信息网",
                "description": "采集甘肃经济信息网公开招标、中标公示、竞争性磋商等7个栏目",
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
                "skipped": 0,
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
                    "skipped": task.get("skipped", 0),
                    "error": task.get("error"),
                    "error_traceback": task.get("error_traceback"),
                    "error_location": task.get("error_location"),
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
                "skipped": task.get("skipped", 0),
                "error": task.get("error"),
                "error_traceback": task.get("error_traceback"),
                "error_location": task.get("error_location"),
            }

    def start_task(self, name, max_pages=5, start_date=None):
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
            task["skipped"] = 0
            task["error"] = None
            task["start_date"] = start_date

            thread = threading.Thread(
                target=self._run_spider,
                args=(name, max_pages, start_date),
                daemon=True,
            )
            task["thread"] = thread
            thread.start()
            return True, f"采集器 {task['label']} 已启动"

    def start_all(self, max_pages=5, start_date=None):
        results = []
        for name in self._tasks:
            ok, msg = self.start_task(name, max_pages, start_date)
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
            "interval_minutes": self._scheduler_interval_minutes,
            "interval_hours": round(self._scheduler_interval_minutes / 60, 2),
            "next_run": self._get_next_run_time(),
        }

    def start_scheduler(self, interval_minutes=240, interval_hours=None):
        """启动定时任务.

        Args:
            interval_minutes: 间隔分钟数 (推荐)
            interval_hours: 间隔小时数 (兼容旧 API)
        """
        if self._scheduler_running:
            return False, "定时任务已在运行"

        if interval_hours is not None:
            interval_minutes = int(interval_hours * 60)
        interval_minutes = max(1, int(interval_minutes))

        self._scheduler_interval_minutes = interval_minutes
        self._scheduler_running = True
        self._scheduler_thread = threading.Thread(
            target=self._scheduler_loop,
            daemon=True,
        )
        self._scheduler_thread.start()
        return True, f"定时任务已启动，每 {interval_minutes} 分钟执行一次"

    def stop_scheduler(self):
        if not self._scheduler_running:
            return False, "定时任务未在运行"

        self._scheduler_running = False
        return True, "定时任务已停止"

    def _scheduler_loop(self):
        interval = self._scheduler_interval_minutes
        logger.info(f"定时采集启动，间隔 {interval} 分钟")
        # 定时任务默认只采集最近 1 天 (避免重复拉历史数据)
        from datetime import timedelta
        default_start = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        self.start_all(max_pages=3, start_date=default_start)

        # 轮询间隔: 短间隔时 (≤10 min) 用 15s, 否则 60s
        poll_sec = 15 if interval <= 10 else 60
        while self._scheduler_running:
            time.sleep(poll_sec)
            next_run = self._get_next_run_time()
            # next_run 可能是 datetime 或 str (兼容)
            if isinstance(next_run, str):
                try:
                    next_run_dt = datetime.fromisoformat(next_run)
                except ValueError:
                    next_run_dt = None
            else:
                next_run_dt = next_run
            if next_run_dt and datetime.now() >= next_run_dt:
                logger.info("定时任务触发采集")
                # 每次定时按当前时间动态计算
                cur_start = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
                self.start_all(max_pages=3, start_date=cur_start)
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
        next_time = latest_start + timedelta(minutes=self._scheduler_interval_minutes)
        return next_time.isoformat()

    def _run_spider(self, name, max_pages, start_date=None):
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
            skipped = [0]
            page_count = [0]

            def counting_save(bid_data):
                if self.should_stop(name):
                    return False
                title = bid_data.get("title", "")[:80]
                url = bid_data.get("url", "")
                url_hash = spider.compute_url_hash(url)
                if name == "ccgp_zcfg":
                    existing = db_manager.query_one(
                        "SELECT id FROM bid_news WHERE url_hash = %s", (url_hash,)
                    )
                else:
                    existing = db_manager.query_one(
                        "SELECT id FROM bid_info WHERE url_hash = %s", (url_hash,)
                    )
                if existing:
                    skipped[0] += 1
                    self.add_log(name, f"⏭ 跳过(已存在): {title}", "skip",
                                 detail={"url": url, "title": bid_data.get("title", ""), "bid_id": existing['id']})
                    return False
                result = original_save(bid_data)
                if result:
                    collected[0] += 1
                    with self._tasks_lock:
                        task["collected"] = collected[0]
                        task["skipped"] = skipped[0]
                        task["progress"] = f"已采集 {collected[0]} 条 (跳过 {skipped[0]})"
                    # 获取插入的 bid_id
                    try:
                        last_id = db_manager.query_one("SELECT LAST_INSERT_ID() AS id")
                        bid_id = last_id['id'] if last_id else None
                    except Exception:
                        bid_id = None
                    self.add_log(name, f"✓ 保存 #{collected[0]}: {title}", "success",
                                 detail={"url": url, "title": bid_data.get("title", ""), "bid_id": bid_id})
                return result

            spider.save_bid = counting_save

            # 包装 fetch_list 加页面级日志
            original_fetch_list = spider.fetch_list

            def logging_fetch_list(*args, **kwargs):
                page = kwargs.get("page") or (args[0] if args else "?")
                page_count[0] += 1
                self.add_log(name, f"📄 抓取第 {page} 页列表...", "page",
                             detail={"page": page})
                html = original_fetch_list(*args, **kwargs)
                if not html:
                    self.add_log(name, f"❌ 第 {page} 页列表获取失败", "error",
                                 detail={"page": page})
                return html

            spider.fetch_list = logging_fetch_list

            with self._tasks_lock:
                task["progress"] = f"开始采集 (最多 {max_pages} 页, 起始日期: {start_date or '不限'})"

            self.add_log(name, f"🚀 启动采集, 预计最多 {max_pages} 页, 起始日期: {start_date or '不限'}", "info")

            count = spider.run(max_pages=max_pages, start_date=start_date)

            with self._tasks_lock:
                if self.should_stop(name):
                    task["status"] = "stopped"
                    task["progress"] = f"已停止 (新增 {count} 条, 跳过 {skipped[0]} 条)"
                else:
                    task["status"] = "completed"
                    task["progress"] = f"完成 (新增 {count} 条, 跳过 {skipped[0]} 条)"

                task["collected"] = count
                task["skipped"] = skipped[0]
                task["finished_at"] = datetime.now()

                self._task_history.append({
                    "spider": name,
                    "label": task["label"],
                    "started_at": task["started_at"].isoformat() if task["started_at"] else None,
                    "finished_at": task["finished_at"].isoformat(),
                    "collected": count,
                    "skipped": skipped[0],
                    "status": task["status"],
                })

            self.add_log(name, f"🏁 采集结束: 新增 {count} 条, 跳过 {skipped[0]} 条, 共扫描 {page_count[0]} 页", "success")
            logger.info(f"采集器 {task['label']} 完成, 新增 {count} 条, 跳过 {skipped[0]} 条")

        except Exception as e:
            import traceback as _tb
            import sys as _sys
            tb_text = _tb.format_exc()
            error_msg = f"{type(e).__name__}: {e}"
            tb_last = _tb.extract_tb(_sys.exc_info()[2])[-1] if _sys.exc_info()[0] else None
            tb_last_file = f"{tb_last.filename}:{tb_last.lineno} in {tb_last.name}" if tb_last else "?"
            with self._tasks_lock:
                task["status"] = "error"
                task["error"] = error_msg
                task["error_traceback"] = tb_text
                task["error_location"] = tb_last_file
                task["finished_at"] = datetime.now()
            self.add_log(name, f"💥 采集异常: {error_msg}  ({tb_last_file})", "error",
                         detail={"error": error_msg, "traceback": tb_text[-2000:]})
            logger.error(f"采集器 {name} 运行异常: {e}\n{tb_text}")

    def get_history(self, limit=50):
        return self._task_history[-limit:]

    def add_log(self, spider_name, message, level="info", detail=None):
        """
        添加一条实时日志
        level: info | success | error | skip | page | warn
        detail: 附加数据 (如 url, title, id) 用于前端展示
        """
        with self._logs_lock:
            log_entry = {
                "time": datetime.now().isoformat(),
                "spider": spider_name,
                "level": level,
                "message": message
            }
            if detail:
                log_entry.update(detail)
            self._realtime_logs.append(log_entry)
            if len(self._realtime_logs) > 1000:
                self._realtime_logs = self._realtime_logs[-1000:]

    def get_realtime_logs(self, limit=200, level=None, spider=None):
        """
        获取实时日志，支持按 level / spider 过滤
        """
        with self._logs_lock:
            logs = list(self._realtime_logs)
        if spider:
            logs = [l for l in logs if l.get("spider") == spider]
        if level:
            logs = [l for l in logs if l.get("level") == level]
        return logs[-limit:]

    def get_log_summary(self):
        """日志统计汇总"""
        with self._logs_lock:
            logs = list(self._realtime_logs)
        summary = {
            "total": len(logs),
            "success": 0, "error": 0, "info": 0,
            "skip": 0, "page": 0, "warn": 0,
        }
        spiders = {}
        for l in logs:
            lv = l.get("level", "info")
            if lv in summary:
                summary[lv] += 1
            sp = l.get("spider", "unknown")
            spiders[sp] = spiders.get(sp, 0) + 1
        summary["by_spider"] = spiders
        return summary

    def clear_logs(self):
        with self._logs_lock:
            self._realtime_logs.clear()


task_manager = SpiderTaskManager()
