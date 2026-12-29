"""Quiz routes (/api/quiz)."""

from __future__ import annotations

from flask import Blueprint, g, jsonify, request
from pymongo import ReturnDocument

from core.auth import require_auth
from core.db import get_db, serialize_doc, to_object_id, utc_now
from core.errors import APIError
from services.pdf_service import get_ready_pdf
from services.source_fact_extractor import build_grounded_questions

quiz_bp = Blueprint("quiz", __name__, url_prefix="/api/quiz")


@quiz_bp.post("/generate")
@require_auth
def generate_quiz():
    body = request.get_json(silent=True) or {}
    pdf_id = body.get("pdfId")
    if not pdf_id:
        return jsonify({"success": False, "message": "PDF ID is required"}), 400
    regenerate = body.get("regenerate") is True
    try:
        count = min(max(int(body.get("numberOfQuestions") or 5), 1), 20)
    except (TypeError, ValueError):
        count = 5

    pdf = get_ready_pdf(pdf_id, g.user_oid)
    db = get_db()
    existing = db.quizzes.find_one({"pdf": pdf["_id"], "user": g.user_oid}, sort=[("createdAt", -1)])
    if existing and existing.get("questions") and not regenerate:
        return jsonify({"success": True, "quiz": serialize_doc(existing)}), 200

    questions = build_grounded_questions(pdf.get("text", ""), count)
    if not questions:
        raise APIError(
            "This material does not contain four distinct readable study facts for a grounded quiz. "
            "Upload text-based notes with definitions or explanations, or OCR a scanned/question-only PDF first.",
            422,
        )

    if existing and regenerate:
        updated = db.quizzes.find_one_and_update(
            {"_id": existing["_id"]},
            {"$set": {"questions": questions, "attempts": [], "updatedAt": utc_now()}},
            return_document=ReturnDocument.AFTER,
        )
        return jsonify({"success": True, "quiz": serialize_doc(updated)}), 200

    now = utc_now()
    doc = {"user": g.user_oid, "pdf": pdf["_id"], "questions": questions, "attempts": [], "createdAt": now, "updatedAt": now}
    doc["_id"] = db.quizzes.insert_one(doc).inserted_id
    try:
        from services.notification_service import notify_material_prepared

        notify_material_prepared(
            g.user_oid,
            kind="quiz",
            item_title=pdf.get("title") or pdf.get("fileName") or "Study Material",
            route="/quiz",
            metadata={"quizId": str(doc["_id"]), "pdfId": str(pdf["_id"])},
        )
    except Exception:
        pass
    return jsonify({"success": True, "quiz": serialize_doc(doc)}), 200


@quiz_bp.post("/submit/<quiz_id>")
@require_auth
def submit_quiz(quiz_id: str):
    body = request.get_json(silent=True) or {}
    answers = body.get("answers")
    if not isinstance(answers, list):
        raise APIError("Answers must be an array.", 400)

    quiz_oid = to_object_id(quiz_id, "quiz id")
    db = get_db()
    quiz = db.quizzes.find_one({"_id": quiz_oid, "user": g.user_oid})
    if not quiz:
        raise APIError("Quiz not found", 404)

    questions = quiz.get("questions") or []
    norm_answers = [str(answers[i] if i < len(answers) else "").strip() for i in range(len(questions))]
    score = sum(1 for i, q in enumerate(questions) if norm_answers[i] == q.get("answer"))
    total = len(questions)
    attempt = {
        "answers": norm_answers,
        "score": score,
        "total": total,
        "accuracy": round((score / total) * 100) if total else 0,
        "submittedAt": utc_now(),
    }
    db.quizzes.update_one({"_id": quiz_oid}, {"$push": {"attempts": attempt}, "$set": {"updatedAt": utc_now()}})
    return jsonify({"success": True, "attempt": serialize_doc(attempt)}), 200


@quiz_bp.get("/<quiz_id>")
@require_auth
def get_quiz(quiz_id: str):
    quiz_oid = to_object_id(quiz_id, "quiz id")
    quiz = get_db().quizzes.find_one({"_id": quiz_oid, "user": g.user_oid})
    if not quiz:
        raise APIError("Quiz not found", 404)
    return jsonify({"success": True, "quiz": serialize_doc(quiz)}), 200


@quiz_bp.delete("/<quiz_id>")
@require_auth
def delete_quiz(quiz_id: str):
    quiz_oid = to_object_id(quiz_id, "quiz id")
    deleted = get_db().quizzes.find_one_and_delete({"_id": quiz_oid, "user": g.user_oid})
    if not deleted:
        raise APIError("Quiz not found", 404)
    return jsonify({"success": True, "message": "Quiz deleted successfully"}), 200
