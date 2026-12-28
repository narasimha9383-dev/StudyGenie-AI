"""Admin routes (/api/admin/email) for monitoring and managing email providers."""

from __future__ import annotations

from flask import Blueprint, g, jsonify, request

from core.auth import require_admin
from core.errors import APIError
from services.email_service import get_email_service, is_valid_email

admin_email_bp = Blueprint("admin_email", __name__, url_prefix="/api/admin/email")


@admin_email_bp.get("/providers")
@require_admin
def list_providers():
    return jsonify({"success": True, **get_email_service().list_providers()}), 200


@admin_email_bp.patch("/providers/<provider_key>")
@require_admin
def update_provider(provider_key: str):
    body = request.get_json(silent=True) or {}
    enabled = body.get("enabled") if "enabled" in body else None
    priority = body.get("priority") if "priority" in body else None
    daily_limit = body.get("dailyLimit") if "dailyLimit" in body else None

    if enabled is not None and not isinstance(enabled, bool):
        raise APIError("Field 'enabled' must be a boolean.", 400)
    if priority is not None:
        try:
            priority = int(priority)
        except (TypeError, ValueError) as exc:
            raise APIError("Field 'priority' must be an integer.", 400) from exc
    if daily_limit is not None:
        try:
            daily_limit = int(daily_limit)
        except (TypeError, ValueError) as exc:
            raise APIError("Field 'dailyLimit' must be an integer.", 400) from exc

    data = get_email_service().update_provider(
        provider_key,
        enabled=enabled,
        priority=priority,
        daily_limit=daily_limit,
    )
    return jsonify({"success": True, "message": "Provider settings updated.", **data}), 200


@admin_email_bp.post("/providers/reorder")
@require_admin
def reorder_providers():
    body = request.get_json(silent=True) or {}
    order = body.get("order")
    if not isinstance(order, list) or not order:
        raise APIError("Provide a non-empty list of provider keys in 'order'.", 400)
    data = get_email_service().reorder_providers([str(item) for item in order])
    return jsonify({"success": True, "message": "Provider priority order updated.", **data}), 200


@admin_email_bp.post("/test")
@require_admin
def send_test_email():
    body = request.get_json(silent=True) or {}
    to_email = str(body.get("toEmail") or g.user.get("email") or "").strip().lower()
    target_provider = str(body.get("providerKey") or "").strip().lower() or None

    if not is_valid_email(to_email):
        raise APIError("Enter a valid recipient email address for the test.", 400)

    result = get_email_service().send_test_email(
        to_email=to_email,
        requested_by=str(g.user.get("name") or g.user.get("email") or "Administrator"),
        target_provider=target_provider,
    )
    payload = {
        "success": result.ok,
        "status": result.status,
        "providerUsed": result.provider_used,
        "requestId": result.request_id,
        "durationMs": result.duration_ms,
        "attempts": result.attempts,
        "message": (
            f"Test email sent successfully via {result.provider_used}."
            if result.ok
            else result.error_message
        ),
    }
    return jsonify(payload), (200 if result.ok else 503)


@admin_email_bp.get("/logs")
@require_admin
def list_logs():
    limit = request.args.get("limit", "50")
    status = request.args.get("status", "")
    provider = request.args.get("provider", "")
    try:
        parsed_limit = int(limit)
    except ValueError:
        parsed_limit = 50
    logs = get_email_service().list_logs(limit=parsed_limit, status=status, provider=provider)
    return jsonify({"success": True, "logs": logs}), 200


@admin_email_bp.get("/usage")
@require_admin
def daily_usage():
    days = request.args.get("days", "7")
    try:
        parsed_days = int(days)
    except ValueError:
        parsed_days = 7
    return jsonify({"success": True, **get_email_service().get_daily_usage(days=parsed_days)}), 200
