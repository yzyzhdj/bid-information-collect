import time
from datetime import datetime, timedelta
from flask import Blueprint, request, jsonify, g
from bid_collector.db.mysql_helper import db_manager
from bid_collector.web.auth import generate_api_key, hash_api_key, hash_password, require_admin_token, create_admin_session, validate_admin_session, destroy_admin_session
from loguru import logger

admin_bp = Blueprint("admin", __name__, url_prefix="/api/admin")


def _ensure_default_admin():
    try:
        row = db_manager.query_one("SELECT id FROM admin_users WHERE username = 'admin'")
        if not row:
            db_manager.execute(
                "INSERT INTO admin_users (username, password_hash, display_name, is_active, created_at, updated_at) VALUES (%s, %s, %s, 1, NOW(), NOW())",
                ("admin", hash_password("xiujun"), "系统管理员"),
            )
            logger.info("默认管理员账号已创建: admin")
    except Exception as e:
        logger.warning(f"检查默认管理员: {e}")


_ensure_default_admin()


@admin_bp.route("/login", methods=["POST"])
def admin_login():
    _t_start = time.perf_counter()
    username = ""
    try:
        data = request.get_json(silent=True) or {}
        username = data.get("username", "").strip()
        password = data.get("password", "").strip()
        pwd_len = len(password)

        logger.info(f"[admin_login] 入参 ip={request.remote_addr} username='{username}' password_len={pwd_len}")

        if not username or not password:
            logger.warning(f"[admin_login] 失败原因=参数为空 username='{username}' password_len={pwd_len}")
            return jsonify({"code": 400, "message": "用户名和密码不能为空"}), 400

        _t_db = time.perf_counter()
        row = db_manager.query_one(
            "SELECT id, username, password_hash, display_name, is_active FROM admin_users WHERE username = %s",
            (username,),
        )
        _t_db_ms = (time.perf_counter() - _t_db) * 1000

        if not row:
            logger.warning(f"[admin_login] 失败原因=用户不存在 username='{username}' db耗时={_t_db_ms:.1f}ms")
            return jsonify({"code": 401, "message": "用户名或密码错误"}), 401

        if not row["is_active"]:
            logger.warning(f"[admin_login] 失败原因=账号已禁用 username='{username}' user_id={row['id']} db耗时={_t_db_ms:.1f}ms")
            return jsonify({"code": 403, "message": "账号已被禁用"}), 403

        if row["password_hash"] != hash_password(password):
            logger.warning(f"[admin_login] 失败原因=密码错误 username='{username}' user_id={row['id']} db耗时={_t_db_ms:.1f}ms")
            return jsonify({"code": 401, "message": "用户名或密码错误"}), 401

        _t_session = time.perf_counter()
        token = create_admin_session(username)
        _t_session_ms = (time.perf_counter() - _t_session) * 1000

        if not token:
            logger.error(f"[admin_login] 失败原因=创建会话失败 username='{username}' user_id={row['id']} session耗时={_t_session_ms:.1f}ms")
            return jsonify({"code": 500, "message": "创建会话失败，请重试"}), 500

        db_manager.execute(
            "UPDATE admin_users SET last_login_at = NOW(), last_login_ip = %s WHERE id = %s",
            (request.remote_addr, row["id"]),
        )

        _t_total_ms = (time.perf_counter() - _t_start) * 1000
        logger.info(
            f"[admin_login] 成功 username='{username}' user_id={row['id']} "
            f"display_name='{row['display_name']}' token_prefix={token[:8]}... "
            f"耗时: db={_t_db_ms:.1f}ms session={_t_session_ms:.1f}ms total={_t_total_ms:.1f}ms"
        )

        return jsonify({
            "code": 0,
            "message": "登录成功",
            "data": {
                "token": token,
                "username": username,
                "display_name": row["display_name"] or username,
            },
        })
    except Exception as e:
        _t_total_ms = (time.perf_counter() - _t_start) * 1000
        logger.error(f"[admin_login] 异常 username='{username}' type={type(e).__name__} msg={e} 耗时={_t_total_ms:.1f}ms")
        import traceback
        logger.error(traceback.format_exc())
        return jsonify({"code": 1, "message": str(e)}), 500


@admin_bp.route("/logout", methods=["POST"])
def admin_logout():
    token = request.headers.get("X-Admin-Token", "")
    if not token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
    if token:
        destroy_admin_session(token)
    return jsonify({"code": 0, "message": "已退出登录"})


@admin_bp.route("/check", methods=["GET"])
def admin_check():
    token = request.headers.get("X-Admin-Token", "")
    if not token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
    if not token:
        return jsonify({"code": 401, "message": "未登录"}), 401
    session = validate_admin_session(token)
    if session:
        return jsonify({"code": 0, "message": "已登录", "data": {"username": session["username"]}})
    return jsonify({"code": 401, "message": "登录已过期，请重新登录"}), 401


