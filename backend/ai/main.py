import json
import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = Path(__file__).resolve().parents[1]

for path in (PROJECT_ROOT, BACKEND_ROOT):
    path_str = str(path)
    if path_str not in sys.path:
        sys.path.insert(0, path_str)

try:
    from dotenv import load_dotenv

    env_file = BACKEND_ROOT / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=False)
except Exception:
    pass

def _is_refusal_answer(answer: str) -> bool:
    """Return True if answer represents a refusal or insufficient evidence response."""
    if not answer or not isinstance(answer, str):
        return True
    text = answer.strip().lower()
    return bool(
        "couldn't find enough information" in text
        or "could not find enough information" in text
        or "not enough information in the provided" in text
        or "does not contain enough information" in text
        or "do not contain enough information" in text
        or "insufficient information" in text
        or "insufficient context" in text
        or "cannot answer this based on the provided" in text
        or "can't answer this based on the provided" in text
    )

_SUPPORT_STOP_WORDS = {
    "about", "according", "answer", "answers", "below", "describe",
    "does", "explain", "following", "from", "important", "material",
    "please", "question", "questions", "study", "that", "the", "their",
    "these", "this", "those", "what", "when", "where", "which", "who",
    "with", "write", "would", "your",
}

def _support_terms(value: Any) -> set[str]:
    """Return distinctive, exact-match terms for conservative grounding checks."""
    return {
        term
        for term in re.findall(r"[a-z0-9]{4,}", str(value or "").lower())
        if term not in _SUPPORT_STOP_WORDS
    }

def _all_source_terms(chunks: list[Dict[str, Any]], fallback_content: str = "") -> set[str]:
    text = " ".join(
        str(chunk.get("text") or chunk.get("content") or "")
        for chunk in chunks
        if isinstance(chunk, dict)
    )
    return _support_terms(text or fallback_content)

def _has_source_support(value: Any, source_terms: set[str], minimum_ratio: float = 0.4) -> bool:
    """Require several exact source terms instead of trusting model output."""
    terms = _support_terms(value)
    if not terms or not source_terms:
        return False

    matched = len(terms & source_terms)
    minimum_matches = min(2, len(terms))
    return (matched >= minimum_matches and (matched / len(terms)) >= minimum_ratio)

def _is_source_supported(
    item: Dict[str, Any],
    chunks: list[Dict[str, Any]],
    fallback_content: str = "",
    require_question: bool = True,
) -> bool:
    """Reject an item when its answer (or generated question) lacks PDF support."""
    if not isinstance(item, dict):
        return False

    source_terms = _all_source_terms(chunks, fallback_content)
    if not _has_source_support(item.get("answer"), source_terms):
        return False

    if require_question and not _has_source_support(
        item.get("question"), source_terms, minimum_ratio=0.34,
    ):
        return False

    key_points = item.get("key_points") or []
    if isinstance(key_points, list):
        return all(
            _has_source_support(point, source_terms, minimum_ratio=0.34)
            for point in key_points
            if str(point or "").strip()
        )

    return True

def _is_quiz_source_supported(
    item: Dict[str, Any],
    chunks: list[Dict[str, Any]],
    fallback_content: str = "",
) -> bool:
    """Validate every displayed quiz field against the uploaded material."""
    if not isinstance(item, dict):
        return False

    source_terms = _all_source_terms(chunks, fallback_content)
    options = item.get("options")
    explanation = str(item.get("explanation") or "").strip()

    if not isinstance(options, list) or len(options) != 4 or not explanation:
        return False

    return (
        _has_source_support(item.get("question"), source_terms, 0.34)
        and _has_source_support(item.get("answer"), source_terms)
        and _has_source_support(explanation, source_terms, 0.34)
        and all(_has_source_support(option, source_terms, 0.34) for option in options)
    )

def _source_pages(item: Dict[str, Any], chunks: list[Dict[str, Any]]) -> list[int]:
    """Return only pages with exact source-term evidence for an item."""
    if not item or not isinstance(item, dict):
        return []

    # If the item explicitly refused or had insufficient context, attach NO source pages
    if item.get("rag_supported") is False or item.get("mode") == "insufficient_context":
        return []

    answer_text = str(item.get("answer") or "").strip()
    if not answer_text or _is_refusal_answer(answer_text):
        return []

    # Claims must come from the actual answer/explanation, NEVER from the question text alone!
    evidence_text = " ".join([
        answer_text,
        str(item.get("explanation") or ""),
        " ".join(str(point) for point in item.get("key_points") or []),
    ])
    terms = _support_terms(evidence_text)
    if not terms:
        return []

    ranked: list[tuple[int, int]] = []

    for chunk in chunks:
        if not isinstance(chunk, dict):
            continue

        chunk_terms = _support_terms(chunk.get("text") or chunk.get("content") or "")
        overlap = len(terms & chunk_terms)
        metadata = chunk.get("metadata") or {}
        page = metadata.get("page_number") or metadata.get("page")

        # Require meaningful evidence: at least 2 distinct support terms and a valid positive page
        if overlap < 2 or page is None:
            continue

        try:
            page_int = int(page)
            if page_int <= 0:
                continue
            ranked.append((overlap, page_int))
        except (TypeError, ValueError):
            continue

    return sorted({page for _, page in sorted(ranked, reverse=True)[:3]})

