"""Real Firebase Cloud Messaging (FCM) Web Push delivery service with TTL & invalid token cleanup."""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any

from core.auth import get_firebase_messaging
from core.db import get_db, to_object_id, utc_now
from core.errors import APIError

logger = logging.getLogger("StudyGenie.Push")

_DEFAULT_APP_URL = "https://studygenie-ai-orpin.vercel.app"
_INVALID_TOKEN_ERROR_MARKERS = (
    "unregistered",
    "not registered",
    "registration-token-not-registered",
    "invalid-registration-token",
    "invalid registration token",
    "requested entity was not found",
    "mismatched-credential",
    "senderidmismatch",
    "sender id mismatch",
)


def _get_app_origin() -> str:
    raw = os.getenv("FRONTEND_URL", "").split(",")[0].strip().rstrip("/")
    if raw.startswith(("http://", "https://")) and "localhost" not in raw:
        return raw
    return _DEFAULT_APP_URL


def is_push_configured() -> bool:
    """Return True if Firebase Admin Messaging can initialize from backend env vars."""
    return get_firebase_messaging() is not None


def mask_token(token: str) -> str:
    clean = str(token or "").strip()
    if len(clean) <= 14:
        return "***"
    return f"{clean[:8]}…{clean[-6:]}"


def _is_permanent_token_error(exc: Exception, messaging_mod: Any) -> bool:
    err_classes = tuple(
        cls
        for name in ("UnregisteredError", "SenderIdMismatchError", "InvalidArgumentError")
        if (cls := getattr(messaging_mod, name, None)) is not None
    )
    if err_classes and isinstance(exc, err_classes):
        return True
    msg = str(exc or "").lower()
    return any(marker in msg for marker in _INVALID_TOKEN_ERROR_MARKERS)


def register_device(user_oid, payload: dict[str, Any]) -> dict[str, Any]:
    """Register or refresh an FCM device token bound strictly to the authenticated user."""
    token = str(payload.get("token") or "").strip()
    if len(token) < 20 or len(token) > 4096:
        raise APIError("A valid FCM device token is required.", 400)

    platform = str(payload.get("platform") or "web").strip()[:60]
    device_label = str(payload.get("deviceLabel") or payload.get("deviceName") or "").strip()[:120]
    user_agent = str(payload.get("userAgent") or "").strip()[:300]
    tz = str(payload.get("timezone") or "Asia/Kolkata").strip()[:64] or "Asia/Kolkata"
    now = utc_now()

    db = get_db()
    # If this physical device token previously belonged to another account, rebind it
    # to the currently authenticated user to prevent cross-user notification leaks.
    db.pushsubscriptions.delete_many({"token": token, "user": {"$ne": user_oid}})

    existing = db.pushsubscriptions.find_one({"token": token, "user": user_oid})
    if existing:
        updates = {
            "platform": platform or existing.get("platform") or "web",
            "deviceLabel": device_label or existing.get("deviceLabel") or platform or "Web Browser",
            "userAgent": user_agent or existing.get("userAgent") or "",
            "timezone": tz,
            "active": True,
            "failureCount": 0,
            "lastSeenAt": now,
            "updatedAt": now,
        }
        db.pushsubscriptions.update_one({"_id": existing["_id"], "user": user_oid}, {"$set": updates})
        existing.update(updates)
        return _public_device(existing)

    doc = {
        "user": user_oid,
        "token": token,
        "platform": platform or "web",
        "deviceLabel": device_label or _infer_device_label(platform, user_agent),
        "userAgent": user_agent,
        "timezone": tz,
        "active": True,
        "failureCount": 0,
        "lastSeenAt": now,
        "lastSentAt": None,
        "createdAt": now,
        "updatedAt": now,
    }
    res = db.pushsubscriptions.insert_one(doc)
    doc["_id"] = res.inserted_id
    return _public_device(doc)


def _infer_device_label(platform: str, user_agent: str) -> str:
    ua = (user_agent or "").lower()
    if "android" in ua:
        return "Android Chrome" if "chrome" in ua else "Android Browser"
    if "iphone" in ua or "ipad" in ua:
        return "iPhone/iPad Home Screen App"
    if "windows" in ua:
        return "Windows Browser"
    if "mac os" in ua or "macintosh" in ua:
        return "Mac Browser"
    if "linux" in ua:
        return "Linux Browser"
    return platform or "Web Browser"


