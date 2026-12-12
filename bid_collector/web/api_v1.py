from flask import Blueprint, request, jsonify, g
from bid_collector.db.mysql_helper import db_manager
from bid_collector.db.enums import (
    BID_PHASE_SET, BID_TYPE_SET, NOTICE_NATURE_SET, CATEGORY_SET, INDUSTRY_SET,
    is_valid_bid_phase, is_valid_bid_type, is_valid_notice_nature, is_valid_category, is_valid_industry,
    BID_PHASE_VALUES, BID_TYPE_VALUES, NOTICE_NATURE_VALUES, CATEGORY_VALUES, INDUSTRY_VALUES,
)
from bid_collector.web.auth import authenticate_api_key
from loguru import logger

api_v1 = Blueprint("api_v1", __name__, url_prefix="/api/v1")


def _validate_enum_param(value, allowed_set, allowed_list, field_name):
    """校验枚举参数, 非法返回 400 响应, 合法返回 None."""
    if not value:
        return None
    if value in allowed_set:
        return None
    # 非法值 - 返回错误
    sample = ", ".join(allowed_list[:5]) + (", ..." if len(allowed_list) > 5 else "")
    return jsonify({
        "code": 400,
        "message": f"非法的 {field_name}: '{value}'. 允许值示例: {sample}"
    }), 400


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
        bid_phase = request.args.get("bid_phase", "").strip()
        bid_type = request.args.get("bid_type", "").strip()
        notice_nature = request.args.get("notice_nature", "").strip()
        industry = request.args.get("industry", "").strip()
        category = request.args.get("category", "").strip()
        bidding_method = request.args.get("bidding_method", "").strip()
        province = request.args.get("province", "").strip()
        city = request.args.get("city", "").strip()
        buyer = request.args.get("buyer", "").strip()
        publish_date_start = request.args.get("publish_date_start", "").strip()
        publish_date_end = request.args.get("publish_date_end", "").strip()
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

        # 枚举参数白名单校验 (防止非法值传入, 保护数据库)
        for err in (
            _validate_enum_param(bid_type, BID_TYPE_SET, BID_TYPE_VALUES, "bid_type"),
            _validate_enum_param(notice_nature, NOTICE_NATURE_SET, NOTICE_NATURE_VALUES, "notice_nature"),
            _validate_enum_param(industry, INDUSTRY_SET, INDUSTRY_VALUES, "industry"),
            _validate_enum_param(category, CATEGORY_SET, CATEGORY_VALUES, "category"),
        ):
            if err is not None:
                return err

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

        if notice_nature:
            conditions.append("b.notice_nature = %s")
            params.append(notice_nature)

        if industry:
            conditions.append("b.industry = %s")
            params.append(industry)

        if category:
            conditions.append("b.category = %s")
            params.append(category)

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
        # 列表: 排除 content / transaction_result / url_hash (太大, 详情接口返回)
        data_sql = f"""
            SELECT b.id, b.source, b.url, b.title, b.project_number, b.buyer,
                   b.buyer_contact, b.buyer_address, b.buyer_type,
                   b.agent, b.agent_contact, b.agent_address,
                   b.deadline, b.budget, b.max_price,
                   b.publish_date, b.bidding_method,
                   b.notice_nature, b.bid_type, b.bid_phase, b.industry, b.category, b.open_bid_time,
                   b.province, b.city, b.parent_id,
                   b.winner, b.winner_contact, b.win_amount, b.doc_get_time,
                   b.created_at, b.updated_at,
                   b.buyer_profile, b.winner_profile
            FROM bid_info b
            {where_clause}
            ORDER BY b.{sort_by} {sort_order}
            LIMIT {int(page_size)} OFFSET {int(offset)}
        """
        data_params = list(params)
        rows = db_manager.query_all(data_sql, tuple(data_params) if data_params else None)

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

        # 详情接口: 保留所有字段 (url / source / content / transaction_result 全部对外)
        # url_hash 是内部去重键, 不对外
        row.pop('url_hash', None)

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
                "SELECT id, source, url, title, project_number, buyer, buyer_contact, "
                "buyer_address, buyer_type, agent, agent_contact, agent_address, "
                "deadline, budget, max_price, publish_date, bidding_method, "
                "notice_nature, bid_type, bid_phase, industry, category, open_bid_time, "
                "province, city, winner, winner_contact, win_amount, doc_get_time, "
                "buyer_profile, winner_profile "
                "FROM bid_info WHERE id = %s",
                (row["parent_id"],),
            )
            row["parent_bid"] = _serialize_row(parent)
        else:
            children = db_manager.query_all(
                "SELECT id, source, url, title, project_number, buyer, buyer_contact, "
                "buyer_address, buyer_type, agent, agent_contact, agent_address, "
                "deadline, budget, max_price, publish_date, bidding_method, "
                "notice_nature, bid_type, bid_phase, industry, category, open_bid_time, "
                "province, city, winner, winner_contact, win_amount, doc_get_time, "
                "buyer_profile, winner_profile "
                "FROM bid_info WHERE parent_id = %s",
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
        # 搜索: 与列表保持一致, 排除 content/transaction_result/url_hash
        data_sql = f"""
            SELECT b.id, b.source, b.url, b.title, b.project_number, b.buyer,
                   b.buyer_contact, b.buyer_address, b.buyer_type,
                   b.agent, b.agent_contact, b.agent_address,
                   b.deadline, b.budget, b.max_price,
                   b.publish_date, b.bidding_method,
                   b.notice_nature, b.bid_type, b.bid_phase, b.industry, b.category, b.open_bid_time,
                   b.province, b.city, b.parent_id,
                   b.winner, b.winner_contact, b.win_amount, b.doc_get_time,
                   b.created_at, b.updated_at,
                   b.buyer_profile, b.winner_profile
            FROM bid_info b
            WHERE b.title LIKE %s OR b.buyer LIKE %s OR b.agent LIKE %s
               OR b.content LIKE %s OR b.province LIKE %s OR b.city LIKE %s
            ORDER BY b.publish_date DESC
            LIMIT {int(page_size)} OFFSET {int(offset)}
        """
        rows = db_manager.query_all(data_sql, (kw, kw, kw, kw, kw, kw))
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
            "SELECT COUNT(*) as cnt FROM bid_info WHERE DATE(created_at) = CURDATE()"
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
        # 即便 filters 接口本身不消费这些字段, 也对 query 中的
        # notice_nature / bid_type / industry / bid_phase 进行白名单校验, 防止非法值传入.
        # (兜底防护: 调用方可能误把过滤参数拼到 /filters 上)
        notice_nature_param = request.args.get("notice_nature", "").strip()
        bid_type_param = request.args.get("bid_type", "").strip()
        industry_param = request.args.get("industry", "").strip()
        category_param = request.args.get("category", "").strip()
        bid_phase_param = request.args.get("bid_phase", "").strip()
        for err in (
            _validate_enum_param(
                notice_nature_param, NOTICE_NATURE_SET, NOTICE_NATURE_VALUES, "notice_nature"
            ),
            _validate_enum_param(
                bid_type_param, BID_TYPE_SET, BID_TYPE_VALUES, "bid_type"
            ),
            _validate_enum_param(
                industry_param, INDUSTRY_SET, INDUSTRY_VALUES, "industry"
            ),
            _validate_enum_param(
                category_param, CATEGORY_SET, CATEGORY_VALUES, "category"
            ),
            _validate_enum_param(
                bid_phase_param, BID_PHASE_SET, BID_PHASE_VALUES, "bid_phase"
            ),
        ):
            if err is not None:
                return err

        sources = db_manager.query_all(
            "SELECT DISTINCT source FROM bid_info WHERE source IS NOT NULL ORDER BY source"
        )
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
        bid_types = db_manager.query_all(
            "SELECT DISTINCT bid_type FROM bid_info WHERE bid_type IS NOT NULL AND bid_type != '' ORDER BY bid_type"
        )
        categories = db_manager.query_all(
            "SELECT DISTINCT category FROM bid_info WHERE category IS NOT NULL AND category != '' ORDER BY category"
        )
        industries = db_manager.query_all(
            "SELECT DISTINCT industry FROM bid_info WHERE industry IS NOT NULL AND industry != '' ORDER BY industry"
        )
        cities = db_manager.query_all(
            "SELECT DISTINCT city FROM bid_info WHERE city IS NOT NULL AND city != '' ORDER BY city"
        )
        buyer_types = db_manager.query_all(
            "SELECT DISTINCT buyer_type FROM bid_info WHERE buyer_type IS NOT NULL AND buyer_type != '' ORDER BY buyer_type"
        )
        bid_phases = db_manager.query_all(
            "SELECT DISTINCT bid_phase FROM bid_info WHERE bid_phase IS NOT NULL AND bid_phase != '' ORDER BY bid_phase"
        )

        response = jsonify({
            "code": 0,
            "message": "success",
            "data": {
                "sources": [r["source"] for r in sources],
                "notice_natures": [r["notice_nature"] for r in notice_natures],
                "bidding_methods": [r["bidding_method"] for r in methods],
                "provinces": [r["province"] for r in provinces],
                "cities": [r["city"] for r in cities],
                "bid_types": [r["bid_type"] for r in bid_types],
                "bid_phases": [r["bid_phase"] for r in bid_phases],
                "categories": [r["category"] for r in categories],
                "industries": [r["industry"] for r in industries],
                "buyer_types": [r["buyer_type"] for r in buyer_types],
            },
        })
        for k, v in _rate_headers().items():
            response.headers[k] = v
        return response
    except Exception as e:
        logger.error(f"api_v1 get_filters错误: {e}")
        return jsonify({"code": 1, "message": str(e)}), 500
