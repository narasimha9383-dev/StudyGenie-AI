"""Quiz routes (/api/quiz) — AI-first MCQ generation with difficulty, explanations, and append support."""

from __future__ import annotations

import json
import logging
import random
import re

from flask import Blueprint, g, jsonify, request
from pymongo import ReturnDocument

from core.ai_gateway import chat_completion, is_ai_gateway_enabled
from core.auth import require_auth
from core.db import get_db, serialize_doc, to_object_id, utc_now
from core.errors import APIError
from services.pdf_service import get_ready_pdf
from services.source_fact_extractor import build_grounded_questions, is_metadata_noise, normalize

logger = logging.getLogger("StudyGenie.Quiz")

quiz_bp = Blueprint("quiz", __name__, url_prefix="/api/quiz")

_ALLOWED_DIFFICULTIES = {"Easy", "Medium", "Hard", "Mixed"}


def _clean_content_for_ai(content: str, limit: int = 16000) -> str:
    lines = [ln.strip() for ln in str(content or "").splitlines() if ln.strip()]
    filtered = [ln for ln in lines if not (len(ln) < 120 and is_metadata_noise(ln))]
    joined = "\n".join(filtered) if len(filtered) >= 3 else "\n".join(lines)
    return joined[:limit]


def _parse_ai_questions(
    raw_text: str,
    limit: int,
    *,
    default_difficulty: str = "Medium",
    exclude_keys: set[str] | None = None,
) -> list[dict]:
    cleaned = str(raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.I | re.S).strip()
    try:
        payload = json.loads(cleaned)
    except Exception:
        match = re.search(r"\{.*\}", cleaned, flags=re.S)
        if not match:
            return []
        try:
            payload = json.loads(match.group(0))
        except Exception:
            return []

    raw_items = None
    if isinstance(payload, dict):
        for key in ("questions", "items", "quiz"):
            if isinstance(payload.get(key), list):
                raw_items = payload[key]
                break
    elif isinstance(payload, list):
        raw_items = payload

    if not isinstance(raw_items, list):
        return []

    out: list[dict] = []
    seen_q: set[str] = set(exclude_keys or set())
    fallback_diff = default_difficulty if default_difficulty in {"Easy", "Medium", "Hard"} else "Medium"

    for item in raw_items:
        if not isinstance(item, dict):
            continue
        q = str(item.get("question") or "").strip()
        raw_opts = item.get("options")
        answer = str(item.get("answer") or item.get("correctAnswer") or "").strip()
        explanation = str(item.get("explanation") or "").strip()
        diff = str(item.get("difficulty") or fallback_diff).strip().capitalize()
        if diff not in {"Easy", "Medium", "Hard"}:
            diff = fallback_diff

        if len(q) < 10 or is_metadata_noise(q):
            continue
        if not isinstance(raw_opts, list):
            continue

        opts: list[str] = []
        seen_opt: set[str] = set()
        for opt in raw_opts:
            clean_opt = str(opt or "").strip()
            opt_key = normalize(clean_opt)
            if clean_opt and opt_key and opt_key not in seen_opt:
                seen_opt.add(opt_key)
                opts.append(clean_opt)
        if len(opts) != 4:
            continue

        # Match answer cleanly against the 4 options (handling case/whitespace differences or letter A-D).
        matched_answer = ""
        if answer in opts:
            matched_answer = answer
        elif len(answer) == 1 and answer.upper() in "ABCD":
            matched_answer = opts["ABCD".index(answer.upper())]
        else:
            ans_key = normalize(answer)
            for opt in opts:
                if normalize(opt) == ans_key:
                    matched_answer = opt
                    break
        if not matched_answer:
            continue

        q_key = normalize(q)
        if not q_key or q_key in seen_q:
            continue
        seen_q.add(q_key)

        shuffled = list(opts)
        random.SystemRandom().shuffle(shuffled)
        out.append(
            {
                "question": q,
                "options": shuffled,
                "answer": matched_answer,
                "explanation": explanation or f"The correct answer is: {matched_answer}",
                "difficulty": diff,
            }
        )
        if len(out) >= limit:
            break
    return out


def _generate_questions_with_ai(
    content: str,
    count: int,
    *,
    difficulty: str = "Mixed",
    title: str = "",
    exclude_questions: list[str] | None = None,
) -> list[dict]:
    target = min(max(1, int(count or 5)), 20)
    snippet = _clean_content_for_ai(content, limit=16000)
    if len(snippet) < 40 or not is_ai_gateway_enabled():
        return []

    exclude_list = [str(q).strip() for q in (exclude_questions or []) if str(q).strip()][:60]
    exclude_block = ""
    if exclude_list:
        joined = "\n".join(f"- {q}" for q in exclude_list)
        exclude_block = (
            "\n\nDO NOT repeat or closely paraphrase ANY of these existing questions:\n"
            f"{joined}\nWrite completely NEW questions testing different concepts from the material."
        )

    diff_instruction = (
        "Include a balanced mix of Easy, Medium, and Hard conceptual questions."
        if difficulty == "Mixed"
        else f"Target {difficulty} difficulty for all questions."
    )

    system_msg = (
        "You are an expert university examiner creating realistic multiple-choice quiz questions. "
        "Return ONLY a valid JSON object matching: "
        '{"questions": [{"question": "...", "options": ["...", "...", "...", "..."], '
        '"answer": "<exact text of 1 option>", "explanation": "...", "difficulty": "Easy"|"Medium"|"Hard"}]}. '
        "QUALITY RULES:\n"
        "- Every question must have EXACTLY 4 distinct, plausible, same-category options of similar length.\n"
        "- `answer` must match the exact string of one of the 4 `options`.\n"
        "- Provide a clear, concise 1-2 sentence explanation teaching why the answer is right.\n"
        "- Test genuine concepts, mechanisms, comparisons, formulas, and applications—NOT trivial wording.\n"
        "- NEVER ask about document metadata, cover pages, faculty/professor/author names, student names, "
        "roll numbers, course/subject codes, colleges, universities, semesters, dates, or page numbers.\n"
        f"- {diff_instruction}"
    )
    user_msg = (
        f"Document title: {title or 'Study Material'}\n"
        f"Generate {target} high-quality MCQ questions from this material:{exclude_block}\n\n"
        f"{snippet}"
    )
    try:
        raw = chat_completion(
            [{"role": "system", "content": system_msg}, {"role": "user", "content": user_msg}],
            temperature=0.35 if exclude_list else 0.25,
            max_tokens=3072,
            json_mode=True,
            timeout=45.0,
        )
        exclude_keys = {normalize(q) for q in exclude_list if normalize(q)}
        return _parse_ai_questions(raw, target, default_difficulty=difficulty, exclude_keys=exclude_keys)
    except Exception as exc:
        logger.warning("AI quiz generation failed for %s: %s", title or "material", exc)
        return []


