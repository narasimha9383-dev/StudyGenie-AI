"""Study material generation (Notes, Q&A, Quiz, 10-Mark Exam PDFs)."""

from __future__ import annotations

import base64
import logging
import os
import re
from pathlib import Path
from typing import Any

from core.blob_storage import delete_blob, is_blob_enabled, upload_bytes
from core.config import GENERATED_UPLOAD_DIR, IS_VERCEL
from core.db import get_db, to_object_id, utc_now
from core.errors import APIError
from services.chunk_service import build_bounded_materials_content
from services.pdf_renderer import is_refusal_answer, render_exam_answer_pdf, render_study_material_pdf
from services.pdf_service import (
    extract_questions_from_pages,
    get_ready_pdf,
    materialize_pdf_path,
    merge_question_blocks,
    select_relevant_figures,
)
from services.rag_bridge import answer_question, get_configured_provider

logger = logging.getLogger("StudyGenie.Materials")


def _classify_generation_error(message: str) -> tuple[int, str]:
    text = str(message or "")
    if re.search(r"\b429\b|rate limit|too many requests", text, re.I):
        return 429, "RATE_LIMITED"
    if re.search(r"timed out|timeout|took too long", text, re.I):
        return 504, "LLM_TIMEOUT"
    if re.search(r"not reachable|unavailable|connection (?:refused|failed)|failed to connect", text, re.I):
        return 503, "LLM_UNAVAILABLE"
    return 502, "GENERATION_FAILED"


def _format_notes_markdown(title: str, notes: dict[str, Any]) -> str:
    def fmt_list(items: list[Any]) -> str:
        return "\n".join(
            f"- {item if isinstance(item, str) else (item.get('term') or item.get('text') or str(item))}"
            for item in items
        )

    parts = [f"# {title}"]
    if notes.get("summary"):
        parts.append(f"## Summary\n\n{notes['summary']}")
    for section in notes.get("sections") or []:
        if not isinstance(section, dict):
            continue
        heading = str(section.get("heading") or "Topic").strip()
        sec_lines = [f"## {heading}"]
        if section.get("explanation"):
            sec_lines.append(str(section["explanation"]).strip())
        if section.get("key_points"):
            sec_lines.append(fmt_list(section["key_points"]))
        parts.append("\n\n".join(sec_lines))
    if notes.get("key_concepts"):
        parts.append(f"## Important Concepts\n\n{fmt_list(notes['key_concepts'])}")
    if notes.get("important_points"):
        parts.append(f"## Important Points\n\n{fmt_list(notes['important_points'])}")
    if notes.get("revision_tips"):
        parts.append(f"## Revision Tips\n\n{fmt_list(notes['revision_tips'])}")
    return "\n\n".join(parts)


def _format_question_bank_markdown(title: str, questions: list[dict[str, Any]], generation_type: str = "qa") -> str:
    if generation_type == "qa":
        sections = ["# Questions & Answers", f"Based on: {title}"]
        for idx, item in enumerate(questions, start=1):
            block = [f"## Q{idx}. {item['question']}", f"**Answer:** {item['answer']}"]
            if item.get("key_points"):
                pts = "\n".join(f"- {p}" for p in item["key_points"])
                block.append(f"**Key points:**\n{pts}")
            if item.get("source_pages"):
                block.append(f"**Source:** Uploaded Study Material, p. {', '.join(map(str, item['source_pages']))}")
            sections.append("\n\n".join(block))
        return "\n\n".join(sections)

    sections = ["# Question Bank", f"Based on: {title}"]
    for diff in ("easy", "medium", "hard"):
        entries = [q for q in questions if q.get("difficulty") == diff]
        if not entries:
            continue
        rendered = []
        for item in entries:
            parts = [f"### Q{item['question_number']}. {item['question']}", f"**Answer:** {item['answer']}"]
            if item.get("explanation"):
                parts.append(f"**Explanation:** {item['explanation']}")
            if item.get("source_pages"):
                parts.append(f"**Source:** {', '.join(f'PDF Page {p}' for p in item['source_pages'])}")
            rendered.append("\n\n".join(parts))
        sections.append(f"## {diff.title()} Questions\n\n" + "\n\n---\n\n".join(rendered))
    return "\n\n".join(sections)


