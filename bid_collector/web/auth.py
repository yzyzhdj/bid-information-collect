import secrets
import time
import hashlib
from functools import wraps
from flask import request, jsonify, g
from loguru import logger
from bid_collector.db.mysql_helper import db_manager

_admin_sessions = {}


def generate_api_key(prefix="bid"):
    raw = f"{prefix}_{secrets.token_hex(24)}"
    return raw


def hash_api_key(key):
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def hash_password(password):
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def get_api_key_from_request():
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        return auth_header[7:].strip()

    api_key = request.args.get("api_key", "").strip()
    if api_key:
        return api_key

    return None


def authenticate_api_key(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        api_key = get_api_key_from_request()
        if not api_key:
            return jsonify({
                "code": 401,
                "message": "缺少API Key，请通过 Authorization: Bearer <key> 或 ?api_key=<key> 传递",
            }), 401

        key_hash = hash_api_key(api_key)
        record = db_manager.query_one(
            "SELECT * FROM api_keys WHERE key_hash = %s AND is_active = 1",
            (key_hash,),
        )

        if not record:
            return jsonify({"code": 401, "message": "无效的API Key"}), 401

        if record.get("expires_at"):
            from datetime import datetime
            expires = record["expires_at"]
            if isinstance(expires, str):
                expires = datetime.fromisoformat(expires)
            if expires < datetime.now():
                return jsonify({"code": 401, "message": "API Key已过期"}), 401

        rate_limit = record.get("rate_limit", 1000)
        window_seconds = 3600
        now = time.time()
        window_start = now - window_seconds

        try:
            count_result = db_manager.query_one(
                "SELECT COUNT(*) as cnt FROM api_request_logs "
                "WHERE key_id = %s AND requested_at > FROM_UNIXTIME(%s)",
                (record["id"], int(window_start)),
            )
            request_count = count_result["cnt"] if count_result else 0
        except Exception:
            request_count = 0

        if request_count >= rate_limit:
            return jsonify({
                "code": 429,
                "message": f"请求频率超限，每小时最多{rate_limit}次请求",
                "data": {"limit": rate_limit, "remaining": 0, "reset_at": int(window_start + window_seconds)},
            }), 429

        g.api_key_record = record
        g.api_key_id = record["id"]
        g.rate_limit = rate_limit
        g.rate_remaining = rate_limit - request_count - 1

        try:
            db_manager.execute(
                "INSERT INTO api_request_logs (key_id, endpoint, ip_address, requested_at) "
                "VALUES (%s, %s, %s, NOW())",
                (record["id"], request.path, request.remote_addr),
            )
        except Exception as e:
            logger.warning(f"记录API请求日志失败: {e}")

        return f(*args, **kwargs)

    return decorated


def _cleanup_sessions():
    now = time.time()
    expired = [k for k, v in _admin_sessions.items() if now - v["created_at"] > v["ttl"]]
    for k in expired:
        del _admin_sessions[k]


def create_admin_session(username, ttl=86400):
    _cleanup_sessions()
    token = secrets.token_hex(32)
    _admin_sessions[token] = {
        "username": username,
        "created_at": time.time(),
        "ttl": ttl,
    }
    return token


def validate_admin_session(token):
    _cleanup_sessions()
    session = _admin_sessions.get(token)
    if not session:
        return None
    if time.time() - session["created_at"] > session["ttl"]:
        del _admin_sessions[token]
        return None
    return session


def destroy_admin_session(token):
    _admin_sessions.pop(token, None)


def require_admin_token(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        token = request.headers.get("X-Admin-Token", "")
        if not token:
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                token = auth_header[7:].strip()

        if not token:
            return jsonify({"code": 401, "message": "请先登录"}), 401

        session = validate_admin_session(token)
        if session:
            g.admin_user = session["username"]
            return f(*args, **kwargs)

        from bid_collector.config import ADMIN_TOKEN
        if token == ADMIN_TOKEN:
            g.admin_user = "system"
            return f(*args, **kwargs)

        return jsonify({"code": 403, "message": "管理员权限不足，请重新登录"}), 403

    return decorated