def _public_device(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(doc.get("_id") or ""),
        "tokenPreview": mask_token(str(doc.get("token") or "")),
        "platform": str(doc.get("platform") or "web"),
        "deviceLabel": str(doc.get("deviceLabel") or "Web Browser"),
        "timezone": str(doc.get("timezone") or "Asia/Kolkata"),
        "active": bool(doc.get("active", True)),
        "lastSeenAt": doc.get("lastSeenAt"),
        "lastSentAt": doc.get("lastSentAt"),
        "createdAt": doc.get("createdAt"),
    }


def list_devices(user_oid) -> list[dict[str, Any]]:
    rows = list(
        get_db()
        .pushsubscriptions.find({"user": user_oid, "active": True})
        .sort([("lastSeenAt", -1)])
    )
    return [_public_device(row) for row in rows]


def remove_device(user_oid, device_id: str) -> dict[str, str]:
    oid = to_object_id(device_id, "device id")
    deleted = get_db().pushsubscriptions.find_one_and_delete({"_id": oid, "user": user_oid})
    if not deleted:
        raise APIError("Registered device not found.", 404)
    return {"message": "Device removed from push notifications."}


def get_firebase_project_id() -> str:
    """Return the non-secret project_id of the initialized Firebase Admin app."""
    try:
        from core.auth import get_firebase_app

        app = get_firebase_app()
        if app is None:
            return ""
        pid = str(getattr(app, "project_id", "") or "").strip()
        if pid:
            return pid
        cred = getattr(app, "credential", None)
        return str(getattr(cred, "project_id", "") or "").strip()
    except Exception:
        return ""


