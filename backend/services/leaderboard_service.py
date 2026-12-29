"""Community leaderboard service backed by quizzes, flashcards, PDFs, notes, planner tasks, and AI chats."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from core.db import get_db, utc_now

PERIOD_DAYS = {"weekly": 7, "monthly": 30}
VALID_PERIODS = {"weekly", "monthly", "overall"}
VALID_SUBJECTS = {"all", "data structures", "dbms", "operating systems", "computer networks", "computer architecture"}

POINTS_QUIZ_ATTEMPT = 10
POINTS_LEARNED_FLASHCARD = 5
POINTS_PDF_UPLOAD = 8
POINTS_NOTES_GENERATED = 6
POINTS_PLANNER_TASK = 5
POINTS_CHAT_SESSION = 3


def _to_utc(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _in_window(value: Any, start: datetime | None, end: datetime | None) -> bool:
    if start is None and end is None:
        return True
    dt = _to_utc(value)
    if dt is None:
        return False
    if start is not None and dt < start:
        return False
    if end is not None and dt >= end:
        return False
    return True


def _calculate_rankings(
    *,
    period: str,
    users: list[dict[str, Any]],
    now: datetime | None = None,
    end: datetime | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    now = now or utc_now()
    days = PERIOD_DAYS.get(period)
    start = (now - timedelta(days=days)) if days else None
    db = get_db()

    # Quizzes (filter by attempt submittedAt when present, otherwise createdAt)
    quiz_map: dict[str, dict[str, float]] = {}
    for quiz in db.quizzes.find({}, {"user": 1, "questions": 1, "attempts": 1, "createdAt": 1}):
        uid = str(quiz.get("user") or "")
        if not uid:
            continue
        attempts = quiz.get("attempts") or []
        if attempts:
            matched_attempts = [
                att for att in attempts
                if isinstance(att, dict) and _in_window(att.get("submittedAt") or quiz.get("createdAt"), start, end)
            ]
            if not matched_attempts:
                continue
            entry = quiz_map.setdefault(uid, {"completed": 0, "questions": 0, "score_sum": 0, "total_sum": 0})
            entry["completed"] += len(matched_attempts)
            for att in matched_attempts:
                total = int(att.get("total") or 0)
                score = int(att.get("score") or 0)
                entry["questions"] += total
                entry["score_sum"] += score
                entry["total_sum"] += total
        elif _in_window(quiz.get("createdAt"), start, end):
            entry = quiz_map.setdefault(uid, {"completed": 0, "questions": 0, "score_sum": 0, "total_sum": 0})
            entry["completed"] += 1
            entry["questions"] += len(quiz.get("questions") or [])

    # Learned flashcards
    fc_map: dict[str, int] = {}
    for card in db.flashcards.find({"isLearned": True}, {"user": 1, "updatedAt": 1, "createdAt": 1}):
        if not _in_window(card.get("updatedAt") or card.get("createdAt"), start, end):
            continue
        uid = str(card.get("user") or "")
        if uid:
            fc_map[uid] = fc_map.get(uid, 0) + 1

    # Uploaded PDFs (completed or processing)
    pdf_map: dict[str, int] = {}
    for pdf in db.pdfs.find({}, {"user": 1, "status": 1, "createdAt": 1}):
        if not _in_window(pdf.get("createdAt"), start, end):
            continue
        if str(pdf.get("status") or "").lower() == "failed":
            continue
        uid = str(pdf.get("user") or "")
        if uid:
            pdf_map[uid] = pdf_map.get(uid, 0) + 1

    # Generated Notes
    notes_map: dict[str, int] = {}
    for note in db.notes.find({}, {"user": 1, "status": 1, "createdAt": 1}):
        if not _in_window(note.get("createdAt"), start, end):
            continue
        if str(note.get("status") or "").lower() == "failed":
            continue
        uid = str(note.get("user") or "")
        if uid:
            notes_map[uid] = notes_map.get(uid, 0) + 1

    # Completed Study Planner tasks (real study minutes!)
    task_map: dict[str, dict[str, int]] = {}
    for task in db.plannertasks.find(
        {"status": "completed"},
        {"user": 1, "duration": 1, "actualDuration": 1, "completedAt": 1, "date": 1},
    ):
        if not _in_window(task.get("completedAt") or task.get("date"), start, end):
            continue
        uid = str(task.get("user") or "")
        if not uid:
            continue
        bucket = task_map.setdefault(uid, {"completed": 0, "minutes": 0})
        bucket["completed"] += 1
        bucket["minutes"] += max(0, int(task.get("actualDuration") or task.get("duration") or 0))

    # AI Tutor chats
    chat_map: dict[str, int] = {}
    for chat in db.chats.find({}, {"user": 1, "createdAt": 1}):
        if not _in_window(chat.get("createdAt"), start, end):
            continue
        uid = str(chat.get("user") or "")
        if uid:
            chat_map[uid] = chat_map.get(uid, 0) + 1

    rows: list[dict[str, Any]] = []
    total_pdfs = 0
    total_quizzes = 0
    total_notes = 0
    total_minutes = 0
    active_learners = 0

    for user in users:
        uid = str(user["_id"])
        q = quiz_map.get(uid) or {}
        completed_quizzes = int(q.get("completed") or 0)
        questions_practiced = int(q.get("questions") or 0)
        learned_cards = fc_map.get(uid, 0)
        pdfs_uploaded = pdf_map.get(uid, 0)
        notes_generated = notes_map.get(uid, 0)
        t = task_map.get(uid) or {}
        tasks_completed = int(t.get("completed") or 0)
        study_minutes = int(t.get("minutes") or 0)
        chats_count = chat_map.get(uid, 0)

        points = (
            completed_quizzes * POINTS_QUIZ_ATTEMPT
            + learned_cards * POINTS_LEARNED_FLASHCARD
            + pdfs_uploaded * POINTS_PDF_UPLOAD
            + notes_generated * POINTS_NOTES_GENERATED
            + tasks_completed * POINTS_PLANNER_TASK
            + chats_count * POINTS_CHAT_SESSION
        )

        if points > 0:
            active_learners += 1
        total_pdfs += pdfs_uploaded
        total_quizzes += completed_quizzes
        total_notes += notes_generated
        total_minutes += study_minutes

        accuracy = round((q["score_sum"] / q["total_sum"]) * 100) if q.get("total_sum") else None
        study_hours = round(study_minutes / 60.0, 1) if study_minutes > 0 else 0.0
        rows.append(
            {
                "userId": uid,
                "name": str(user.get("name") or "Student").strip() or "Student",
                "avatar": str(user.get("avatar") or ""),
                "college": str(user.get("college") or "").strip(),
                "course": str(user.get("course") or "").strip(),
                "studyHours": study_hours,
                "questionsPracticed": questions_practiced,
                "quizzesCompleted": completed_quizzes,
                "learnedCards": learned_cards,
                "pdfsUploaded": pdfs_uploaded,
                "notesGenerated": notes_generated,
                "tasksCompleted": tasks_completed,
                "chatsCount": chats_count,
                "accuracy": accuracy,
                "points": points,
            }
        )

    rows.sort(
        key=lambda r: (
            -r["points"],
            -r["quizzesCompleted"],
            -r["pdfsUploaded"],
            -r["notesGenerated"],
            r["name"].lower(),
        )
    )
    ranked: list[dict[str, Any]] = []
    for idx, row in enumerate(rows, start=1):
        row["rank"] = idx if row["points"] > 0 else None
        if row["points"] > 0 or period == "overall":
            ranked.append(row)

    summary = {
        "totalMembers": len(users),
        "activeLearners": active_learners,
        "totalPdfs": total_pdfs,
        "totalQuizzes": total_quizzes,
        "totalNotes": total_notes,
        "totalStudyHours": round(total_minutes / 60.0, 1),
    }
    return ranked, summary


def get_leaderboard(*, user_id: str, period: str = "overall", subject: str = "all") -> dict[str, Any]:
    norm_period = str(period or "overall").strip().lower()
    if norm_period not in VALID_PERIODS:
        norm_period = "overall"
    norm_subject = str(subject or "all").strip().lower()
    if norm_subject not in VALID_SUBJECTS:
        norm_subject = "all"

    # Public community profile fields only (never expose emails, hashes, or tokens).
    users = list(get_db().users.find({}, {"name": 1, "avatar": 1, "college": 1, "course": 1}))
    now = utc_now()
    rankings, summary = _calculate_rankings(period=norm_period, users=users, now=now)
    current_user = next((r for r in rankings if r["userId"] == str(user_id)), None)

    movement = None
    if current_user and current_user.get("rank") is not None and norm_period != "overall":
        prev_end = now - timedelta(days=PERIOD_DAYS[norm_period])
        prev_rankings, _ = _calculate_rankings(period=norm_period, users=users, now=prev_end, end=prev_end)
        prev_user = next((r for r in prev_rankings if r["userId"] == str(user_id)), None)
        if prev_user and prev_user.get("rank") is not None:
            movement = prev_user["rank"] - current_user["rank"]

    return {
        "period": norm_period,
        "subject": norm_subject,
        "subjectFilteringAvailable": False,
        "rankings": rankings,
        "summary": summary,
        "pointsGuide": {
            "quizAttempt": POINTS_QUIZ_ATTEMPT,
            "learnedCard": POINTS_LEARNED_FLASHCARD,
            "pdfUpload": POINTS_PDF_UPLOAD,
            "notesGenerated": POINTS_NOTES_GENERATED,
            "plannerTask": POINTS_PLANNER_TASK,
            "chatSession": POINTS_CHAT_SESSION,
        },
        "currentUser": {**current_user, "movement": movement} if current_user else None,
    }
