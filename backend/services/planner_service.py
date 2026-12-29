"""AI-powered adaptive study planner: auto-context gathering, LLM scheduling, CRUD, and analytics."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from pymongo import ReturnDocument

from core import ai_gateway
from core.db import get_db, to_object_id, utc_now
from core.errors import APIError

logger = logging.getLogger("StudyGenie.Planner")

_VALID_TASK_TYPES = {"study", "notes", "flashcards", "quiz", "revision", "tutor"}
_TASK_TYPE_ROUTES = {
    "study": "/library",
    "notes": "/notes",
    "flashcards": "/flashcards",
    "quiz": "/quiz",
    "revision": "/notes",
    "tutor": "/chatbot",
}
_TIME_SLOT_START = {
    "morning": 7,
    "afternoon": 13,
    "evening": 18,
    "night": 20,
    "balanced": 9,
}


def _safe_date(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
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


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = str(raw_text or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        pass
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return {}
    try:
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def _extract_topics_from_text(chunks: list[dict[str, Any]], fallback_title: str) -> list[str]:
    """Pull concise readable topic candidates from PDF chunks without leaking raw text."""
    topics: list[str] = []
    seen: set[str] = set()
    for chunk in chunks[:6]:
        text = str(chunk.get("text") or chunk.get("content") or "")
        for line in text.splitlines():
            clean = line.strip(" \t#-•*:")
            if 4 <= len(clean) <= 58 and not clean.endswith("."):
                alpha_ratio = sum(ch.isalpha() for ch in clean) / max(1, len(clean))
                if alpha_ratio >= 0.65 and clean.lower() not in seen:
                    seen.add(clean.lower())
                    topics.append(clean)
                    if len(topics) >= 5:
                        return topics
    if not topics and fallback_title:
        topics.append(fallback_title.strip())
    return topics


def _compute_streak(tasks: list[dict[str, Any]]) -> int:
    completed_dates = set()
    for task in tasks:
        if task.get("status") != "completed":
            continue
        ts = task.get("completedAt") or task.get("date")
        if isinstance(ts, datetime):
            dt = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
            completed_dates.add(dt.date())
    if not completed_dates:
        return 0
    cursor = utc_now().date()
    if cursor not in completed_dates:
        cursor -= timedelta(days=1)
    streak = 0
    while cursor in completed_dates:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def _infer_params_from_prompt(prompt: str) -> dict[str, Any]:
    """Extract optional days/hours/time-of-day hints from a natural-language goal."""
    text = (prompt or "").strip().lower()
    inferred: dict[str, Any] = {}
    if not text:
        return inferred

    day_match = re.search(r"(\d{1,2})\s*(?:day|days|d)\b", text)
    if day_match:
        inferred["availableDays"] = max(1, min(90, int(day_match.group(1))))
    elif "weekend" in text:
        inferred["availableDays"] = 2
    elif re.search(r"\b(?:week|weeks|wk)\b", text):
        wk_match = re.search(r"(\d{1,2})\s*(?:week|weeks|wk)\b", text)
        inferred["availableDays"] = max(1, min(90, int(wk_match.group(1)) * 7 if wk_match else 7))
    elif "tomorrow" in text:
        inferred["availableDays"] = 1

    hr_match = re.search(r"(\d{1,2}(?:\.\d+)?)\s*(?:hour|hours|hr|hrs|h)\b", text)
    if hr_match:
        inferred["dailyStudyTime"] = max(0.5, min(12.0, float(hr_match.group(1))))
    else:
        min_match = re.search(r"(\d{2,3})\s*(?:min|mins|minute|minutes)\b", text)
        if min_match:
            inferred["dailyStudyTime"] = max(0.25, min(12.0, round(int(min_match.group(1)) / 60.0, 2)))

    if "morning" in text:
        inferred["preferredTime"] = "morning"
    elif "afternoon" in text:
        inferred["preferredTime"] = "afternoon"
    elif "evening" in text:
        inferred["preferredTime"] = "evening"
    elif "night" in text:
        inferred["preferredTime"] = "night"

    if "weak" in text or "struggl" in text or "score" in text or "fail" in text:
        inferred["priority"] = "weak"
    return inferred


def get_study_context(user_oid, *, pdf_ids: list[str] | None = None) -> dict[str, Any]:
    """Automatically analyze the student's PDFs, quizzes, flashcards, notes, and profile."""
    db = get_db()
    user = db.users.find_one({"_id": user_oid}, {"password": 0, "passwordResetToken": 0, "passwordResetExpires": 0}) or {}
    prefs = user.get("learningPreferences") or {}

    pdf_filter: dict[str, Any] = {"user": user_oid, "status": "completed"}
    if pdf_ids:
        valid_oids = []
        for raw_id in pdf_ids:
            try:
                valid_oids.append(to_object_id(raw_id, "PDF id"))
            except APIError:
                continue
        if valid_oids:
            pdf_filter["_id"] = {"$in": valid_oids}

    pdfs = list(
        db.pdfs.find(
            pdf_filter,
            {"_id": 1, "title": 1, "fileName": 1, "pageCount": 1, "totalPages": 1, "subject": 1, "metadata": 1, "createdAt": 1},
        )
    )
    quizzes = list(db.quizzes.find({"user": user_oid}, {"pdf": 1, "attempts": 1, "questions": 1}))
    flashcards = list(db.flashcards.find({"user": user_oid}, {"pdf": 1, "isLearned": 1, "difficulty": 1}))
    notes = list(db.notes.find({"user": user_oid}, {"pdf": 1, "title": 1, "keyConcepts": 1, "generatedNotes": 1}))

    quiz_by_pdf: dict[str, list[int]] = {}
    all_accuracies: list[int] = []
    for quiz in quizzes:
        pid = str(quiz.get("pdf") or "")
        attempts = quiz.get("attempts") or []
        for attempt in attempts:
            if isinstance(attempt, dict) and attempt.get("accuracy") is not None:
                try:
                    acc = int(round(float(str(attempt["accuracy"]).rstrip("%"))))
                except (TypeError, ValueError):
                    continue
                quiz_by_pdf.setdefault(pid, []).append(acc)
                all_accuracies.append(acc)

    cards_by_pdf: dict[str, dict[str, int]] = {}
    total_unlearned = 0
    for card in flashcards:
        pid = str(card.get("pdf") or "")
        bucket = cards_by_pdf.setdefault(pid, {"total": 0, "unlearned": 0, "hard": 0})
        bucket["total"] += 1
        if not card.get("isLearned"):
            bucket["unlearned"] += 1
            total_unlearned += 1
        if str(card.get("difficulty") or "").lower() == "hard":
            bucket["hard"] += 1

    notes_by_pdf: dict[str, dict[str, Any]] = {}
    for note in notes:
        notes_by_pdf[str(note.get("pdf") or "")] = note

    def _clean_concept_list(raw_items: Any) -> list[str]:
        cleaned: list[str] = []
        seen_local: set[str] = set()
        for entry in raw_items or []:
            text = str(entry.get("term") or entry.get("text") or "") if isinstance(entry, dict) else str(entry or "")
            text = text.strip()
            if text and text.lower() not in seen_local:
                seen_local.add(text.lower())
                cleaned.append(text)
            if len(cleaned) >= 5:
                break
        return cleaned

    materials: list[dict[str, Any]] = []
    weak_topics: list[dict[str, Any]] = []
    for pdf in pdfs:
        pid = str(pdf["_id"])
        title = str(pdf.get("title") or pdf.get("fileName") or "Untitled material").strip()
        note_doc = notes_by_pdf.get(pid)
        generated_notes = (note_doc.get("generatedNotes") or {}) if note_doc else {}
        note_concepts = _clean_concept_list(
            generated_notes.get("key_concepts") or (note_doc.get("keyConcepts") if note_doc else None)
        )
        analysis_concepts = _clean_concept_list(((pdf.get("metadata") or {}).get("analysis") or {}).get("concepts"))
        if note_concepts:
            topics = note_concepts
        elif analysis_concepts:
            topics = analysis_concepts
        else:
            chunks = list(
                db.documentchunks.find({"user": user_oid, "pdf": pdf["_id"]}, {"text": 1, "content": 1, "index": 1})
                .sort([("index", 1)])
                .limit(6)
            )
            topics = _extract_topics_from_text(chunks, title)

        accs = quiz_by_pdf.get(pid, [])
        avg_acc = round(sum(accs) / len(accs)) if accs else None
        latest_acc = accs[-1] if accs else None
        card_stats = cards_by_pdf.get(pid, {"total": 0, "unlearned": 0, "hard": 0})

        # Compute urgency score (higher = study earlier)
        urgency = 40
        reason = "Ready for guided study and active recall."
        priority = "medium"
        if latest_acc is not None and latest_acc < 70:
            urgency = 100 - latest_acc
            priority = "high"
            reason = f"Weak quiz score ({latest_acc}%) — review core concepts and re-test."
        elif card_stats["hard"] > 0 or card_stats["unlearned"] >= 5:
            urgency = 65 + min(20, card_stats["unlearned"])
            priority = "high" if card_stats["hard"] > 0 else "medium"
            if card_stats["unlearned"] > 0:
                reason = f"{card_stats['unlearned']} unlearned flashcard{'s' if card_stats['unlearned'] != 1 else ''} waiting for recall."
            else:
                reason = f"{card_stats['hard']} hard flashcard{'s' if card_stats['hard'] != 1 else ''} marked for repeat recall."
        elif not accs and not note_doc:
            urgency = 60
            priority = "medium"
            reason = "Uploaded material not yet practiced with notes or a quiz."
        elif latest_acc is not None and latest_acc >= 85:
            urgency = 25
            priority = "low"
            reason = f"Strong mastery ({latest_acc}%) — light spaced revision to keep it sharp."

        item = {
            "id": pid,
            "title": title,
            "subject": str(pdf.get("subject") or title).strip(),
            "pageCount": int(pdf.get("pageCount") or pdf.get("totalPages") or 0),
            "topics": topics,
            "hasNotes": bool(note_doc),
            "quizAttempts": len(accs),
            "averageQuizAccuracy": avg_acc,
            "latestQuizAccuracy": latest_acc,
            "totalFlashcards": card_stats["total"],
            "unlearnedFlashcards": card_stats["unlearned"],
            "hardFlashcards": card_stats["hard"],
            "urgency": urgency,
            "priority": priority,
            "reason": reason,
        }
        materials.append(item)
        if priority == "high":
            weak_topics.append({"id": pid, "title": title, "reason": reason, "latestQuizAccuracy": latest_acc})

    materials.sort(key=lambda m: (-m["urgency"], m["title"].lower()))
    avg_quiz = round(sum(all_accuracies) / len(all_accuracies)) if all_accuracies else None

    return {
        "student": {
            "name": str(user.get("name") or "").strip(),
            "course": str(user.get("course") or "").strip(),
            "year": str(user.get("year") or "").strip(),
            "level": str(prefs.get("level") or "Intermediate").strip(),
            "explanationStyle": str(prefs.get("explanationStyle") or "Like a Teacher").strip(),
        },
        "summary": {
            "totalPdfs": len(materials),
            "weakCount": len(weak_topics),
            "totalQuizzesAttempted": len(all_accuracies),
            "averageQuizAccuracy": avg_quiz,
            "unlearnedFlashcards": total_unlearned,
            "suggestedDays": 7 if len(materials) <= 5 else 14,
            "suggestedHoursPerDay": 2.0,
        },
        "materials": materials,
        "weakTopics": weak_topics,
    }


