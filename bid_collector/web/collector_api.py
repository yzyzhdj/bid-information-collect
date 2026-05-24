from flask import Blueprint, request, jsonify
from bid_collector.web.auth import require_admin_token
from bid_collector.web.task_manager import task_manager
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
        results = task_manager.start_all(max_pages)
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
        interval_hours = data.get("interval_hours", 4)
        ok, msg = task_manager.start_scheduler(interval_hours)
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
        limit = request.args.get("limit", 50, type=int)
        logs = task_manager.get_realtime_logs(limit)
        return jsonify({"code": 0, "message": "success", "data": {"logs": logs}})
    except Exception as e:
        logger.error(f"get_realtime_logs错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@collector_bp.route("/logs/clear", methods=["POST"])
@require_admin_token
def clear_logs():
    try:
        task_manager.clear_logs()
        return jsonify({"code": 0, "message": "日志已清空"})
    except Exception as e:
        logger.error(f"clear_logs错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500
