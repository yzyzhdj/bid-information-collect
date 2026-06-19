"""DeepSeek 客户端: 查询公司概况, 含磁盘缓存.

提供两个公开方法:
  - enrich_buyer(company_name) -> str
  - enrich_winner(company_name) -> str
"""
import hashlib
import json
import os
import time
import logging
from pathlib import Path
from typing import Optional

try:
    import requests
except ImportError:
    requests = None

from bid_collector.config import (
    DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL, DEEPSEEK_MODEL,
    DEEPSEEK_TIMEOUT, DEEPSEEK_CACHE_DIR, DEEPSEEK_ENABLED,
)

logger = logging.getLogger(__name__)

# 确保缓存目录存在
Path(DEEPSEEK_CACHE_DIR).mkdir(parents=True, exist_ok=True)


def _cache_path(key: str) -> str:
    """缓存文件路径: hash -> .json."""
    h = hashlib.md5(key.encode("utf-8")).hexdigest()
    return os.path.join(DEEPSEEK_CACHE_DIR, f"{h}.json")


def _read_cache(key: str) -> Optional[str]:
    """读取缓存, 命中返回 text, 否则 None."""
    path = _cache_path(key)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        # 缓存 30 天过期
        if time.time() - data.get("ts", 0) > 30 * 86400:
            return None
        return data.get("text")
    except Exception as e:
        logger.debug(f"读缓存失败 {path}: {e}")
        return None


def _write_cache(key: str, text: str):
    """写入缓存."""
    path = _cache_path(key)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"key": key, "text": text, "ts": time.time()}, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.debug(f"写缓存失败 {path}: {e}")


def _call_deepseek(prompt: str, system: str, max_retries: int = 2) -> Optional[str]:
    """调用 DeepSeek API, 失败重试."""
    if not DEEPSEEK_ENABLED:
        logger.info("DeepSeek 已禁用, 跳过")
        return None
    if not requests:
        logger.error("requests 库未安装, 无法调用 DeepSeek")
        return None
    if not DEEPSEEK_API_KEY:
        logger.error("DEEPSEEK_API_KEY 未配置")
        return None

    url = f"{DEEPSEEK_BASE_URL.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": DEEPSEEK_MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "max_tokens": 800,
    }

    for attempt in range(max_retries + 1):
        try:
            r = requests.post(url, headers=headers, json=payload, timeout=DEEPSEEK_TIMEOUT)
            if r.status_code == 200:
                data = r.json()
                return data["choices"][0]["message"]["content"].strip()
            elif r.status_code == 429:
                # 限流, 等待后重试
                wait = 5 * (attempt + 1)
                logger.warning(f"DeepSeek 限流 (429), {wait}s 后重试")
                time.sleep(wait)
                continue
            else:
                logger.warning(f"DeepSeek HTTP {r.status_code}: {r.text[:300]}")
                return None
        except requests.exceptions.Timeout:
            logger.warning(f"DeepSeek 超时 (attempt {attempt+1})")
            time.sleep(2)
        except Exception as e:
            logger.error(f"DeepSeek 调用异常: {e}")
            return None
    return None


# ========== 公开方法 ==========

def _name_variants(company_name: str) -> list:
    """生成公司名变体, 逐个尝试查询.

    策略: 先尝试全名 -> 短名 -> 去前缀(中国/青海/某省某市) -> 去公司/有限后缀
    """
    name = (company_name or "").strip()
    if not name:
        return []

    variants = [name]
    # 去常见后缀
    for suffix in ("有限责任公司", "有限公司", "股份公司", "公司", "集团"):
        if name.endswith(suffix) and len(name) > len(suffix) + 2:
            short = name[:-len(suffix)].strip("（）()")
            if short and short not in variants:
                variants.append(short)
    # 去常见前缀
    for prefix in ("中国", "中华", "全国", "青海省", "青海", "西宁市", "西宁"):
        if name.startswith(prefix) and len(name) > len(prefix) + 2:
            short = name[len(prefix):].strip("（）()")
            if short and short not in variants:
                variants.append(short)
    return variants[:3]  # 最多试 3 个变体


def _enrich_with_variants(company_name: str, kind: str) -> str:
    """核心: 尝试多个变体查询, 取第一个非空结果."""
    for variant in _name_variants(company_name):
        cache_key = f"{kind}::{variant}"
        cached = _read_cache(cache_key)
        if cached is not None:
            if cached:  # 缓存命中且非空
                return cached
            # 缓存空, 尝试下一个变体
            continue

        # 根据 kind 选不同 prompt
        if kind == "buyer":
            prompt, system = _build_buyer_prompt(variant)
        else:
            prompt, system = _build_winner_prompt(variant)

        result = _call_deepseek(prompt, system)
        if result and "未找到" not in result and "无法确定" not in result:
            _write_cache(cache_key, result)
            return result
        # 缓存空结果, 避免下次重复
        _write_cache(cache_key, "")
    return ""


def _build_buyer_prompt(company_name: str) -> tuple:
    """构造采购单位查询 prompt."""
    system = "你是一个企业信息查询助手, 请基于你的知识回答关于中国机构/企业的公开信息."
    prompt = (
        f"请简要介绍以下中国单位/公司的公开信息:\n\n"
        f"名称: {company_name}\n\n"
        f"如果知道, 请按以下格式回答 (Markdown 列表):\n"
        f"- 单位介绍: 性质、主营业务、规模、背景等\n"
        f"- 联系方式: 电话、地址、官网等 (如有)\n"
        f"- 注册资本/统一社会信用代码 (如有)\n\n"
        f"注意:\n"
        f"1. 如果该单位有部分信息, 请只提供已知的部分, 不要编造未知内容\n"
        f"2. 如果完全没有信息, 请只回答: '未找到该公司的公开信息'"
    )
    return prompt, system


def _build_winner_prompt(company_name: str) -> tuple:
    """构造中标单位查询 prompt."""
    system = "你是一个企业信息查询助手, 请基于你的知识回答关于中国企业的公开信息."
    prompt = (
        f"请简要介绍以下中标公司的公开信息:\n\n"
        f"公司名称: {company_name}\n\n"
        f"如果知道, 请按以下格式回答 (Markdown 列表):\n"
        f"- 单位介绍: 公司性质、主营业务、规模、资质等\n"
        f"- 联系方式: 电话、地址、官网等 (如有)\n"
        f"- 注册资本/统一社会信用代码 (如有)\n"
        f"- 同类项目经历 (如有)\n\n"
        f"注意:\n"
        f"1. 如果该公司有部分信息, 请只提供已知的部分, 不要编造未知内容\n"
        f"2. 如果完全没有信息, 请只回答: '未找到该公司的公开信息'"
    )
    return prompt, system


def enrich_buyer(company_name: str) -> str:
    """查询采购单位概况: 单位介绍、联系人、联系方式等.

    返回: 概况文本, 失败/无信息时返回空字符串.
    """
    if not company_name or len(company_name) < 4:
        return ""
    return _enrich_with_variants(company_name, "buyer")


def enrich_winner(company_name: str) -> str:
    """查询中标单位概况."""
    if not company_name or len(company_name) < 4:
        return ""
    return _enrich_with_variants(company_name, "winner")