def _source_records(chunks: list[Dict[str, Any]]) -> list[Dict[str, Any]]:
    """Expose only source metadata supplied by ingestion; never invent it."""
    records = []
    seen = set()

    for chunk in chunks:
        metadata = chunk.get("metadata") or {}

        text = str(chunk.get("text") or chunk.get("content") or "").strip()

        if not text:
            continue

        pdf_id = metadata.get("pdf_id") or chunk.get("pdf_id")
        chunk_id = metadata.get("chunk_id") or chunk.get("chunk_id")
        page = metadata.get("page_number") or metadata.get("page")

        key = (
            str(pdf_id),
            str(chunk_id),
            str(page),
            metadata.get("source") or metadata.get("file_name"),
        )

        if key in seen:
            continue

        seen.add(key)

        asset_type = str(metadata.get("type") or metadata.get("asset_type") or "text").lower()

        records.append({
            "pdf_id": str(pdf_id) if pdf_id is not None else None,
            "chunk_id": str(chunk_id) if chunk_id is not None else None,
            "page_number": page,
            "document_name": (
                metadata.get("source")
                or metadata.get("file_name")
                or metadata.get("title")
            ),
            "source_type": "PDF_RAG",
            "asset_type": asset_type,
            "caption": metadata.get("caption") or None,
        })

        try:
            images = json.loads(metadata.get("images_json") or "[]")
        except (TypeError, ValueError, json.JSONDecodeError):
            images = []

        for image in images if isinstance(images, list) else []:
            image_path = (image.get("image_path") if isinstance(image, dict) else None)

            image_key = ("image", image.get("image_id"), image_path)

            if not image_path or image_key in seen:
                continue

            seen.add(image_key)

            records.append({
                "pdf_id": str(pdf_id) if pdf_id is not None else None,
                "chunk_id": str(chunk_id) if chunk_id is not None else None,
                "page_number": image.get("page_number") or page,
                "document_name": (metadata.get("source") or metadata.get("title")),
                "source_type": "PDF_RAG",
                "asset_type": image.get("image_type") or "image",
                "caption": (image.get("caption") or metadata.get("caption") or None),
                "image_id": image.get("image_id"),
                "image_path": image_path,
                "width": image.get("width"),
                "height": image.get("height"),
            })

    return records

# Descriptive Q&A orchestration

_PLACEHOLDER_MARKERS = (
    "could not generate an answer",
    "could not prepare the question",
    "uploaded study material is empty",
    "insufficient information in the uploaded material",
)

def _qa_answer_max_tokens() -> int:
    """Per-answer token cap for the batch Q&A path."""
    try:
        return max(256, int(os.getenv("RAG_QA_ANSWER_MAX_TOKENS", "800")))
    except (TypeError, ValueError):
        return 800

def _is_placeholder_answer(text: str) -> bool:
    lowered = str(text or "").strip().lower()

    if not lowered:
        return True

    return any(marker in lowered for marker in _PLACEHOLDER_MARKERS)

def _extract_rag_answer(result: Any) -> str:
    """Return a grounded answer string from a RAGService result, else ""."""
    if not isinstance(result, dict):
        return ""

    data = (result.get("data") if result.get("success") is True else result)

    if result.get("success") is False or not isinstance(data, dict):
        return ""

    if data.get("rag_supported") is not True:
        return ""

    answer = str(data.get("answer") or "").strip()

    return ("" if _is_placeholder_answer(answer) else answer)

def _make_rag_service(user_id: str | None):
    """Build a RAGService once per generation."""
    if not user_id:
        return None

    try:
        from core.ai_gateway import is_ai_gateway_enabled
        from core.config import is_pgvector_enabled

        if is_pgvector_enabled() or is_ai_gateway_enabled():
            from services.rag_bridge import _get_rag_service

            return _get_rag_service()

        from ai.generation.rag_service import RAGService

        return RAGService()

    except Exception:
        logging.getLogger("StudyGenie.AI").warning(
            "RAGService unavailable; Q&A will answer from bounded content only."
        )
        return None

