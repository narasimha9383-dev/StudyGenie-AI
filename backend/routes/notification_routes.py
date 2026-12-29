"""Notifications & real-time FCM push API routes (/api/notifications)."""

from __future__ import annotations

import os
import secrets

from flask import Blueprint, g, jsonify, request

from core.auth import is_admin_user, require_auth
from core.db import serialize_doc
from services import notification_service, push_service

notification_bp = Blueprint("notifications", __name__, url_prefix="/api/notifications")


@notification_bp.get("/")
@notification_bp.get("")
@require_auth
def list_notifications():
    unread_only = str(request.args.get("unread") or "").lower() in {"1", "true", "yes"}
    notif_type = str(request.args.get("type") or "").strip() or None
    try:
        limit = int(request.args.get("limit") or 50)
    except (TypeError, ValueError):
        limit = 50
    result = notification_service.list_notifications(
        g.user_oid,
        unread_only=unread_only,
        notif_type=notif_type,
        limit=limit,
    )
    return jsonify({"success": True, **serialize_doc(result)}), 200


@notification_bp.get("/unread-count")
@require_auth
def unread_count():
    result = notification_service.get_unread_count(g.user_oid)
    return jsonify({"success": True, **serialize_doc(result)}), 200


@notification_bp.get("/status")
@require_auth
def push_status():
    result = notification_service.get_push_status(g.user_oid, is_admin=is_admin_user(g.user))
    return jsonify({"success": True, **serialize_doc(result)}), 200


@notification_bp.put("/read-all")
@require_auth
def mark_all_read():
    result = notification_service.mark_all_read(g.user_oid)
    return jsonify({"success": True, **result}), 200


@notification_bp.put("/<notif_id>/read")
@require_auth
def mark_read(notif_id: str):
    notif = notification_service.mark_read(g.user_oid, notif_id)
    return jsonify({"success": True, "notification": serialize_doc(notif)}), 200


@notification_bp.delete("/<notif_id>")
@require_auth
def delete_notification(notif_id: str):
    result = notification_service.delete_notification(g.user_oid, notif_id)
    return jsonify({"success": True, **result}), 200


@notification_bp.put("/preferences")
@require_auth
def update_preferences():
    body = request.get_json(silent=True) or {}
    prefs = notification_service.update_preferences(g.user_oid, body)
    return jsonify({"success": True, "preferences": prefs}), 200


@notification_bp.post("/devices/register")
@require_auth
def register_device():
    body = request.get_json(silent=True) or {}
    device = push_service.register_device(g.user_oid, body)
    return jsonify({"success": True, "device": serialize_doc(device)}), 201


@notification_bp.get("/devices")
@require_auth
def list_devices():
    devices = push_service.list_devices(g.user_oid)
    return jsonify({"success": True, "devices": serialize_doc(devices)}), 200


@notification_bp.delete("/devices/<device_id>")
@require_auth
def remove_device(device_id: str):
    result = push_service.remove_device(g.user_oid, device_id)
    return jsonify({"success": True, **result}), 200


@notification_bp.post("/test-reminder")
@notification_bp.post("/test-push")
@require_auth
def test_reminder():
    body = request.get_json(silent=True) or {}
    category = str(body.get("category") or "evening").strip().lower() or "evening"
    notif = notification_service.send_test_focus_reminder(g.user_oid, category=category)
    return jsonify({"success": True, "notification": serialize_doc(notif)}), 201


@notification_bp.route("/cron/study-reminders", methods=["GET", "POST"])
def cron_study_reminders():
    """Protected scheduled endpoint for external cron / GitHub Actions / backend worker."""
    expected = os.getenv("CRON_SECRET", "").strip()
    if expected:
        auth_header = str(request.headers.get("Authorization") or "")
        provided = auth_header.removeprefix("Bearer ").strip() if auth_header.startswith("Bearer ") else ""
        if not provided or not secrets.compare_digest(provided, expected):
            return jsonify({"success": False, "message": "Unauthorized"}), 401
    elif os.getenv("VERCEL") or os.getenv("FLASK_ENV") == "production":
        return jsonify({"success": False, "message": "CRON_SECRET is not configured."}), 403
    result = notification_service.dispatch_due_study_reminders_all_users(source="cron")
    return jsonify({"success": True, **result}), 200
