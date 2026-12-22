from flask import Blueprint, request, jsonify
import json
import time
from bid_collector.web.auth import require_admin_token
from bid_collector.web.task_manager import task_manager
from bid_collector.db.mysql_helper import db_manager
from loguru import logger

collector_bp = Blueprint("collector", __name__, url_prefix="/api/admin/collector")


@collector_bp.route("/tasks", methods=["GET"])
@require_admin_token
def get_tasks():
    try:
        tasks = task_manager.get_all_tasks()
        return jsonify({"code": 0, "message": "success", "data": {"tasks": tasks}})
    except Exception as e:
        logger.error(f"get_tasks错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/tasks/<name>", methods=["GET"])
@require_admin_token
def get_task(name):
    try:
        task = task_manager.get_task(name)
        if not task:
            return jsonify({"code": 404, "message": f"未知采集器: {name}"}), 404
        return jsonify({"code": 0, "message": "success", "data": task})
    except Exception as e:
        logger.error(f"get_task错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/tasks/<name>/start", methods=["POST"])
@require_admin_token
def start_task(name):
    try:
        data = request.get_json(silent=True) or {}
        max_pages = data.get("max_pages", 5)
        ok, msg = task_manager.start_task(name, max_pages)
        if ok:
            return jsonify({"code": 0, "message": msg})
        return jsonify({"code": 400, "message": msg}), 400
    except Exception as e:
        logger.error(f"start_task错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/tasks/<name>/stop", methods=["POST"])
@require_admin_token
def stop_task(name):
    try:
        ok, msg = task_manager.stop_task(name)
        if ok:
            return jsonify({"code": 0, "message": msg})
        return jsonify({"code": 400, "message": msg}), 400
    except Exception as e:
        logger.error(f"stop_task错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/start-all", methods=["POST"])
@require_admin_token
def start_all():
    try:
        data = request.get_json(silent=True) or {}
        max_pages = data.get("max_pages", 5)
        start_date = data.get("start_date") or None
        batch_size = data.get("batch_size")
        results = task_manager.start_all(max_pages, start_date=start_date, batch_size=batch_size)
        return jsonify({"code": 0, "message": "批量启动完成", "data": {"results": results}})
    except Exception as e:
        logger.error(f"start_all错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/scheduler", methods=["GET"])
@require_admin_token
def get_scheduler():
    try:
        status = task_manager.get_scheduler_status()
        return jsonify({"code": 0, "message": "success", "data": status})
    except Exception as e:
        logger.error(f"get_scheduler错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/scheduler/start", methods=["POST"])
@require_admin_token
def start_scheduler():
    try:
        data = request.get_json(silent=True) or {}
        # 优先 interval_minutes, 兼容 interval_hours
        interval_minutes = data.get("interval_minutes")
        interval_hours = data.get("interval_hours")
        batch_size = data.get("batch_size")
        max_pages = data.get("max_pages")
        if interval_minutes is not None:
            ok, msg = task_manager.start_scheduler(interval_minutes=int(interval_minutes), batch_size=batch_size,
                                                   max_pages=max_pages)
        elif interval_hours is not None:
            ok, msg = task_manager.start_scheduler(interval_hours=float(interval_hours), batch_size=batch_size,
                                                   max_pages=max_pages)
        else:
            ok, msg = task_manager.start_scheduler(batch_size=batch_size, max_pages=max_pages)  # 默认 60 分钟
        if ok:
            return jsonify({"code": 0, "message": msg})
        return jsonify({"code": 400, "message": msg}), 400
    except Exception as e:
        logger.error(f"start_scheduler错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/scheduler/stop", methods=["POST"])
@require_admin_token
def stop_scheduler():
    try:
        ok, msg = task_manager.stop_scheduler()
        if ok:
            return jsonify({"code": 0, "message": msg})
        return jsonify({"code": 400, "message": msg}), 400
    except Exception as e:
        logger.error(f"stop_scheduler错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/scheduler/selected", methods=["GET", "POST"])