def _answer_one_question(generator, rag_service, content, question, source_images, user_id, pdf_id):
    """Answer ONE generated question."""

    answer = ""
    key_points: list = []

    # Primary: RAG
    if rag_service is not None:
        try:
            rag_result = rag_service.ask_question(
                question,
                user_id=user_id,
                pdf_id=pdf_id,
                question_type="10_mark",
                max_answer_tokens=_qa_answer_max_tokens(),
            )

            answer = _extract_rag_answer(rag_result)

        except Exception:
            logging.getLogger("StudyGenie.AI").warning(
                "RAG answering failed for a generated question; using fallback."
            )

    # Fallback: bounded study material
    if not answer:
        single = generator.answer_single(content, question, source_images=source_images)

        candidate = str(single.get("answer") or "").strip()

        if candidate and not _is_placeholder_answer(candidate):
            answer = candidate

            points = single.get("key_points") or []

            if isinstance(points, list):
                key_points = [str(p).strip() for p in points if str(p).strip()]

    if not answer:
        return None

    return {"question": question, "answer": answer, "key_points": key_points}

def _generate_qa_items(
    content,
    chunks,
    requested_count,
    source_questions,
    source_images,
    user_id,
    pdf_id,
):
    """Produce descriptive Q&A items."""

    from ai.generation.qa_generator import QAGenerator

    generator = QAGenerator()

    # Source-question mode
    if source_questions:
        items = []
        rejected = 0
        rag_service = _make_rag_service(user_id) if (user_id and pdf_id) else None
        valid_questions = [
            str(item.get("question") or "").strip()
            for item in source_questions
            if isinstance(item, dict)
            and str(item.get("question") or "").strip()
        ]

        batch_size = max(1, min(5, int(os.getenv("QA_ANSWER_BATCH_SIZE", "3"))))

        for offset in range(0, len(valid_questions), batch_size):
            batch = valid_questions[offset:offset + batch_size]

            batch_items = []
            if rag_service is None:
                try:
                    batch_items = (generator.answer_batch(content, batch) if len(batch) > 1 else [])
                except Exception as error:
                    logging.getLogger("StudyGenie.AI").warning(
                        "Source question batch failed: %s",
                        error,
                    )
                    batch_items = []

            if not batch_items:
                batch_items = []

                for question in batch:
                    try:
                        item = _answer_one_question(
                            generator,
                            rag_service,
                            content,
                            question,
                            source_images,
                            user_id,
                            pdf_id,
                        )

                        if item is not None:
                            batch_items.append(item)

                    except Exception as error:
                        logging.getLogger("StudyGenie.AI").warning(
                            "Source question failed: %s",
                            error,
                        )

            supported_by_question = {}

            for item in batch_items:
                if not isinstance(item, dict):
                    rejected += 1
                    continue

                item_question = str(item.get("question") or "").strip()
                if _is_source_supported(item, chunks, content, require_question=False):
                    supported_by_question.setdefault(item_question, item)
                else:
                    rejected += 1

            # Source-question mode preserves every extracted question. If the
            # supplied material cannot support its answer, make that limitation
            # explicit instead of silently inventing or substituting a question.
            for question in batch:
                supported = supported_by_question.get(question)
                items.append(
                    supported
                    if supported is not None
                    else {
                        "question": question,
                        "answer": (
                            "I couldn't find enough information in the provided "
                            "study material to answer that accurately."
                        ),
                        "key_points": [],
                        "rag_supported": False,
                    }
                )

            print(
                f"[QA-PROGRESS] completed={len(items)} "
                f"total={len(valid_questions)}",
                file=sys.stderr,
                flush=True,
            )

        stats = {
            "mode": "source",
            "requested": len(valid_questions),
            "effective": len(valid_questions),
            "generated": len(valid_questions),
            "answered": len(items) - sum(1 for item in items if item.get("rag_supported") is False),
            "returned": len(items),
            "rejected": rejected,
            "safe_fallbacks": sum(1 for item in items if item.get("rag_supported") is False),
            "batch_size": batch_size,
        }

        return items, stats

    # Generate-from-material mode

    effective = QAGenerator.effective_question_count(requested_count)

    rag_service = _make_rag_service(user_id)

    qgen_ms = 0.0
    answer_ms: list[float] = []

    # Question generation
    _q_start = time.perf_counter()

    questions = generator.generate_questions(content, effective)

    qgen_ms += (time.perf_counter() - _q_start) * 1000

    generated_total = len(questions)

    items: list = []
    seen: set = set()
    rejected = 0
    pending = list(questions)

    max_topup_rounds = 3
    round_index = 0

    batch_size = max(2, min(10, int(os.getenv("QA_ANSWER_BATCH_SIZE", "5"))))

    while True:
        if not pending:
            break

        for start in range(0, len(pending), batch_size):
            batch = pending[start:start + batch_size]

            batch_items: list[dict] = []

            # Single question
            if len(batch) == 1:
                question = batch[0]

                key = generator._dedup_key(question)

                if key and key in seen:
                    continue

                _a_start = time.perf_counter()

                try:
                    item = _answer_one_question(
                        generator,
                        rag_service,
                        content,
                        question,
                        source_images,
                        user_id,
                        pdf_id,
                    )

                    if item is not None:
                        batch_items = [item]

                except Exception as error:
                    logging.getLogger("StudyGenie.AI").warning(
                        "Failed to answer question: %s",
                        error,
                    )

                answer_ms.append((time.perf_counter() - _a_start) * 1000)

            # Batch questions
            else:
                batch_questions = [question for question in batch if generator._dedup_key(question)]

                if not batch_questions:
                    continue

                _a_start = time.perf_counter()

                batch_result = []
                if rag_service is None:
                    try:
                        batch_result = generator.answer_batch(content, batch_questions)

                    except Exception as error:
                        logging.getLogger("StudyGenie.AI").warning(
                            "Batch answer generation failed: %s. "
                            "Falling back to individual answers.",
                            error,
                        )

                        batch_result = []

                    answer_ms.append((time.perf_counter() - _a_start) * 1000)

                # Batch answering with partial fallback support
                batch_items = []
                answered_indices = set()
                if batch_result:
                    for index, item in enumerate(batch_result):
                        if isinstance(item, dict) and item.get("answer"):
                            batch_items.append(item)
                            answered_indices.add(index)

                # Fallback only for questions specifically missing from the batch
                for index, question in enumerate(batch_questions):
                    if index in answered_indices:
                        continue
                    try:
                        _a_start = time.perf_counter()
                        item = _answer_one_question(
                            generator,
                            rag_service,
                            content,
                            question,
                            source_images,
                            user_id,
                            pdf_id,
                        )
                        answer_ms.append((time.perf_counter() - _a_start) * 1000)
                        if item is not None:
                            batch_items.append(item)
                    except Exception as error:
                        logging.getLogger("StudyGenie.AI").warning(
                            "Failed to answer question: %s",
                            error,
                        )

            # Deduplicate + collect
            for item in batch_items:
                question_txt = str(item.get("question") or "").strip()

                key = generator._dedup_key(question_txt)

                if (not question_txt or not key or key in seen):
                    continue

                if not _is_source_supported(item, chunks, content):
                    rejected += 1
                    continue

                seen.add(key)

                items.append(item)

                print(
                    f"[QA-PROGRESS] "
                    f"completed={len(items)} "
                    f"total={effective}",
                    file=sys.stderr,
                    flush=True,
                )

                if len(items) >= effective:
                    break

            if len(items) >= effective:
                break

        # Enough answers
        if (len(items) >= effective or round_index >= max_topup_rounds):
            break

        # Top-up question generation

        round_index += 1

        answered_questions = [item["question"] for item in items]

        _q_start = time.perf_counter()

        pending = generator.generate_questions(
            content,
            effective - len(items),
            avoid=answered_questions + questions,
        )

        qgen_ms += (time.perf_counter() - _q_start) * 1000

        generated_total += len(pending)

        if not pending:
            break

    if not items:
        raise RuntimeError(
            "No source-supported question-answer pairs could be generated "
            "from the uploaded material."
        )

    # Return fewer items when needed; never pad an output with made-up Q&A.
    items = items[:effective]

    stats = {
        "mode": "material",
        "requested": requested_count,
        "effective": effective,
        "generated": generated_total,
        "answered": len(items),
        "returned": len(items),
        "rejected": rejected,
        "target_met": len(items) >= effective,
        "question_generation_ms": int(qgen_ms),
        "answer_attempts": len(answer_ms),
        "answer_total_ms": int(sum(answer_ms)),
        "answer_avg_ms": (int(sum(answer_ms) / len(answer_ms)) if answer_ms else 0),
        "answer_min_ms": (int(min(answer_ms)) if answer_ms else 0),
        "answer_max_ms": (int(max(answer_ms)) if answer_ms else 0),
    }

    return items, stats
