import threading
import time
import gc
import os
from datetime import datetime
from loguru import logger
from bid_collector.db.mysql_helper import db_manager


def _log_memory_usage():
    """记录当前进程内存使用情况 (用于排查 MemoryMax OOM kill)"""
    try:
        import resource
        # ru_maxrss: peak resident set size (Linux: KB, macOS: bytes)
        rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        rss_mb = rss_kb / 1024
    except (ImportError, AttributeError):
        rss_mb = 0
    try:
        # /proc/self/status 中 VmRSS 更准确 (Linux only)
        with open("/proc/self/status", "r") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    rss_mb = int(line.split()[1]) / 1024  # KB -> MB
                    break
    except (FileNotFoundError, OSError, ValueError):
        pass
    logger.info(f"[Memory] RSS={rss_mb:.0f}MB, PID={os.getpid()}")
    return rss_mb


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
        self._scheduler_selected = set()  # 定时采集选中的采集器 (空集=全部)
        self._scheduler_batch_size = None  # 定时采集每批并发数 (None=用环境变量默认值)
        self._scheduler_max_pages = None  # 定时采集每次页数 (None=用各采集器推荐值)
        self._task_history = []
        self._tasks_lock = threading.Lock()
        self._scheduler_lock = threading.Lock()
        self._realtime_logs = []
        self._logs_lock = threading.Lock()
        self._proxy_auto_enabled = False  # 追踪代理是否由定时采集自动开启（用于结束后自动关闭）
        self._init_tasks()
        # 内存监控线程 (每5分钟记录一次, 排查 MemoryMax OOM kill)
        self._mem_monitor_thread = threading.Thread(target=self._mem_monitor_loop, daemon=True)
        self._mem_monitor_thread.start()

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
            {
                "name": "gansu_nh",
                "label": "甘肃能化投招标信息",
                "description": "采集甘肃能化投招标信息平台公开招标、邀请招标、谈判采购、寻比采购、竞价采购、单一来源采购6个栏目",
            },
            {
                "name": "guangdong",
                "label": "广东省招标投标监管网",
                "description": "采集广东省招标投标监管网交易公告(工程建设/政府采购/产权交易等)",
            },
            {
                "name": "anhui",
                "label": "安徽省公共资源交易监管网",
                "description": "采集安徽省政府采购公告(采购公告/交易结果/合同公告等)",
            },
            {
                "name": "industry_news",
                "label": "行业新闻采集",
                "description": "采集行业新闻资讯",
            },
            {
                "name": "fujian",
                "label": "福建省公共资源交易平台",
                "description": "采集福建省公共资源交易平台(省级+福州+泉州)工程建设/政府采购公告",
            },
            {
                "name": "jilin",
                "label": "吉林省公共资源交易中心",
                "description": "采集吉林省公共资源交易中心政府采购公告(招标/中标/变更/废标/征求意见/合同)",
            },
            {
                "name": "plap",
                "label": "军队采购网",
                "description": "采集军队采购网公开招标/竞争性磋商/单一来源等公告, REST API + 代理池",
            },
            {
                "name": "hubei",
                "label": "湖北公共资源交易",
                "description": "采集湖北省工程建设招标公告/项目列表/招标计划, 3 个公开 AJAX API, 字段超丰富 (含正文)",
            },
            {
                "name": "sichuan",
                "label": "四川公共资源交易",
                "description": "采集四川省公共资源交易信息网 ES 全文搜索 API, totalcount=350万, 6 大分类, 正文直接嵌入",
            },
            {
                "name": "shaanxi",
                "label": "陕西公共资源交易",
                "description": "采集陕西省公共资源交易中心 ES 全文检索接口, 覆盖工程/政采/国企采购等 23 个栏目, 含招标计划专项, 详情页 SSR 直连",
            },
            {
                "name": "shandong",
                "label": "山东公共资源交易",
                "description": "采集山东省公共资源交易电子服务平台, 首页 SSR 裸发拿列表, 详情页需 Playwright JS click 触发 (TLS 层 IP 级拦截)",
            },
            {
                "name": "china_tower",
                "label": "中国铁塔电子采购",
                "description": "采集中国铁塔电子采购平台 ebid.chinatowercom.cn, 首页 SSR 直接给 5 分类详情链接, requests 直连无反爬",
            },
            {
                "name": "china_post",
                "label": "中国邮政电子采购",
                "description": "采集中国邮政电子采购与供应平台 cg.11185.cn, 首页 SSR + 列表页翻页, 4 分类, requests 直连无反爬",
            },
            {
                "name": "shudao",
                "label": "蜀道集团招标",
                "description": "采集蜀道集团集中招标采购平台 ztb.shudaolink.com, 列表页 SSR 10 条, requests 直连无反爬",
            },
            {
                "name": "tobacco",
                "label": "中国烟草电子采购",
                "description": "采集中国烟草电子采购平台 cgjy.tobacco.com.cn, 3 分类翻页, 详情 h2 即标题, requests 直连无反爬",
            },
            {
                "name": "ccb",
                "label": "中国建设银行电子采购",
                "description": "采集建设银行电子采购平台 ibuy.ccb.com, Playwright popup click 模式, 点击公告打开新 tab 获取详情",
            },
            {
                "name": "icbc",
                "label": "中国工商银行电子采购",
                "description": "采集工商银行供应商门户 jc.icbc.com.cn, POST 列表 API 获取 JSON, popup 新 tab 渲染详情",
            },
            {
                "name": "abchina",
                "label": "中国农业银行电子采购",
                "description": "采集农业银行供应商门户 jc.abchina.com.cn, GET 列表 API 获取 JSON, popup 新 tab 渲染详情",
            },
            {
                "name": "cmb",
                "label": "招商银行电子采购",
                "description": "采集招商银行电子采购平台, Vue SPA 渲染后直接提取 a 标签, Playwright goto 详情页渲染",
            },
            {
                "name": "bocom",
                "label": "交通银行智采平台",
                "description": "采集交通银行智采平台 bocom-gys.bankcomm.com, Playwright 拦截列表 API + requests POST 详情 API",
            },
            {
                "name": "boc",
                "label": "中国银行集中采购平台",
                "description": "采集中国银行集中采购平台 ctpch.fmscop.bankofchina.com, Playwright 拦截 SPA API (银行级 respBody.data 包装) + goto hash 详情",
            },
            {
                "name": "sgcc_ecp",
                "label": "国家电网电子商务平台",
                "description": "采集国家电网电子商务平台 ecp.sgcc.com.cn, Playwright 扫首页 7 个公告 tab (含年度采购计划预安排→招标预告), hash 路由详情",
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
                # 单个 spider 任务超时时间 (分钟), 超过会被强制回收
                "timeout_minutes": cfg.get("timeout_minutes", 120),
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

    def start_task(self, name, max_pages=None, start_date=None):
        """启动单个采集器.

        Args:
            name: 采集器名称
            max_pages: 最大页数, None 时由 SPIDER_MAX_PAGES 决定
            start_date: 起始日期

        互斥逻辑 (防止 30 分钟一次定时任务堆积线程):
        - 已有任务 running 且线程还活着 + 未超时 → 拒绝启动
        - 已有任务 running 但线程已死 (异常退出但 status 没重置) → 重置 status 后启动
        - 已有任务 running 但已超时 → 强制回收 (set stop + 重置 status) 后启动
        """
        with self._tasks_lock:
            task = self._tasks.get(name)
            if not task:
                return False, f"未知采集器: {name}"

            if task["status"] == "running":
                # 1) 检查线程是否还活着
                t = task.get("thread")
                thread_alive = t is not None and t.is_alive()
                # 2) 检查是否超时
                started_at = task.get("started_at")
                timeout_min = task.get("timeout_minutes", 120)
                is_timeout = False
                if started_at:
                    elapsed = (datetime.now() - started_at).total_seconds()
                    is_timeout = elapsed > timeout_min * 60
                # 3) 死线程 (异常退出但 status 没重置) → 重置
                if not thread_alive and not is_timeout:
                    logger.warning(f"[Task] {name} 线程已死但 status=running, 强制重置 (可能上次异常退出)")
                    task["status"] = "error"
                    task["error"] = "上次异常退出 (线程已死), 已强制重置"
                    task["finished_at"] = datetime.now()
                # 4) 超时 → 强制回收
                elif is_timeout:
                    logger.warning(f"[Task] {name} 已运行超过 {timeout_min} 分钟, 强制 set stop + 重置")
                    self._stop_events[name].set()
                    task["status"] = "timeout"
                    task["error"] = f"运行超过 {timeout_min} 分钟未完成, 已强制回收"
                    task["finished_at"] = datetime.now()
                    return False, f"采集器 {task['label']} 已超时被强制回收, 请稍后重试"
                # 5) 线程还活着 + 未超时 → 真正拒绝
                else:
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
                daemon=False,
            )
            task["thread"] = thread
            thread.start()
            return True, f"采集器 {task['label']} 已启动"

    def start_all(self, max_pages=None, start_date=None, spiders=None, batch_size=None):
        """启动多个采集器 (分批串行, 避免全量同时启动把服务器压垮).

        Args:
            max_pages: 每个采集器最大页数, None 时由各采集器的 SPIDER_MAX_PAGES 决定
                       (ccgp/anhui/jiangxi/ggzy/qhgggy 30, 其他 20, guangdong 5)
            start_date: 起始日期
            spiders: 指定采集器名称列表, None 或空列表表示全部
            batch_size: 每批并发数, None 时读环境变量 COLLECT_BATCH_SIZE (默认 4)
                        批与批之间用 COLLECT_BATCH_INTERVAL (默认 30 秒) 间隔

        启动前会先调用 cleanup_stuck_tasks() 清理所有卡死/超时的任务,
        避免 "上轮 30 分钟没跑完, 本轮又被 status=running 拒绝" 的问题.
        """
        # 先清理卡死任务 (超时/死线程), 让 start_task 能正常启动
        cleaned = self.cleanup_stuck_tasks()
        if cleaned:
            logger.warning(f"[Task] start_all 前清理了 {len(cleaned)} 个卡死任务: {cleaned}")

        # 定时采集启动前自动启用代理 (如果配置中代理可用)
        self._auto_enable_proxy()

        results = []
        targets = list(self._tasks.keys())
        if spiders:
            targets = [n for n in targets if n in set(spiders)]
        if not targets:
            return results

        # 分批参数
        if batch_size is None:
            try:
                batch_size = int(os.getenv("COLLECT_BATCH_SIZE", "4"))
            except (TypeError, ValueError):
                batch_size = 4
        else:
            try:
                batch_size = int(batch_size)
            except (TypeError, ValueError):
                batch_size = 4
        # <=0 表示不限制 (一次性全部启动, 兼容后台"不限制"选项)
        if batch_size <= 0:
            batch_size = len(targets)
        batch_size = max(1, batch_size)
        try:
            interval = int(os.getenv("COLLECT_BATCH_INTERVAL", "30"))
        except (TypeError, ValueError):
            interval = 30

        # 采集器数量不超过一批 → 保持原来的同时启动行为
        if len(targets) <= batch_size:
            for name in targets:
                ok, msg = self.start_task(name, max_pages, start_date)
                results.append({"name": name, "success": ok, "message": msg})
                if ok:
                    time.sleep(0.5)
            return results

        # 上一轮分批还没跑完 → 拒绝本次, 避免叠加
        prev = getattr(self, "_batch_thread", None)
        if prev is not None and prev.is_alive():
            logger.warning("[Task] 上一轮分批采集仍在进行中, 忽略本次 start_all")
            return [{"name": "batch", "success": False,
                     "message": "上一轮分批采集仍在进行中, 请等其结束"}]

        batches = [targets[i:i + batch_size] for i in range(0, len(targets), batch_size)]
        logger.info(
            f"[Task] 分批采集: 共 {len(targets)} 个采集器, 分 {len(batches)} 批 "
            f"(每批≤{batch_size} 个, 批间隔 {interval}s)"
        )

        def coordinator():
            for idx, batch in enumerate(batches, 1):
                logger.info(f"[Task] 第 {idx}/{len(batches)} 批启动 ({len(batch)} 个): {batch}")
                for name in batch:
                    ok, msg = self.start_task(name, max_pages, start_date)
                    logger.info(f"[Task] 第 {idx} 批: {name} -> {msg}")
                    if ok:
                        time.sleep(0.5)

                # 等待本批全部结束 (running/stopping 都算未结束)
                while True:
                    with self._tasks_lock:
                        alive = any(
                            self._tasks[n]["status"] in ("running", "stopping")
                            for n in batch if n in self._tasks
                        )
                    if not alive:
                        break
                    time.sleep(5)

                logger.info(f"[Task] 第 {idx}/{len(batches)} 批完成: {batch}")
                if idx < len(batches) and interval > 0:
                    time.sleep(interval)
            logger.info("[Task] 全部分批采集结束")
            # 全部分批结束 → 立刻关闭代理, 避免空闲时刷新线程持续消耗额度
            self._auto_disable_proxy()

        t = threading.Thread(target=coordinator, daemon=True, name="batch-collect")
        self._batch_thread = t
        t.start()
        return [{
            "name": "batch",
            "success": True,
            "message": f"已按 {len(batches)} 批启动 ({len(targets)} 个采集器, 每批≤{batch_size} 个)",
        }]

    def cleanup_stuck_tasks(self):
        """清理所有卡死的任务 (线程已死但 status=running, 或已超时)

        返回: 被清理的 spider 名称列表
        """
        cleaned = []
        with self._tasks_lock:
            for name, task in self._tasks.items():
                if task["status"] != "running":
                    continue
                # 检查线程是否还活着
                t = task.get("thread")
                thread_alive = t is not None and t.is_alive()
                # 检查是否超时
                started_at = task.get("started_at")
                timeout_min = task.get("timeout_minutes", 120)
                is_timeout = False
                if started_at:
                    elapsed = (datetime.now() - started_at).total_seconds()
                    is_timeout = elapsed > timeout_min * 60
                if not thread_alive:
                    # 线程已死 (异常退出但 status 没重置)
                    logger.warning(f"[Task] 清理卡死: {name} 线程已死但 status=running")
                    task["status"] = "error"
                    task["error"] = "上次异常退出 (线程已死), 已强制重置"
                    task["finished_at"] = datetime.now()
                    cleaned.append(name)
                elif is_timeout:
                    # 已超时 → set stop event (让 spider 内部检测到停)
                    logger.warning(f"[Task] 清理卡死: {name} 已运行超过 {timeout_min} 分钟, set stop")
                    self._stop_events[name].set()
                    task["status"] = "timeout"
                    task["error"] = f"运行超过 {timeout_min} 分钟未完成, 已强制回收"
                    task["finished_at"] = datetime.now()
                    cleaned.append(name)
        return cleaned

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
            task["stop_requested_at"] = datetime.now()

            import threading
            def force_stop_after_timeout():
                time.sleep(30)
                with self._tasks_lock:
                    t = self._tasks.get(name)
                    if t and t["status"] == "stopping":
                        logger.warning(f"[Task] {name} 停止超时, 强制重置状态")
                        t["status"] = "error"
                        t["progress"] = "停止超时, 已强制重置"
                        t["error"] = "用户点击停止后超过30秒未响应, 已强制重置"
                        t["finished_at"] = datetime.now()

            threading.Thread(target=force_stop_after_timeout, daemon=True).start()
            return True, f"正在停止采集器 {task['label']}"

    def should_stop(self, name):
        return self._stop_events.get(name, threading.Event()).is_set()

    def get_scheduler_status(self):
        return {
            "running": self._scheduler_running,
            "interval_minutes": self._scheduler_interval_minutes,
            "interval_hours": round(self._scheduler_interval_minutes / 60, 2),
            "next_run": self._get_next_run_time(),
            "selected_spiders": list(self._scheduler_selected) if self._scheduler_selected else [],
            "batch_size": self._scheduler_batch_size,
            "max_pages": self._scheduler_max_pages,
            "all_spiders": [{"name": t["name"], "label": t["label"]} for t in self._tasks.values()],
        }

    def get_scheduler_selected(self):
        """返回定时采集选中的采集器名称列表 (空列表=全部)"""
        return list(self._scheduler_selected) if self._scheduler_selected else []

    def set_scheduler_selected(self, spider_names):
        """设置定时采集选中的采集器.

        Args:
            spider_names: 采集器名称列表, 空列表或 None 表示全部
        """
        if not spider_names:
            self._scheduler_selected = set()
            return True, "已设置为全部采集器"
        valid = set(self._tasks.keys())
        selected = set(n for n in spider_names if n in valid)
        if not selected:
            return False, "无有效采集器"
        self._scheduler_selected = selected
        return True, f"已选择 {len(selected)} 个采集器"

    def start_scheduler(self, interval_minutes=60, interval_hours=None, batch_size=None, max_pages=None):
        """启动定时任务.

        Args:
            interval_minutes: 间隔分钟数 (推荐, 默认 60 分钟适配高发布量网站)
            interval_hours: 间隔小时数 (兼容旧 API)
            batch_size: 每批并发数, None 时用环境变量 COLLECT_BATCH_SIZE (默认 4);
                        <=0 表示不限制 (全部同时)
            max_pages: 每次每个采集器最大页数, None 或 <=0 时用各采集器 SPIDER_MAX_PAGES 推荐值
        """
        if self._scheduler_running:
            return False, "定时任务已在运行"

        if interval_hours is not None:
            interval_minutes = int(interval_hours * 60)
        interval_minutes = max(1, int(interval_minutes))

        if batch_size is not None:
            try:
                self._scheduler_batch_size = int(batch_size)
            except (TypeError, ValueError):
                self._scheduler_batch_size = None

        # 每次采集页数: <=0 或非法值视为"用各采集器推荐值"
        if max_pages is not None:
            try:
                pages = int(max_pages)
                self._scheduler_max_pages = pages if pages > 0 else None
            except (TypeError, ValueError):
                self._scheduler_max_pages = None

        self._scheduler_interval_minutes = interval_minutes
        self._scheduler_running = True
        self._scheduler_thread = threading.Thread(
            target=self._scheduler_loop,
            daemon=False,
        )
        self._scheduler_thread.start()
        bs = self._scheduler_batch_size
        bs_text = "不限制" if (bs is not None and bs <= 0) else (bs if bs else "默认(4)")
        mp = self._scheduler_max_pages
        mp_text = f"{mp} 页" if mp else "各采集器推荐值"
        return True, f"定时任务已启动，每 {interval_minutes} 分钟执行一次，每批并发 {bs_text}，每次采集 {mp_text}"

    def stop_scheduler(self):
        if not self._scheduler_running:
            return False, "定时任务未在运行"

        self._scheduler_running = False
        # 手动停止定时任务时, 如果代理是自动开启的, 也一并关闭
        self._auto_disable_proxy()
        return True, "定时任务已停止"

    def _auto_enable_proxy(self):
        """采集开始前自动启用代理 (仅限配置中代理可用时)"""
        try:
            from bid_collector.config import PROXY_TOKEN
            if not PROXY_TOKEN:
                return  # 未配置代理 token, 跳过
            from bid_collector.utils.proxy import proxy_rotator
            # 关键: 无论这次是否需要自己 enable(), 都标记为"任务生命周期托管"
            # 否则代理若是上一轮遗留的开启状态, 任务结束后不会被自动关闭, 持续烧额度
            self._proxy_auto_enabled = True
            if not proxy_rotator.is_enabled():
                proxy_rotator.enable()
                logger.info("[Proxy] 定时采集启动, 已自动开启代理")
            else:
                logger.info("[Proxy] 代理已处于开启状态, 本轮采集结束后将自动关闭")
        except Exception as e:
            logger.warning(f"[Proxy] 自动开启代理失败: {e}")

    def _auto_disable_proxy(self):
        """所有采集任务结束后自动禁用代理 (仅限本次定时采集自动开启的情况)"""
        try:
            if not self._proxy_auto_enabled:
                return  # 代理不是本次自动开启的, 不动
            running = sum(1 for t in self._tasks.values() if t["status"] == "running")
            if running > 0:
                return  # 还有任务在跑, 不关
            # 分批采集尚未全部结束 (批间空档) → 不能关代理, 否则下一批直连被拦
            bt = getattr(self, "_batch_thread", None)
            if bt is not None and bt.is_alive():
                return
            from bid_collector.utils.proxy import proxy_rotator
            if proxy_rotator.is_enabled():
                proxy_rotator.disable()
                self._proxy_auto_enabled = False
                logger.info("[Proxy] 所有采集任务已结束, 已自动关闭代理")
        except Exception as e:
            logger.warning(f"[Proxy] 自动关闭代理失败: {e}")

    def _scheduler_loop(self):
        interval = self._scheduler_interval_minutes
        logger.info(f"定时采集启动，间隔 {interval} 分钟")
        if self._scheduler_batch_size is not None:
            logger.info(f"定时采集每批并发数: {self._scheduler_batch_size} (<=0 表示不限制)")
        from datetime import timedelta
        from bid_collector.utils.proxy import proxy_rotator
        default_start = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%d")
        selected = list(self._scheduler_selected) if self._scheduler_selected else None
        if selected:
            logger.info(f"定时采集仅运行选中的 {len(selected)} 个采集器: {selected}")

        # 首次启动: 如果当天代理额度已耗尽, 不启动采集 (等 next_run 推迟到明天)
        if proxy_rotator.is_daily_quota_exhausted():
            exhausted_date = proxy_rotator.get_quota_exhausted_date()
            tomorrow = (datetime.now() + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
            logger.warning(f"定时采集跳过启动: 当天代理额度已耗尽 ({exhausted_date}), 下一次检查推迟到 {tomorrow.strftime('%Y-%m-%d %H:%M')}")
        else:
            logger.info(f"定时采集首次触发: start_date={default_start}, spiders={selected}")
            self.start_all(max_pages=self._scheduler_max_pages, start_date=default_start, spiders=selected,
                           batch_size=self._scheduler_batch_size)

        poll_sec = 15 if interval <= 10 else 60
        cycle_count = 0
        # 当代理额度耗尽时, 把 next_run 推迟到明天 00:05, 防止同一分钟反复触发
        _skip_until = None
        while self._scheduler_running:
            time.sleep(poll_sec)
            cycle_count += 1

            # 检测采集是否全部结束 → 自动关闭代理
            self._auto_disable_proxy()

            if cycle_count % 10 == 0:
                running_count = sum(1 for t in self._tasks.values() if t["status"] == "running")
                completed_count = sum(1 for t in self._tasks.values() if t["status"] == "completed")
                error_count = sum(1 for t in self._tasks.values() if t["status"] == "error")
                logger.debug(f"定时采集轮询[{cycle_count}]: 运行中={running_count}, 已完成={completed_count}, 错误={error_count}, scheduler_running={self._scheduler_running}")

            # 如果设定了跳过截止时间且时间未到, 不触发采集
            if _skip_until and datetime.now() < _skip_until:
                continue
            elif _skip_until and datetime.now() >= _skip_until:
                logger.info(f"定时采集: 跳过期结束 ({_skip_until.strftime('%Y-%m-%d %H:%M')}), 恢复正常调度")
                _skip_until = None

            next_run = self._get_next_run_time()
            if isinstance(next_run, str):
                try:
                    next_run_dt = datetime.fromisoformat(next_run)
                except ValueError:
                    next_run_dt = None
            else:
                next_run_dt = next_run
            if next_run_dt and datetime.now() >= next_run_dt:
                # 触发前再查一次代理额度
                if proxy_rotator.is_daily_quota_exhausted():
                    exhausted_date = proxy_rotator.get_quota_exhausted_date()
                    _skip_until = (datetime.now() + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
                    logger.warning(f"定时采集跳过本轮: 当天代理额度已耗尽 ({exhausted_date}), 下一次检查推迟到 {_skip_until.strftime('%Y-%m-%d %H:%M')}")
                    continue

                logger.info(f"定时任务触发采集 (距离上次 {interval} 分钟)")
                cur_start = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%d")
                cur_selected = list(self._scheduler_selected) if self._scheduler_selected else None
                logger.info(f"定时采集参数: start_date={cur_start}, spiders={cur_selected}")
                results = self.start_all(max_pages=self._scheduler_max_pages, start_date=cur_start, spiders=cur_selected,
                                         batch_size=self._scheduler_batch_size)
                logger.info(f"定时采集启动结果: {results}")

    def _get_next_run_time(self):
        if not self._scheduler_running:
            return None
        running_tasks = [t for t in self._tasks.values() if t["status"] == "running"]
        if running_tasks:
            latest_start = max(t["started_at"] for t in running_tasks if t["started_at"])
            from datetime import timedelta
            next_time = latest_start + timedelta(minutes=self._scheduler_interval_minutes)
            return next_time.isoformat()
        completed_tasks = [t for t in self._tasks.values() if t["finished_at"]]
        if completed_tasks:
            latest_finish = max(t["finished_at"] for t in completed_tasks)
            from datetime import timedelta
            next_time = latest_finish + timedelta(minutes=self._scheduler_interval_minutes)
            return next_time.isoformat()
        return datetime.now().isoformat()

    # 各采集器推荐的 max_pages 配置 (按日发布量与分页大小估算)
    # 说明:
    #   - 这是后台定时调用的推荐页数 (与调用方传入的 max_pages 配合使用)
    #   - 调用方显式传入 max_pages 时, 仍按调用方值 (用户意图优先)
    #   - 调用方未传 (或传 None) 时, 使用本配置的推荐值
    #   - 估算公式: 分类数 × 推荐页数 × 每页条数 = 单轮能力
    #   - 福建 10 组合 × 20 页 × 20 = 4000; 安徽 2 类 × 30 页 × 10 = 600; 等
    SPIDER_MAX_PAGES = {
        # 说明: None = 走 spider.run() 自身默认值, 数字 = 强制覆盖
        # 调度器每 60 分钟跑一轮, 以下值已按反爬能力调优:
        #   ggzy:      API total=1000 硬上限 + 反爬最严 (code=800), 20 页刚好 400 条/类
        #   ccgp:      反爬中等, 50 页覆盖更全 (4 分类 × 50 × 20 = 4000/轮)
        #   ccgp_zcfg: 政策法规 20+ 栏目, 20 页够用
        #   guangdong: Playwright + WAF 强, 5 次 API 会话限制, 无法提高
        #   其他省级: 区域级反爬松, 20-30 页拿满数据
        "ccgp":      50,
        "ccgp_zcfg": 20,
        "ggzy":      20,
        "lanzhou":   20,
        "jiangxi":   30,
        "qhggzy":    30,
        "gansu":     20,
        "gansu_nh":  20,
        "guangdong": 5,
        "anhui":     30,
        "fujian":    20,
        "jilin":     20,
        "plap":      30,   # 军队采购网 (弱反爬, total=49087, 公开 REST API)
        "hubei":     20,   # 湖北公共资源交易 (3 个 AJAX API, 字段超丰富, 反爬极弱)
        "sichuan":   30,   # 四川公共资源交易 (ES 全文搜索, totalcount=350万, 正文直接带, 反爬极弱)
        "shaanxi":   30,   # 陕西公共资源交易 (ES 全文检索接口, 无反爬, 详情页 SSR 直连)
        "shandong":  200,  # 山东公共资源交易 (首页 SSR 拿列表, 详情页 Playwright JS click, 反爬中等偏强)
        "china_tower": 50, # 中国铁塔 (首页 SSR 5 分类 × 5 条详情 = 25 条/轮, requests 直连无反爬)
        "china_post": 30,  # 中国邮政 (首页 SSR + 列表页翻页 4 分类, requests 直连无反爬)
        "shudao":     20,  # 蜀道集团 (列表页 SSR 10 条, requests 直连无反爬)
        "tobacco":    30,  # 中国烟草 (3 分类翻页, 详情 h2 即标题, requests 直连无反爬)
        "industry_news": 20,
        # 6 大银行采购平台 (全部 Playwright SPA 模式, 反爬较弱, 详情靠 Playwright 渲染)
        "ccb":        30,  # 建设银行 (popup click 模式, 30 页足够覆盖最新公告)
        "icbc":       30,  # 工商银行 (POST 列表 API, popup 详情)
        "abchina":    30,  # 农业银行 (GET 列表 API, popup 详情)
        "cmb":        30,  # 招商银行 (Vue SPA, a 标签直接提取, Playwright goto 详情)
        "bocom":      30,  # 交通银行 (Playwright 拦截列表 API + requests POST 详情)
        "boc":        30,  # 中国银行 (Playwright 拦截 respBody.data + goto hash 详情)
        # 国网 (Playwright 扫描首页 7 个公告 tab, 含年度采购计划预安排)
        "sgcc_ecp":   40,
    }

    def _run_spider(self, name, max_pages, start_date=None):
        with self._tasks_lock:
            task = self._tasks.get(name)
            if not task:
                return

        # 调用方未传 max_pages (None 或 0) → 使用本采集器的推荐值
        if not max_pages:
            max_pages = self.SPIDER_MAX_PAGES.get(name, 20)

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
                    # 关键修复 (jilin 生产环境 2026-07-25 反馈):
                    # 之前只显示"❌ 第 N 页列表获取失败", 用户无法判断是限流/SSL/超时
                    # 现在读取 spider._last_fetch_error 拿到具体错误信息一并展示
                    err_detail = getattr(spider, "_last_fetch_error", None)
                    if err_detail:
                        # 截断过长的错误信息, 避免撑爆实时日志
                        short_err = err_detail if len(err_detail) <= 250 else err_detail[:250] + "..."
                        self.add_log(
                            name,
                            f"❌ 第 {page} 页列表获取失败: {short_err}",
                            "error",
                            detail={"page": page, "error": err_detail[:500]},
                        )
                    else:
                        self.add_log(name, f"❌ 第 {page} 页列表获取失败", "error",
                                     detail={"page": page})
                return html

            spider.fetch_list = logging_fetch_list

            with self._tasks_lock:
                task["progress"] = f"开始采集 (最多 {max_pages} 页, 起始日期: {start_date or '不限'})"

            self.add_log(name, f"🚀 启动采集, 预计最多 {max_pages} 页, 起始日期: {start_date or '不限'}", "info")

            count = spider.run(max_pages=max_pages, start_date=start_date)

            with self._tasks_lock:
                # 再次检查是否超时 (即使 spider.run 正常返回, 也可能已超时)
                started_at = task.get("started_at")
                timeout_min = task.get("timeout_minutes", 120)
                is_timeout = False
                if started_at:
                    elapsed = (datetime.now() - started_at).total_seconds()
                    is_timeout = elapsed > timeout_min * 60
                if is_timeout:
                    task["status"] = "timeout"
                    task["progress"] = f"超时完成 (新增 {count} 条, 跳过 {skipped[0]} 条)"
                    task["error"] = f"运行超过 {timeout_min} 分钟 (被强制回收时刚好完成)"
                elif self.should_stop(name):
                    task["status"] = "stopped"
                    task["progress"] = f"已停止 (新增 {count} 条, 跳过 {skipped[0]} 条)"
                else:
                    task["status"] = "completed"
                    task["progress"] = f"完成 (新增 {count} 条, 跳过 {skipped[0]} 条)"

                task["collected"] = count
                task["skipped"] = skipped[0]
                task["finished_at"] = datetime.now()
                # 清空 thread 引用 (避免 is_alive() 误判, 让 cleanup 能识别"已死线程但 status 仍 running"的情况)
                task["thread"] = None

                self._task_history.append({
                    "spider": name,
                    "label": task["label"],
                    "started_at": task["started_at"].isoformat() if task["started_at"] else None,
                    "finished_at": task["finished_at"].isoformat(),
                    "collected": count,
                    "skipped": skipped[0],
                    "status": task["status"],
                })
                # 限制历史记录大小, 防止长期运行内存泄漏
                if len(self._task_history) > 200:
                    self._task_history = self._task_history[-200:]

            self.add_log(name, f"🏁 采集结束: 新增 {count} 条, 跳过 {skipped[0]} 条, 共扫描 {page_count[0]} 页", "success")
            logger.info(f"采集器 {task['label']} 完成, 新增 {count} 条, 跳过 {skipped[0]} 条")
            # 主动 GC 释放 spider 运行期间累积的临时对象 (HTML/Session 等)
            gc.collect()
            _log_memory_usage()
            # 若无其他任务在跑且不在分批中 → 关闭代理, 避免空闲时持续消耗额度
            self._auto_disable_proxy()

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
                # 清空 thread 引用 (异常退出后 is_alive() 返回 False 但 status 已被设为 error, 保险)
                task["thread"] = None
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

    def _mem_monitor_loop(self):
        """每5分钟记录一次内存使用, 排查 MemoryMax=4G OOM kill"""
        while True:
            time.sleep(300)
            try:
                running = [t for t in self._tasks.values() if t["status"] == "running"]
                if running:
                    _log_memory_usage()
            except Exception:
                pass


task_manager = SpiderTaskManager()