def _normalize_task_type(raw_type: Any) -> str:
    value = str(raw_type or "study").strip().lower()
    if value in _VALID_TASK_TYPES:
        return value
    if "quiz" in value or "test" in value or "mcq" in value:
        return "quiz"
    if "flash" in value or "card" in value or "recall" in value:
        return "flashcards"
    if "note" in value or "summar" in value:
        return "notes"
    if "tutor" in value or "chat" in value or "ask" in value:
        return "tutor"
    if "revis" in value or "review" in value:
        return "revision"
    return "study"


def _build_resource_entry(material: dict[str, Any] | None, task_type: str) -> list[dict[str, str]]:
    action_route = _TASK_TYPE_ROUTES.get(task_type, "/library")
    if not material:
        return [{"type": task_type, "resourceId": "", "title": "Open Study Workspace", "route": action_route}]
    return [
        {
            "type": "pdf",
            "resourceId": str(material["id"]),
            "title": str(material["title"]),
            "route": action_route,
        }
    ]


def _generate_with_ai(
    context: dict[str, Any],
    *,
    goal: str,
    days: int,
    daily_hours: float,
    start: datetime,
    preferred_time: str,
    priority_mode: str,
) -> tuple[list[dict[str, Any]], str]:
    materials = context["materials"]
    student = context["student"]
    start_hour = _TIME_SLOT_START.get(preferred_time, 9)
    total_minutes_per_day = int(round(daily_hours * 60))
    sessions_per_day = max(1, min(6, total_minutes_per_day // 45 or 1))
    session_duration = max(25, min(90, total_minutes_per_day // sessions_per_day))

    material_brief = [
        {
            "id": m["id"],
            "title": m["title"],
            "topics": m["topics"],
            "priority": m["priority"],
            "latestQuizAccuracy": m["latestQuizAccuracy"],
            "unlearnedFlashcards": m["unlearnedFlashcards"],
            "hasNotes": m["hasNotes"],
            "weakReason": m["reason"],
        }
        for m in materials[:12]
    ]

    system_prompt = (
        "You are StudyGenie AI, an expert adaptive academic coach. "
        "Create a realistic, high-impact, personalized day-by-day study plan as strict JSON only. "
        "Prioritize weak quiz topics and unlearned flashcards earlier in the plan. "
        "Never output generic titles like 'Study session' or 'Focused review' — use specific topic/chapter names "
        "and mix active learning methods: study, notes, flashcards, quiz, revision, tutor. "
        "Return JSON with exactly this shape: "
        '{"strategySummary": "1-2 sentence explanation of how this plan is tailored to the student", '
        '"tasks": [{"dayOffset": 0, "startTime": "09:00", "duration": 45, "title": "...", '
        '"subject": "...", "topic": "...", "type": "study|notes|flashcards|quiz|revision|tutor", '
        '"priority": "high|medium|low", "pdfId": "matching id or empty string", '
        '"description": "concise actionable instruction", "reason": "why AI scheduled this task"}]}'
    )

    user_prompt = json.dumps(
        {
            "student": student,
            "goal": goal or "Master uploaded study materials and boost exam readiness",
            "availableDays": days,
            "dailyStudyMinutes": total_minutes_per_day,
            "sessionsPerDay": sessions_per_day,
            "suggestedSessionMinutes": session_duration,
            "preferredStartHour": f"{start_hour:02d}:00",
            "priorityStrategy": priority_mode,
            "maxTotalTasks": min(42, days * sessions_per_day),
            "uploadedMaterials": material_brief,
        },
        ensure_ascii=False,
    )

    raw = ai_gateway.chat_completion(
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.35,
        max_tokens=2200,
        json_mode=True,
        timeout=45.0,
    )
    parsed = _extract_json_object(raw)
    raw_tasks = parsed.get("tasks") if isinstance(parsed.get("tasks"), list) else []
    if not raw_tasks:
        raise ValueError("AI planner returned no tasks.")

    mat_by_id = {m["id"]: m for m in materials}
    now = utc_now()
    tasks: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_tasks[:42]):
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        day_offset = max(0, min(days - 1, int(item.get("dayOffset") or 0)))
        task_type = _normalize_task_type(item.get("type"))
        pdf_id = str(item.get("pdfId") or "").strip()
        matched_mat = mat_by_id.get(pdf_id) or (materials[idx % len(materials)] if materials else None)
        prio = str(item.get("priority") or (matched_mat["priority"] if matched_mat else "medium")).lower()
        if prio not in {"low", "medium", "high"}:
            prio = "medium"
        duration = max(15, min(180, int(item.get("duration") or session_duration)))
        start_time = str(item.get("startTime") or "").strip()
        if not re.match(r"^\d{2}:\d{2}$", start_time):
            slot = idx % sessions_per_day
            start_time = f"{min(22, start_hour + slot * 2):02d}:00"

        tasks.append(
            {
                "title": title[:120],
                "description": str(item.get("description") or "").strip()[:320],
                "reason": str(item.get("reason") or (matched_mat["reason"] if matched_mat else "")).strip()[:200],
                "type": task_type,
                "subject": str(item.get("subject") or (matched_mat["subject"] if matched_mat else "General")).strip()[:80],
                "topic": str(item.get("topic") or "").strip()[:80],
                "date": start + timedelta(days=day_offset),
                "startTime": start_time,
                "duration": duration,
                "priority": prio,
                "status": "not_started",
                "aiGenerated": True,
                "resources": _build_resource_entry(matched_mat, task_type),
                "notes": "",
                "completedAt": None,
                "actualDuration": None,
                "createdAt": now,
                "updatedAt": now,
            }
        )

    if not tasks:
        raise ValueError("AI planner produced no valid tasks.")

    summary = str(parsed.get("strategySummary") or "").strip()
    return tasks, summary


def _generate_smart_fallback(
    context: dict[str, Any],
    *,
    goal: str,
    days: int,
    daily_hours: float,
    start: datetime,
    preferred_time: str,
    priority_mode: str,
    explicit_subjects: list[str],
) -> tuple[list[dict[str, Any]], str]:
    """Deterministic adaptive planner driven by weakness scores, flashcards, and real PDF topics."""
    materials = context["materials"]
    start_hour = _TIME_SLOT_START.get(preferred_time, 9)
    total_minutes = int(round(daily_hours * 60))
    sessions_per_day = max(1, min(4, total_minutes // 45 or 1))
    duration = max(25, min(90, total_minutes // sessions_per_day))
    now = utc_now()

    action_cycle = ["study", "flashcards", "quiz", "revision", "tutor"]
    action_verbs = {
        "study": ("Deep-dive", "Read the core concepts and summarize key takeaways."),
        "notes": ("Build notes on", "Generate structured revision notes from this material."),
        "flashcards": ("Active recall:", "Review flashcards and mark hard concepts for repeat practice."),
        "quiz": ("Practice quiz:", "Test understanding and close weak spots immediately."),
        "revision": ("Spaced revision:", "Revisit formulas, definitions, and missed questions."),
        "tutor": ("AI Tutor Q&A:", "Ask the grounded tutor to simplify the toughest concepts."),
    }

    if materials:
        pool = list(materials)
    else:
        subjects = explicit_subjects or ([context["student"]["course"]] if context["student"]["course"] else ["Core Concepts"])
        pool = [
            {
                "id": "",
                "title": subj,
                "subject": subj,
                "topics": [subj],
                "priority": "high" if priority_mode == "weak" else "medium",
                "reason": "Structured starter block — upload PDFs to unlock topic-level personalization.",
                "latestQuizAccuracy": None,
                "unlearnedFlashcards": 0,
            }
            for subj in subjects
        ]

    tasks: list[dict[str, Any]] = []
    capped_days = min(days, 30)
    for day in range(capped_days):
        for slot in range(sessions_per_day):
            idx = day * sessions_per_day + slot
            mat = pool[idx % len(pool)]
            topics = mat.get("topics") or [mat["title"]]
            topic = topics[(idx // len(pool)) % len(topics)]
            if mat.get("unlearnedFlashcards", 0) > 0 and slot == 1:
                task_type = "flashcards"
            elif mat.get("latestQuizAccuracy") is not None and mat["latestQuizAccuracy"] < 70 and slot == sessions_per_day - 1:
                task_type = "quiz"
            else:
                task_type = action_cycle[idx % len(action_cycle)]
            verb, instruction = action_verbs[task_type]
            label_title = f"{verb} {topic}" if topic.lower() != mat["title"].lower() else f"{verb} {mat['title']}"

            tasks.append(
                {
                    "title": label_title[:120],
                    "description": f"{instruction} Goal: {goal}" if goal else instruction,
                    "reason": mat["reason"],
                    "type": task_type,
                    "subject": mat["subject"],
                    "topic": topic,
                    "date": start + timedelta(days=day),
                    "startTime": f"{min(22, start_hour + slot * 2):02d}:00",
                    "duration": duration,
                    "priority": mat["priority"],
                    "status": "not_started",
                    "aiGenerated": True,
                    "resources": _build_resource_entry(mat if mat.get("id") else None, task_type),
                    "notes": "",
                    "completedAt": None,
                    "actualDuration": None,
                    "createdAt": now,
                    "updatedAt": now,
                }
            )

    weak_count = context["summary"]["weakCount"]
    summary = (
        f"Auto-built from {len(materials)} uploaded material{'s' if len(materials) != 1 else ''}"
        + (f", prioritizing {weak_count} weak topic{'s' if weak_count != 1 else ''} first." if weak_count else " with balanced study, recall, and quiz blocks.")
        if materials
        else "Starter plan created from your profile. Upload PDFs to automatically personalize every session to your actual chapters and quiz scores."
    )
    return tasks, summary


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
    task_type = _normalize_task_type(payload.get("type"))
    now = utc_now()
    doc = {
        "user": user_oid,
        "title": title,
        "description": str(payload.get("description") or ""),
        "reason": str(payload.get("reason") or ""),
        "type": task_type,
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
    for field in ("title", "description", "reason", "type", "subject", "topic", "startTime", "priority", "notes"):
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
    goal = str(payload.get("goal") or payload.get("prompt") or "").strip()
    inferred = _infer_params_from_prompt(goal)

    days = max(1, min(90, int(payload.get("availableDays") or inferred.get("availableDays") or 7)))
    daily_hours = max(0.25, min(16.0, float(payload.get("dailyStudyTime") or inferred.get("dailyStudyTime") or 2)))
    preferred_time = str(payload.get("preferredTime") or inferred.get("preferredTime") or "balanced").strip().lower()
    priority_mode = str(payload.get("priority") or inferred.get("priority") or "weak").strip().lower()
    start = _safe_date(payload.get("startDate") or utc_now())

    raw_subjects = payload.get("subjects") if isinstance(payload.get("subjects"), list) else []
    explicit_subjects = [str(s).strip() for s in raw_subjects if str(s).strip()]
    pdf_ids = payload.get("pdfIds") if isinstance(payload.get("pdfIds"), list) else None

    context = get_study_context(user_oid, pdf_ids=pdf_ids)

    generated_by = "adaptive-fallback"
    strategy_summary = ""
    tasks: list[dict[str, Any]] = []

    if ai_gateway.is_ai_gateway_enabled():
        try:
            tasks, strategy_summary = _generate_with_ai(
                context,
                goal=goal,
                days=days,
                daily_hours=daily_hours,
                start=start,
                preferred_time=preferred_time,
                priority_mode=priority_mode,
            )
            generated_by = "ai-gateway"
        except Exception as exc:
            logger.warning("AI study planner fell back to adaptive scheduler: %s", exc)

    if not tasks:
        tasks, strategy_summary = _generate_smart_fallback(
            context,
            goal=goal,
            days=days,
            daily_hours=daily_hours,
            start=start,
            preferred_time=preferred_time,
            priority_mode=priority_mode,
            explicit_subjects=explicit_subjects,
        )

    for task in tasks:
        task["user"] = user_oid

    db = get_db()
    db.plannertasks.delete_many({"user": user_oid, "aiGenerated": True, "status": {"$ne": "completed"}})
    if tasks:
        res = db.plannertasks.insert_many(tasks)
        inserted_ids = getattr(res, "inserted_ids", None) or []
        for doc, oid in zip(tasks, inserted_ids):
            doc["_id"] = oid

    return {
        "tasks": tasks,
        "generatedBy": generated_by,
        "strategySummary": strategy_summary,
        "contextSummary": context["summary"],
        "note": strategy_summary or "Adaptive study plan built from your uploaded PDFs, quiz scores, and flashcards.",
    }


def get_analytics(user_oid) -> dict[str, Any]:
    db = get_db()
    tasks = list(db.plannertasks.find({"user": user_oid}, {"duration": 1, "actualDuration": 1, "status": 1, "completedAt": 1, "date": 1}))
    planned_min = sum(int(t.get("duration") or 0) for t in tasks)
    completed = [t for t in tasks if t.get("status") == "completed"]
    actual_min = sum(int(t.get("actualDuration") or t.get("duration") or 0) for t in completed)
    context = get_study_context(user_oid)
    summary = context["summary"]

    return {
        "totalTasks": len(tasks),
        "completedTasks": len(completed),
        "completionRate": round((len(completed) / len(tasks)) * 100) if tasks else 0,
        "plannedMinutes": planned_min,
        "actualMinutes": actual_min,
        "plannedHours": round(planned_min / 60.0, 1),
        "actualHours": round(actual_min / 60.0, 1),
        "averageSessionMinutes": round(actual_min / len(completed)) if completed else 0,
        "streak": _compute_streak(tasks),
        "averageQuizAccuracy": summary["averageQuizAccuracy"],
        "weakTopicsCount": summary["weakCount"],
        "unlearnedFlashcards": summary["unlearnedFlashcards"],
        "totalPdfs": summary["totalPdfs"],
    }
