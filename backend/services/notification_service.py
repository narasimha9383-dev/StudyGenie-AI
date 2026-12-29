"""Persistent notifications & real-time FCM push orchestration.

Daily schedule (in each user's local timezone, default Asia/Kolkata / IST):
  - 06:00 AM ("06" / "morning")      — Morning motivation
  - 12:00 PM ("12" / "afternoon")    — Afternoon motivation
  - 03:00 PM ("15" / "productivity") — Afternoon productivity
  - 06:00 PM ("18" / "evening")      — Evening study & revision

Uses:
  - ``services.slogan_engine`` (128 unique slogans with anti-repetition tracking)
  - ``services.push_service`` (Firebase Cloud Messaging Web Push with TTL & invalid token cleanup)
  - ``pushjobexecutions`` collection for restart-safe job monitoring & duplicate prevention
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pymongo import ReturnDocument

from core.db import get_db, to_object_id, utc_now
from core.errors import APIError
from services import push_service, push_templates, slogan_engine

logger = logging.getLogger("StudyGenie.Notifications")

DEFAULT_TIMEZONE = "Asia/Kolkata"
IST = timezone(timedelta(hours=5, minutes=30))

DAILY_REMINDER_SLOTS: tuple[dict[str, Any], ...] = (
    {
        "hour": 6,
        "code": "06",
        "category": "morning",
        "label": "6:00 AM",
        "description": "Morning motivation",
        "route": "/planner",
    },
    {
        "hour": 12,
        "code": "12",
        "category": "afternoon",
        "label": "12:00 PM",
        "description": "Afternoon motivation",
        "route": "/planner",
    },
    {
        "hour": 15,
        "code": "15",
        "category": "productivity",
        "label": "3:00 PM",
        "description": "Afternoon productivity",
        "route": "/flashcards",
    },
    {
        "hour": 18,
        "code": "18",
        "category": "evening",
        "label": "6:00 PM",
        "description": "Evening study & revision",
        "route": "/quiz",
    },
)

COMMON_TIMEZONES: tuple[str, ...] = (
    "Asia/Kolkata",
    "Asia/Dubai",
    "Asia/Singapore",
    "Europe/London",
    "Europe/Berlin",
    "America/New_York",
    "America/Chicago",
    "America/Los_Angeles",
    "Australia/Sydney",
    "UTC",
)

DEFAULT_SLOTS_ENABLED = {"06": True, "12": True, "15": True, "18": True}


def _safe_zoneinfo(tz_name: str | None):
    candidate = str(tz_name or DEFAULT_TIMEZONE).strip() or DEFAULT_TIMEZONE
    try:
        return ZoneInfo(candidate), candidate
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        if candidate == "Asia/Kolkata":
            return IST, "Asia/Kolkata"
        try:
            return ZoneInfo(DEFAULT_TIMEZONE), DEFAULT_TIMEZONE
        except Exception:
            return IST, DEFAULT_TIMEZONE


def _local_now(tz_name: str, now: datetime | None = None) -> tuple[datetime, str]:
    base = now or utc_now()
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    tz, normalized = _safe_zoneinfo(tz_name)
    return base.astimezone(tz), normalized


def get_user_preferences(user_doc: dict[str, Any] | None) -> dict[str, Any]:
    raw = (user_doc or {}).get("notificationPreferences") or {}
    raw_slots = raw.get("slots") if isinstance(raw.get("slots"), dict) else {}
    slots = {code: (raw_slots.get(code, True) is not False) for code in DEFAULT_SLOTS_ENABLED}
    _, norm_tz = _safe_zoneinfo(raw.get("timezone"))
    raw_style = str(raw.get("pushStyle") or "clean").strip().lower()
    push_style = raw_style if raw_style in {"clean", "rich"} else "clean"
    return {
        "dailyReminders": raw.get("dailyReminders", True) is not False,
        "materialReady": raw.get("materialReady", True) is not False,
        "emailReminders": raw.get("emailReminders", False) is True,
        "pushStyle": push_style,
        "timezone": norm_tz,
        "slots": slots,
    }


def create_notification(
    user_oid,
    *,
    notif_type: str,
    title: str,
    message: str,
    category: str = "general",
    route: str = "",
    slot_key: str = "",
    slogan_id: str = "",
    scheduled_time: datetime | None = None,
    user_timezone: str = DEFAULT_TIMEZONE,
    created_at: datetime | None = None,
    send_push: bool = True,
    ttl_seconds: int = 14400,
    metadata: dict[str, Any] | None = None,
    image: str = "",
    actions: list[dict[str, str]] | None = None,
    vibrate: list[int] | None = None,
    badge_label: str = "",
    accent: str = "",
    personalize: bool = True,
) -> tuple[dict[str, Any] | None, bool]:
    """Persist a notification (deduplicated by slot_key) and optionally fire FCM push.

    Returns ``(notification_doc, created_new)``.
    """
    try:
        db = get_db()
        if slot_key:
            existing = db.notifications.find_one({"user": user_oid, "slotKey": slot_key})
            if existing:
                return existing, False

        tpl = push_templates.decorate_notification(
            user_oid,
            category=category,
            title=title,
            message=message,
            route=route,
            personalize=personalize,
        )
        final_title = tpl["title"]
        final_message = tpl["message"]
        final_route = str(route or tpl["route"] or "").strip()
        final_image = str(image or tpl["image"] or "").strip()
        final_actions = actions if actions is not None else tpl["actions"]
        final_vibrate = vibrate if vibrate is not None else tpl["vibrate"]
        final_badge_label = str(badge_label or tpl["badgeLabel"] or "").strip()
        final_accent = str(accent or tpl["accent"] or "#39ff14").strip()
        meta = metadata if isinstance(metadata, dict) else {}

        now = created_at or utc_now()
        doc: dict[str, Any] = {
            "user": user_oid,
            "type": str(notif_type or "info"),
            "category": str(category or "general"),
            "title": str(final_title or "StudyGenie Notification").strip()[:160],
            "message": str(final_message or "").strip()[:500],
            "route": final_route,
            "image": final_image,
            "actions": final_actions,
            "badgeLabel": final_badge_label,
            "accent": final_accent,
            "vibrate": final_vibrate,
            "isRead": False,
            "readAt": None,
            "slotKey": str(slot_key or ""),
            "sloganId": str(slogan_id or ""),
            "scheduledTime": scheduled_time or now,
            "timezone": str(user_timezone or DEFAULT_TIMEZONE),
            "deliveryStatus": "in_app_only",
            "pushStats": {"sent": 0, "failed": 0, "invalidRemoved": 0},
            "metadata": meta,
            "createdAt": now,
        }
        res = db.notifications.insert_one(doc)
        doc["_id"] = res.inserted_id

        if send_push:
            user_row = db.users.find_one({"_id": user_oid}, {"notificationPreferences": 1}) or {}
            prefs = get_user_preferences(user_row)
            push_style = prefs["pushStyle"]

            unique_tag = f"sg-{slot_key}" if slot_key else f"sg-{doc['_id']}"
            if push_style == "clean":
                clean_os = push_templates.build_clean_os_payload(
                    user_oid,
                    notif_type=str(notif_type or "info"),
                    category=str(category or "general"),
                    item_title=str(meta.get("itemTitle") or ""),
                    slot_label=str(meta.get("slot") or ""),
                    is_test=bool(meta.get("test")),
                    tag=unique_tag,
                )
                os_title = clean_os["title"]
                os_body = clean_os["body"]
                os_tag = clean_os["tag"]
            else:
                os_title = doc["title"]
                os_body = doc["message"]
                os_tag = unique_tag

            push_res = push_service.send_push_to_user(
                user_oid,
                title=os_title,
                body=os_body,
                route=doc["route"] or "/notifications",
                category=doc["category"],
                tag=os_tag,
                notification_id=str(doc["_id"]),
                ttl_seconds=ttl_seconds,
                slogan_id=slogan_id,
                image=final_image,
                actions=final_actions,
                vibrate=final_vibrate,
                badge_label=final_badge_label,
                push_style=push_style,
            )
            delivery_status = push_res.get("status") or "in_app_only"
            doc["deliveryStatus"] = delivery_status
            doc["pushStyle"] = push_style
            doc["pushStats"] = {
                "sent": int(push_res.get("sent") or 0),
                "failed": int(push_res.get("failed") or 0),
                "invalidRemoved": int(push_res.get("invalidRemoved") or 0),
                "lastError": str(push_res.get("lastError") or ""),
            }
            db.notifications.update_one(
                {"_id": doc["_id"]},
                {"$set": {"deliveryStatus": delivery_status, "pushStyle": push_style, "pushStats": doc["pushStats"]}},
            )

        return doc, True
    except Exception as exc:
        logger.warning("Failed to create notification for user %s: %s", user_oid, exc)
        return None, False


def notify_material_prepared(
    user_oid,
    *,
    kind: str,
    item_title: str,
    route: str = "/notes",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Send immediate in-app + FCM push notification ONLY after material succeeds."""
    try:
        user = get_db().users.find_one({"_id": user_oid}, {"notificationPreferences": 1}) or {}
        prefs = get_user_preferences(user)
        if not prefs["materialReady"]:
            return None

        clean_title = str(item_title or "Your study material").strip()
        kind_labels = {
            "pdf": (
                "Your PDF is ready! 🎉",
                f'Buddy, "{clean_title}" is processed and waiting! Open it for notes, quizzes, flashcards & AI Tutor.',
            ),
            "notes": (
                "Your study notes are ready! 📚",
                f'Buddy, detailed notes for "{clean_title}" are prepared. Come and start learning!',
            ),
            "qa": (
                "Your Q&A material is ready! ✨",
                f'Buddy, descriptive Q&A for "{clean_title}" is waiting. Come revise now!',
            ),
            "quiz_pdf": (
                "Your Quiz PDF is ready! 🎓",
                f'Buddy, your quiz PDF for "{clean_title}" is ready to download and practice!',
            ),
            "10_mark": (
                "Your 10-Mark Answer is ready! 📝",
                f'Buddy, your exam answer PDF for "{clean_title}" is ready to review!',
            ),
            "quiz": (
                "Your interactive quiz is ready! 🏆",
                f'Buddy, the quiz for "{clean_title}" is prepared. Test yourself right now!',
            ),
            "flashcards": (
                "Your flashcards are ready! ⚡",
                f'Buddy, flashcards for "{clean_title}" are ready for quick active recall!',
            ),
        }
        heading, msg = kind_labels.get(
            kind,
            ("Your study material is ready! 🎉", f'Buddy, "{clean_title}" is waiting. Come and start learning!'),
        )
        doc, _created = create_notification(
            user_oid,
            notif_type="material_ready",
            category=kind,
            title=heading,
            message=msg,
            route=route,
            user_timezone=prefs["timezone"],
            send_push=True,
            ttl_seconds=86400,  # Keep material-ready alerts for 24h if offline
            metadata={"kind": kind, "itemTitle": clean_title, **(metadata or {})},
        )
        return doc
    except Exception as exc:
        logger.warning("notify_material_prepared failed for %s: %s", user_oid, exc)
        return None