@quiz_bp.post("/generate")
@require_auth
def generate_quiz():
    body = request.get_json(silent=True) or {}
    pdf_id = body.get("pdfId")
    if not pdf_id:
        return jsonify({"success": False, "message": "PDF ID is required"}), 400
    regenerate = body.get("regenerate") is True
    append = body.get("append") is True
    raw_diff = str(body.get("difficulty") or "Mixed").strip().capitalize()
    difficulty = raw_diff if raw_diff in _ALLOWED_DIFFICULTIES else "Mixed"
    try:
        count = min(max(int(body.get("numberOfQuestions") or 10), 1), 20)
    except (TypeError, ValueError):
        count = 10

    pdf = get_ready_pdf(pdf_id, g.user_oid)
    db = get_db()
    existing_rows = list(db.quizzes.find({"pdf": pdf["_id"], "user": g.user_oid}).sort("createdAt", -1).limit(1))
    existing = existing_rows[0] if existing_rows else None
    existing_questions = list(existing.get("questions") or []) if existing else []

    if existing and existing_questions and not regenerate and not append:
        return jsonify({"success": True, "quiz": serialize_doc(existing), "addedCount": 0, "generator": "cached"}), 200

    content = str(pdf.get("text") or "").strip()
    if not content:
        raise APIError("This PDF does not contain usable text.", 400)

    exclude_questions = [str(q.get("question") or "") for q in existing_questions if isinstance(q, dict)] if (append or regenerate) else []
    exclude_keys = {normalize(q) for q in exclude_questions if normalize(q)}

    # AI-first for realistic distractors, explanations, and zero metadata noise.
    generator = "ai"
    questions = _generate_questions_with_ai(
        content,
        count,
        difficulty=difficulty,
        title=str(pdf.get("title") or pdf.get("fileName") or ""),
        exclude_questions=exclude_questions,
    )

    if not questions:
        generator = "grounded"
        fallback_qs = build_grounded_questions(content, max(count * 2, 10))
        filtered = []
        for q in fallback_qs:
            q_text = str(q.get("question") or "").strip()
            q_key = normalize(q_text)
            if not q_text or is_metadata_noise(q_text) or q_key in exclude_keys:
                continue
            exclude_keys.add(q_key)
            filtered.append({**q, "difficulty": difficulty if difficulty != "Mixed" else "Medium"})
            if len(filtered) >= count:
                break
        questions = filtered

    if not questions:
        if append and existing and existing_questions:
            return jsonify(
                {
                    "success": True,
                    "quiz": serialize_doc(existing),
                    "addedCount": 0,
                    "generator": generator,
                    "message": "No additional unique quiz questions were found in this material.",
                }
            ), 200
        raise APIError(
            "This material does not contain enough readable study concepts for a quiz. "
            "Upload text-based notes with explanations or OCR a scanned PDF first.",
            422,
        )

    if existing and append:
        merged_questions = existing_questions + questions
        updated = db.quizzes.find_one_and_update(
            {"_id": existing["_id"]},
            {
                "$set": {
                    "questions": merged_questions,
                    "difficulty": difficulty,
                    "generator": generator,
                    "updatedAt": utc_now(),
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        return jsonify({"success": True, "quiz": serialize_doc(updated), "addedCount": len(questions), "generator": generator}), 200

    if existing and regenerate:
        updated = db.quizzes.find_one_and_update(
            {"_id": existing["_id"]},
            {
                "$set": {
                    "questions": questions,
                    "attempts": [],
                    "difficulty": difficulty,
                    "generator": generator,
                    "updatedAt": utc_now(),
                }
            },
            return_document=ReturnDocument.AFTER,
        )
        return jsonify({"success": True, "quiz": serialize_doc(updated), "addedCount": len(questions), "generator": generator}), 200

    now = utc_now()
    doc = {
        "user": g.user_oid,
        "pdf": pdf["_id"],
        "questions": questions,
        "attempts": [],
        "difficulty": difficulty,
        "generator": generator,
        "createdAt": now,
        "updatedAt": now,
    }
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
    return jsonify({"success": True, "quiz": serialize_doc(doc), "addedCount": len(questions), "generator": generator}), 200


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


@quiz_bp.get("/pdf/<pdf_id>")
@require_auth
def get_latest_quiz_for_pdf(pdf_id: str):
    pdf_oid = to_object_id(pdf_id, "PDF ID")
    rows = list(get_db().quizzes.find({"pdf": pdf_oid, "user": g.user_oid}).sort("createdAt", -1).limit(1))
    quiz = rows[0] if rows else None
    return jsonify({"success": True, "quiz": serialize_doc(quiz) if quiz else None}), 200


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
