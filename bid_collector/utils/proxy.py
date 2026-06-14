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
    PROXY_POOL_SIZE, PROXY_REFRESH_INTERVAL,
    PROXY_ROTATE_STRATEGY, PROXY_TEST_URL,
    PROXY_TIMEOUT,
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
        # 启动后台刷新线程 (无论是否启用都启动, 启用后再实际刷新)
        self._start_refresh_thread()

    # ---------------- 启用/停用 ----------------
    def enable(self):
        if self._enabled:
            return {"enabled": True, "pool_size": len(self._pool), "msg": "已启用"}
        self._enabled = True
        logger.info("[Proxy] 已启用, 立即触发一次刷新")
        # 立即异步刷新一次
        threading.Thread(target=self.refresh, daemon=True).start()
        return {"enabled": True, "pool_size": len(self._pool), "msg": "已启用并开始刷新"}

    def disable(self):
        self._enabled = False
        self._pool.clear()
        logger.info("[Proxy] 已停用, 池已清空")
        return {"enabled": False, "pool_size": 0, "msg": "已停用"}

    def is_enabled(self):
        return self._enabled

    # ---------------- 刷新 IP 池 ----------------
    def refresh(self, force: bool = False) -> Dict:
        """从 API 拉取一批新IP加入池"""
        if not self._enabled and not force:
            return {"ok": False, "error": "代理未启用"}
        try:
            params = {
                "token": PROXY_TOKEN,
                "limit": str(PROXY_POOL_SIZE),
                "type": str(PROXY_TYPE),
                "time": "",
                "data_format": "json",
            }
            resp = _requests.get(PROXY_API_URL, params=params, timeout=PROXY_TIMEOUT)
            resp.raise_for_status()
            data = resp.json()
            self._last_refresh = time.time()
            if data.get("code") != 1:
                self._last_refresh_error = f"API code={data.get('code')}, info={data.get('info')}"
                logger.error(f"[Proxy] 刷新失败: {self._last_refresh_error}")
                return {"ok": False, "error": self._last_refresh_error}
            items = data.get("data") or []
            added = 0
            with self._pool_lock:
                # 清空旧池
                self._pool.clear()
                for it in items:
                    ip = it.get("ip")
                    port = it.get("port")
                    if not ip or not port:
                        continue
                    # 跳过冷却中的
                    if self._cooled.get(f"{ip}:{port}", 0) > time.time():
                        continue
                    self._pool.append(ProxyInfo(ip, int(port)))
                    added += 1
            self._last_refresh_count = added
            self._last_refresh_error = None
            logger.info(f"[Proxy] 刷新成功, 池大小: {added}")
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
                # 池用完 或 距上次刷新 > 间隔
                if len(self._pool) < 2 or (time.time() - self._last_refresh) > PROXY_REFRESH_INTERVAL:
                    self.refresh()
            self._refresh_stop.wait(10)  # 10秒轮询一次

    # ---------------- 获取/轮换 ----------------
    def get_proxy(self, force_new: bool = False) -> Optional[ProxyInfo]:
        """获取一个可用代理
        force_new=True: 强制轮换新IP (用于失败重试)
        """
        if not self._enabled:
            return None
        with self._pool_lock:
            now = time.time()
            # 清理过期冷却
            self._cooled = {k: v for k, v in self._cooled.items() if v > now}

            if not self._pool:
                # 池空, 触发一次同步刷新
                self.refresh()
                if not self._pool:
                    logger.warning("[Proxy] 池为空, 无法获取代理")
                    return None

            if self._strategy == "per_request":
                # 每个请求都换: 轮盘式
                p = self._pool[0]
                if not force_new:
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

    def mark_success(self, proxy: ProxyInfo):
        if proxy:
            proxy.total_success += 1
            proxy.fail_count = 0

    def mark_failed(self, proxy: ProxyInfo, cooldown_sec: int = 300):
        """标记代理失败, 冷却 5 分钟内不再使用"""
        if not proxy:
            return
        proxy.fail_count += 1
        proxy.last_failed = time.time()
        # 失败3次直接冷却
        if proxy.fail_count >= 3:
            self._cooled[f"{proxy.ip}:{proxy.port}"] = time.time() + cooldown_sec
            with self._pool_lock:
                try:
                    self._pool.remove(proxy)
                except ValueError:
                    pass
            logger.warning(f"[Proxy] {proxy.ip}:{proxy.port} 失败 {proxy.fail_count} 次, 冷却 {cooldown_sec}s 并移除")
        else:
            logger.warning(f"[Proxy] {proxy.ip}:{proxy.port} 失败 ({proxy.fail_count}/3)")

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
                "refresh_interval": PROXY_REFRESH_INTERVAL,
                "strategy": PROXY_ROTATE_STRATEGY,
                "timeout": PROXY_TIMEOUT,
                "test_url": PROXY_TEST_URL,
            }
        }

    def set_strategy(self, strategy: str):
        if strategy not in ("per_request", "per_page", "per_session"):
            return False
        self._strategy = strategy
        return True


# 全局单例
proxy_rotator = ProxyRotator()
