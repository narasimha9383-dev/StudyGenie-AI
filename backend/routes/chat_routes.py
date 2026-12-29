"""AI Tutor chat routes (/api/chat)."""

from __future__ import annotations

import re
from typing import Any

from flask import Blueprint, g, jsonify, request

from core.auth import require_auth
from core.db import get_db, serialize_doc, to_object_id, utc_now
from services.rag_bridge import answer_question, get_configured_provider

chat_bp = Blueprint("chat", __name__, url_prefix="/api/chat")

SUPPORTED_PROVIDERS = {"local", "qwen", "gateway"}


def _save_chat(
    *,
    user_oid,
    pdf_id: str | None,
    question: str,
    answer: str,
    sources: list[dict[str, Any]],
    related_concepts: list[str],
    confidence: float | None,
    retrieval_method: str,
) -> None:
    pdf_oid = None
    if pdf_id:
        try:
            pdf_oid = to_object_id(pdf_id, "pdf id")
        except Exception:
            pdf_oid = None

    safe_conf = float(confidence) if isinstance(confidence, (int, float)) else None
    if safe_conf is not None:
        safe_conf = max(0.0, min(1.0, safe_conf))

    now = utc_now()
    get_db().chats.insert_one(
        {
            "user": user_oid,
            "pdf": pdf_oid,
            "question": question.strip(),
            "answer": answer.strip(),
            "sources": sources if isinstance(sources, list) else [],
            "relatedConcepts": related_concepts if isinstance(related_concepts, list) else [],
            "confidence": safe_conf,
            "retrievalMethod": retrieval_method or "unknown",
            "createdAt": now,
            "updatedAt": now,
        }
    )


def _recent_document_context(user_oid, pdf_id: str, limit: int = 3) -> list[dict[str, str]]:
    try:
        pdf_oid = to_object_id(pdf_id, "pdf id")
    except Exception:
        return []
    rows = list(
        get_db().chats.find({"user": user_oid, "pdf": pdf_oid}, {"question": 1, "answer": 1})
        .sort("createdAt", -1)
        .limit(max(1, min(limit, 5)))
    )
    rows.reverse()
    return [
        {"question": str(r.get("question") or "").strip()[:600], "answer": str(r.get("answer") or "").strip()[:1200]}
        for r in rows
        if r.get("question") and r.get("answer")
    ]