@require_admin_token
def scheduler_selected():
    """获取/设置定时采集选中的采集器."""
    try:
        if request.method == "GET":
            selected = task_manager.get_scheduler_selected()
            all_spiders = [{"name": t["name"], "label": t["label"]}
                           for t in task_manager._tasks.values()]
            return jsonify({"code": 0, "data": {
                "selected": selected,
                "all_spiders": all_spiders,
                "max_pages": task_manager._scheduler_max_pages,
            }})
        else:
            data = request.get_json(silent=True) or {}
            spider_names = data.get("spiders", [])
            ok, msg = task_manager.set_scheduler_selected(spider_names)
            if ok:
                return jsonify({"code": 0, "message": msg})
            return jsonify({"code": 400, "message": msg}), 400
    except Exception as e:
        logger.error(f"scheduler_selected错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/history", methods=["GET"])
@require_admin_token
def get_history():
    try:
        limit = request.args.get("limit", 50, type=int)
        history = task_manager.get_history(limit)
        return jsonify({"code": 0, "message": "success", "data": {"history": history}})
    except Exception as e:
        logger.error(f"get_history错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/logs", methods=["GET"])
@require_admin_token
def get_realtime_logs():
    try:
        limit = request.args.get("limit", 200, type=int)
        level = request.args.get("level", None)
        spider = request.args.get("spider", None)
        logs = task_manager.get_realtime_logs(limit=limit, level=level, spider=spider)
        summary = task_manager.get_log_summary()
        return jsonify({"code": 0, "message": "success",
                        "data": {"logs": logs, "summary": summary}})
    except Exception as e:
        logger.error(f"get_realtime_logs错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/logs/summary", methods=["GET"])
@require_admin_token
def get_logs_summary():
    try:
        summary = task_manager.get_log_summary()
        return jsonify({"code": 0, "message": "success", "data": summary})
    except Exception as e:
        logger.error(f"get_logs_summary错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/logs/file", methods=["GET"])
