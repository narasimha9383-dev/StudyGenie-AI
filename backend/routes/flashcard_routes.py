"""Flashcard routes (/api/flashcards) — AI-first generation with true 'Generate More' append support."""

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
from services.source_fact_extractor import build_grounded_flashcards, is_metadata_noise, normalize

logger = logging.getLogger("StudyGenie.Flashcards")

flashcard_bp = Blueprint("flashcards", __name__, url_prefix="/api/flashcards")

_ALLOWED_DIFFICULTIES = {"Easy", "Medium", "Hard"}


def _clean_content_for_ai(content: str, limit: int = 16000) -> str:
    """Trim obvious blank noise while keeping full study material for AI."""
    lines = [ln.strip() for ln in str(content or "").splitlines() if ln.strip()]
    filtered = [ln for ln in lines if not (len(ln) < 120 and is_metadata_noise(ln))]
    joined = "\n".join(filtered) if len(filtered) >= 3 else "\n".join(lines)
    return joined[:limit]


def _parse_ai_flashcards(
    raw_text: str,
    limit: int,
    *,
    exclude_keys: set[str] | None = None,
) -> list[dict[str, str]]:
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
    seen_q: set[str] = set(exclude_keys or set())
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        q = str(item.get("question") or item.get("front") or "").strip()
        a = str(item.get("answer") or item.get("back") or "").strip()
        diff = str(item.get("difficulty") or "Medium").strip().capitalize()
        if diff not in _ALLOWED_DIFFICULTIES:
            diff = "Medium"
        if len(q) < 10 or len(a) < 8:
            continue
        if is_metadata_noise(q):
            continue
        q_key = normalize(q)
        if not q_key or q_key in seen_q:
            continue
        seen_q.add(q_key)
        out.append({"question": q, "answer": a, "difficulty": diff})
        if len(out) >= limit:
            break
    return out


def _generate_flashcards_with_ai(
    content: str,
    count: int,
    *,
    title: str = "",
    exclude_questions: list[str] | None = None,
) -> list[dict[str, str]]:
    """Generate high-quality, exam-worthy study flashcards using AI Gateway / Gemini."""
    target = min(max(1, int(count or 10)), 25)
    snippet = _clean_content_for_ai(content, limit=16000)
    if len(snippet) < 40 or not is_ai_gateway_enabled():
        return []

    exclude_list = [str(q).strip() for q in (exclude_questions or []) if str(q).strip()][:60]
    exclude_block = ""
    if exclude_list:
        joined = "\n".join(f"- {q}" for q in exclude_list)
        exclude_block = (
            "\n\nDO NOT repeat or closely paraphrase ANY of these already-generated questions:\n"
            f"{joined}\nFocus strictly on NEW concepts, deeper details, applications, or comparisons from the material."
        )

    system_msg = (
        "You are a university professor creating high-yield active-recall flashcards for exam preparation. "
        "Return ONLY a valid JSON object matching: "
        '{"flashcards": [{"question": "...", "answer": "...", "difficulty": "Easy"|"Medium"|"Hard"}]}. '
        "QUALITY RULES:\n"
        "- Every question must test genuine subject knowledge: definitions, core concepts, mechanisms, "
        "comparisons, formulas, algorithms, advantages/limitations, or real applications.\n"
        "- Keep answers accurate, concise, and self-contained (1-3 clear sentences).\n"
        "- Mix Easy, Medium, and Hard difficulty naturally.\n"
        "- NEVER create questions about document metadata, cover pages, faculty/professor/author names, "
        "student names, roll numbers, course/subject codes, colleges, universities, semesters, dates, "
        "page numbers, watermarks, or table-of-contents entries.\n"
        "- If the material is a question bank or topic list without full answers, write clear exam-ready answers."
    )
    user_msg = (
        f"Document title: {title or 'Study Material'}\n"
        f"Generate {target} distinct, high-quality study flashcards from this material:{exclude_block}\n\n"
        f"{snippet}"
    )
    try:
        raw = chat_completion(
            [{"role": "system", "content": system_msg}, {"role": "user", "content": user_msg}],
            temperature=0.35 if exclude_list else 0.25,
            max_tokens=2800,
            json_mode=True,
            timeout=40.0,
        )
        exclude_keys = {normalize(q) for q in exclude_list if normalize(q)}
        return _parse_ai_flashcards(raw, target, exclude_keys=exclude_keys)
    except Exception as exc:
        logger.warning("AI flashcard generation failed for %s: %s", title or "material", exc)
        return []


