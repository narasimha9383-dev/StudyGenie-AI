"""Flashcard routes (/api/flashcards)."""

from __future__ import annotations

import json
import logging
import re

from flask import Blueprint, g, jsonify, request
from pymongo import ReturnDocument

from core.ai_gateway import chat_completion, is_ai_gateway_enabled
from core.auth import require_auth
from core.db import get_db, serialize_doc, to_object_id, utc_now
from core.errors import APIError
from services.pdf_service import get_ready_pdf
from services.source_fact_extractor import build_grounded_flashcards, normalize

logger = logging.getLogger("StudyGenie.Flashcards")

flashcard_bp = Blueprint("flashcards", __name__, url_prefix="/api/flashcards")

_ALLOWED_DIFFICULTIES = {"Easy", "Medium", "Hard"}


def _parse_ai_flashcards(raw_text: str, limit: int) -> list[dict[str, str]]:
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
        for key in ("flashcards", "cards", "items"):
            if isinstance(payload.get(key), list):
                raw_items = payload[key]
                break
    elif isinstance(payload, list):
        raw_items = payload

    if not isinstance(raw_items, list):
        return []

    out: list[dict[str, str]] = []
    seen_q: set[str] = set()
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        q = str(item.get("question") or item.get("front") or "").strip()
        a = str(item.get("answer") or item.get("back") or "").strip()
        diff = str(item.get("difficulty") or "Medium").strip().capitalize()
        if diff not in _ALLOWED_DIFFICULTIES:
            diff = "Medium"
        if not q or not a:
            continue
        q_key = normalize(q)
        if not q_key or q_key in seen_q:
            continue
        seen_q.add(q_key)
        out.append({"question": q, "answer": a, "difficulty": diff})
        if len(out) >= limit:
            break
    return out


def _generate_flashcards_with_ai(content: str, count: int, *, title: str = "") -> list[dict[str, str]]:
    """Use AI Gateway/Gemini when deterministic extraction finds too few study facts."""
    target = min(max(1, int(count or 20)), 30)
    snippet = str(content or "").strip()[:14000]
    if len(snippet) < 40 or not is_ai_gateway_enabled():
        return []

    system_msg = (
        "You are an expert study-flashcard generator for university students. "
        "Return ONLY a valid JSON object of the exact shape: "
        '{"flashcards": [{"question": "...", "answer": "...", "difficulty": "Easy"|"Medium"|"Hard"}]}. '
        "Keep answers concise, clear, and accurate (1-3 sentences). "
        "Base cards on the provided study material. If the document is a question bank, syllabus, or list of topics "
        "without full answers, write clear exam-ready answers for each question/topic."
    )
    user_msg = (
        f"Document title: {title or 'Study Material'}\n"
        f"Generate {target} distinct, high-yield flashcards from this text:\n\n"
        f"{snippet}"
    )
    try:
        raw = chat_completion(
            [{"role": "system", "content": system_msg}, {"role": "user", "content": user_msg}],
            temperature=0.25,
            max_tokens=2048,
            json_mode=True,
            timeout=35.0,
        )
        return _parse_ai_flashcards(raw, target)
    except Exception as exc:
        logger.warning("AI flashcard fallback failed for %s: %s", title or "material", exc)
        return []


