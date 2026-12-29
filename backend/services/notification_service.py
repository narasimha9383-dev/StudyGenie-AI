"""Persistent in-app notifications: material-ready alerts and daily IST focus reminders (6 AM, 12 AM, 6 PM)."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from pymongo import ReturnDocument

from core.db import get_db, to_object_id, utc_now
from core.errors import APIError

logger = logging.getLogger("StudyGenie.Notifications")

IST = timezone(timedelta(hours=5, minutes=30))

# Daily reminder schedule in IST (24-hour clock):
# 0 -> 12:00 AM (Midnight), 6 -> 6:00 AM, 18 -> 6:00 PM
DAILY_REMINDER_SLOTS: tuple[dict[str, Any], ...] = (
    {
        "hour": 0,
        "code": "00",
        "label": "12:00 AM",
        "title": "Midnight Focus Reminder",
        "message": "Focus on study: Wrap up today's key concepts, review your flashcards, and set tomorrow's top goal.",
        "route": "/planner",
    },
    {
        "hour": 6,
        "code": "06",
        "label": "6:00 AM",
        "title": "Morning Focus Reminder",
        "message": "Good morning! Focus on study now — start with your hardest topic while your mind is fresh.",
        "route": "/planner",
    },
    {
        "hour": 18,
        "code": "18",
        "label": "6:00 PM",
        "title": "Evening Focus Reminder",
        "message": "Evening check-in! Focus on study — revise your notes, practice a quick quiz, and protect your streak.",
        "route": "/quiz",
    },
)

DEFAULT_PREFERENCES = {
    "dailyReminders": True,
    "materialReady": True,
    "emailReminders": False,
}


def get_user_preferences(user_doc: dict[str, Any] | None) -> dict[str, bool]:
    raw = (user_doc or {}).get("notificationPreferences") or {}
    return {
        "dailyReminders": raw.get("dailyReminders", True) is not False,
        "materialReady": raw.get("materialReady", True) is not False,
        "emailReminders": raw.get("emailReminders", False) is True,
    }


def _ist_now(now: datetime | None = None) -> datetime:
    base = now or utc_now()
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    return base.astimezone(IST)


def create_notification(
    user_oid,
    *,
    notif_type: str,
    title: str,
    message: str,
    route: str = "",
    slot_key: str = "",
    created_at: datetime | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Persist a notification, deduplicating by (user, slotKey) when slot_key is provided."""
    try:
        db = get_db()
        if slot_key:
            existing = db.notifications.find_one({"user": user_oid, "slotKey": slot_key})
            if existing:
                return existing

        now = created_at or utc_now()
        doc: dict[str, Any] = {
            "user": user_oid,
            "type": str(notif_type or "info"),
            "title": str(title or "StudyGenie Notification").strip()[:160],
            "message": str(message or "").strip()[:500],
            "route": str(route or "").strip(),
            "isRead": False,
            "readAt": None,
            "slotKey": str(slot_key or ""),
            "metadata": metadata if isinstance(metadata, dict) else {},
            "createdAt": now,
        }
        res = db.notifications.insert_one(doc)
        doc["_id"] = res.inserted_id
        return doc
    except Exception as exc:
        logger.warning("Failed to create notification for user %s: %s", user_oid, exc)
        return None


