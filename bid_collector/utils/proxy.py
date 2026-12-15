"""
动态代理IP池管理器
- 后台线程定时从 API 拉取可用IP
- 线程安全队列, 多 spider 并发使用
- 支持按请求/按页/按会话三种轮换策略
- 自动剔除失败 IP, 失败次数多的 IP 标记为冷却
- 提供测试/刷新/启停接口
"""
import threading
import time
import queue
import random
from collections import deque
from typing import Optional, Dict, List
import requests as _requests
from loguru import logger

from bid_collector.config import (
    PROXY_API_URL, PROXY_TOKEN, PROXY_TYPE,
    PROXY_POOL_SIZE, PROXY_FETCH_COUNT, PROXY_REFRESH_INTERVAL,
    PROXY_ROTATE_STRATEGY, PROXY_TEST_URL,
    PROXY_TIMEOUT, PROXY_SPIDERS,
)


class ProxyInfo:
    """单个代理IP信息"""
    __slots__ = ("ip", "port", "url", "fail_count", "last_used", "last_failed", "total_used", "total_success")

    def __init__(self, ip: str, port: int):
        self.ip = ip
        self.port = port
        self.url = f"http://{ip}:{port}"
        self.fail_count = 0
        self.last_used = 0.0
        self.last_failed = 0.0
        self.total_used = 0
        self.total_success = 0

    def to_dict(self):
        return {
            "ip": self.ip,
            "port": self.port,
            "url": self.url,
            "fail_count": self.fail_count,
            "total_used": self.total_used,
            "total_success": self.total_success,
        }

    def __repr__(self):
        return f"ProxyInfo({self.ip}:{self.port}, fail={self.fail_count})"