def _fallback_notes_from_pdf(pdf: dict[str, Any], content: str) -> dict[str, Any]:
    analysis = (pdf.get("metadata") or {}).get("analysis") or {}
    concepts = [c.get("term") if isinstance(c, dict) else str(c) for c in (analysis.get("concepts") or [])[:10]]
    points = (analysis.get("definitions") or analysis.get("keySentences") or [])[:8]
    summary = " ".join(points[:3]) if points else content[:600]
    return {
        "title": pdf.get("title") or "Study Notes",
        "summary": summary,
        "key_concepts": concepts,
        "important_points": points,
        "revision_tips": ["Review core definitions and practice active recall from the key concepts above."],
    }


def generate_notes_record(pdf_id: str, user_oid) -> dict[str, Any]:
    """Generate structured notes for a PDF (LLM-backed with grounded deterministic fallback)."""
    db = get_db()
    pdf = get_ready_pdf(pdf_id, user_oid)
    existing = db.notes.find_one({"user": user_oid, "pdf": pdf["_id"], "generationType": {"$exists": False}})
    if existing:
        return existing

    chunks = list(db.documentchunks.find({"user": user_oid, "pdf": pdf["_id"]}).sort("index", 1))
    source_chunks = chunks if chunks else [{"text": pdf["text"], "metadata": {"page": 1}}]
    budget = build_bounded_materials_content(source_chunks, max_chars=8000, max_chunks=12)

    notes_data = None
    try:
        from ai.generation.notes_generator import NotesGenerator
        res = NotesGenerator().generate(budget["content"])
        if res.get("success") and isinstance(res.get("data"), dict):
            notes_data = res["data"]
    except Exception as exc:
        logger.warning("LLM notes generation fell back to structured summary: %s", exc)

    if not notes_data:
        notes_data = _fallback_notes_from_pdf(pdf, budget["content"])

    markdown = _format_notes_markdown(pdf.get("title") or "Study Notes", notes_data)
    now = utc_now()
    doc = {
        "user": user_oid,
        "pdf": pdf["_id"],
        "title": f"{pdf.get('title') or 'Study'} Notes",
        "content": markdown,
        "generatedNotes": notes_data,
        "status": "completed",
        "createdAt": now,
        "updatedAt": now,
    }
    res = db.notes.insert_one(doc)
    doc["_id"] = res.inserted_id
    return doc


def generate_exam_answer_pdf(*, raw_pdf_id: str, question_text: str, user_oid) -> dict[str, Any]:
    raw_pdf = get_ready_pdf(raw_pdf_id, user_oid)
    question = re.sub(r"\s+", " ", str(question_text or "")).strip()
    if not question:
        raise APIError("A question is required to generate a 10-mark answer.", 400, "QUESTION_REQUIRED")

    rag = answer_question(
        question=question,
        user_id=str(user_oid),
        pdf_id=str(raw_pdf_id),
        question_type="10_mark",
    )
    answer = str(rag.get("answer") or "").strip()
    if not answer:
        raise APIError("The AI could not generate a 10-mark answer from the uploaded material.", 422, "NO_EXAM_ANSWER")

    refusal = is_refusal_answer(answer) or rag.get("rag_supported") is False
    sources = [] if refusal else (rag.get("sources") or [])
    source_pages = (
        []
        if refusal
        else sorted({int(s["page_number"]) for s in sources if isinstance(s, dict) and str(s.get("page_number", "")).isdigit() and int(s["page_number"]) > 0})
    )

    file_name = f"exam_{user_oid}_{int(utc_now().timestamp() * 1000)}.pdf"
    file_path = GENERATED_UPLOAD_DIR / file_name
    render_exam_answer_pdf(
        file_path=file_path,
        title=raw_pdf.get("title") or "Study Material",
        question=question,
        answer=answer,
        sources=sources,
        source_pages=source_pages,
    )
    blob_meta: dict[str, str] = {}
    if is_blob_enabled():
        uploaded = upload_bytes(f"generated/{file_name}", file_path.read_bytes(), content_type="application/pdf")
        blob_meta = {"blobUrl": uploaded["url"], "blobPathname": uploaded["pathname"]}
        if IS_VERCEL:
            file_path.unlink(missing_ok=True)
    content = f"# {raw_pdf.get('title')}\n\n## Question\n{question}\n\n## 10-Mark Answer\n\n{answer}"
    return {
        "filePath": str(file_path),
        "fileName": file_name,
        **blob_meta,
        "content": content,
        "notes": {},
        "questions": [],
        "sourcePages": source_pages,
        "processing": {
            "mode": rag.get("mode"),
            "retrievalMethod": rag.get("retrievalMethod"),
            "rag_supported": bool(rag.get("rag_supported") is True),
            "rag_complete": bool(rag.get("rag_complete") is True),
            "llm_used": bool(rag.get("llm_used") is True),
            "questionType": rag.get("questionType") or "10_mark",
        },
    }