@require_admin_token
def get_log_file():
    """读取服务器端日志文件最后 N 行"""
    try:
        import os
        from bid_collector.config import LOG_FILE
        lines = request.args.get("lines", 200, type=int)
        lines = min(lines, 2000)
        if not os.path.exists(LOG_FILE):
            return jsonify({"code": 0, "message": "success",
                            "data": {"path": LOG_FILE, "lines": [], "exists": False}})
        # 读取最后 N 行
        with open(LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
            all_lines = f.readlines()
        tail = all_lines[-lines:]
        return jsonify({"code": 0, "message": "success",
                        "data": {
                            "path": LOG_FILE,
                            "exists": True,
                            "size": os.path.getsize(LOG_FILE),
                            "lines": [l.rstrip("\n") for l in tail],
                        }})
    except Exception as e:
        logger.error(f"get_log_file错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/diagnose", methods=["GET"])
@require_admin_token
def diagnose():
    """系统自检：环境/依赖/数据库/网络"""
    import sys
    import platform
    import os
    import socket
    from bid_collector.db.mysql_helper import db_manager
    from bid_collector.config import LOG_FILE

    result = {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "cwd": os.getcwd(),
        "log_file": LOG_FILE,
        "log_file_exists": os.path.exists(LOG_FILE),
    }

    # 检查日志目录可写
    log_dir = os.path.dirname(LOG_FILE)
    try:
        result["log_dir_writable"] = os.access(log_dir, os.W_OK) if os.path.isdir(log_dir) else False
    except Exception as e:
        result["log_dir_writable"] = f"error: {e}"

    # 检查依赖
    deps = ["requests", "bs4", "pymysql", "flask", "flask_cors", "loguru", "cryptography"]
    dep_status = {}
    for d in deps:
        try:
            __import__(d)
            dep_status[d] = "ok"
        except ImportError as e:
            dep_status[d] = f"missing: {e}"
    result["dependencies"] = dep_status

    # 数据库
    try:
        r = db_manager.query_one("SELECT VERSION() AS v, NOW() AS t")
        result["database"] = {"status": "ok", "version": r['v'] if r else "?", "time": str(r['t']) if r else "?"}
        # 统计表
        tables = ["bid_info", "bid_attachment", "bid_section"]
        for t in tables:
            try:
                c = db_manager.query_one(f"SELECT COUNT(*) AS c FROM `{t}`")
                result["database"][f"count_{t}"] = c['c'] if c else 0
            except Exception as e:
                result["database"][f"count_{t}"] = f"error: {e}"
    except Exception as e:
        result["database"] = {"status": "error", "message": str(e)}

    # 网络测试
    net_targets = [
        ("www.baidu.com", 443),
        ("www.ccgp.gov.cn", 443),
        ("www.ggzy.gov.cn", 443),
        ("www.lzaee.cn", 443),
    ]
    net_status = {}
    for host, port in net_targets:
        try:
            sock = socket.create_connection((host, port), timeout=5)
            sock.close()
            net_status[host] = "ok"
        except Exception as e:
            net_status[host] = f"error: {type(e).__name__}: {e}"[:120]
    result["network"] = net_status

    # 文件系统
    try:
        from bid_collector.config import ATTACHMENT_DIR
        os.makedirs(ATTACHMENT_DIR, exist_ok=True)
        result["attachment_dir"] = {"path": ATTACHMENT_DIR, "writable": os.access(ATTACHMENT_DIR, os.W_OK)}
    except Exception as e:
        result["attachment_dir"] = {"error": str(e)}

    return jsonify({"code": 0, "message": "success", "data": result})


@collector_bp.route("/logs/clear", methods=["POST"])
@require_admin_token
def clear_logs():
    try:
        task_manager.clear_logs()
        return jsonify({"code": 0, "message": "日志已清空"})
    except Exception as e:
        logger.error(f"clear_logs错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/migrate", methods=["POST"])
@require_admin_token
def run_migrate():
    """手动执行数据库迁移 (补齐缺失的列)"""
    try:
        from bid_collector.db.mysql_helper import migrate_bid_info_columns
        report = migrate_bid_info_columns()
        added = report.get("added", [])
        existed = report.get("existed", [])
        errors = report.get("errors", [])
        msg = f"迁移完成: 新增 {len(added)} 个列, 已有 {len(existed)} 个列"
        if errors:
            msg += f", 失败 {len(errors)} 个"
            return jsonify({"code": 2, "message": msg, "data": report}), 200
        return jsonify({"code": 0, "message": msg, "data": report})
    except Exception as e:
        logger.error(f"run_migrate错误: {e}")
        import traceback
        return jsonify({"code": 1, "message": str(e), "traceback": traceback.format_exc()}), 500


@collector_bp.route("/backfill_open_bid_time", methods=["GET", "POST"])
@require_admin_token
def backfill_open_bid_time():
    """回填 open_bid_time 字段.

    GET  = dry-run (只预览, 不写入)
    POST + body {"yes": true} = 实际更新

    Query/body 参数:
      source       - 限定数据源 (默认: 江西省公共资源交易平台)
      limit        - 最多处理 N 条
      ids          - 逗号分隔的 ID 列表
      sample_size  - 预览时返回的样例条数 (默认 10)
    """
    import re as _re
    from bid_collector.db.mysql_helper import db_manager as _dbm

    # 取参数
    if request.method == "GET":
        params = request.args
        do_update = False
    else:
        body = request.get_json(silent=True) or {}
        params = body
        do_update = bool(body.get("yes"))

    source = (params.get("source") or "江西省公共资源交易平台").strip()
    limit = int(params.get("limit") or 0)
    ids_csv = (params.get("ids") or "").strip()
    sample_size = int(params.get("sample_size") or 10)

    # 与 jiangxi_spider 完全同步的正则
    PATTERNS = [
        r"(?:开标时间|磋商时间|开启时间|谈判时间)[：:\s]+([12]\d{3}[\s\-年/.]\d{1,2}[\s月/.]\d{1,2}\s*日?\s*\d{1,2}\s*[：:点时]\s*\d{1,2}\s*分?)",
        r"提交投标文件截止时间[、，]开标时间和地点\s*([12]\d{3}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*\d{1,2}\s*点\s*\d{1,2}\s*分?)",
        r"[四五六七八九十]、[、\s]*提交(?:\s*响应\s*文件)?\s*截止时间[、，\s\S]{0,30}?([12]\d{3}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*\d{1,2}\s*点\s*\d{1,2}\s*分?)",
        r"[一二三四五六七八九十]+、[\s\u3000]*开启[\s\u3000]+([12]\d{3}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*\d{1,2}\s*点\s*\d{1,2}\s*分?)",
        r"开启[\s\u3000]+([12]\d{3}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日\s*\d{1,2}\s*点\s*\d{1,2}\s*分?)",
    ]

    def strip_html(html: str) -> str:
        if not html:
            return ""
        s = _re.sub(r"<[^>]+>", " ", html)
        s = s.replace("\u3000", " ").replace("\xa0", " ")
        s = _re.sub(r"\s+", " ", s)
        return s

    def extract(plain: str):
        for pat in PATTERNS:
            m = _re.search(pat, plain)
            if m:
                return m.group(1).strip()[:50], pat
        return None, None

    # 构建查询
    conditions = ["source = %s", "(open_bid_time IS NULL OR TRIM(open_bid_time) = '')"]
    sql_params = [source]
    if ids_csv:
        id_list = [int(x.strip()) for x in ids_csv.split(",") if x.strip().isdigit()]
        if id_list:
            ph = ",".join(["%s"] * len(id_list))
            conditions.append(f"id IN ({ph})")
            sql_params.extend(id_list)
    where = "WHERE " + " AND ".join(conditions)
    limit_clause = f"LIMIT {limit}" if limit else ""
    sql = f"SELECT id, title, open_bid_time, content FROM bid_info {where} ORDER BY id {limit_clause}"
    rows = _dbm.query_all(sql, tuple(sql_params))

    fixes = []
    no_change = []
    for r in rows:
        plain = strip_html(r.get("content") or "")
        new_val, hit_pat = extract(plain)
        if new_val and new_val != (r.get("open_bid_time") or ""):
            fixes.append({
                "id": r["id"],
                "title": (r.get("title") or "")[:80],
                "old": r.get("open_bid_time") or "",
                "new": new_val,
                "hit_pattern_idx": PATTERNS.index(hit_pat) if hit_pat else None,
            })
        else:
            no_change.append(r["id"])

    summary = {
        "source": source,
        "dry_run": not do_update,
        "total_candidates": len(rows),
        "to_fix": len(fixes),
        "no_change": len(no_change),
    }

    if not do_update:
        # Dry-run
        return jsonify({
            "code": 0,
            "message": f"DRY-RUN: 共 {len(rows)} 条待处理, 可补全 {len(fixes)} 条",
            "data": {
                **summary,
                "sample": fixes[:sample_size],
                "note": "这是预览, 未写入数据库. 要实际更新, 用 POST + {\"yes\": true}",
            }
        })
    else:
        # 实际更新
        import time as _t
        start = _t.time()
        updated = 0
        failed = []
        for f in fixes:
            try:
                _dbm.execute(
                    "UPDATE bid_info SET open_bid_time = %s WHERE id = %s",
                    (f["new"], f["id"]),
                )
                updated += 1
            except Exception as e:
                failed.append({"id": f["id"], "err": str(e)})
        elapsed = _t.time() - start
        return jsonify({
            "code": 0,
            "message": f"完成: 修复 {updated}/{len(fixes)} 条, 耗时 {elapsed:.2f}s",
            "data": {
                **summary,
                "updated": updated,
                "failed": failed,
                "elapsed_sec": round(elapsed, 2),
            }
        })


@collector_bp.route("/schema", methods=["GET"])
@require_admin_token
def get_schema():
    """检查 bid_info 表的当前结构"""
    try:
        rows = db_manager.query_all(
            "SELECT COLUMN_NAME, DATA_TYPE, COLUMN_DEFAULT, IS_NULLABLE, COLUMN_COMMENT "
            "FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'bid_info' "
            "ORDER BY ORDINAL_POSITION"
        )
        # 关键列检查
        required = ["winner", "win_amount", "winner_contact", "industry", "buyer_type",
                    "doc_get_time", "buyer_address", "agent_address", "max_price"]
        existing = {r['COLUMN_NAME'] for r in rows}
        missing = [c for c in required if c not in existing]
        return jsonify({
            "code": 0, "message": "success",
            "data": {
                "columns": rows,
                "total": len(rows),
                "required_missing": missing,
                "is_complete": len(missing) == 0,
            }
        })
    except Exception as e:
        logger.error(f"get_schema错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


# ========== 代理IP管理 ==========
@collector_bp.route("/proxy/status", methods=["GET"])
@require_admin_token
def proxy_status():
    try:
        from bid_collector.utils.proxy import proxy_rotator
        return jsonify({"code": 0, "message": "success", "data": proxy_rotator.get_status()})
    except Exception as e:
        logger.error(f"proxy_status错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/proxy/enable", methods=["POST"])
@require_admin_token
def proxy_enable():
    try:
        from bid_collector.utils.proxy import proxy_rotator
        result = proxy_rotator.enable()
        return jsonify({"code": 0, "message": result.get("msg", "已启用"), "data": result})
    except Exception as e:
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/proxy/disable", methods=["POST"])
@require_admin_token
def proxy_disable():
    try:
        from bid_collector.utils.proxy import proxy_rotator
        result = proxy_rotator.disable()
        return jsonify({"code": 0, "message": result.get("msg", "已停用"), "data": result})
    except Exception as e:
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/proxy/refresh", methods=["POST"])
@require_admin_token
def proxy_refresh():
    try:
        from bid_collector.utils.proxy import proxy_rotator
        result = proxy_rotator.refresh(force=True)
        if result.get("ok"):
            return jsonify({"code": 0, "message": f"刷新成功, 池大小: {result.get('count')}", "data": result})
        return jsonify({"code": 2, "message": f"刷新失败: {result.get('error')}", "data": result})
    except Exception as e:
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/proxy/test", methods=["POST"])
@require_admin_token
def proxy_test():
    try:
        from bid_collector.utils.proxy import proxy_rotator
        n = request.args.get("n", 5, type=int)
        if request.is_json:
            n = (request.get_json() or {}).get("n", n)
        result = proxy_rotator.test_single()
        pool_test = proxy_rotator.test_pool(n=n)
        return jsonify({"code": 0, "message": "success",
                        "data": {"single": result, "pool": pool_test}})
    except Exception as e:
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/proxy/strategy", methods=["POST"])
@require_admin_token
def proxy_strategy():
    try:
        from bid_collector.utils.proxy import proxy_rotator
        body = request.get_json() or {}
        strategy = body.get("strategy", "per_request")
        ok = proxy_rotator.set_strategy(strategy)
        if not ok:
            return jsonify({"code": 1, "message": "strategy 必须是 per_request/per_page/per_session"})
        return jsonify({"code": 0, "message": f"已切换到 {strategy}"})
    except Exception as e:
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/proxy/fetch_count", methods=["POST"])
@require_admin_token
def proxy_fetch_count():
    """设置每次从API拉取的IP数量 (1-100, 默认1)"""
    try:
        from bid_collector.utils.proxy import proxy_rotator
        body = request.get_json() or {}
        count = body.get("count", 1)
        try:
            count = int(count)
        except (TypeError, ValueError):
            return jsonify({"code": 1, "message": "count 必须是整数"})
        ok = proxy_rotator.set_fetch_count(count)
        if not ok:
            return jsonify({"code": 1, "message": "count 必须是 1-100 的整数"})
        return jsonify({"code": 0, "message": f"fetch_count 已设置为 {count}"})
    except Exception as e:
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/proxy/test_fetch", methods=["POST"])
@require_admin_token
def proxy_test_fetch():
    """快速测试: 用当前代理+策略, 试采 ggzy 1 页"""
    try:
        from bid_collector.utils.proxy import proxy_rotator
        from bid_collector.spiders.ggzy_spider import GgzySpider
        from bid_collector.config import REQUEST_TIMEOUT
        sp = GgzySpider()
        result = {
            "proxy_enabled": proxy_rotator.is_enabled(),
            "strategy": proxy_rotator._strategy,
            "pool_size": len(proxy_rotator._pool),
        }
        # 取 1 个代理 (诊断接口不等待刷新)
        p = proxy_rotator.get_proxy(wait_timeout=0)
        if p:
            result["using_proxy"] = p.url
        t0 = time.time()
        # 直接调 fetch_list 走 base.request, 走代理
        html = sp.request(sp.API_URL, method="POST", data={"PAGENUMBER": "1", "SOURCE_TYPE": "1"})
        elapsed = round((time.time() - t0) * 1000)
        result["latency_ms"] = elapsed
        result["response_len"] = len(html) if html else 0
        if html:
            try:
                d = json.loads(html)
                result["code"] = d.get("code")
                result["message"] = d.get("message", "")[:200]
                if d.get("code") == 200:
                    records = d.get("data", {}).get("records", [])
                    result["records_count"] = len(records)
                    if records:
                        result["first_title"] = records[0].get("title", "")[:60]
                else:
                    result["is_rate_limit"] = d.get("code") in (800, 401, 403, 429)
            except json.JSONDecodeError:
                result["parse_error"] = "非 JSON 响应"
        else:
            result["error"] = "请求返回 None"
        return jsonify({"code": 0, "message": "试采完成", "data": result})
    except Exception as e:
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/proxy/health", methods=["GET"])
def proxy_health():
    """代理池健康度检查 (供外部监控/Prometheus/健康检查调用)

    返回:
    - code: 0=健康, 1=有报警
    - healthy: bool
    - alerts: 报警列表 (空数组=健康)
    - data: 详细状态 (池大小/冷却数/最近刷新/失败原因等)

    报警规则:
    - 代理启用但池空 (无法服务请求)
    - 最近一次刷新失败 (上游 API 异常)
    - 长时间 (>5分钟) 没有成功刷新
    """
    try:
        from bid_collector.utils.proxy import proxy_rotator
        import time as _t

        status = proxy_rotator.get_status()
        pool_size = status.get("pool_size", 0)
        cooled_count = status.get("cooled_count", 0)
        last_refresh = status.get("last_refresh", 0)
        last_refresh_ago = status.get("last_refresh_ago_sec")
        last_refresh_error = status.get("last_refresh_error")
        enabled = status.get("enabled", False)
        total_requested = status.get("total_requested", 0)
        total_rotated = status.get("total_rotated", 0)
        # 获取当前是否在异步刷新
        is_refilling = proxy_rotator._refilling

        alerts = []
        if not enabled:
            # 未启用: 不算报警 (用户主动停的)
            health_status = "disabled"
        else:
            health_status = "healthy"
            # 报警 1: 启用但池空
            if pool_size == 0:
                alerts.append({
                    "level": "critical",
                    "code": "PROXY_POOL_EMPTY",
                    "message": "代理已启用但池中无 IP, 所有请求将走非代理路径或失败",
                })
                health_status = "critical"
            # 报警 2: 上次刷新失败
            if last_refresh_error:
                alerts.append({
                    "level": "error",
                    "code": "LAST_REFRESH_FAILED",
                    "message": f"上次刷新失败: {last_refresh_error}",
                })
                health_status = "critical"
            # 报警 3: 长时间没刷新 (5分钟) 但启用状态
            if last_refresh and last_refresh_ago and last_refresh_ago > 300:
                alerts.append({
                    "level": "warning",
                    "code": "STALE_REFRESH",
                    "message": f"已 {round(last_refresh_ago)}s 未刷新, 后台线程可能异常",
                })
                if health_status == "healthy":
                    health_status = "warning"

        return jsonify({
            "code": 0 if not alerts else 1,
            "healthy": not alerts,
            "status": health_status,
            "alerts": alerts,
            "data": {
                "enabled": enabled,
                "pool_size": pool_size,
                "cooled_count": cooled_count,
                "total_requested": total_requested,
                "total_rotated": total_rotated,
                "is_refilling": is_refilling,
                "last_refresh_ago_sec": last_refresh_ago,
                "last_refresh_error": last_refresh_error,
                "config": status.get("config", {}),
            },
        })
    except Exception as e:
        logger.exception(f"proxy_health错误: {e}")
        return jsonify({
            "code": 1,
            "healthy": False,
            "status": "error",
            "alerts": [{"level": "critical", "code": "HEALTH_CHECK_FAILED",
                        "message": f"健康检查异常: {e}"}],
            "data": {},
        }), 500
