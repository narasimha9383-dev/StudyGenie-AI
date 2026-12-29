"""In-process RAG answering service with TTL caching and provider routing."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections import OrderedDict
from typing import Any

from core.errors import APIError

_CACHE_LOCK = threading.RLock()
_ANSWER_CACHE: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()

_RAG_LOCK = threading.Lock()
_RAG_INSTANCES: dict[str, Any] = {}


def _cache_ttl_s() -> float:
    try:
        return max(1.0, float(os.getenv("RAG_ANSWER_CACHE_TTL_MS", "600000")) / 1000.0)
    except (TypeError, ValueError):
        return 600.0


def _cache_max_entries() -> int:
    try:
        return max(1, int(os.getenv("RAG_ANSWER_CACHE_MAX_ENTRIES", "100")))
    except (TypeError, ValueError):
        return 100


def is_refusal_answer(text: Any) -> bool:
    if not text:
        return True
    return bool(
        re.search(
            r"couldn't find enough information|could not find enough information|"
            r"not enough information in the provided|does not contain enough information|"
            r"do not contain enough information|insufficient information",
            str(text),
            re.I,
        )
    )


def normalize_conversation_history(history: Any) -> list[dict[str, str]]:
    if not isinstance(history, list):
        return []
    result: list[dict[str, str]] = []
    for entry in history[-5:]:
        if not isinstance(entry, dict):
            continue
        q = str(entry.get("question") or "").strip()[:600]
        a = str(entry.get("answer") or "").strip()[:1200]
        if q and a:
            result.append({"question": q, "answer": a})
    return result


class _NoOpReranker:
    """Lightweight reranker for serverless builds without CrossEncoder/PyTorch."""

    def rerank(self, _query: str, results, top_k: int = 5):
        items = list(results or [])
        return items[:max(0, int(top_k))]


def get_configured_provider() -> str:
    from core.ai_gateway import is_ai_gateway_enabled

    if is_ai_gateway_enabled():
        return "gateway"
    provider = os.getenv("LLM_PROVIDER", "qwen").strip().lower()
    if provider in {"gateway", "ai-gateway", "vercel"}:
        return "gateway"
    return "qwen"


def _get_rag_service(provider: str | None = None):
    from ai.generation.llm_service import LLMService
    from ai.generation.rag_service import RAGService
    from core.config import is_pgvector_enabled

    key = (provider or get_configured_provider()).strip().lower()
    if key in {"ai-gateway", "vercel"}:
        key = "gateway"
    use_pgvector = is_pgvector_enabled()
    cache_id = f"{key}:{'pgvector' if use_pgvector else 'chroma'}"
    with _RAG_LOCK:
        svc = _RAG_INSTANCES.get(cache_id)
        if svc is None:
            if use_pgvector:
                from core.pgvector_store import get_pgvector_store

                retrieval = get_pgvector_store()
                reranker = _NoOpReranker()
            else:
                from ai.retrieval.retrieval_service import retrieval_service as retrieval

                reranker = None
            llm = LLMService(provider_override=key if (provider or key == "gateway") else None)
            from ai.generation.web_search_service import WebSearchConfig, WebSearchService

            ws_cfg = WebSearchConfig()
            # Default live chat research ON unless operator explicitly disables ALLOW_ONLINE_SEARCH=false.
            raw_allow = os.getenv("ALLOW_ONLINE_SEARCH")
            if raw_allow is None or not raw_allow.strip():
                ws_cfg.enabled = True
            web_svc = WebSearchService(config=ws_cfg)
            svc = RAGService(
                retrieval_service=retrieval,
                reranker_service=reranker,
                llm_service=llm,
                web_search_service=web_svc,
            )
            svc.allow_online_search = ws_cfg.enabled
            _RAG_INSTANCES[cache_id] = svc
        return svc


def _cache_key(
    user_id: str,
    pdf_id: str | None,
    question: str,
    question_type: str | None,
    provider: str,
    history: list[dict[str, str]],
    pdf_ids: list[str] | None = None,
) -> str:
    normalized = re.sub(r"\s+", " ", question.strip().lower())
    scope = ",".join(sorted({str(p).strip() for p in (pdf_ids or []) if str(p).strip()})) if pdf_ids else str(pdf_id or "")
    digest = hashlib.sha256(
        json.dumps({"question": normalized, "history": history, "provider": provider, "scope": scope}, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return f"{user_id}:{pdf_id or ''}:{question_type or 'normal'}:{digest}"


def invalidate_pdf_cache(pdf_id: str) -> int:
    """Remove all cached RAG answers referencing ``pdf_id`` (used on PDF delete/reindex)."""
    target = str(pdf_id or "").strip()
    if not target:
        return 0
    removed = 0
    with _CACHE_LOCK:
        stale_keys = [
            k for k, (_ts, val) in _ANSWER_CACHE.items()
            if (f":{target}:" in k)
            or (str((val or {}).get("pdfId") or "") == target)
            or any(str(s.get("pdf_id") or "") == target for s in ((val or {}).get("sources") or []) if isinstance(s, dict))
        ]
        for k in stale_keys:
            _ANSWER_CACHE.pop(k, None)
            removed += 1
    return removed


def _cache_get(key: str) -> dict[str, Any] | None:
    ttl = _cache_ttl_s()
    with _CACHE_LOCK:
        entry = _ANSWER_CACHE.get(key)
        if not entry:
            return None
        created_at, val = entry
        if time.monotonic() - created_at > ttl:
            _ANSWER_CACHE.pop(key, None)
            return None
        if not val or val.get("mode") not in {"rag", "rag_enriched", "online_search"} or not (val.get("sources") or val.get("externalSources")):
            _ANSWER_CACHE.pop(key, None)
            return None
        _ANSWER_CACHE.move_to_end(key)
        return val


def _cache_set(key: str, val: dict[str, Any]) -> None:
    if not val or val.get("mode") not in {"rag", "rag_enriched", "online_search"} or not (val.get("sources") or val.get("externalSources")):
        return
    max_entries = _cache_max_entries()
    with _CACHE_LOCK:
        _ANSWER_CACHE[key] = (time.monotonic(), val)
        _ANSWER_CACHE.move_to_end(key)
        while len(_ANSWER_CACHE) > max_entries:
            _ANSWER_CACHE.popitem(last=False)


def answer_question(
    *,
    question: str,
    user_id: str,
    pdf_id: str | None = None,
    pdf_ids: list[str] | None = None,
    question_type: str | None = None,
    llm_provider: str | None = None,
    conversation_history: list[dict[str, str]] | None = None,
    pdf_figures: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    safe_history = normalize_conversation_history(conversation_history)
    clean_pdf_ids = [str(p).strip() for p in (pdf_ids or []) if p is not None and str(p).strip()] or None
    active_provider = (llm_provider or get_configured_provider()).strip().lower()
    key = _cache_key(user_id, pdf_id, question, question_type, active_provider, safe_history, pdf_ids=clean_pdf_ids)
    cached = _cache_get(key)
    if cached:
        return {**cached, "cacheHit": True}

    try:
        rag = _get_rag_service(active_provider if llm_provider else None)
    except Exception as exc:
        raise APIError(f"AI provider configuration error: {exc}", 503, "AI_PROVIDER_UNAVAILABLE", expose=True) from exc

    ask_kwargs: dict[str, Any] = {
        "user_id": str(user_id),
        "pdf_id": str(pdf_id) if pdf_id else None,
        "question_type": question_type,
        "conversation_history": safe_history,
        "pdf_figures": pdf_figures or [],
    }
    if clean_pdf_ids:
        ask_kwargs["pdf_ids"] = clean_pdf_ids

    raw = rag.ask_question(question.strip(), **ask_kwargs)

    if isinstance(raw, dict) and raw.get("success") is False:
        raise APIError(str(raw.get("error") or "AI service unavailable."), 503, "AI_RESPONSE_FAILED", expose=True)

    data = raw.get("data") if isinstance(raw, dict) and raw.get("success") is True else (raw if isinstance(raw, dict) else {})
    answer_text = str(data.get("answer") or "AI response unavailable.")
    raw_mode = str(data.get("mode") or "llm")
    is_general = raw_mode == "general_tutor"
    is_online = raw_mode == "online_search"
    refusal = (not is_general) and (not is_online) and (
        is_refusal_answer(answer_text)
        or raw_mode == "insufficient_context"
        or data.get("rag_supported") is False
    )

    provider_info = rag.llm_service.active_provider_info()
    ext_sources = data.get("external_sources") or ([] if not is_online else (data.get("sources") or []))
    final_mode = (
        "insufficient_context"
        if refusal
        else ("general_tutor" if is_general else ("online_search" if is_online else raw_mode))
    )
    response = {
        "answer": answer_text,
        "mode": final_mode,
        "llm_used": bool(data.get("llm_used") is True),
        "llm_provider": data.get("llm_provider") or provider_info["llm_provider"],
        "llm_model": data.get("llm_model") or provider_info["llm_model"],
        "rag_supported": (not refusal) and (not is_general) and (not is_online) and (data.get("rag_supported") is True),
        "rag_complete": (not refusal) and (not is_general) and (not is_online) and (data.get("rag_complete") is True),
        "sources": [] if (refusal or is_general) else (data.get("sources") or []),
        "externalSources": [] if (refusal or is_general) else ext_sources,
        "crossChecked": bool(data.get("cross_checked") is True),
        "diagrams": [] if refusal else (data.get("diagrams") or []),
        "diagramPlan": data.get("diagram_plan"),
        "diagramDecisions": data.get("diagram_decisions") or [],
        "pdfId": data.get("pdfId") or pdf_id,
        "relatedConcepts": [] if (refusal or is_general or is_online) else (data.get("relatedConcepts") or []),
        "confidence": data.get("confidence"),
        "grounding_score": data.get("grounding_score"),
        "coverage_report": data.get("coverage_report"),
        "citation_accuracy": data.get("citation_accuracy"),
        "is_from_pdf": False if (refusal or is_general or is_online) else bool(data.get("is_from_pdf") is True),
        "retrievalMethod": data.get("retrievalMethod") or "python-rag",
        "answer_source": data.get("answer_source"),
        "questionType": data.get("questionType"),
    }
    _cache_set(key, response)
    return response
