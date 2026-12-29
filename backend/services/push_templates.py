"""Rich, personalized push notification templates for StudyGenie-AI.

Pairs each daily slot / material-ready category with:
  - A branded dark-neon hero banner PNG served from ``frontend/public/``
  - 2 interactive quick-action buttons with deep-link routes
  - Tuned vibration pattern & accent metadata for Android/Desktop Web Push
  - Safe, non-blocking personalization hooks pulled from the student's real DB stats
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from core.db import get_db

logger = logging.getLogger("StudyGenie.PushTemplates")

MATERIAL_KINDS = frozenset({"pdf", "notes", "qa", "quiz_pdf", "10_mark", "quiz", "flashcards", "material_ready"})

TEMPLATES: dict[str, dict[str, Any]] = {
    "morning": {
        "key": "morning",
        "label": "Morning 6 AM",
        "badgeLabel": "6:00 AM · Morning Boost",
        "banner": "/push-banner-morning.png",
        "accent": "#39ff14",
        "vibrate": [180, 80, 180, 80, 260],
        "defaultRoute": "/planner",
        "actions": [
            {"action": "study", "title": "Start Studying", "route": "/planner"},
            {"action": "plan", "title": "View Plan", "route": "/planner"},
        ],
    },
    "afternoon": {
        "key": "afternoon",
        "label": "Afternoon 12 PM",
        "badgeLabel": "12:00 PM · Midday Check-In",
        "banner": "/push-banner-afternoon.png",
        "accent": "#00e5ff",
        "vibrate": [160, 100, 200],
        "defaultRoute": "/notes",
        "actions": [
            {"action": "notes", "title": "Open Notes", "route": "/notes"},
            {"action": "quiz", "title": "Quick Quiz", "route": "/quiz"},
        ],
    },
    "productivity": {
        "key": "productivity",
        "label": "Sprint 3 PM",
        "badgeLabel": "3:00 PM · Focus Sprint",
        "banner": "/push-banner-productivity.png",
        "accent": "#ffb300",
        "vibrate": [120, 60, 120, 60, 300],
        "defaultRoute": "/flashcards",
        "actions": [
            {"action": "cards", "title": "Flashcards", "route": "/flashcards"},
            {"action": "timer", "title": "Focus Timer", "route": "/planner"},
        ],
    },
    "evening": {
        "key": "evening",
        "label": "Evening 6 PM",
        "badgeLabel": "6:00 PM · Revision Fire",
        "banner": "/push-banner-evening.png",
        "accent": "#a855f7",
        "vibrate": [220, 100, 220, 100, 320],
        "defaultRoute": "/quiz",
        "actions": [
            {"action": "quiz", "title": "Revision Quiz", "route": "/quiz"},
            {"action": "tutor", "title": "Ask AI Tutor", "route": "/chatbot"},
        ],
    },
    "material_ready": {
        "key": "material_ready",
        "label": "Material Ready",
        "badgeLabel": "Material Ready",
        "banner": "/push-banner-material.png",
        "accent": "#39ff14",
        "vibrate": [200, 70, 280],
        "defaultRoute": "/notes",
        "actions": [
            {"action": "open", "title": "Open Now", "route": "/notes"},
            {"action": "quiz", "title": "Practice Quiz", "route": "/quiz"},
        ],
    },
}

VALID_TEMPLATE_KEYS = tuple(TEMPLATES.keys())

_MATERIAL_BADGE_LABELS: dict[str, str] = {
    "pdf": "PDF Processed",
    "notes": "AI Notes Ready",
    "qa": "Q&A Pack Ready",
    "quiz_pdf": "Quiz PDF Ready",
    "10_mark": "10-Mark Answer Ready",
    "quiz": "Interactive Quiz Ready",
    "flashcards": "Flashcards Ready",
    "material_ready": "Material Ready",
}


def resolve_template_key(category: str | None) -> str:
    raw = str(category or "").strip().lower()
    if raw in TEMPLATES:
        return raw
    if raw in MATERIAL_KINDS:
        return "material_ready"
    return "evening"


def get_template_catalog() -> list[dict[str, Any]]:
    """Return UI-safe list of rich push templates for preview & category testing."""
    return [
        {
            "key": tpl["key"],
            "label": tpl["label"],
            "badgeLabel": tpl["badgeLabel"],
            "banner": tpl["banner"],
            "accent": tpl["accent"],
            "defaultRoute": tpl["defaultRoute"],
            "actions": [dict(a) for a in tpl["actions"]],
        }
        for tpl in TEMPLATES.values()
    ]


def _first_name(raw_name: str | None) -> str:
    parts = str(raw_name or "").strip().split()
    if not parts:
        return ""
    first = parts[0][:24]
    return first if any(ch.isalpha() for ch in first) else ""


def _compute_streak_days(completed_dates: set[str], today_utc: datetime) -> int:
    streak = 0
    cursor = today_utc.date()
    # Allow streak to continue if user finished a task today OR yesterday.
    if cursor.isoformat() not in completed_dates:
        cursor = cursor - timedelta(days=1)
    while cursor.isoformat() in completed_dates and streak < 365:
        streak += 1
        cursor = cursor - timedelta(days=1)
    return streak


def _to_utc_date_str(value: Any) -> str:
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).date().isoformat()
    if isinstance(value, str) and len(value) >= 10:
        return value[:10]
    return ""


def build_personalization_hook(user_oid) -> dict[str, Any]:
    """Safely fetch lightweight student context for personalized notification copy."""
    stats: dict[str, Any] = {
        "firstName": "",
        "unlearnedCards": 0,
        "streakDays": 0,
        "pdfCount": 0,
        "weakQuizzes": 0,
    }
    try:
        db = get_db()
        user = db.users.find_one({"_id": user_oid}, {"name": 1}) or {}
        stats["firstName"] = _first_name(user.get("name"))

        try:
            stats["unlearnedCards"] = int(
                db.flashcards.count_documents({"user": user_oid, "isLearned": False}) or 0
            )
        except Exception:
            pass

        try:
            stats["pdfCount"] = int(
                db.pdfs.count_documents({"user": user_oid, "status": {"$ne": "failed"}}) or 0
            )
        except Exception:
            pass

        try:
            completed_dates: set[str] = set()
            for task in db.plannertasks.find(
                {"user": user_oid, "status": "completed"},
                {"completedAt": 1, "date": 1},
            ):
                day = _to_utc_date_str(task.get("completedAt") or task.get("date"))
                if day:
                    completed_dates.add(day)
            stats["streakDays"] = _compute_streak_days(completed_dates, datetime.now(timezone.utc))
        except Exception:
            pass

        try:
            weak = 0
            for quiz in db.quizzes.find({"user": user_oid}, {"attempts": 1}):
                attempts = quiz.get("attempts") or []
                if not attempts:
                    continue
                latest = attempts[-1] if isinstance(attempts[-1], dict) else {}
                total = int(latest.get("total") or 0)
                score = int(latest.get("score") or 0)
                if total > 0 and (score / total) < 0.7:
                    weak += 1
            stats["weakQuizzes"] = weak
        except Exception:
            pass
    except Exception as exc:
        logger.debug("Personalization hook fallback for %s: %s", user_oid, exc)
    return stats


def _format_stat_nudge(template_key: str, stats: dict[str, Any]) -> str:
    streak = int(stats.get("streakDays") or 0)
    cards = int(stats.get("unlearnedCards") or 0)
    weak = int(stats.get("weakQuizzes") or 0)
    pdfs = int(stats.get("pdfCount") or 0)

    if template_key == "morning":
        if streak >= 2:
            return f"Keep your {streak}-day streak alive!"
        if pdfs > 0:
            return f"{pdfs} PDF{'s' if pdfs != 1 else ''} ready for today's block."
    elif template_key == "afternoon":
        if weak > 0:
            return f"{weak} quiz topic{'s' if weak != 1 else ''} below 70% — quick boost?"
        if pdfs > 0:
            return f"Revisit your {pdfs} study PDF{'s' if pdfs != 1 else ''} now."
    elif template_key == "productivity":
        if cards > 0:
            return f"{cards} flashcard{'s' if cards != 1 else ''} waiting for active recall!"
        if streak >= 2:
            return f"{streak}-day streak in motion — don't break it!"
    elif template_key == "evening":
        if weak > 0:
            return f"Nail {weak} weak quiz topic{'s' if weak != 1 else ''} before sleep."
        if cards > 0:
            return f"Flip {min(10, cards)} of your {cards} flashcards tonight!"
        if streak >= 2:
            return f"Lock in day {streak} of your study streak!"
    return ""


def _inject_name(title: str, first_name: str) -> str:
    clean_title = str(title or "").strip()
    if not first_name:
        return clean_title[:160]
    lower = clean_title.lower()
    if first_name.lower() in lower:
        return clean_title[:160]
    for marker in ("Hey buddy", "hey buddy", "HEY BUDDY", "Buddy", "buddy"):
        if marker in clean_title:
            if marker == "HEY BUDDY":
                return clean_title.replace(marker, f"HEY {first_name.upper()}", 1)[:160]
            if marker in {"Hey buddy", "hey buddy"}:
                return clean_title.replace(marker, f"Hey {first_name}", 1)[:160]
            return clean_title.replace(marker, first_name, 1)[:160]
    return f"{first_name}, {clean_title}"[:160]


def decorate_notification(
    user_oid,
    *,
    category: str,
    title: str,
    message: str,
    route: str = "",
    personalize: bool = True,
) -> dict[str, Any]:
    """Enrich notification title/message with banner image, quick actions & live student context."""
    tpl_key = resolve_template_key(category)
    tpl = TEMPLATES[tpl_key]

    badge_label = tpl["badgeLabel"]
    if tpl_key == "material_ready":
        badge_label = _MATERIAL_BADGE_LABELS.get(str(category or "").lower(), badge_label)

    actions = [dict(a) for a in tpl["actions"]]
    if tpl_key == "material_ready" and route:
        actions[0]["route"] = route

    final_title = str(title or "StudyGenie AI").strip()[:160]
    final_message = str(message or "").strip()

    if personalize and user_oid is not None:
        stats = build_personalization_hook(user_oid)
        first_name = stats.get("firstName") or ""
        if tpl_key != "material_ready":
            final_title = _inject_name(final_title, first_name)
        elif first_name and first_name.lower() not in final_message.lower():
            final_message = final_message.replace("Buddy,", f"{first_name},", 1)

        nudge = _format_stat_nudge(tpl_key, stats)
        if nudge and nudge.lower() not in final_message.lower():
            combined = f"{final_message} {nudge}".strip()
            if len(combined) <= 480:
                final_message = combined

    final_message = final_message[:500]
    action_routes = {a["action"]: a["route"] for a in actions}

    return {
        "templateKey": tpl_key,
        "title": final_title,
        "message": final_message,
        "image": tpl["banner"],
        "accent": tpl["accent"],
        "badgeLabel": badge_label,
        "vibrate": list(tpl["vibrate"]),
        "route": route or tpl["defaultRoute"],
        "actions": actions,
        "actionRoutes": action_routes,
    }
