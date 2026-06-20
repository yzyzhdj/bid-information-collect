"""标讯记录入库后, 异步调用 DeepSeek 补全采购单位/中标单位概况.

集成点:
  - 任意 spider 入库成功后, 调用 enrich_bid_record(bid_id, data)
  - 内部判断: 公告类型/字段是否需要补全
  - 后台线程执行, 不阻塞主流程

缓存策略:
  - 按公司名 MD5 缓存到磁盘, 30 天有效
  - 已补全的记录 7 天内不再重复查询
"""
import logging
import threading
import time
from typing import Dict, Any, Optional

from bid_collector.db.mysql_helper import db_manager
from bid_collector.spiders.deepseek_client import enrich_buyer, enrich_winner
from bid_collector.config import DEEPSEEK_AUTO_ENRICH

logger = logging.getLogger(__name__)

# 公告类型关键词: 哪些算"成交公示"
WINNER_NOTICE_KEYWORDS = (
    "成交公示", "成交公告", "中标公示", "中标公告", "中标结果",
    "结果公告", "成交结果", "中标候选人", "成交候选人",
    "中标候选人公示",
)

# 线程本地锁, 避免同一公司并发查询
_company_locks: Dict[str, threading.Lock] = {}
_locks_mutex = threading.Lock()


def _get_lock(key: str) -> threading.Lock:
    with _locks_mutex:
        if key not in _company_locks:
            _company_locks[key] = threading.Lock()
        return _company_locks[key]


def is_winner_notice(bid_phase: str, notice_nature: str = "", bid_type: str = "") -> bool:
    """判断公告类型是否为成交公示 (需要补全中标单位概况).

    触发条件 (任一满足):
      1. bid_phase == '中标' (新分类体系, 最可靠)
      2. notice_nature / bid_type 包含中标相关关键词 (兼容历史数据)
    """
    # 1. 优先用 bid_phase 一级分类判断
    if bid_phase == "中标":
        return True
    # 2. 关键词兜底 (兼容 bid_phase 尚未填充的历史/异常数据)
    text = f"{notice_nature or ''} {bid_type or ''}"
    for kw in WINNER_NOTICE_KEYWORDS:
        if kw in text:
            return True
    return False


def _fetch_record(bid_id: int) -> Optional[Dict[str, Any]]:
    """从 DB 读取记录."""
    rows = db_manager.query_all(
        "SELECT id, title, source, notice_nature, bid_type, category, "
        "buyer, buyer_profile, winner, winner_profile, bid_phase, "
        "DATE(created_at) AS dt "
        "FROM bid_info WHERE id = %s",
        (bid_id,),
    )
    return rows[0] if rows else None


def _update_profile(bid_id: int, field: str, text: str):
    """更新概况字段到 DB."""
    if not text:
        return
    db_manager.execute(
        f"UPDATE bid_info SET {field} = %s WHERE id = %s",
        (text, bid_id),
    )
    logger.info(f"[DeepSeek] ID={bid_id} {field} 已更新 ({len(text)} 字)")


def _do_enrich(bid_id: int):
    """实际补全逻辑 (在线程中执行)."""
    try:
        rec = _fetch_record(bid_id)
        if not rec:
            return

        # 1. 采购单位概况: 有 buyer 但 buyer_profile 为空
        buyer = (rec.get("buyer") or "").strip()
        buyer_profile = (rec.get("buyer_profile") or "").strip()
        if buyer and not buyer_profile and len(buyer) >= 4:
            lock = _get_lock(f"buyer::{buyer}")
            with lock:
                profile = enrich_buyer(buyer)
                if profile:
                    _update_profile(bid_id, "buyer_profile", profile)
                else:
                    logger.debug(f"[DeepSeek] ID={bid_id} buyer={buyer!r} 查无信息")

        # 2. 中标单位概况: bid_phase='中标' (或兼容旧关键词), 且 winner_profile 为空
        winner = (rec.get("winner") or "").strip()
        winner_profile = (rec.get("winner_profile") or "").strip()
        notice_nature = rec.get("notice_nature") or ""
        bid_type = rec.get("bid_type") or ""
        bid_phase = rec.get("bid_phase") or ""
        if is_winner_notice(bid_phase, notice_nature, bid_type) and winner and not winner_profile and len(winner) >= 4:
            lock = _get_lock(f"winner::{winner}")
            with lock:
                profile = enrich_winner(winner)
                if profile:
                    _update_profile(bid_id, "winner_profile", profile)
                else:
                    logger.debug(f"[DeepSeek] ID={bid_id} winner={winner!r} 查无信息")
    except Exception as e:
        logger.error(f"[DeepSeek] 补全异常 ID={bid_id}: {e}", exc_info=True)


def enrich_bid_record(bid_id: int, async_mode: bool = True):
    """入库后调用: 异步补全 buyer/winner 概况.

    async_mode=True (默认): 启动后台线程, 不阻塞主流程
    async_mode=False: 同步执行 (测试用)
    """
    if not DEEPSEEK_AUTO_ENRICH:
        return
    if not bid_id:
        return
    if async_mode:
        t = threading.Thread(target=_do_enrich, args=(bid_id,), daemon=True)
        t.start()
    else:
        _do_enrich(bid_id)


def enrich_bid_records_batch(bid_ids: list, async_mode: bool = True):
    """批量补全."""
    for bid_id in bid_ids:
        enrich_bid_record(bid_id, async_mode=async_mode)