class ProxyRotator:
    """代理IP池管理器 (单例)"""

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._initialized = True
        self._enabled = False
        self._pool: deque = deque(maxlen=PROXY_POOL_SIZE)
        self._pool_lock = threading.Lock()
        self._cooled: Dict[str, float] = {}  # ip -> cool_until_timestamp
        self._refresh_thread: Optional[threading.Thread] = None
        self._refresh_stop = threading.Event()
        self._last_refresh: float = 0.0
        self._last_refresh_count: int = 0
        self._last_refresh_error: Optional[str] = None
        self._total_requested: int = 0
        self._total_rotated: int = 0
        self._strategy = PROXY_ROTATE_STRATEGY
        self._fetch_count = PROXY_FETCH_COUNT  # 每次从API拉取的IP数量
        # 防止 enable() 重复启动初始刷新线程
        self._refresh_in_progress = threading.Event()
        # 池空时是否正在异步刷新 (避免多个 get_proxy() 触发多次 API 调用)
        self._refilling = False
        self._refill_lock = threading.Lock()
        # 上次触发异步刷新的时间戳 (防止频繁触发 API)
        self._last_refill_trigger = 0.0
        # 当天额度耗尽标记: 'YYYY-MM-DD' 字符串; None 表示正常
        # 触发条件: API 返回 code=10007 或 info 含 "当天使用量超出"/"今日已用尽" 等
        # 隔天自动清空 (is_daily_quota_exhausted() 检测日期 != 今天就置 None)
        self._daily_quota_exhausted_on: Optional[str] = None
        # 启动后台刷新线程 (无论是否启用都启动, 启用后再实际刷新)
        self._start_refresh_thread()

    # ---------------- 启用/停用 ----------------
    def enable(self):
        if self._enabled:
            return {"enabled": True, "pool_size": len(self._pool), "msg": "已启用"}
        self._enabled = True
        logger.info("[Proxy] 已启用, 立即触发一次刷新")
        # 用 Event 锁防止并发启动多个刷新线程
        if not self._refresh_in_progress.is_set():
            self._refresh_in_progress.set()
            t = threading.Thread(target=self._initial_refresh, daemon=True,
                                 name="proxy-initial-refresh")
            t.start()
        return {"enabled": True, "pool_size": len(self._pool), "msg": "已启用并开始刷新"}

    def _initial_refresh(self):
        """enable() 触发的初始刷新 (独立线程, 避免与定时刷新冲突)"""
        try:
            self.refresh()
        finally:
            self._refresh_in_progress.clear()

    def disable(self):
        self._enabled = False
        self._pool.clear()
        logger.info("[Proxy] 已停用, 池已清空")
        return {"enabled": False, "pool_size": 0, "msg": "已停用"}

    def is_enabled(self):
        return self._enabled

    def is_daily_quota_exhausted(self) -> bool:
        """检测当天代理额度是否已耗尽.

        跨天自动清空标记: 如果上次耗尽日期 != 今天 → 置 None 并返回 False.
        这样隔天定时任务自动恢复, 无需人工干预.
        """
        if not self._daily_quota_exhausted_on:
            return False
        from datetime import datetime
        today = datetime.now().strftime("%Y-%m-%d")
        if self._daily_quota_exhausted_on != today:
            # 跨天了, 自动清空 (API 每日重置额度)
            logger.info(f"[Proxy] 新的一天 ({today}), 自动清掉昨天 ({self._daily_quota_exhausted_on}) 的额度耗尽标记")
            self._daily_quota_exhausted_on = None
            return False
        return True

    def get_quota_exhausted_date(self) -> Optional[str]:
        """返回当天额度耗尽的日期字符串 (状态展示用)"""
        return self._daily_quota_exhausted_on

    # ---------------- 刷新 IP 池 ----------------
    def refresh(self, force: bool = False) -> Dict:
        """从 API 拉取新IP加入池.

        策略:
        - fetch_count >= pool_size: 清空旧池, 填入新IP (整批替换)
        - fetch_count < pool_size: 追加模式, 不清空旧池, 跳过已存在/冷却中的IP
        """
        if not self._enabled and not force:
            return {"ok": False, "error": "代理未启用"}
        try:
            fetch_count = max(1, self._fetch_count)
            params = {
                "token": PROXY_TOKEN,
                "limit": str(fetch_count),
                "type": str(PROXY_TYPE),
                "time": "",
                "data_format": "json",
            }
            resp = _requests.get(PROXY_API_URL, params=params, timeout=PROXY_TIMEOUT)
            resp.raise_for_status()
            data = resp.json()
            self._last_refresh = time.time()
            api_code = data.get("code")
            api_info = data.get("info", "") or ""
            if api_code != 1:
                self._last_refresh_error = f"API code={api_code}, info={api_info}"
                logger.error(f"[Proxy] 刷新失败: {self._last_refresh_error}")
                # 检测当天额度耗尽 (code=10007 或 info 含 "当天"/"今日"/"配额"/"用量超出")
                DAILY_QUOTA_KEYWORDS = ("当天", "今日", "配额", "用量超出", "已用尽", "已用完",
                                        "daily", "quota", "exceed")
                if api_code == 10007 or any(k in api_info.lower() for k in DAILY_QUOTA_KEYWORDS):
                    from datetime import datetime
                    today = datetime.now().strftime("%Y-%m-%d")
                    if self._daily_quota_exhausted_on != today:
                        self._daily_quota_exhausted_on = today
                        logger.warning(f"[Proxy] 当天代理额度已耗尽 ({self._daily_quota_exhausted_on}), 定时采集今天将自动跳过, 明天自动恢复")
                return {"ok": False, "error": self._last_refresh_error}
            items = data.get("data") or []
            added = 0
            with self._pool_lock:
                # fetch_count >= pool_size 时整批替换 (兼容旧行为)
                if fetch_count >= PROXY_POOL_SIZE:
                    self._pool.clear()
                # 记录池中已有IP, 避免重复添加
                existing_keys = {f"{p.ip}:{p.port}" for p in self._pool}
                now = time.time()
                for it in items:
                    ip = it.get("ip")
                    port = it.get("port")
                    if not ip or not port:
                        continue
                    key = f"{ip}:{port}"
                    # 跳过冷却中的
                    if self._cooled.get(key, 0) > now:
                        continue
                    # 跳过池中已存在的
                    if key in existing_keys:
                        continue
                    self._pool.append(ProxyInfo(ip, int(port)))
                    existing_keys.add(key)
                    added += 1
            self._last_refresh_count = added
            self._last_refresh_error = None
            # 刷新成功 → 清掉当天额度耗尽状态 (可能用户中途补了额度)
            if self._daily_quota_exhausted_on:
                logger.info(f"[Proxy] 刷新成功, 清掉当天额度耗尽标记 (原标记: {self._daily_quota_exhausted_on})")
                self._daily_quota_exhausted_on = None
            logger.info(f"[Proxy] 刷新成功, 拉取 {len(items)} 个, 新增 {added} 个, 池大小: {len(self._pool)}")
            return {"ok": True, "count": added, "pool_size": len(self._pool)}
        except Exception as e:
            self._last_refresh_error = f"{type(e).__name__}: {e}"
            logger.error(f"[Proxy] 刷新异常: {self._last_refresh_error}")
            return {"ok": False, "error": self._last_refresh_error}

    def _start_refresh_thread(self):
        if self._refresh_thread and self._refresh_thread.is_alive():
            return
        self._refresh_stop.clear()
        self._refresh_thread = threading.Thread(target=self._refresh_loop, daemon=True)
        self._refresh_thread.start()
        logger.info("[Proxy] 后台刷新线程已启动")

    def _refresh_loop(self):
        while not self._refresh_stop.is_set():
            if self._enabled:
                # 池空 (所有IP不可用) 或 距上次刷新 > 间隔 时刷新
                # 注意: fetch_count=1 时不等到池空, 只要池不满就追加
                now = time.time()
                pool_empty = len(self._pool) == 0
                interval_expired = (now - self._last_refresh) > PROXY_REFRESH_INTERVAL
                if pool_empty or interval_expired:
                    self.refresh()
            self._refresh_stop.wait(10)  # 10秒轮询一次

    # ---------------- 获取/轮换 ----------------
    def get_proxy(self, force_new: bool = False, wait_timeout: float = 8.0) -> Optional[ProxyInfo]:
        """获取一个可用代理

        force_new=True: 强制轮换新IP (用于失败重试), 等待时间更长
        wait_timeout: 池空时等待异步刷新的最长时间 (秒)

        池空时: 等待异步刷新完成 (最多 wait_timeout 秒), 而不是立即返回 None.
        避免代理失效后所有请求直连被目标网站拦截, 导致采集任务全部中断.
        """
        if not self._enabled:
            return None

        deadline = time.time() + wait_timeout
        logged_waiting = False

        while True:
            with self._pool_lock:
                now = time.time()
                # 清理过期冷却
                self._cooled = {k: v for k, v in self._cooled.items() if v > now}

                if self._pool:
                    if self._strategy == "per_request":
                        # 每个请求都换: 轮盘式
                        p = self._pool[0]
                        self._pool.rotate(-1)  # 把第一个换到末尾
                        self._total_rotated += 1
                    elif self._strategy == "per_page":
                        # 同一 IP 用 5 次再换
                        if self._pool[0].total_used >= 5:
                            self._pool.rotate(-1)
                        p = self._pool[0]
                    else:  # per_session / 默认
                        # 一直用同一个, 直到失败
                        p = self._pool[0]

                    p.last_used = now
                    p.total_used += 1
                    self._total_requested += 1
                    return p

                # 池空, 触发异步刷新
                self._trigger_async_refill()

            # 释放锁后等待刷新完成
            if time.time() >= deadline:
                logger.warning(f"[Proxy] 等待 {wait_timeout}s 后池仍为空, 返回 None (本次请求将直连)")
                return None

            if not logged_waiting:
                logger.info(f"[Proxy] 池为空, 等待异步刷新 (最多 {wait_timeout}s)...")
                logged_waiting = True

            time.sleep(1)

    def _trigger_async_refill(self):
        """池空时异步触发一次刷新, 仅一个线程在跑 (避免多线程同时打 API)

        防频繁触发: 距上次触发不足 3 秒则跳过 (刷新线程本身有 _refilling 锁,
        这里额外加时间间隔防止刷新秒失败后立即重试导致 API 被刷)
        """
        with self._refill_lock:
            if self._refilling:
                return  # 已有刷新线程在跑
            now = time.time()
            if now - self._last_refill_trigger < 3:
                return  # 距上次触发不足 3 秒, 跳过
            self._last_refill_trigger = now
            self._refilling = True
        t = threading.Thread(target=self._async_refill_worker, daemon=True,
                             name="proxy-async-refill")
        t.start()

    def _async_refill_worker(self):
        """异步刷新工作线程, 完成后释放 _refilling 标志"""
        try:
            logger.info("[Proxy] 异步刷新开始")
            self.refresh()
        except Exception as e:
            logger.error(f"[Proxy] 异步刷新异常: {type(e).__name__}: {e}")
        finally:
            with self._refill_lock:
                self._refilling = False
            logger.info("[Proxy] 异步刷新结束")

    def mark_success(self, proxy: ProxyInfo):
        if proxy:
            proxy.total_success += 1
            proxy.fail_count = 0

    def mark_failed(self, proxy: ProxyInfo, cooldown_sec: int = 300):
        """标记代理失败, 立即移除并冷却.

        失败1次即移除 (fetch_count=1 时需要快速换IP, 不等3次).
        冷却 cooldown_sec 秒内不会被 refresh 重新加入池.
        """
        if not proxy:
            return

        pool_now_empty = False
        with self._pool_lock:
            proxy.fail_count += 1
            proxy.last_failed = time.time()
            # 失败即移除 + 冷却 (快速换IP, 不再等3次)
            self._cooled[f"{proxy.ip}:{proxy.port}"] = time.time() + cooldown_sec
            try:
                self._pool.remove(proxy)
            except ValueError:
                pass
            pool_now_empty = len(self._pool) == 0

        logger.warning(f"[Proxy] {proxy.ip}:{proxy.port} 失败 {proxy.fail_count} 次, 冷却 {cooldown_sec}s 并移除")

        # 移除后池空则立即触发异步刷新
        if pool_now_empty:
            logger.warning("[Proxy] 池已空, 立即触发异步刷新")
            self._trigger_async_refill()

    # ---------------- 测试 ----------------
    def test_single(self) -> Dict:
        """拉一个 IP 测试连通性"""
        try:
            params = {
                "token": PROXY_TOKEN,
                "limit": "1",
                "type": str(PROXY_TYPE),
                "data_format": "json",
            }
            r = _requests.get(PROXY_API_URL, params=params, timeout=PROXY_TIMEOUT)
            d = r.json()
            if d.get("code") != 1 or not d.get("data"):
                return {"ok": False, "error": f"API 返回异常: {d.get('info')}"}
            proxy = d["data"][0]
            ip = proxy["ip"]
            port = proxy["port"]
            url = f"http://{ip}:{port}"
            t0 = time.time()
            try:
                resp = _requests.get(PROXY_TEST_URL, proxies={"http": url, "https": url}, timeout=PROXY_TIMEOUT)
                latency = round((time.time() - t0) * 1000)
                return {
                    "ok": resp.status_code == 200,
                    "status": resp.status_code,
                    "proxy": url,
                    "latency_ms": latency,
                    "response_len": len(resp.text),
                    "test_url": PROXY_TEST_URL,
                }
            except Exception as e:
                return {"ok": False, "proxy": url, "error": f"{type(e).__name__}: {e}"}
        except Exception as e:
            return {"ok": False, "error": f"API 调用失败: {e}"}

    def test_pool(self, n: int = 5) -> List[Dict]:
        """测试池中前 N 个 IP"""
        results = []
        with self._pool_lock:
            sample = list(self._pool)[:n]
        for p in sample:
            t0 = time.time()
            try:
                r = _requests.get(PROXY_TEST_URL, proxies={"http": p.url, "https": p.url}, timeout=PROXY_TIMEOUT)
                latency = round((time.time() - t0) * 1000)
                results.append({
                    "proxy": p.url,
                    "ok": r.status_code == 200,
                    "status": r.status_code,
                    "latency_ms": latency,
                })
            except Exception as e:
                results.append({
                    "proxy": p.url,
                    "ok": False,
                    "error": str(e)[:100],
                })
        return results

    # ---------------- 状态 ----------------
    def get_status(self) -> Dict:
        with self._pool_lock:
            pool_snapshot = [p.to_dict() for p in self._pool]
        return {
            "enabled": self._enabled,
            "strategy": self._strategy,
            "pool_size": len(pool_snapshot),
            "cooled_count": len(self._cooled),
            "pool": pool_snapshot,
            "last_refresh": self._last_refresh,
            "last_refresh_ago_sec": round(time.time() - self._last_refresh, 1) if self._last_refresh else None,
            "last_refresh_count": self._last_refresh_count,
            "last_refresh_error": self._last_refresh_error,
            "total_requested": self._total_requested,
            "total_rotated": self._total_rotated,
            "config": {
                "api_url": PROXY_API_URL,
                "type": PROXY_TYPE,
                "pool_size": PROXY_POOL_SIZE,
                "fetch_count": self._fetch_count,
                "refresh_interval": PROXY_REFRESH_INTERVAL,
                "strategy": PROXY_ROTATE_STRATEGY,
                "timeout": PROXY_TIMEOUT,
                "test_url": PROXY_TEST_URL,
                # 走代理的采集器 key 列表 (空=全部; guangdong 用 Playwright 不经代理池)
                "proxy_spiders": [s.strip() for s in PROXY_SPIDERS.split(",") if s.strip()],
            }
        }

    def set_strategy(self, strategy: str):
        if strategy not in ("per_request", "per_page", "per_session"):
            return False
        self._strategy = strategy
        return True

    def set_fetch_count(self, count: int):
        """设置每次从API拉取的IP数量 (1-100)"""
        if not isinstance(count, int) or count < 1:
            return False
        self._fetch_count = min(count, 100)
        logger.info(f"[Proxy] fetch_count 已设置为 {self._fetch_count}")
        return True


# 全局单例
proxy_rotator = ProxyRotator()
