"""Study planner CRUD, schedule generation, and analytics."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from pymongo import ReturnDocument

from core.db import get_db, to_object_id, utc_now
from core.errors import APIError


def _safe_date(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    raw = str(value or "").strip()
    if not raw:
        raise APIError("A valid task date is required.", 400)
    try:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        if len(raw) == 10:
            return datetime.fromisoformat(f"{raw}T00:00:00+00:00")
        dt = datetime.fromisoformat(raw)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise APIError("A valid task date is required.", 400) from exc


def list_tasks(user_oid, query: dict[str, Any]) -> list[dict[str, Any]]:
    flt: dict[str, Any] = {"user": user_oid}
    date_filter: dict[str, datetime] = {}
    if query.get("from"):
        date_filter["$gte"] = _safe_date(query["from"])
    if query.get("to"):
        date_filter["$lte"] = _safe_date(query["to"])
    if date_filter:
        flt["date"] = date_filter
    return list(get_db().plannertasks.find(flt).sort([("date", 1), ("startTime", 1)]))


def create_task(user_oid, payload: dict[str, Any]) -> dict[str, Any]:
    title = str(payload.get("title") or "").strip()
    if not title:
        raise APIError("Task title is required.", 400)
    duration = max(5, min(720, int(payload.get("duration") or 45)))
    now = utc_now()
    doc = {
        "user": user_oid,
        "title": title,
        "description": str(payload.get("description") or ""),
        "type": payload.get("type") or "study",
        "subject": str(payload.get("subject") or "General"),
        "topic": str(payload.get("topic") or ""),
        "date": _safe_date(payload.get("date")),
        "startTime": str(payload.get("startTime") or "09:00"),
        "duration": duration,
        "priority": payload.get("priority") or "medium",
        "status": "not_started",
        "resources": payload.get("resources") if isinstance(payload.get("resources"), list) else [],
        "notes": str(payload.get("notes") or ""),
        "aiGenerated": False,
        "completedAt": None,
        "actualDuration": None,
        "createdAt": now,
        "updatedAt": now,
    }
    res = get_db().plannertasks.insert_one(doc)
    doc["_id"] = res.inserted_id
    return doc


def update_task(task_id: str, user_oid, payload: dict[str, Any]) -> dict[str, Any]:
    task_oid = to_object_id(task_id, "task id")
    updates: dict[str, Any] = {"updatedAt": utc_now()}
    for field in ("title", "description", "type", "subject", "topic", "startTime", "priority", "notes"):
        if field in payload and payload[field] is not None:
            updates[field] = payload[field]
    for field in ("duration", "actualDuration"):
        if field in payload and payload[field] is not None:
            updates[field] = int(payload[field])
    if payload.get("date") is not None:
        updates["date"] = _safe_date(payload["date"])
    if payload.get("status") is not None:
        updates["status"] = payload["status"]
        if payload["status"] == "completed":
            updates["completedAt"] = utc_now()

    updated = get_db().plannertasks.find_one_and_update(
        {"_id": task_oid, "user": user_oid},
        {"$set": updates},
        return_document=ReturnDocument.AFTER,
    )
    if not updated:
        raise APIError("Planner task not found.", 404)
    return updated


def delete_task(task_id: str, user_oid) -> dict[str, str]:
    task_oid = to_object_id(task_id, "task id")
    deleted = get_db().plannertasks.find_one_and_delete({"_id": task_oid, "user": user_oid})
    if not deleted:
        raise APIError("Planner task not found.", 404)
    return {"message": "Planner task deleted successfully."}


def generate_plan(user_oid, payload: dict[str, Any]) -> dict[str, Any]:
    days = max(1, min(90, int(payload.get("availableDays") or 7)))
    daily_hours = max(0.25, min(16.0, float(payload.get("dailyStudyTime") or 2)))
    raw_subjects = payload.get("subjects") if isinstance(payload.get("subjects"), list) else []
    chosen_subjects = [str(s).strip() for s in raw_subjects if str(s).strip()] or ["My study materials"]
    start = _safe_date(payload.get("startDate") or utc_now())

    db = get_db()
    materials = list(db.pdfs.find({"user": user_oid, "status": "completed"}, {"_id": 1, "title": 1}))
    per_day = max(1, int((daily_hours * 60) // 45))
    now = utc_now()
    tasks: list[dict[str, Any]] = []

    for day in range(days):
        for slot in range(per_day):
            dt = start + timedelta(days=day)
            subject = chosen_subjects[(day * per_day + slot) % len(chosen_subjects)]
            first_word = subject.lower().split(" ")[0]
            resource = next((m for m in materials if first_word in str(m.get("title", "")).lower()), materials[0] if materials else None)
            tasks.append(
                {
                    "user": user_oid,
                    "title": f"{subject} study session",
                    "description": payload.get("goal") or "Build understanding and exam readiness.",
                    "type": "revision" if slot % 2 else "study",
                    "subject": subject,
                    "topic": "Focused review",
                    "date": dt,
                    "startTime": f"{9 + slot * 2:02d}:00",
                    "duration": 45,
                    "priority": "high" if payload.get("priority") == "weak" else "medium",
                    "status": "not_started",
                    "aiGenerated": True,
                    "resources": (
                        [{"type": "pdf", "resourceId": str(resource["_id"]), "title": resource["title"]}]
                        if resource
                        else []
                    ),
                    "notes": "",
                    "completedAt": None,
                    "actualDuration": None,
                    "createdAt": now,
                    "updatedAt": now,
                }
            )

    db.plannertasks.delete_many({"user": user_oid, "aiGenerated": True, "status": {"$ne": "completed"}})
    if tasks:
        db.plannertasks.insert_many(tasks)
    return {
        "tasks": tasks,
        "generatedBy": "structured-planner",
        "note": "Tasks were scheduled from your goal, available time, subjects, and processed materials.",
    }


def get_analytics(user_oid) -> dict[str, Any]:
    tasks = list(get_db().plannertasks.find({"user": user_oid}, {"duration": 1, "actualDuration": 1, "status": 1}))
    planned_min = sum(int(t.get("duration") or 0) for t in tasks)
    completed = [t for t in tasks if t.get("status") == "completed"]
    actual_min = sum(int(t.get("actualDuration") or t.get("duration") or 0) for t in completed)
    return {
        "totalTasks": len(tasks),
        "completedTasks": len(completed),
        "completionRate": round((len(completed) / len(tasks)) * 100) if tasks else 0,
        "plannedMinutes": planned_min,
        "actualMinutes": actual_min,
        "plannedHours": round(planned_min / 60.0, 1),
        "actualHours": round(actual_min / 60.0, 1),
        "averageSessionMinutes": round(actual_min / len(completed)) if completed else 0,
        "streak": None,
    }
