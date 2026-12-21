"""Leaderboard rankings service backed by MongoDB quiz attempts and learned flashcards."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from core.db import get_db, utc_now

PERIOD_DAYS = {"weekly": 7, "monthly": 30}
VALID_PERIODS = {"weekly", "monthly", "overall"}
VALID_SUBJECTS = {"all", "data structures", "dbms", "operating systems", "computer networks", "computer architecture"}
POINTS_QUIZ_ATTEMPT = 10
POINTS_LEARNED_FLASHCARD = 5


def _calculate_rankings(*, period: str, users: list[dict[str, Any]], now: datetime | None = None, end: datetime | None = None) -> list[dict[str, Any]]:
    now = now or utc_now()
    days = PERIOD_DAYS.get(period)
    start = (now - timedelta(days=days)) if days else None
    db = get_db()

    date_match: dict[str, Any] = {}
    if start and end:
        date_match = {"$gte": start, "$lt": end}
    elif start:
        date_match = {"$gte": start}

    # Count actual submitted quiz attempts (fall back to created quizzes if attempts array is empty).
    quiz_filter = {"createdAt": date_match} if date_match else {}
    quiz_map: dict[str, dict[str, float]] = {}
    for quiz in db.quizzes.find(quiz_filter, {"user": 1, "questions": 1, "attempts": 1}):
        uid = str(quiz.get("user"))
        entry = quiz_map.setdefault(uid, {"completed": 0, "questions": 0, "score_sum": 0, "total_sum": 0})
        attempts = quiz.get("attempts") or []
        if attempts:
            entry["completed"] += len(attempts)
            for att in attempts:
                entry["questions"] += int(att.get("total") or 0)
                entry["score_sum"] += int(att.get("score") or 0)
                entry["total_sum"] += int(att.get("total") or 0)
        else:
            entry["completed"] += 1
            entry["questions"] += len(quiz.get("questions") or [])

    fc_match: dict[str, Any] = {"isLearned": True}
    if date_match:
        fc_match["$or"] = [{"updatedAt": date_match}, {"createdAt": date_match}]
    fc_map: dict[str, int] = {}
    for row in db.flashcards.aggregate([{"$match": fc_match}, {"$group": {"_id": "$user", "learned": {"$sum": 1}}}]):
        fc_map[str(row["_id"])] = int(row.get("learned") or 0)

    rows: list[dict[str, Any]] = []
    for user in users:
        uid = str(user["_id"])
        q = quiz_map.get(uid) or {}
        completed_quizzes = int(q.get("completed") or 0)
        questions_practiced = int(q.get("questions") or 0)
        learned_cards = fc_map.get(uid, 0)
        points = completed_quizzes * POINTS_QUIZ_ATTEMPT + learned_cards * POINTS_LEARNED_FLASHCARD
        if points <= 0:
            continue
        accuracy = round((q["score_sum"] / q["total_sum"]) * 100) if q.get("total_sum") else None
        rows.append(
            {
                "userId": uid,
                "name": user.get("name", "Student"),
                "avatar": user.get("avatar") or "",
                "studyHours": None,
                "questionsPracticed": questions_practiced,
                "accuracy": accuracy,
                "points": points,
            }
        )

    rows.sort(key=lambda r: (-r["points"], -r["questionsPracticed"], str(r["name"])))
    for idx, row in enumerate(rows, start=1):
        row["rank"] = idx
    return rows


def get_leaderboard(*, user_id: str, period: str = "weekly", subject: str = "all") -> dict[str, Any]:
    norm_period = str(period or "weekly").strip().lower()
    if norm_period not in VALID_PERIODS:
        norm_period = "weekly"
    norm_subject = str(subject or "all").strip().lower()
    if norm_subject not in VALID_SUBJECTS:
        norm_subject = "all"

    users = list(get_db().users.find({}, {"name": 1, "avatar": 1}))
    rankings = _calculate_rankings(period=norm_period, users=users)
    current_user = next((r for r in rankings if r["userId"] == str(user_id)), None)

    movement = None
    if current_user and norm_period != "overall":
        now = utc_now()
        prev_end = now - timedelta(days=PERIOD_DAYS[norm_period])
        prev_rankings = _calculate_rankings(period=norm_period, users=users, now=prev_end, end=now)
        prev_user = next((r for r in prev_rankings if r["userId"] == str(user_id)), None)
        if prev_user:
            movement = prev_user["rank"] - current_user["rank"]

    return {
        "period": norm_period,
        "subject": norm_subject,
        "subjectFilteringAvailable": False,
        "rankings": rankings,
        "currentUser": {**current_user, "movement": movement} if current_user else None,
    }