def ensure_due_study_reminders(
    user_oid,
    *,
    now: datetime | None = None,
    send_push: bool = False,
) -> dict[str, int]:
    """Create any due today (user local TZ) 6 AM, 12 PM, 3 PM, 6 PM reminders once per slot.

    When called from UI page loads, ``send_push=False`` avoids popping an OS push
    while the student is already looking inside the app. When called from the
    background scheduler / cron, ``send_push=True`` sends real FCM device pushes!
    """
    stats = {"created": 0, "pushSent": 0, "pushFailed": 0, "invalidRemoved": 0}
    try:
        db = get_db()
        user = db.users.find_one({"_id": user_oid}, {"notificationPreferences": 1, "name": 1}) or {}
        prefs = get_user_preferences(user)
        if not prefs["dailyReminders"]:
            return stats

        local_now, norm_tz = _local_now(prefs["timezone"], now)
        date_str = local_now.strftime("%Y-%m-%d")

        for slot in DAILY_REMINDER_SLOTS:
            code = slot["code"]
            if not prefs["slots"].get(code, True):
                continue
            if local_now.hour < slot["hour"]:
                continue

            slot_key = f"{date_str}:{code}:{norm_tz}"
            # Backward-safe check for legacy keys without timezone suffix
            legacy_key = f"{date_str}:{code}"
            existing = db.notifications.find_one(
                {"user": user_oid, "slotKey": {"$in": [slot_key, legacy_key]}},
                {"_id": 1},
            )
            if existing:
                continue

            slogan = slogan_engine.pick_slogan(user_oid, slot["category"])
            slot_local_dt = local_now.replace(hour=slot["hour"], minute=0, second=0, microsecond=0)
            slot_utc_dt = slot_local_dt.astimezone(timezone.utc)

            # Avoid spamming old pushes if the user is just opening the app hours late;
            # cron triggers push strictly within the active slot hour (+2h grace via TTL).
            should_push = send_push and (local_now - slot_local_dt) <= timedelta(hours=2)

            doc, created_new = create_notification(
                user_oid,
                notif_type="focus_reminder",
                category=slot["category"],
                title=slogan["title"],
                message=slogan["message"],
                route=slot["route"],
                slot_key=slot_key,
                slogan_id=slogan["id"],
                scheduled_time=slot_utc_dt,
                user_timezone=norm_tz,
                created_at=slot_utc_dt if not should_push else utc_now(),
                send_push=should_push,
                ttl_seconds=14400,  # 4h TTL so offline devices get it on reconnect without stale spam
                metadata={
                    "slot": slot["label"],
                    "slotCode": code,
                    "timezone": norm_tz,
                    "sloganId": slogan["id"],
                },
            )
            if created_new and doc:
                stats["created"] += 1
                ps = doc.get("pushStats") or {}
                stats["pushSent"] += int(ps.get("sent") or 0)
                stats["pushFailed"] += int(ps.get("failed") or 0)
                stats["invalidRemoved"] += int(ps.get("invalidRemoved") or 0)
        return stats
    except Exception as exc:
        logger.warning("ensure_due_study_reminders failed for %s: %s", user_oid, exc)
        return stats