@flashcard_bp.post("/generate")
@require_auth
def generate_flashcards():
    body = request.get_json(silent=True) or {}
    pdf_id = body.get("pdfId")
    if not pdf_id:
        raise APIError("PDF ID is required.", 400)
    regenerate = body.get("regenerate") is True
    append = body.get("append") is True
    try:
        count = min(max(int(body.get("count") or 10), 1), 25)
    except (TypeError, ValueError):
        count = 10

    pdf = get_ready_pdf(pdf_id, g.user_oid)
    db = get_db()
    existing = list(db.flashcards.find({"pdf": pdf["_id"], "user": g.user_oid}).sort("createdAt", 1))
    if existing and not regenerate and not append:
        return jsonify({"success": True, "flashcards": serialize_doc(existing), "addedCount": 0, "generator": "cached"}), 200

    content = str(pdf.get("text") or "").strip()
    if not content:
        raise APIError("This PDF does not contain usable text.", 400)

    exclude_questions = [str(c.get("question") or "") for c in existing if c.get("question")] if append else []
    exclude_keys = {normalize(q) for q in exclude_questions if normalize(q)}

    # AI-first so flashcards test real concepts instead of regex-matching cover-page headers.
    generator = "ai"
    cards = _generate_flashcards_with_ai(
        content,
        count,
        title=str(pdf.get("title") or pdf.get("fileName") or ""),
        exclude_questions=exclude_questions,
    )

    if not cards:
        generator = "grounded"
        fallback_cards = build_grounded_flashcards(content, max(count * 2, 20))
        filtered = []
        for c in fallback_cards:
            q = str(c.get("question") or "").strip()
            a = str(c.get("answer") or "").strip()
            q_key = normalize(q)
            if not q or not a or is_metadata_noise(q) or q_key in exclude_keys:
                continue
            exclude_keys.add(q_key)
            filtered.append(c)
            if len(filtered) >= count:
                break
        cards = filtered

    if not cards:
        if append and existing:
            return jsonify(
                {
                    "success": True,
                    "flashcards": serialize_doc(existing),
                    "addedCount": 0,
                    "generator": generator,
                    "message": "No additional unique study concepts were found in this material.",
                }
            ), 200
        raise APIError(
            "This material does not contain enough readable study concepts for flashcards. "
            "Upload text-based notes with explanations or OCR a scanned PDF first.",
            422,
        )

    now = utc_now()
    new_docs = [
        {
            "user": g.user_oid,
            "pdf": pdf["_id"],
            "question": str(c["question"]).strip(),
            "answer": str(c["answer"]).strip(),
            "difficulty": c.get("difficulty") if c.get("difficulty") in _ALLOWED_DIFFICULTIES else "Medium",
            "isLearned": False,
            "createdAt": now,
            "updatedAt": now,
        }
        for c in cards
        if str(c.get("question") or "").strip() and str(c.get("answer") or "").strip()
    ]
    if not new_docs:
        raise APIError("Generated flashcards were invalid.", 502)

    if regenerate and not append and existing:
        db.flashcards.delete_many({"_id": {"$in": [c["_id"] for c in existing]}, "user": g.user_oid, "pdf": pdf["_id"]})

    res = db.flashcards.insert_many(new_docs)
    for doc, oid in zip(new_docs, res.inserted_ids):
        doc["_id"] = oid

    final_deck = existing + new_docs if append else new_docs

    try:
        from services.notification_service import notify_material_prepared

        notify_material_prepared(
            g.user_oid,
            kind="flashcards",
            item_title=pdf.get("title") or pdf.get("fileName") or "Study Material",
            route="/flashcards",
            metadata={"pdfId": str(pdf["_id"]), "count": len(new_docs)},
        )
    except Exception:
        pass
    return (
        jsonify(
            {
                "success": True,
                "flashcards": serialize_doc(final_deck),
                "addedCount": len(new_docs),
                "generator": generator,
            }
        ),
        200,
    )


@flashcard_bp.get("/<pdf_id>")
@require_auth
def get_flashcards(pdf_id: str):
    pdf_oid = to_object_id(pdf_id, "PDF ID")
    cards = list(get_db().flashcards.find({"pdf": pdf_oid, "user": g.user_oid}).sort("createdAt", 1))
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
    if "difficulty" in updates and updates["difficulty"] not in _ALLOWED_DIFFICULTIES:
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