def generate_question_answer_pdf(
    *,
    raw_pdf_id: str,
    question_pdf_id: str | None,
    question_text: str,
    question_images: list[str],
    user_oid,
    generation_type: str = "qa",
    count: int | None = None,
    note_oid=None,
) -> dict[str, Any]:
    raw_pdf = get_ready_pdf(raw_pdf_id, user_oid)

    db = get_db()
    if not IS_VERCEL and not ((raw_pdf.get("metadata") or {}).get("figures")):
        local_path = None
        is_temp = False
        try:
            from ai.ingestion.figure_extractor import figure_extractor
            local_path, is_temp = materialize_pdf_path(raw_pdf)
            fig_res = figure_extractor.extract_result(str(local_path), str(raw_pdf["_id"]))
            figures = [f.to_dict() for f in fig_res.figures]
            db.pdfs.update_one(
                {"_id": raw_pdf["_id"]},
                {"$set": {"metadata.figures": figures}},
            )
            raw_pdf.setdefault("metadata", {})["figures"] = figures
        except Exception as exc:
            logger.warning("Figure backfill skipped: %s", exc)
        finally:
            if is_temp and local_path is not None:
                local_path.unlink(missing_ok=True)

    question_pdf = get_ready_pdf(question_pdf_id, user_oid) if question_pdf_id else None
    text_questions = extract_questions_from_pages([{"page": None, "text": question_text}]) if question_text.strip() else []
    pdf_questions: list[dict[str, Any]] = []
    if question_pdf:
        pdf_questions = (
            ((question_pdf.get("metadata") or {}).get("questionExtraction") or {}).get("questionBlocks")
            or extract_questions_from_pages([{"page": None, "text": question_pdf.get("text", "")}])
        )
    source_questions = merge_question_blocks(text_questions, pdf_questions)
    if question_pdf and not source_questions:
        raise APIError("No valid questions were detected in the Question Source PDF.", 422, "NO_VALID_QUESTIONS")

    chunks = list(db.documentchunks.find({"user": user_oid, "pdf": raw_pdf["_id"]}).sort("index", 1))
    source_chunks = chunks if chunks else [{"text": raw_pdf["text"], "metadata": {"page": 1}}]
    budget = build_bounded_materials_content(
        source_chunks,
        max_chars=int(os.getenv("NOTES_CONTEXT_MAX_CHARS", os.getenv("RAG_MAX_CONTEXT_CHARS", "16000"))),
        max_chunks=int(os.getenv("NOTES_CONTEXT_MAX_CHUNKS", "24")),
    )
    content = budget["content"]
    if not content:
        raise APIError("The document has no extractable text to generate study material from.", 422, "EMPTY_CONTENT")

    from ai.generation.notes_generator import NotesGenerator
    from ai.generation.quiz_generator import QuizGenerator
    from ai.main import _generate_qa_items, _is_quiz_source_supported, _source_pages

    notes_obj: dict[str, Any] = {}
    questions: list[dict[str, Any]] = []

    if generation_type == "notes":
        res = NotesGenerator().generate(content)
        if not res.get("success"):
            status, code = _classify_generation_error(str(res.get("error") or ""))
            raise APIError(str(res.get("error") or "Notes generation failed."), status, code)
        notes_obj = res.get("data") or {}
    elif generation_type == "qa":
        qa_items, _stats = _generate_qa_items(
            content,
            source_chunks,
            count,
            source_questions,
            question_images,
            str(user_oid),
            str(raw_pdf["_id"]),
        )
        for idx, item in enumerate(qa_items, start=1):
            item["question_number"] = idx
            src_q = source_questions[idx - 1] if idx <= len(source_questions) else {}
            if src_q.get("question"):
                item["question"] = src_q["question"]
            item["source_pages"] = [src_q["sourcePage"]] if src_q.get("sourcePage") else _source_pages(item, source_chunks)
            if note_oid is not None:
                db.notes.update_one(
                    {"_id": note_oid, "user": user_oid},
                    {"$set": {"processing": {"stage": "answer_generation", "completed": idx, "total": len(qa_items), "percent": round((idx / max(len(qa_items), 1)) * 100)}}},
                )
        questions = qa_items
    else:
        if IS_VERCEL:
            mixed_count = max(3, min(20, int(os.getenv("QUESTION_BANK_MIXED_COUNT", "12"))))
            tier_plan: list[tuple[str, int]] = [("Mixed", mixed_count)]
        else:
            tier_plan = [
                ("Easy", max(0, min(int(os.getenv("QUESTION_BANK_EASY_COUNT", "5")), 20))),
                ("Medium", max(0, min(int(os.getenv("QUESTION_BANK_MEDIUM_COUNT", "5")), 20))),
                ("Hard", max(0, min(int(os.getenv("QUESTION_BANK_HARD_COUNT", "5")), 20))),
            ]

        q_num = 1
        last_error_msg = ""
        fallback_items: list[dict[str, Any]] = []
        quiz_gen = QuizGenerator()
        for diff, d_count in tier_plan:
            if not d_count:
                continue
            q_res = quiz_gen.generate(content, count=d_count, difficulty=diff)
            if not q_res.get("success"):
                last_error_msg = str(q_res.get("error") or f"{diff} question generation failed.")
                logger.warning("Quiz tier %s failed: %s", diff, last_error_msg)
                continue
            for item in q_res.get("data") or []:
                options = item.get("options") or []
                ans = item.get("answer", "")
                if isinstance(ans, str) and len(ans) == 1 and ans.upper() in "ABCD":
                    opt_idx = ord(ans.upper()) - ord("A")
                    if opt_idx < len(options):
                        ans = options[opt_idx]
                item_diff = str(item.get("difficulty") or (diff if diff != "Mixed" else "Medium")).strip().lower()
                if item_diff not in {"easy", "medium", "hard"}:
                    item_diff = "medium"
                validated = {**item, "answer": ans, "options": options}
                pages = _source_pages(validated, source_chunks)
                candidate = {
                    "question_number": q_num,
                    "question": str(item.get("question") or "").strip(),
                    "answer": str(ans or "").strip(),
                    "explanation": str(item.get("explanation") or "").strip(),
                    "difficulty": item_diff,
                    "source_pages": pages,
                    "options": options,
                }
                if _is_quiz_source_supported(validated, source_chunks, content):
                    questions.append(candidate)
                    q_num += 1
                else:
                    fallback_items.append(candidate)

        # Keep valid LLM-parsed items if strict token-overlap filtering dropped everything.
        if not questions and fallback_items:
            for idx, item in enumerate(fallback_items, start=1):
                item["question_number"] = idx
                questions.append(item)

        if not questions:
            if last_error_msg:
                status, code = _classify_generation_error(last_error_msg)
                raise APIError(last_error_msg, status, code)
            raise APIError("The PDF was processed, but the AI could not generate enough supported questions.", 422)

    all_figures = (raw_pdf.get("metadata") or {}).get("figures") or []
    for item in questions:
        raw_ans = item.get("answer") or item.get("explanation") or ""
        if is_refusal_answer(raw_ans) or item.get("rag_supported") is False or item.get("mode") == "insufficient_context":
            item["images"] = []
            item["source_pages"] = []
        else:
            item["images"] = select_relevant_figures(
                figures=all_figures,
                question=item.get("question") or "",
                retrieved_context=raw_ans,
                source_pages=item.get("source_pages") or [],
                user_id=user_oid,
                pdf_id=raw_pdf["_id"],
            )

    notes_md = _format_notes_markdown(raw_pdf.get("title") or "Study Material", notes_obj)
    qb_md = _format_question_bank_markdown(raw_pdf.get("title") or "Study Material", questions, generation_type) if questions else ""
    markdown = f"{notes_md}\n\n---\n\n{qb_md}".strip(" -\n")

    file_name = f"notes_{user_oid}_{int(utc_now().timestamp() * 1000)}.pdf"
    file_path = GENERATED_UPLOAD_DIR / file_name
    render_study_material_pdf(
        file_path=file_path,
        title=raw_pdf.get("title") or "Study Material",
        notes=notes_obj,
        questions=questions,
        generation_type=generation_type,
    )
    blob_meta: dict[str, str] = {}
    if is_blob_enabled():
        uploaded = upload_bytes(f"generated/{file_name}", file_path.read_bytes(), content_type="application/pdf")
        blob_meta = {"blobUrl": uploaded["url"], "blobPathname": uploaded["pathname"]}
        if IS_VERCEL:
            file_path.unlink(missing_ok=True)

    source_pages = sorted({int(p) for item in questions for p in (item.get("source_pages") or []) if str(p).isdigit()})
    chroma_sync = (raw_pdf.get("metadata") or {}).get("chromaSync") or {}
    return {
        "filePath": str(file_path),
        "fileName": file_name,
        **blob_meta,
        "content": markdown,
        "notes": notes_obj,
        "questions": questions,
        "sourcePages": source_pages,
        "processing": {
            "pages": raw_pdf.get("totalPages") or 0,
            "characters": len(raw_pdf.get("text") or ""),
            "chunks": len(chunks),
            "embeddings": len(chunks),
            "vectors_stored": chroma_sync.get("indexed", 0) if chroma_sync.get("status") == "ready" else 0,
        },
    }


