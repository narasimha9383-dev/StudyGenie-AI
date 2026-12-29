"""Flashcard routes (/api/flashcards)."""

from __future__ import annotations

from flask import Blueprint, g, jsonify, request
from pymongo import ReturnDocument

from core.auth import require_auth
from core.db import get_db, serialize_doc, to_object_id, utc_now
from core.errors import APIError
from services.pdf_service import get_ready_pdf
from services.source_fact_extractor import build_grounded_flashcards

flashcard_bp = Blueprint("flashcards", __name__, url_prefix="/api/flashcards")


@flashcard_bp.post("/generate")
@require_auth
def generate_flashcards():
    body = request.get_json(silent=True) or {}
    pdf_id = body.get("pdfId")
    if not pdf_id:
        raise APIError("PDF ID is required.", 400)
    regenerate = body.get("regenerate") is True
    try:
        count = int(body.get("count") or 20)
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
