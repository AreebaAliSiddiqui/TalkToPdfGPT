"""Usage metering and analytics dashboard API (#39 non-billing scope)."""

from flask import Blueprint, jsonify, request

from auth import current_owner_id, is_auth_enabled
from db.database import get_usage_analytics, is_db_configured

analytics_bp = Blueprint("analytics", __name__)


@analytics_bp.route("/analytics", methods=["GET"])
def usage_analytics():
    if not is_db_configured():
        return jsonify({"error": "DATABASE_URL is required for usage analytics."}), 503
    raw_days = request.args.get("days", "30")
    try:
        days = max(1, min(90, int(raw_days)))
    except (TypeError, ValueError):
        days = 30
    owner_id = current_owner_id() if is_auth_enabled() else None
    return jsonify(get_usage_analytics(owner_id=owner_id, days=days))