def notify_material_prepared(
    user_oid,
    *,
    kind: str,
    item_title: str,
    route: str = "/notes",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Notify a user when uploaded/generated study material finishes preparing."""
    try:
        user = get_db().users.find_one({"_id": user_oid}, {"notificationPreferences": 1}) or {}
        prefs = get_user_preferences(user)
        if not prefs["materialReady"]:
            return None

        clean_title = str(item_title or "Your study material").strip()
        kind_labels = {
            "pdf": ("PDF Ready to Study", f'"{clean_title}" has been processed and is ready for notes, quizzes, flashcards, and AI Tutor.'),
            "notes": ("Study Notes Prepared", f'Your detailed study notes for "{clean_title}" are ready to view and download.'),
            "qa": ("Q&A Material Prepared", f'Your descriptive Q&A material for "{clean_title}" is ready to view and download.'),
            "quiz_pdf": ("Quiz PDF Prepared", f'Your quiz PDF for "{clean_title}" is ready to download and practice.'),
            "10_mark": ("10-Mark Answer Prepared", f'Your exam answer PDF for "{clean_title}" is ready to download.'),
            "quiz": ("Interactive Quiz Ready", f'Your quiz for "{clean_title}" is prepared and waiting for you.'),
            "flashcards": ("Flashcards Ready", f'Your flashcards for "{clean_title}" are prepared and ready for active recall.'),
        }
        heading, msg = kind_labels.get(
            kind,
            ("Material Prepared", f'"{clean_title}" is prepared and ready in your StudyGenie workspace.'),
        )
        return create_notification(
            user_oid,
            notif_type="material_ready",
            title=heading,
            message=msg,
            route=route,
            metadata={"kind": kind, "itemTitle": clean_title, **(metadata or {})},
        )
    except Exception as exc:
        logger.warning("notify_material_prepared failed for %s: %s", user_oid, exc)
        return None


def ensure_due_study_reminders(user_oid, *, now: datetime | None = None) -> int:
    """Create any due today (IST) 12:00 AM, 6:00 AM, and 6:00 PM Focus on Study reminders once per slot."""
    try:
        db = get_db()
        user = db.users.find_one({"_id": user_oid}, {"notificationPreferences": 1, "name": 1}) or {}
        prefs = get_user_preferences(user)
        if not prefs["dailyReminders"]:
            return 0

        local_now = _ist_now(now)
        date_str = local_now.strftime("%Y-%m-%d")
        created_count = 0

        for slot in DAILY_REMINDER_SLOTS:
            if local_now.hour < slot["hour"]:
                continue
            slot_key = f"{date_str}:{slot['code']}"
            existing = db.notifications.find_one({"user": user_oid, "slotKey": slot_key}, {"_id": 1})
            if existing:
                continue
            slot_local_dt = local_now.replace(hour=slot["hour"], minute=0, second=0, microsecond=0)
            slot_utc_dt = slot_local_dt.astimezone(timezone.utc)
            doc = create_notification(
                user_oid,
                notif_type="focus_reminder",
                title=f"{slot['title']} ({slot['label']} IST)",
                message=slot["message"],
                route=slot["route"],
                slot_key=slot_key,
                created_at=slot_utc_dt,
                metadata={"slot": slot["label"], "timezone": "IST"},
            )
            if doc:
                created_count += 1
        return created_count
    except Exception as exc:
        logger.warning("ensure_due_study_reminders failed for %s: %s", user_oid, exc)
        return 0


def dispatch_due_study_reminders_all_users(*, now: datetime | None = None) -> dict[str, int]:
    """Batch-dispatch due daily IST reminders to all users (safe to invoke from cron)."""
    users = list(get_db().users.find({}, {"_id": 1}))
    total_created = 0
    for user in users:
        total_created += ensure_due_study_reminders(user["_id"], now=now)
    return {"usersChecked": len(users), "remindersCreated": total_created}


def list_notifications(
    user_oid,
    *,
    unread_only: bool = False,
    notif_type: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    ensure_due_study_reminders(user_oid)
    db = get_db()
    query: dict[str, Any] = {"user": user_oid}
    if unread_only:
        query["isRead"] = False
    if notif_type and notif_type in {"material_ready", "focus_reminder"}:
        query["type"] = notif_type

    capped_limit = max(1, min(100, int(limit or 50)))
    items = list(db.notifications.find(query).sort([("createdAt", -1)]).limit(capped_limit))
    unread_count = db.notifications.count_documents({"user": user_oid, "isRead": False})
    user = db.users.find_one({"_id": user_oid}, {"notificationPreferences": 1}) or {}
    return {
        "notifications": items,
        "unreadCount": unread_count,
        "preferences": get_user_preferences(user),
        "schedule": [
            {"label": slot["label"], "hour": slot["hour"], "title": slot["title"], "timezone": "IST"}
            for slot in DAILY_REMINDER_SLOTS
        ],
    }


def get_unread_count(user_oid) -> dict[str, Any]:
    ensure_due_study_reminders(user_oid)
    db = get_db()
    unread_count = db.notifications.count_documents({"user": user_oid, "isRead": False})
    latest_rows = list(db.notifications.find({"user": user_oid, "isRead": False}).sort([("createdAt", -1)]).limit(1))
    return {"unreadCount": unread_count, "latestUnread": latest_rows[0] if latest_rows else None}


def mark_read(user_oid, notif_id: str) -> dict[str, Any]:
    oid = to_object_id(notif_id, "notification id")
    updated = get_db().notifications.find_one_and_update(
        {"_id": oid, "user": user_oid},
        {"$set": {"isRead": True, "readAt": utc_now()}},
        return_document=ReturnDocument.AFTER,
    )
    if not updated:
        raise APIError("Notification not found.", 404)
    return updated


def mark_all_read(user_oid) -> dict[str, int]:
    res = get_db().notifications.update_many(
        {"user": user_oid, "isRead": False},
        {"$set": {"isRead": True, "readAt": utc_now()}},
    )
    return {"markedRead": int(getattr(res, "modified_count", 0) or 0)}


def delete_notification(user_oid, notif_id: str) -> dict[str, str]:
    oid = to_object_id(notif_id, "notification id")
    deleted = get_db().notifications.find_one_and_delete({"_id": oid, "user": user_oid})
    if not deleted:
        raise APIError("Notification not found.", 404)
    return {"message": "Notification deleted."}


def update_preferences(user_oid, payload: dict[str, Any]) -> dict[str, bool]:
    db = get_db()
    existing = db.users.find_one({"_id": user_oid}, {"notificationPreferences": 1}) or {}
    current = get_user_preferences(existing)
    next_prefs = {
        "dailyReminders": bool(payload["dailyReminders"]) if "dailyReminders" in payload else current["dailyReminders"],
        "materialReady": bool(payload["materialReady"]) if "materialReady" in payload else current["materialReady"],
        "emailReminders": bool(payload["emailReminders"]) if "emailReminders" in payload else current["emailReminders"],
    }
    db.users.update_one(
        {"_id": user_oid},
        {"$set": {"notificationPreferences": next_prefs, "updatedAt": utc_now()}},
    )
    return next_prefs


def send_test_focus_reminder(user_oid) -> dict[str, Any] | None:
    return create_notification(
        user_oid,
        notif_type="focus_reminder",
        title="Focus on Study (Test Reminder)",
        message="This is how your daily 6:00 AM, 12:00 AM, and 6:00 PM IST focus reminders appear. Stay consistent!",
        route="/planner",
        metadata={"test": True, "timezone": "IST"},
    )