def dispatch_due_study_reminders_all_users(*, now: datetime | None = None, source: str = "cron") -> dict[str, Any]:
    """Dispatch due 6 AM / 12 PM / 3 PM / 6 PM FCM pushes across all users with job tracking."""
    db = get_db()
    started = utc_now()
    users = list(db.users.find({}, {"_id": 1}))

    totals = {
        "usersChecked": len(users),
        "remindersCreated": 0,
        "pushSent": 0,
        "pushFailed": 0,
        "invalidTokensCleaned": 0,
    }
    for user in users:
        res = ensure_due_study_reminders(user["_id"], now=now, send_push=True)
        totals["remindersCreated"] += res["created"]
        totals["pushSent"] += res["pushSent"]
        totals["pushFailed"] += res["pushFailed"]
        totals["invalidTokensCleaned"] += res["invalidRemoved"]

    finished = utc_now()
    try:
        db.pushjobexecutions.insert_one(
            {
                "jobType": "study_reminders",
                "source": source,
                "status": "completed",
                **totals,
                "startedAt": started,
                "finishedAt": finished,
                "durationMs": int((finished - started).total_seconds() * 1000),
            }
        )
    except Exception as exc:
        logger.warning("Failed to record pushjobexecution: %s", exc)

    return totals


def compute_next_reminder(prefs: dict[str, Any], now: datetime | None = None) -> dict[str, Any] | None:
    """Compute the next upcoming enabled daily study reminder slot in the user's timezone."""
    if not prefs.get("dailyReminders", True):
        return None
    slots_enabled = prefs.get("slots") or {}
    local_now, norm_tz = _local_now(prefs.get("timezone") or DEFAULT_TIMEZONE, now)

    candidates: list[tuple[datetime, dict[str, Any]]] = []
    for day_offset in (0, 1):
        base_date = local_now + timedelta(days=day_offset)
        for slot in DAILY_REMINDER_SLOTS:
            if not slots_enabled.get(slot["code"], True):
                continue
            slot_dt = base_date.replace(hour=slot["hour"], minute=0, second=0, microsecond=0)
            if slot_dt > local_now:
                candidates.append((slot_dt, slot))

    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0])
    next_dt, next_slot = candidates[0]
    in_minutes = max(1, int((next_dt - local_now).total_seconds() // 60))
    return {
        "code": next_slot["code"],
        "label": next_slot["label"],
        "category": next_slot["category"],
        "description": next_slot["description"],
        "route": next_slot["route"],
        "scheduledAt": next_dt.astimezone(timezone.utc).isoformat(),
        "localDate": next_dt.strftime("%Y-%m-%d"),
        "inMinutes": in_minutes,
        "timezone": norm_tz,
        "isTomorrow": next_dt.date() != local_now.date(),
    }


def list_notifications(
    user_oid,
    *,
    unread_only: bool = False,
    notif_type: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    ensure_due_study_reminders(user_oid, send_push=False)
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
    prefs = get_user_preferences(user)
    return {
        "notifications": items,
        "unreadCount": unread_count,
        "preferences": prefs,
        "nextReminder": compute_next_reminder(prefs),
        "templates": push_templates.get_template_catalog(),
        "pushConfigured": push_service.is_push_configured(),
        "firebaseProjectId": push_service.get_firebase_project_id(),
        "devices": push_service.list_devices(user_oid),
        "availableTimezones": list(COMMON_TIMEZONES),
        "sloganCount": slogan_engine.total_slogan_count(),
        "schedule": [
            {
                "code": slot["code"],
                "label": slot["label"],
                "hour": slot["hour"],
                "category": slot["category"],
                "description": slot["description"],
            }
            for slot in DAILY_REMINDER_SLOTS
        ],
    }


def get_unread_count(user_oid) -> dict[str, Any]:
    ensure_due_study_reminders(user_oid, send_push=False)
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


def update_preferences(user_oid, payload: dict[str, Any]) -> dict[str, Any]:
    db = get_db()
    existing = db.users.find_one({"_id": user_oid}, {"notificationPreferences": 1}) or {}
    current = get_user_preferences(existing)

    next_slots = dict(current["slots"])
    if isinstance(payload.get("slots"), dict):
        for code in DEFAULT_SLOTS_ENABLED:
            if code in payload["slots"]:
                next_slots[code] = bool(payload["slots"][code])

    raw_tz = payload.get("timezone", current["timezone"])
    _, norm_tz = _safe_zoneinfo(raw_tz)
    raw_style = str(payload.get("pushStyle", current.get("pushStyle", "clean")) or "clean").strip().lower()
    next_style = raw_style if raw_style in {"clean", "rich"} else current.get("pushStyle", "clean")

    next_prefs = {
        "dailyReminders": bool(payload["dailyReminders"]) if "dailyReminders" in payload else current["dailyReminders"],
        "materialReady": bool(payload["materialReady"]) if "materialReady" in payload else current["materialReady"],
        "emailReminders": bool(payload["emailReminders"]) if "emailReminders" in payload else current["emailReminders"],
        "pushStyle": next_style,
        "timezone": norm_tz,
        "slots": next_slots,
    }
    db.users.update_one(
        {"_id": user_oid},
        {"$set": {"notificationPreferences": next_prefs, "updatedAt": utc_now()}},
    )
    return next_prefs


def send_test_focus_reminder(user_oid, category: str = "evening") -> dict[str, Any] | None:
    user = get_db().users.find_one({"_id": user_oid}, {"notificationPreferences": 1}) or {}
    prefs = get_user_preferences(user)
    tpl_key = push_templates.resolve_template_key(category)

    if tpl_key == "material_ready":
        doc, _ = create_notification(
            user_oid,
            notif_type="material_ready",
            category="notes",
            title="Your study notes are ready! 📚",
            message='Buddy, detailed notes for "Exam Prep Preview" are prepared. Come and start learning!',
            route="/notes",
            user_timezone=prefs["timezone"],
            send_push=True,
            ttl_seconds=3600,
            metadata={"test": True, "templateKey": "material_ready", "timezone": prefs["timezone"]},
        )
        return doc

    slogan = slogan_engine.pick_slogan(user_oid, tpl_key)
    route_by_slot = {slot["category"]: slot["route"] for slot in DAILY_REMINDER_SLOTS}
    doc, _ = create_notification(
        user_oid,
        notif_type="focus_reminder",
        category=tpl_key,
        title=slogan["title"],
        message=slogan["message"],
        route=route_by_slot.get(tpl_key, "/planner"),
        slogan_id=slogan["id"],
        user_timezone=prefs["timezone"],
        send_push=True,
        ttl_seconds=3600,
        metadata={"test": True, "templateKey": tpl_key, "timezone": prefs["timezone"], "sloganId": slogan["id"]},
    )
    return doc


def get_push_status(user_oid, *, is_admin: bool = False) -> dict[str, Any]:
    devices = push_service.list_devices(user_oid)
    user = get_db().users.find_one({"_id": user_oid}, {"notificationPreferences": 1}) or {}
    prefs = get_user_preferences(user)
    info: dict[str, Any] = {
        "pushConfigured": push_service.is_push_configured(),
        "firebaseProjectId": push_service.get_firebase_project_id(),
        "registeredDevices": len(devices),
        "devices": devices,
        "preferences": prefs,
        "nextReminder": compute_next_reminder(prefs),
        "templates": push_templates.get_template_catalog(),
        "sloganCount": slogan_engine.total_slogan_count(),
    }
    if is_admin:
        recent_jobs = list(
            get_db().pushjobexecutions.find({}).sort([("startedAt", -1)]).limit(10)
        )
        info["recentJobs"] = recent_jobs
    return info