def send_push_to_user(
    user_oid,
    *,
    title: str,
    body: str,
    route: str = "/notifications",
    category: str = "general",
    tag: str = "",
    notification_id: str = "",
    ttl_seconds: int = 14400,
    slogan_id: str = "",
    image: str = "",
    actions: list[dict[str, str]] | None = None,
    vibrate: list[int] | None = None,
    badge_label: str = "",
    push_style: str = "clean",
) -> dict[str, Any]:
    """Send a real FCM Web Push notification to all active devices of a user.

    ``push_style="clean"`` (default) sends a minimal, native-app-style notification
    (icon + badge + title + calm factual text, no shade hero image or CTA buttons)
    to avoid Chrome Android's on-device spam warning while keeping rich visuals inside the app.
    """
    db = get_db()
    devices = list(db.pushsubscriptions.find({"user": user_oid, "active": True}))
    if not devices:
        return {"status": "no_devices", "sent": 0, "failed": 0, "invalidRemoved": 0, "lastError": ""}

    messaging = get_firebase_messaging()
    if messaging is None:
        return {
            "status": "unconfigured",
            "sent": 0,
            "failed": 0,
            "invalidRemoved": 0,
            "lastError": "FIREBASE_SERVICE_ACCOUNT_JSON is missing or invalid on the backend.",
        }

    is_rich = str(push_style or "clean").strip().lower() == "rich"
    origin = _get_app_origin()
    clean_route = route if route.startswith("/") else f"/{route or 'notifications'}"
    click_url = f"{origin}{clean_route}"
    safe_tag = tag or f"studygenie-{category}"
    clamped_ttl = max(300, min(86400 * 7, int(ttl_seconds or 14400)))

    raw_image = str(image or "").strip()
    if raw_image.startswith("/"):
        full_image_url = f"{origin}{raw_image}"
    elif raw_image.startswith(("http://", "https://")) and "localhost" not in raw_image:
        full_image_url = raw_image
    else:
        full_image_url = ""

    clean_actions: list[dict[str, str]] = []
    action_routes: dict[str, str] = {}
    for act in (actions or [])[:2]:
        if not isinstance(act, dict):
            continue
        act_id = str(act.get("action") or "").strip()[:32]
        act_title = str(act.get("title") or "").strip()[:40]
        act_route = str(act.get("route") or clean_route).strip()
        if not act_route.startswith("/"):
            act_route = f"/{act_route}"
        if act_id and act_title:
            clean_actions.append({"action": act_id, "title": act_title, "route": act_route})
            action_routes[act_id] = act_route

    vibrate_pattern = (
        [max(20, min(500, int(v))) for v in vibrate[:6]]
        if isinstance(vibrate, list) and vibrate
        else [120, 60, 120]
    )

    is_immediate_material = str(category or "").lower() in {
        "pdf", "notes", "qa", "quiz_pdf", "10_mark", "quiz", "flashcards", "material_ready",
    }
    webpush_urgency = "high" if is_immediate_material else "normal"

    data_payload = {
        "title": str(title)[:160],
        "body": str(body)[:500],
        "route": clean_route,
        "clickUrl": click_url,
        "category": str(category),
        "tag": safe_tag,
        "notificationId": str(notification_id or ""),
        "sloganId": str(slogan_id or ""),
        "sentAt": utc_now().isoformat(),
        "badgeLabel": str(badge_label or "")[:80],
        "pushStyle": "rich" if is_rich else "clean",
    }
    if full_image_url:
        data_payload["image"] = full_image_url
    if clean_actions:
        data_payload["actions"] = json.dumps(
            [{"action": a["action"], "title": a["title"]} for a in clean_actions]
        )
        data_payload["actionRoutes"] = json.dumps(action_routes)
    if is_rich:
        data_payload["vibrate"] = json.dumps(vibrate_pattern)

    webpush_action_cls = getattr(messaging, "WebpushNotificationAction", None)
    webpush_actions = (
        [
            webpush_action_cls(action=a["action"], title=a["title"])
            for a in clean_actions
        ]
        if (is_rich and clean_actions and webpush_action_cls is not None)
        else None
    )

    sent = 0
    failed = 0
    invalid_removed = 0
    last_error = ""
    now = utc_now()

    for device in devices:
        token = str(device.get("token") or "").strip()
        if not token:
            continue
        try:
            notif_kwargs: dict[str, Any] = {
                "title": str(title)[:160],
                "body": str(body)[:500],
                "icon": f"{origin}/icon-192x192.png",
                "badge": f"{origin}/favicon-96x96.png",
                "tag": safe_tag,
                "renotify": False,
                "require_interaction": False,
            }
            if is_rich:
                notif_kwargs["vibrate"] = vibrate_pattern
                if full_image_url:
                    notif_kwargs["image"] = full_image_url
                if webpush_actions:
                    notif_kwargs["actions"] = webpush_actions

            msg = messaging.Message(
                token=token,
                data=data_payload,
                webpush=messaging.WebpushConfig(
                    headers={
                        "TTL": str(clamped_ttl),
                        "Urgency": webpush_urgency,
                    },
                    notification=messaging.WebpushNotification(**notif_kwargs),
                    fcm_options=messaging.WebpushFCMOptions(link=click_url),
                ),
            )
            messaging.send(msg)
            sent += 1
            db.pushsubscriptions.update_one(
                {"_id": device["_id"]},
                {"$set": {"lastSentAt": now, "failureCount": 0, "updatedAt": now}},
            )
        except Exception as exc:
            last_error = str(exc)[:240]
            if _is_permanent_token_error(exc, messaging):
                db.pushsubscriptions.delete_one({"_id": device["_id"]})
                invalid_removed += 1
                logger.info("Removed invalid FCM token %s for user %s: %s", mask_token(token), user_oid, exc)
            else:
                failed += 1
                next_failures = int(device.get("failureCount") or 0) + 1
                updates: dict[str, Any] = {"failureCount": next_failures, "updatedAt": now}
                if next_failures >= 5:
                    updates["active"] = False
                db.pushsubscriptions.update_one({"_id": device["_id"]}, {"$set": updates})
                logger.warning("FCM send failed for device %s: %s", mask_token(token), exc)

    if sent > 0 and failed == 0:
        status = "sent"
    elif sent > 0 and failed > 0:
        status = "partial"
    else:
        status = "failed"

    return {
        "status": status,
        "sent": sent,
        "failed": failed,
        "invalidRemoved": invalid_removed,
        "lastError": "" if status == "sent" else last_error,
    }