def _serialize_row(row):
    if row is None:
        return None
    for key, value in row.items():
        if hasattr(value, "isoformat"):
            row[key] = value.isoformat()
    return row


@admin_bp.route("/keys", methods=["POST"])
@require_admin_token
def create_api_key():
    try:
        data = request.get_json(silent=True) or {}
        name = data.get("name", "").strip()
        description = data.get("description", "").strip()
        rate_limit = data.get("rate_limit", 1000)
        expires_days = data.get("expires_days", 0)

        if not name:
            return jsonify({"code": 400, "message": "name字段不能为空"}), 400

        if not isinstance(rate_limit, int) or rate_limit < 1:
            return jsonify({"code": 400, "message": "rate_limit必须为正整数"}), 400

        raw_key = generate_api_key()
        key_hash = hash_api_key(raw_key)

        expires_at = None
        if expires_days and expires_days > 0:
            expires_at = (datetime.now() + timedelta(days=expires_days)).strftime("%Y-%m-%d %H:%M:%S")

        key_prefix = raw_key[:8] + "..." + raw_key[-4:]

        insert_id = db_manager.execute(
            "INSERT INTO api_keys (name, description, key_hash, key_prefix, rate_limit, expires_at, is_active) "
            "VALUES (%s, %s, %s, %s, %s, %s, 1)",
            (name, description, key_hash, key_prefix, rate_limit, expires_at),
        )

        return jsonify({
            "code": 0,
            "message": "API Key创建成功",
            "data": {
                "id": insert_id,
                "name": name,
                "api_key": raw_key,
                "key_prefix": key_prefix,
                "rate_limit": rate_limit,
                "expires_at": expires_at,
                "created_at": datetime.now().isoformat(),
            },
        })
    except Exception as e:
        logger.error(f"create_api_key错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@admin_bp.route("/keys", methods=["GET"])
@require_admin_token
def list_api_keys():
    try:
        page = request.args.get("page", 1, type=int)
        page_size = request.args.get("page_size", 20, type=int)
        if page < 1:
            page = 1
        if page_size < 1 or page_size > 100:
            page_size = 20

        count_result = db_manager.query_one("SELECT COUNT(*) as total FROM api_keys")
        total = count_result["total"] if count_result else 0

        offset = (page - 1) * page_size
        rows = db_manager.query_all(
            "SELECT k.id, k.name, k.description, k.key_prefix, k.rate_limit, "
            "k.is_active, k.expires_at, k.created_at, k.updated_at "
            "FROM api_keys k ORDER BY k.created_at DESC "
            f"LIMIT {int(page_size)} OFFSET {int(offset)}"
        )

        items = [_serialize_row(row) for row in rows]

        for item in items:
            request_count = db_manager.query_one(
                "SELECT COUNT(*) as cnt FROM api_request_logs WHERE key_id = %s",
                (item["id"],),
            )
            item["total_requests"] = request_count["cnt"] if request_count else 0

            today_count = db_manager.query_one(
                "SELECT COUNT(*) as cnt FROM api_request_logs "
                "WHERE key_id = %s AND DATE(requested_at) = CURDATE()",
                (item["id"],),
            )
            item["today_requests"] = today_count["cnt"] if today_count else 0

        total_pages = (total + page_size - 1) // page_size

        return jsonify({
            "code": 0,
            "message": "success",
            "data": {
                "items": items,
                "pagination": {
                    "total": total,
                    "page": page,
                    "page_size": page_size,
                    "total_pages": total_pages,
                },
            },
        })
    except Exception as e:
        logger.error(f"list_api_keys错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@admin_bp.route("/keys/<int:key_id>", methods=["GET"])
@require_admin_token
def get_api_key(key_id):
    try:
        row = db_manager.query_one(
            "SELECT k.id, k.name, k.description, k.key_prefix, k.rate_limit, "
            "k.is_active, k.expires_at, k.created_at, k.updated_at "
            "FROM api_keys k WHERE k.id = %s",
            (key_id,),
        )
        if not row:
            return jsonify({"code": 404, "message": "API Key不存在"}), 404

        _serialize_row(row)

        request_count = db_manager.query_one(
            "SELECT COUNT(*) as cnt FROM api_request_logs WHERE key_id = %s",
            (key_id,),
        )
        row["total_requests"] = request_count["cnt"] if request_count else 0

        recent_logs = db_manager.query_all(
            "SELECT endpoint, ip_address, requested_at FROM api_request_logs "
            "WHERE key_id = %s ORDER BY requested_at DESC LIMIT 20",
            (key_id,),
        )
        row["recent_requests"] = [_serialize_row(log) for log in recent_logs]

        return jsonify({"code": 0, "message": "success", "data": row})
    except Exception as e:
        logger.error(f"get_api_key错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@admin_bp.route("/keys/<int:key_id>", methods=["PUT"])
@require_admin_token
def update_api_key(key_id):
    try:
        row = db_manager.query_one("SELECT * FROM api_keys WHERE id = %s", (key_id,))
        if not row:
            return jsonify({"code": 404, "message": "API Key不存在"}), 404

        data = request.get_json(silent=True) or {}
        updates = []
        params = []

        if "name" in data:
            name = data["name"].strip()
            if not name:
                return jsonify({"code": 400, "message": "name不能为空"}), 400
            updates.append("name = %s")
            params.append(name)

        if "description" in data:
            updates.append("description = %s")
            params.append(data["description"].strip())

        if "rate_limit" in data:
            rate_limit = data["rate_limit"]
            if not isinstance(rate_limit, int) or rate_limit < 1:
                return jsonify({"code": 400, "message": "rate_limit必须为正整数"}), 400
            updates.append("rate_limit = %s")
            params.append(rate_limit)

        if "is_active" in data:
            is_active = 1 if data["is_active"] else 0
            updates.append("is_active = %s")
            params.append(is_active)

        if "expires_days" in data:
            expires_days = data["expires_days"]
            if expires_days and expires_days > 0:
                expires_at = (datetime.now() + timedelta(days=expires_days)).strftime("%Y-%m-%d %H:%M:%S")
            else:
                expires_at = None
            updates.append("expires_at = %s")
            params.append(expires_at)

        if not updates:
            return jsonify({"code": 400, "message": "没有需要更新的字段"}), 400

        updates.append("updated_at = NOW()")
        params.append(key_id)

        sql = f"UPDATE api_keys SET {', '.join(updates)} WHERE id = %s"
        db_manager.execute(sql, tuple(params))

        return jsonify({"code": 0, "message": "API Key更新成功"})
    except Exception as e:
        logger.error(f"update_api_key错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@admin_bp.route("/keys/<int:key_id>", methods=["DELETE"])
@require_admin_token
def delete_api_key(key_id):
    try:
        row = db_manager.query_one("SELECT * FROM api_keys WHERE id = %s", (key_id,))
        if not row:
            return jsonify({"code": 404, "message": "API Key不存在"}), 404

        db_manager.execute("UPDATE api_keys SET is_active = 0, updated_at = NOW() WHERE id = %s", (key_id,))

        return jsonify({"code": 0, "message": "API Key已禁用"})
    except Exception as e:
        logger.error(f"delete_api_key错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@admin_bp.route("/keys/<int:key_id>/refresh", methods=["POST"])
@require_admin_token
def refresh_api_key(key_id):
    try:
        row = db_manager.query_one("SELECT * FROM api_keys WHERE id = %s", (key_id,))
        if not row:
            return jsonify({"code": 404, "message": "API Key不存在"}), 404

        raw_key = generate_api_key()
        key_hash = hash_api_key(raw_key)
        key_prefix = raw_key[:8] + "..." + raw_key[-4:]

        db_manager.execute(
            "UPDATE api_keys SET key_hash = %s, key_prefix = %s, updated_at = NOW() WHERE id = %s",
            (key_hash, key_prefix, key_id),
        )

        return jsonify({
            "code": 0,
            "message": "API Key已刷新，旧Key将立即失效",
            "data": {
                "id": key_id,
                "api_key": raw_key,
                "key_prefix": key_prefix,
            },
        })
    except Exception as e:
        logger.error(f"refresh_api_key错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@admin_bp.route("/keys/<int:key_id>/logs", methods=["GET"])
@require_admin_token
def get_api_key_logs(key_id):
    try:
        row = db_manager.query_one("SELECT * FROM api_keys WHERE id = %s", (key_id,))
        if not row:
            return jsonify({"code": 404, "message": "API Key不存在"}), 404

        page = request.args.get("page", 1, type=int)
        page_size = request.args.get("page_size", 50, type=int)
        if page < 1:
            page = 1
        if page_size < 1 or page_size > 200:
            page_size = 50

        count_result = db_manager.query_one(
            "SELECT COUNT(*) as total FROM api_request_logs WHERE key_id = %s",
            (key_id,),
        )
        total = count_result["total"] if count_result else 0

        offset = (page - 1) * page_size
        logs = db_manager.query_all(
            "SELECT id, endpoint, ip_address, requested_at FROM api_request_logs "
            "WHERE key_id = %s ORDER BY requested_at DESC "
            f"LIMIT {int(page_size)} OFFSET {int(offset)}",
            (key_id,),
        )

        items = [_serialize_row(log) for log in logs]
        total_pages = (total + page_size - 1) // page_size

        return jsonify({
            "code": 0,
            "message": "success",
            "data": {
                "items": items,
                "pagination": {
                    "total": total,
                    "page": page,
                    "page_size": page_size,
                    "total_pages": total_pages,
                },
            },
        })
    except Exception as e:
        logger.error(f"get_api_key_logs错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500