@flashcard_bp.post("/generate")
@require_auth
def generate_flashcards():
    body = request.get_json(silent=True) or {}
    pdf_id = body.get("pdfId")
    if not pdf_id:
        raise APIError("PDF ID is required.", 400)
    regenerate = body.get("regenerate") is True
    try:
        count = min(max(int(body.get("count") or 20), 1), 50)
    except (TypeError, ValueError):
        count = 20

    pdf = get_ready_pdf(pdf_id, g.user_oid)
    db = get_db()
    existing = list(db.flashcards.find({"pdf": pdf["_id"], "user": g.user_oid}).sort("createdAt", -1))
    if existing and not regenerate:
        return jsonify({"success": True, "flashcards": serialize_doc(existing)}), 200

    content = str(pdf.get("text") or "").strip()
    if not content:
        raise APIError("This PDF does not contain usable text.", 400)

    cards = build_grounded_flashcards(content, count)
    # Fall back to AI when rule-based extraction finds too few facts (prose, slides, question banks, etc.).
    if len(cards) < min(count, 4):
        ai_cards = _generate_flashcards_with_ai(
            content,
            count,
            title=str(pdf.get("title") or pdf.get("fileName") or ""),
        )
        if len(ai_cards) > len(cards):
            cards = ai_cards

    if not cards:
        raise APIError(
            "This material does not contain enough readable study facts for flashcards. "
            "Upload text-based notes with definitions or explanations, or OCR a scanned/question-only PDF first.",
            422,
        )

    now = utc_now()
    docs = [
        {
            "user": g.user_oid,
            "pdf": pdf["_id"],
            "question": str(c["question"]).strip(),
            "answer": str(c["answer"]).strip(),
            "difficulty": c.get("difficulty") or "Medium",
            "isLearned": False,
            "createdAt": now,
            "updatedAt": now,
        }
        for c in cards
        if str(c.get("question") or "").strip() and str(c.get("answer") or "").strip()
    ]
    if not docs:
        raise APIError("Generated flashcards were invalid.", 502)

    if regenerate and existing:
        db.flashcards.delete_many({"_id": {"$in": [c["_id"] for c in existing]}, "user": g.user_oid, "pdf": pdf["_id"]})

    res = db.flashcards.insert_many(docs)
    for doc, oid in zip(docs, res.inserted_ids):
        doc["_id"] = oid
    try:
        from services.notification_service import notify_material_prepared

        notify_material_prepared(
            g.user_oid,
            kind="flashcards",
            item_title=pdf.get("title") or pdf.get("fileName") or "Study Material",
            route="/flashcards",
            metadata={"pdfId": str(pdf["_id"]), "count": len(docs)},
        )
    except Exception:
        pass
    return jsonify({"success": True, "flashcards": serialize_doc(docs)}), 200


@flashcard_bp.get("/<pdf_id>")
@require_auth
def get_flashcards(pdf_id: str):
    pdf_oid = to_object_id(pdf_id, "PDF ID")
    cards = list(get_db().flashcards.find({"pdf": pdf_oid, "user": g.user_oid}).sort("createdAt", -1))
    return jsonify({"success": True, "flashcards": serialize_doc(cards)}), 200


@flashcard_bp.put("/<flashcard_id>")
@require_auth
def update_flashcard(flashcard_id: str):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise APIError("Invalid flashcard update data.", 400)
    allowed = {"question", "answer", "difficulty", "isLearned"}
    updates = {k: v for k, v in body.items() if k in allowed}
    if not updates:
        raise APIError("No valid fields provided for update.", 400)
    if "difficulty" in updates and updates["difficulty"] not in {"Easy", "Medium", "Hard"}:
        raise APIError("Invalid difficulty value.", 400)
    updates["updatedAt"] = utc_now()

    card_oid = to_object_id(flashcard_id, "Flashcard ID")
    updated = get_db().flashcards.find_one_and_update(
        {"_id": card_oid, "user": g.user_oid},
        {"$set": updates},
        return_document=ReturnDocument.AFTER,
    )
    if not updated:
        raise APIError("Flashcard not found.", 404)
    return jsonify({"success": True, "flashcard": serialize_doc(updated)}), 200


@flashcard_bp.delete("/<flashcard_id>")
@require_auth
def delete_flashcard(flashcard_id: str):
    card_oid = to_object_id(flashcard_id, "Flashcard ID")
    deleted = get_db().flashcards.find_one_and_delete({"_id": card_oid, "user": g.user_oid})
    if not deleted:
        raise APIError("Flashcard not found.", 404)
    return jsonify({"success": True, "message": "Flashcard deleted successfully."}), 200