def list_generated_notes(user_oid) -> list[dict[str, Any]]:
    db = get_db()
    rows = list(
        db.notes.find({"user": user_oid, "pdfPath": {"$exists": True, "$ne": ""}, "status": "completed"}).sort("createdAt", -1)
    )
    pdf_ids = [r["pdf"] for r in rows if r.get("pdf")]
    pdf_map = {p["_id"]: {"_id": p["_id"], "title": p.get("title"), "status": p.get("status")} for p in db.pdfs.find({"_id": {"$in": pdf_ids}})}
    for row in rows:
        if row.get("pdf") in pdf_map:
            row["pdf"] = pdf_map[row["pdf"]]
    return rows


def get_notes(pdf_id: str, user_oid) -> list[dict[str, Any]]:
    pdf_oid = to_object_id(pdf_id, "pdf id")
    return list(get_db().notes.find({"pdf": pdf_oid, "user": user_oid}).sort("createdAt", -1))


def delete_note(note_id: str, user_oid) -> dict[str, str]:
    note_oid = to_object_id(note_id, "note id")
    note = get_db().notes.find_one_and_delete({"_id": note_oid, "user": user_oid})
    if not note:
        raise APIError("Note not found", 404)
    if note.get("pdfPath"):
        Path(note["pdfPath"]).unlink(missing_ok=True)
    delete_blob(note.get("blobUrl") or note.get("blobPathname"))
    return {"message": "Note deleted successfully"}