@chat_bp.post("/")
@chat_bp.post("")
@require_auth
def chat():
    body = request.get_json(silent=True) or {}
    question = body.get("question")
    if not isinstance(question, str) or not question.strip():
        return jsonify({"success": False, "message": "Question is required"}), 400
    if len(question) > 4000:
        return jsonify({"success": False, "message": "Question is too long. Please keep it under 4,000 characters."}), 413

    q_type_raw = str(body.get("questionType") or "").strip().lower()
    normalized_type = "10_mark" if q_type_raw in {"10_mark", "10-mark", "ten_mark", "10mark"} else None

    provider_raw = str(body.get("llmProvider") or "").strip().lower()
    normalized_provider = provider_raw if provider_raw in SUPPORTED_PROVIDERS else None

    requested_pdf_id = str(body.get("pdfId") or "").strip() or None
    raw_pdf_ids = body.get("pdfIds")
    authorized_pdf_ids: list[str] | None = None
    if isinstance(raw_pdf_ids, list) and raw_pdf_ids:
        oids = []
        for raw_pid in raw_pdf_ids[:10]:
            try:
                oids.append(to_object_id(str(raw_pid).strip(), "pdf id"))
            except Exception:
                continue
        if oids:
            owned = list(get_db().pdfs.find({"_id": {"$in": oids}, "user": g.user_oid}, {"_id": 1}))
            authorized_pdf_ids = [str(doc["_id"]) for doc in owned]
            if not authorized_pdf_ids:
                return jsonify({"success": False, "message": "No authorized PDFs matched pdfIds."}), 403

    norm_q = re.sub(r"[!.?,]+$", "", question.strip().lower())
    if re.match(
        r"^(hi|hello|hey|hii|good morning|good afternoon|good evening|"
        r"how are you|how are you doing|how r u|who are you|thanks|thank you)$",
        norm_q,
    ):
        greeting = "Hi! I’m your StudyGenie tutor. I’m doing well and ready to help—ask me anything about your selected study material."
        _save_chat(
            user_oid=g.user_oid,
            pdf_id=requested_pdf_id,
            question=question,
            answer=greeting,
            sources=[],
            related_concepts=[],
            confidence=1.0,
            retrieval_method="greeting",
        )
        return jsonify(
            {
                "success": True,
                "answer": greeting,
                "mode": "greeting",
                "llm_used": False,
                "llm_provider": get_configured_provider(),
                "llm_model": None,
                "rag_supported": False,
                "rag_complete": False,
                "sources": [],
                "is_from_pdf": False,
                "confidence": 1,
                "pdfId": requested_pdf_id,
                "retrievalMethod": "greeting",
                "questionType": None,
            }
        ), 200

    pdf_figures: list[dict[str, Any]] = []
    fig_lookup_ids = authorized_pdf_ids or ([requested_pdf_id] if requested_pdf_id else [])
    if fig_lookup_ids:
        fig_oids = []
        for raw_pid in fig_lookup_ids[:10]:
            try:
                fig_oids.append(to_object_id(raw_pid, "pdf id"))
            except Exception:
                continue
        if fig_oids:
            for doc in get_db().pdfs.find({"_id": {"$in": fig_oids}, "user": g.user_oid}, {"metadata.figures": 1}):
                figs = ((doc.get("metadata") or {}).get("figures") or [])
                if isinstance(figs, list):
                    for fig in figs:
                        if isinstance(fig, dict):
                            pdf_figures.append(fig)

    history = _recent_document_context(g.user_oid, requested_pdf_id) if requested_pdf_id else []
    result = answer_question(
        question=question.strip(),
        user_id=g.user_id,
        pdf_id=requested_pdf_id,
        pdf_ids=authorized_pdf_ids,
        question_type=normalized_type,
        llm_provider=normalized_provider,
        conversation_history=history,
        pdf_figures=pdf_figures,
    )

    _save_chat(
        user_oid=g.user_oid,
        pdf_id=result.get("pdfId"),
        question=question,
        answer=result["answer"],
        sources=result.get("sources") or [],
        related_concepts=result.get("relatedConcepts") or [],
        confidence=result.get("confidence"),
        retrieval_method=result.get("retrievalMethod") or "unknown",
    )

    return jsonify(
        {
            "success": True,
            "answer": result["answer"],
            "mode": result.get("mode") or "llm",
            "llm_used": result.get("llm_used") is True,
            "llm_provider": result.get("llm_provider") or get_configured_provider(),
            "llm_model": result.get("llm_model"),
            "rag_supported": result.get("rag_supported") is True,
            "rag_complete": result.get("rag_complete") is True,
            "sources": result.get("sources") or [],
            "externalSources": result.get("externalSources") or [],
            "crossChecked": result.get("crossChecked") is True,
            "diagrams": result.get("diagrams") or [],
            "diagramPlan": result.get("diagramPlan"),
            "is_from_pdf": result.get("is_from_pdf") is True,
            "confidence": result.get("confidence"),
            "grounding_score": result.get("grounding_score"),
            "coverage_report": result.get("coverage_report"),
            "pdfId": result.get("pdfId"),
            "retrievalMethod": result.get("retrievalMethod") or "unknown",
            "answer_source": result.get("answer_source"),
            "questionType": result.get("questionType"),
        }
    ), 200


@chat_bp.get("/history")
@require_auth
def history():
    rows = list(get_db().chats.find({"user": g.user_oid}).sort("createdAt", -1))
    return jsonify({"success": True, "history": serialize_doc(rows)}), 200


@chat_bp.delete("/history")
@require_auth
def delete_history():
    res = get_db().chats.delete_many({"user": g.user_oid})
    return jsonify({"success": True, "message": "Chat history deleted successfully.", "deletedCount": res.deleted_count}), 200
