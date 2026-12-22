import time
from flask import Flask, jsonify, request, render_template, send_from_directory
from flask_cors import CORS
from bid_collector.db.mysql_helper import db_manager, init_database, verify_database_connection
from bid_collector.config import ATTACHMENT_DIR
from bid_collector.utils.regions import PROVINCES, CITIES
from bid_collector.web.api_v1 import api_v1
from bid_collector.web.admin import admin_bp
from bid_collector.web.collector_api import collector_bp
import os
import sys
from loguru import logger


# 初始化日志系统 (写文件 + stderr, 与采集器统一)
def _setup_logging():
    try:
        from bid_collector.main import setup_logging
        setup_logging()
    except Exception as e:
        # fallback: 最简 stderr 模式
        logger.remove()
        logger.add(sys.stderr, level="INFO", format="<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan> - <level>{message}</level>")
        try:
            from bid_collector.config import LOG_FILE
            logger.add(LOG_FILE, level="DEBUG", rotation="10 MB", retention="30 days",
                       encoding="utf-8", enqueue=True)
        except Exception:
            pass
        logger.warning(f"setup_logging 失败, 使用 fallback: {e}")


_setup_logging()


app = Flask(__name__)

CORS(app, resources={
    r"/api/*": {
        "origins": "*",
        "methods": ["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        "allow_headers": ["Authorization", "X-Admin-Token", "Content-Type", "Accept"],
        "expose_headers": ["X-RateLimit-Limit", "X-RateLimit-Remaining"],
        "supports_credentials": True
    }
})


@app.after_request
def add_no_cache_headers(response):
    """防止浏览器缓存 admin.html (修复按钮点击不响应问题)."""
    if request.path.endswith("admin.html") or "/admin" in request.path or "/api/news" in request.path:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response

app.register_blueprint(api_v1)
app.register_blueprint(admin_bp)
app.register_blueprint(collector_bp)


# 全局 JSON 错误处理 (修复前端 "Unexpected token '<', '<html>...'" 错误)
# 之前任何未捕获异常 Flask 都返回 HTML 错误页, 前端 fetchJSON().json() 解析失败
@app.errorhandler(404)
def _json_404(e):
    return jsonify({"code": 404, "message": f"接口不存在: {request.path}"}), 404


@app.errorhandler(405)
def _json_405(e):
    return jsonify({"code": 405, "message": f"方法不允许: {request.method} {request.path}"}), 405


@app.errorhandler(500)
def _json_500(e):
    logger.exception(f"500 错误: {request.method} {request.path}")
    return jsonify({"code": 500, "message": f"服务器内部错误: {e}"}), 500


@app.errorhandler(Exception)
def _json_exception(e):
    # 跳过 HTTPException (已由上面 404/405/500 处理)
    from werkzeug.exceptions import HTTPException
    if isinstance(e, HTTPException):
        return jsonify({"code": e.code, "message": e.description}), e.code
    logger.exception(f"未捕获异常: {request.method} {request.path}")
    return jsonify({"code": 500, "message": f"服务器内部错误: {type(e).__name__}: {e}"}), 500


@app.before_request
def log_request():
    logger.info(f"请求: {request.method} {request.path}")
    logger.info(f"请求参数: {request.args}")


try:
    if verify_database_connection():
        logger.info("数据库连接正常 (未执行任何 schema 变更)")
    else:
        logger.error("数据库连接失败, Web 服务可能无法正常工作")
except Exception as e:
    logger.error(f"数据库连接验证失败: {e}")


def _auto_start_scheduler():
    """应用启动时自动恢复定时采集 (可选, 默认关闭)
    
    通过环境变量 SCHEDULER_AUTO_START=1 开启自动恢复
    默认关闭, 避免服务重启后用户未准备好就开始采集
    """
    try:
        if os.getenv("SCHEDULER_AUTO_START", "0") != "1":
            logger.info("SCHEDULER_AUTO_START=0, 定时调度器未自动启动, 请在后台手动开启")
            return
        from bid_collector.web.task_manager import task_manager
        if task_manager._scheduler_running:
            logger.info("定时调度器已在运行, 跳过自动恢复")
            return
        scheduler_interval = int(os.getenv("SCHEDULER_INTERVAL_MINUTES", "50"))
        scheduler_spiders = os.getenv("SCHEDULER_SPIDERS", "")
        scheduler_max_pages = os.getenv("SCHEDULER_MAX_PAGES", "").strip()
        spider_list = [s.strip() for s in scheduler_spiders.split(",") if s.strip()] if scheduler_spiders else None
        ok, msg = task_manager.start_scheduler(
            interval_minutes=scheduler_interval,
            max_pages=int(scheduler_max_pages) if scheduler_max_pages.isdigit() else None,
        )
        if ok:
            if spider_list:
                task_manager.set_scheduler_selected(spider_list)
                logger.info(f"定时调度器自动恢复: 间隔 {scheduler_interval} 分钟, 采集器: {spider_list}")
            else:
                logger.info(f"定时调度器自动恢复: 间隔 {scheduler_interval} 分钟, 全部采集器")
        else:
            logger.info(f"定时调度器未自动恢复: {msg}")
    except Exception as e:
        logger.error(f"自动恢复定时调度器失败: {e}")


_auto_start_scheduler()


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/admin")
def admin_page():
    return render_template("admin.html")


@app.route("/plan/<int:bid_id>")
def plan_detail(bid_id):
    return render_template("plan_detail.html")


@app.route("/api/bids", methods=["GET"])
def get_bids():
    _t_start = time.perf_counter()
    try:
        page = request.args.get("page", 1, type=int)
        page_size = request.args.get("page_size", 20, type=int)
        keyword = request.args.get("keyword", "").strip()
        source = request.args.get("source", "").strip()
        bid_phase = request.args.get("bid_phase", "").strip()
        bid_type = request.args.get("bid_type", "").strip()
        category = request.args.get("category", "").strip()
        notice_nature = request.args.get("notice_nature", "").strip()
        bidding_method = request.args.get("bidding_method", "").strip()
        province = request.args.get("province", "").strip()
        city = request.args.get("city", "").strip()
        sort_by = request.args.get("sort_by", "id")
        sort_order = request.args.get("sort_order", "desc")

        if page < 1:
            page = 1
        if page_size < 1 or page_size > 100:
            page_size = 20

        allowed_sorts = {"publish_date", "created_at", "id"}
        if sort_by not in allowed_sorts:
            sort_by = "publish_date"
        if sort_order not in ("asc", "desc"):
            sort_order = "desc"

        logger.info(
            f"[get_bids] 入参 ip={request.remote_addr} page={page} page_size={page_size} "
            f"sort={sort_by}/{sort_order} keyword='{keyword}' source='{source}' "
            f"bid_type='{bid_type}' category='{category}' notice_nature='{notice_nature}' "
            f"bidding_method='{bidding_method}' province='{province}' city='{city}'"
        )

        conditions = []
        params = []

        if keyword:
            conditions.append("(b.title LIKE %s OR b.buyer LIKE %s OR b.agent LIKE %s OR b.province LIKE %s OR b.city LIKE %s)")
            kw = f"%{keyword}%"
            params.extend([kw, kw, kw, kw, kw])

        if source:
            conditions.append("b.source = %s")
            params.append(source)

        if bid_type:
            conditions.append("b.bid_type = %s")
            params.append(bid_type)

        if category:
            conditions.append("b.category = %s")
            params.append(category)

        if notice_nature:
            conditions.append("b.notice_nature = %s")
            params.append(notice_nature)

        if bidding_method:
            conditions.append("b.bidding_method = %s")
            params.append(bidding_method)

        if province:
            conditions.append("b.province = %s")
            params.append(province)

        if city:
            conditions.append("b.city = %s")
            params.append(city)

        where_clause = ""
        if conditions:
            where_clause = "WHERE " + " AND ".join(conditions)

        count_sql = f"SELECT COUNT(*) as total FROM bid_info b {where_clause}"
        _t_count = time.perf_counter()
        count_result = db_manager.query_one(count_sql, tuple(params) if params else None)
        _t_count_ms = (time.perf_counter() - _t_count) * 1000
        total = count_result["total"] if count_result else 0

        offset = (page - 1) * page_size
        data_sql = f"""
            SELECT b.id, b.source, b.title, b.url, b.buyer, b.buyer_contact,
                   b.agent, b.agent_contact, b.deadline, b.budget,
                   b.publish_date, b.bidding_method,
                   b.notice_nature, b.bid_type, b.bid_phase, b.category, b.industry, b.open_bid_time, b.created_at,
                   b.province, b.city, b.parent_id, b.winner, b.win_amount,
                   b.buyer_profile, b.winner_profile,
                   CASE WHEN b.transaction_result IS NOT NULL AND b.transaction_result != '' THEN 1 ELSE 0 END as has_result
            FROM bid_info b
            {where_clause}
            ORDER BY b.{sort_by} {sort_order}
            LIMIT {int(page_size)} OFFSET {int(offset)}
        """
        data_params = list(params)
        _t_data = time.perf_counter()
        rows = db_manager.query_all(data_sql, tuple(data_params) if data_params else None)
        _t_data_ms = (time.perf_counter() - _t_data) * 1000

        _t_serialize = time.perf_counter()
        for row in rows:
            for key, value in row.items():
                if hasattr(value, "isoformat"):
                    row[key] = value.isoformat()
        _t_serialize_ms = (time.perf_counter() - _t_serialize) * 1000

        total_pages = (total + page_size - 1) // page_size

        _t_total_ms = (time.perf_counter() - _t_start) * 1000
        logger.info(
            f"[get_bids] 出参 total={total} total_pages={total_pages} "
            f"rows={len(rows)} 耗时: count={_t_count_ms:.1f}ms data={_t_data_ms:.1f}ms "
            f"serialize={_t_serialize_ms:.1f}ms total={_t_total_ms:.1f}ms"
        )

        return jsonify({
            "code": 0,
            "data": {
                "items": rows,
                "total": total,
                "page": page,
                "page_size": page_size,
                "total_pages": total_pages,
            },
        })
    except Exception as e:
        _t_total_ms = (time.perf_counter() - _t_start) * 1000
        logger.error(f"[get_bids] 异常 type={type(e).__name__} msg={e} 耗时={_t_total_ms:.1f}ms")
        import traceback
        logger.error(traceback.format_exc())
        return jsonify({"code": 1, "message": str(e)}), 500


@app.route("/api/bids/<int:bid_id>", methods=["GET"])
def get_bid_detail(bid_id):
    try:
        row = db_manager.query_one("SELECT * FROM bid_info b WHERE b.id = %s", (bid_id,))
        if not row:
            return jsonify({"code": 1, "message": "未找到该记录"}), 404

        for key, value in row.items():
            if hasattr(value, "isoformat"):
                row[key] = value.isoformat()

        sections = db_manager.query_all(
            "SELECT * FROM bid_section WHERE bid_id = %s ORDER BY id", (bid_id,)
        )
        for section in sections:
            for key, value in section.items():
                if hasattr(value, "isoformat"):
                    section[key] = value.isoformat()

        row["sections"] = sections

        attachments = db_manager.query_all(
            "SELECT id, file_name, original_url, local_path, file_size, file_type FROM bid_attachment WHERE bid_id = %s ORDER BY id",
            (bid_id,),
        )
        for att in attachments:
            for key, value in att.items():
                if hasattr(value, "isoformat"):
                    att[key] = value.isoformat()
        row["attachments"] = attachments

        if row.get("parent_id"):
            parent = db_manager.query_one("SELECT id, title, bid_type FROM bid_info WHERE id = %s", (row["parent_id"],))
            row["parent_bid"] = parent
        else:
            children = db_manager.query_all("SELECT id, title, bid_type, winner, win_amount FROM bid_info WHERE parent_id = %s", (bid_id,))
            row["child_bids"] = children

        return jsonify({"code": 0, "data": row})
    except Exception as e:
        logger.error(f"get_bid_detail错误: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return jsonify({"code": 1, "message": str(e)}), 500


@app.route("/api/filters", methods=["GET"])
def get_filters():
    try:
        sources = db_manager.query_all(
            "SELECT DISTINCT source FROM bid_info WHERE source IS NOT NULL ORDER BY source"
        )
        # 公告性质只返回 4 个标准值: 正常公告/变更公告/澄清公告/更正公告
        # 即使数据中有其他脏值, 也不在前端展示
        notice_natures = db_manager.query_all(
            "SELECT DISTINCT notice_nature FROM bid_info "
            "WHERE notice_nature IN ('正常公告', '变更公告', '澄清公告', '更正公告') "
            "ORDER BY notice_nature"
        )
        methods = db_manager.query_all(
            "SELECT DISTINCT bidding_method FROM bid_info WHERE bidding_method IS NOT NULL AND bidding_method != '' ORDER BY bidding_method"
        )
        provinces = db_manager.query_all(
            "SELECT DISTINCT province FROM bid_info WHERE province IS NOT NULL AND province != '' ORDER BY province"
        )
        categories = db_manager.query_all(
            "SELECT DISTINCT category FROM bid_info WHERE category IS NOT NULL AND category != '' ORDER BY category"
        )
        bid_types = db_manager.query_all(
            "SELECT DISTINCT bid_type FROM bid_info WHERE bid_type IS NOT NULL AND bid_type != '' ORDER BY bid_type"
        )
        # 各分类数量统计
        category_stats = db_manager.query_all(
            "SELECT category, COUNT(*) as cnt FROM bid_info WHERE category IS NOT NULL AND category != '' GROUP BY category"
        )
        # 各公告类型数量统计
        bid_type_stats = db_manager.query_all(
            "SELECT bid_type, COUNT(*) as cnt FROM bid_info WHERE bid_type IS NOT NULL AND bid_type != '' GROUP BY bid_type"
        )
        # 业务阶段数量统计
        bid_phase_stats = db_manager.query_all(
            "SELECT bid_phase, COUNT(*) as cnt FROM bid_info WHERE bid_phase IS NOT NULL AND bid_phase != '' GROUP BY bid_phase"
        )
        bid_phases = db_manager.query_all(
            "SELECT DISTINCT bid_phase FROM bid_info WHERE bid_phase IS NOT NULL AND bid_phase != '' ORDER BY bid_phase"
        )
        stats = {r["category"]: r["cnt"] for r in category_stats}
        bid_type_stats_map = {r["bid_type"]: r["cnt"] for r in bid_type_stats}
        bid_phase_stats_map = {r["bid_phase"]: r["cnt"] for r in bid_phase_stats}

        return jsonify({
            "code": 0,
            "data": {
                "sources": [r["source"] for r in sources],
                "notice_natures": [r["notice_nature"] for r in notice_natures],
                "bidding_methods": [r["bidding_method"] for r in methods],
                "provinces": [r["province"] for r in provinces],
                "categories": [r["category"] for r in categories],
                "bid_types": [r["bid_type"] for r in bid_types],
                "bid_phases": [r["bid_phase"] for r in bid_phases],
                "category_stats": stats,
                "bid_type_stats": bid_type_stats_map,
                "bid_phase_stats": bid_phase_stats_map,
            },
        })
    except Exception as e:
        logger.error(f"get_filters错误: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return jsonify({"code": 1, "message": str(e)}), 500


@app.route("/api/regions", methods=["GET"])
def get_regions():
    try:
        provinces = [{"code": p["code"], "name": p["name"], "short_name": p["short_name"]} for p in PROVINCES]
        cities = CITIES

        return jsonify({
            "code": 0,
            "data": {
                "provinces": provinces,
                "cities": cities,
            },
        })
    except Exception as e:
        logger.error(f"get_regions错误: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return jsonify({"code": 1, "message": str(e)}), 500


@app.route("/api/stats", methods=["GET"])
def get_stats():
    try:
        total = db_manager.query_one("SELECT COUNT(*) as cnt FROM bid_info")["cnt"]
        today = db_manager.query_one(
            "SELECT COUNT(*) as cnt FROM bid_info WHERE DATE(created_at) = CURDATE()"
        )["cnt"]
        by_source = db_manager.query_all(
            "SELECT source, COUNT(*) as cnt FROM bid_info GROUP BY source ORDER BY cnt DESC"
        )
        by_type = db_manager.query_all(
            "SELECT bid_type, COUNT(*) as cnt FROM bid_info WHERE bid_type IS NOT NULL AND bid_type != '' GROUP BY bid_type ORDER BY cnt DESC"
        )

        for row in by_source + by_type:
            for key, value in row.items():
                if hasattr(value, "isoformat"):
                    row[key] = value.isoformat()

        return jsonify({
            "code": 0,
            "data": {
                "total": total,
                "today": today,
                "by_source": by_source,
                "by_type": by_type,
            },
        })
    except Exception as e:
        logger.error(f"get_stats错误: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return jsonify({"code": 1, "message": str(e)}), 500


def create_app():
    return app


@app.route("/api/news", methods=["GET"])
def list_news():
    try:
        page = request.args.get("page", 1, type=int)
        page_size = request.args.get("page_size", 20, type=int)
        keyword = request.args.get("keyword", "").strip()
        column_key = request.args.get("column_key", "").strip()
        source = request.args.get("source", "").strip()
        sort_by = request.args.get("sort_by", "publish_date")
        sort_order = request.args.get("sort_order", "desc")

        if page < 1:
            page = 1
        if page_size < 1 or page_size > 100:
            page_size = 20

        allowed_sorts = {"publish_date", "created_at", "id"}
        if sort_by not in allowed_sorts:
            sort_by = "publish_date"
        if sort_order not in ("asc", "desc"):
            sort_order = "desc"

        conditions = []
        params = []

        if keyword:
            conditions.append("(n.title LIKE %s OR n.doc_number LIKE %s)")
            kw = f"%{keyword}%"
            params.extend([kw, kw])

        if column_key:
            conditions.append("n.column_key = %s")
            params.append(column_key)

        if source:
            conditions.append("n.source = %s")
            params.append(source)

        where_clause = ""
        if conditions:
            where_clause = "WHERE " + " AND ".join(conditions)

        count_sql = f"SELECT COUNT(*) as total FROM bid_news n {where_clause}"
        count_result = db_manager.query_one(count_sql, tuple(params) if params else None)
        total = count_result["total"] if count_result else 0

        offset = (page - 1) * page_size
        data_sql = f"""
            SELECT n.id, n.source, n.column_key, n.column_name, n.title, n.url,
                   n.publish_date, n.doc_number, n.created_at
            FROM bid_news n
            {where_clause}
            ORDER BY n.{sort_by} {sort_order}
            LIMIT {int(page_size)} OFFSET {int(offset)}
        """
        data_params = list(params)
        rows = db_manager.query_all(data_sql, tuple(data_params) if data_params else None)

        for row in rows:
            for key, value in row.items():
                if hasattr(value, "isoformat"):
                    row[key] = value.isoformat()

        total_pages = (total + page_size - 1) // page_size

        return jsonify({
            "code": 0,
            "data": {
                "items": rows,
                "total": total,
                "page": page,
                "page_size": page_size,
                "total_pages": total_pages,
            },
        })
    except Exception as e:
        logger.error(f"list_news错误: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return jsonify({"code": 1, "message": str(e)}), 500


@app.route("/api/news/<int:news_id>", methods=["GET"])
def get_news_detail(news_id):
    try:
        row = db_manager.query_one("SELECT * FROM bid_news WHERE id = %s", (news_id,))
        if not row:
            return jsonify({"code": 1, "message": "未找到该记录"}), 404

        for key, value in row.items():
            if hasattr(value, "isoformat"):
                row[key] = value.isoformat()

        row.pop('url_hash', None)
        row.pop('issuing_authority', None)

        attachments = db_manager.query_all(
            "SELECT id, file_name, original_url, file_type FROM bid_news_attachment WHERE news_id = %s ORDER BY id",
            (news_id,),
        )
        for att in attachments:
            for key, value in att.items():
                if hasattr(value, "isoformat"):
                    att[key] = value.isoformat()
        row["attachments"] = attachments

        return jsonify({"code": 0, "data": row})
    except Exception as e:
        logger.error(f"get_news_detail错误: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return jsonify({"code": 1, "message": str(e)}), 500


@app.route("/api/news/columns", methods=["GET"])
def get_news_columns():
    try:
        rows = db_manager.query_all(
            "SELECT column_key, column_name, COUNT(*) as cnt FROM bid_news GROUP BY column_key, column_name ORDER BY cnt DESC"
        )
        return jsonify({
            "code": 0,
            "data": [{"column_key": r["column_key"], "column_name": r["column_name"], "count": r["cnt"]} for r in rows],
        })
    except Exception as e:
        logger.error(f"get_news_columns错误: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return jsonify({"code": 1, "message": str(e)}), 500


@app.route("/api/news/stats", methods=["GET"])
def get_news_stats():
    try:
        total = db_manager.query_one("SELECT COUNT(*) as cnt FROM bid_news")["cnt"]
        today = db_manager.query_one(
            "SELECT COUNT(*) as cnt FROM bid_news WHERE DATE(publish_date) = CURDATE()"
        )["cnt"]
        by_column = db_manager.query_all(
            "SELECT column_key, column_name, COUNT(*) as cnt FROM bid_news GROUP BY column_key, column_name ORDER BY cnt DESC"
        )
        by_source = db_manager.query_all(
            "SELECT source, COUNT(*) as cnt FROM bid_news GROUP BY source ORDER BY cnt DESC"
        )

        return jsonify({
            "code": 0,
            "data": {
                "total": total,
                "today": today,
                "by_column": by_column,
                "by_source": by_source,
            },
        })
    except Exception as e:
        logger.error(f"get_news_stats错误: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return jsonify({"code": 1, "message": str(e)}), 500


@app.route("/api/attachments/<int:att_id>/download", methods=["GET"])
def download_attachment(att_id):
    try:
        att = db_manager.query_one("SELECT * FROM bid_attachment WHERE id = %s", (att_id,))
        if not att:
            return jsonify({"code": 1, "message": "附件不存在"}), 404

        local_path = att.get("local_path")
        if local_path:
            full_path = os.path.join(ATTACHMENT_DIR, local_path)
            if os.path.exists(full_path):
                directory = os.path.dirname(full_path)
                filename = os.path.basename(full_path)
                return send_from_directory(directory, filename, as_attachment=True)

        original_url = att.get("original_url")
        if original_url:
            return f'<html><head><meta charset="utf-8"><title>跳转下载</title></head><body style="display:flex;justify-content:center;align-items:center;height:100vh;font-family:sans-serif"><div style="text-align:center"><p>本地文件不可用，正在跳转到原始下载链接...</p><p><a href="{original_url}" style="color:#1a73e8;font-size:16px">如果没有自动跳转，请点击这里</a></p></div><script>window.location.href="{original_url}";</script></body></html>'

        return jsonify({"code": 1, "message": "附件文件不存在且无原始链接"}), 404
    except Exception as e:
        logger.error(f"download_attachment错误: {e}")
        import traceback
        logger.error(traceback.format_exc())
        return jsonify({"code": 1, "message": str(e)}), 500
