from flask import Blueprint, request, jsonify, g
from bid_collector.db.mysql_helper import db_manager
from bid_collector.web.auth import authenticate_api_key
from loguru import logger

api_v1 = Blueprint("api_v1", __name__, url_prefix="/api/v1")


def _serialize_row(row):
    if row is None:
        return None
    for key, value in row.items():
        if hasattr(value, "isoformat"):
            row[key] = value.isoformat()
    return row


def _rate_headers():
    return {
        "X-RateLimit-Limit": str(g.get("rate_limit", 0)),
        "X-RateLimit-Remaining": str(g.get("rate_remaining", 0)),
    }


@api_v1.route("/bids", methods=["GET"])
@authenticate_api_key
def list_bids():
    try:
        page = request.args.get("page", 1, type=int)
        page_size = request.args.get("page_size", 20, type=int)
        keyword = request.args.get("keyword", "").strip()
        source = request.args.get("source", "").strip()
        bid_type = request.args.get("bid_type", "").strip()
        bidding_method = request.args.get("bidding_method", "").strip()
        province = request.args.get("province", "").strip()
        city = request.args.get("city", "").strip()
        buyer = request.args.get("buyer", "").strip()
        publish_date_start = request.args.get("publish_date_start", "").strip()
        publish_date_end = request.args.get("publish_date_end", "").strip()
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
            conditions.append("(b.title LIKE %s OR b.buyer LIKE %s OR b.agent LIKE %s)")
            kw = f"%{keyword}%"
            params.extend([kw, kw, kw])

        if source:
            conditions.append("b.source = %s")
            params.append(source)

        if bid_type:
            conditions.append("b.bid_type = %s")
            params.append(bid_type)

        if bidding_method:
            conditions.append("b.bidding_method = %s")
            params.append(bidding_method)

        if province:
            conditions.append("b.province = %s")
            params.append(province)

        if city:
            conditions.append("b.city = %s")
            params.append(city)

        if buyer:
            conditions.append("b.buyer LIKE %s")
            params.append(f"%{buyer}%")

        if publish_date_start:
            conditions.append("b.publish_date >= %s")
            params.append(publish_date_start)

        if publish_date_end:
            conditions.append("b.publish_date <= %s")
            params.append(publish_date_end)

        where_clause = ""
        if conditions:
            where_clause = "WHERE " + " AND ".join(conditions)

        count_sql = f"SELECT COUNT(*) as total FROM bid_info b {where_clause}"
        count_result = db_manager.query_one(count_sql, tuple(params) if params else None)
        total = count_result["total"] if count_result else 0

        offset = (page - 1) * page_size
        data_sql = f"""
            SELECT b.id, b.title, b.buyer, b.buyer_contact,
                   b.agent, b.agent_contact, b.deadline, b.budget,
                   b.publish_date, b.bidding_method, b.supervisor,
                   b.notice_nature, b.bid_type, b.open_bid_time,
                   b.province, b.city, b.winner, b.win_amount,
                   b.project_number, b.tender_number,
                   b.created_at, b.updated_at
            FROM bid_info b
            {where_clause}
            ORDER BY b.{sort_by} {sort_order}
            LIMIT %s OFFSET %s
        """
        data_params = list(params) + [page_size, offset]
        rows = db_manager.query_all(data_sql, tuple(data_params))

        items = [_serialize_row(row) for row in rows]

        total_pages = (total + page_size - 1) // page_size

        response = jsonify({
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
        for k, v in _rate_headers().items():
            response.headers[k] = v
        return response
    except Exception as e:
        logger.error(f"api_v1 list_bids错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@api_v1.route("/bids/<int:bid_id>", methods=["GET"])
@authenticate_api_key
def get_bid_detail(bid_id):
    try:
        row = db_manager.query_one("SELECT * FROM bid_info b WHERE b.id = %s", (bid_id,))
        if not row:
            return jsonify({"code": 404, "message": "未找到该招标信息"}), 404

        _serialize_row(row)
        
        row.pop('url', None)
        row.pop('source', None)

        sections = db_manager.query_all(
            "SELECT * FROM bid_section WHERE bid_id = %s ORDER BY id", (bid_id,)
        )
        row["sections"] = [_serialize_row(s) for s in sections]

        attachments = db_manager.query_all(
            "SELECT id, file_name, original_url, file_size, file_type FROM bid_attachment WHERE bid_id = %s ORDER BY id",
            (bid_id,),
        )
        host = request.host
        if request.headers.get('X-Forwarded-Proto') == 'https' or request.is_secure:
            scheme = 'https'
        else:
            scheme = 'http'
        row["attachments"] = []
        for a in attachments:
            _serialize_row(a)
            a["download_url"] = f"{scheme}://{host}/api/attachments/{a['id']}/download"
            row["attachments"].append(a)

        if row.get("parent_id"):
            parent = db_manager.query_one(
                "SELECT id, title, bid_type, publish_date FROM bid_info WHERE id = %s",
                (row["parent_id"],),
            )
            row["parent_bid"] = _serialize_row(parent)
        else:
            children = db_manager.query_all(
                "SELECT id, title, bid_type, winner, win_amount, publish_date FROM bid_info WHERE parent_id = %s",
                (bid_id,),
            )
            row["child_bids"] = [_serialize_row(c) for c in children]

        response = jsonify({"code": 0, "message": "success", "data": row})
        for k, v in _rate_headers().items():
            response.headers[k] = v
        return response
    except Exception as e:
        logger.error(f"api_v1 get_bid_detail错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@api_v1.route("/bids/search", methods=["GET"])
@authenticate_api_key
def search_bids():
    try:
        keyword = request.args.get("keyword", "").strip()
        if not keyword:
            return jsonify({"code": 400, "message": "请提供keyword参数"}), 400

        page = request.args.get("page", 1, type=int)
        page_size = request.args.get("page_size", 20, type=int)
        if page < 1:
            page = 1
        if page_size < 1 or page_size > 100:
            page_size = 20

        kw = f"%{keyword}%"
        count_sql = """
            SELECT COUNT(*) as total FROM bid_info b
            WHERE b.title LIKE %s OR b.buyer LIKE %s OR b.agent LIKE %s
               OR b.content LIKE %s OR b.province LIKE %s OR b.city LIKE %s
        """
        count_result = db_manager.query_one(count_sql, (kw, kw, kw, kw, kw, kw))
        total = count_result["total"] if count_result else 0

        offset = (page - 1) * page_size
        data_sql = """
            SELECT b.id, b.title, b.buyer, b.buyer_contact,
                   b.agent, b.agent_contact, b.deadline, b.budget,
                   b.publish_date, b.bidding_method, b.bid_type,
                   b.province, b.city, b.winner, b.win_amount,
                   b.project_number, b.tender_number, b.created_at
            FROM bid_info b
            WHERE b.title LIKE %s OR b.buyer LIKE %s OR b.agent LIKE %s
               OR b.content LIKE %s OR b.province LIKE %s OR b.city LIKE %s
            ORDER BY b.publish_date DESC
            LIMIT %s OFFSET %s
        """
        rows = db_manager.query_all(data_sql, (kw, kw, kw, kw, kw, kw, page_size, offset))
        items = [_serialize_row(row) for row in rows]
        total_pages = (total + page_size - 1) // page_size

        response = jsonify({
            "code": 0,
            "message": "success",
            "data": {
                "keyword": keyword,
                "items": items,
                "pagination": {
                    "total": total,
                    "page": page,
                    "page_size": page_size,
                    "total_pages": total_pages,
                },
            },
        })
        for k, v in _rate_headers().items():
            response.headers[k] = v
        return response
    except Exception as e:
        logger.error(f"api_v1 search_bids错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@api_v1.route("/stats", methods=["GET"])
@authenticate_api_key
def get_stats():
    try:
        total = db_manager.query_one("SELECT COUNT(*) as cnt FROM bid_info")["cnt"]
        today = db_manager.query_one(
            "SELECT COUNT(*) as cnt FROM bid_info WHERE DATE(publish_date) = CURDATE()"
        )["cnt"]
        by_source = db_manager.query_all(
            "SELECT source, COUNT(*) as cnt FROM bid_info GROUP BY source ORDER BY cnt DESC"
        )
        by_type = db_manager.query_all(
            "SELECT bid_type, COUNT(*) as cnt FROM bid_info WHERE bid_type IS NOT NULL AND bid_type != '' GROUP BY bid_type ORDER BY cnt DESC"
        )
        by_province = db_manager.query_all(
            "SELECT province, COUNT(*) as cnt FROM bid_info WHERE province IS NOT NULL AND province != '' GROUP BY province ORDER BY cnt DESC LIMIT 20"
        )

        for row in list(by_source) + list(by_type) + list(by_province):
            _serialize_row(row)

        response = jsonify({
            "code": 0,
            "message": "success",
            "data": {
                "total": total,
                "today": today,
                "by_source": by_source,
                "by_type": by_type,
                "by_province": by_province,
            },
        })
        for k, v in _rate_headers().items():
            response.headers[k] = v
        return response
    except Exception as e:
        logger.error(f"api_v1 get_stats错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500


@api_v1.route("/filters", methods=["GET"])
@authenticate_api_key
def get_filters():
    try:
        sources = db_manager.query_all(
            "SELECT DISTINCT source FROM bid_info WHERE source IS NOT NULL ORDER BY source"
        )
        bid_types = db_manager.query_all(
            "SELECT DISTINCT bid_type FROM bid_info WHERE bid_type IS NOT NULL AND bid_type != '' ORDER BY bid_type"
        )
        methods = db_manager.query_all(
            "SELECT DISTINCT bidding_method FROM bid_info WHERE bidding_method IS NOT NULL AND bidding_method != '' ORDER BY bidding_method"
        )
        provinces = db_manager.query_all(
            "SELECT DISTINCT province FROM bid_info WHERE province IS NOT NULL AND province != '' ORDER BY province"
        )

        response = jsonify({
            "code": 0,
            "message": "success",
            "data": {
                "sources": [r["source"] for r in sources],
                "bid_types": [r["bid_type"] for r in bid_types],
                "bidding_methods": [r["bidding_method"] for r in methods],
                "provinces": [r["province"] for r in provinces],
            },
        })
        for k, v in _rate_headers().items():
            response.headers[k] = v
        return response
    except Exception as e:
        logger.error(f"api_v1 get_filters错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500
