"""PDF upload, extraction, OCR fallback, chunking, indexing, and lifecycle service."""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import shutil
import subprocess
import threading
import uuid
from pathlib import Path
from typing import Any

import pymupdf as fitz

from core.blob_storage import delete_blob, download_bytes, is_blob_enabled, upload_bytes
from core.config import (
    FIGURES_UPLOAD_DIR,
    IS_VERCEL,
    OCR_UPLOAD_DIR,
    PDF_UPLOAD_DIR,
    get_embedding_provider_info,
    is_pgvector_enabled,
)
from core.db import get_db, serialize_doc, to_object_id, utc_now
from core.errors import APIError
from services.chunk_service import analyze_document, create_semantic_chunks

logger = logging.getLogger("StudyGenie.PDFService")

TESSERACT_DEFAULT_PATH = r"C:\Program Files\Tesseract-OCR\tesseract.exe"

_IMAGE_STOP_WORDS = set(
    "a an and are as at be by for from how in into is it of on or that the their this to was what when where which with explain about use using working does do describe define why".split()
)
_QUESTION_NOISE = re.compile(
    r"^(?:page\s*\d+|\d+\s*(?:of|/|-)\s*\d+|section\s*[a-z0-9]*|time\s*:|duration\s*:|marks?\s*:|max(?:imum)?\s+marks|answer\s+(?:all|any)|instructions?|university|semester\s+exam(?:ination)?|date\s*:|roll\s*(?:no|number))",
    re.I,
)
_QUESTION_LEAD = re.compile(
    r"^(?:what|why|when|where|which|who|how|define|describe|explain|discuss|compare|differentiate|write|state|list|illustrate|derive|analyse|analyze|evaluate|give|mention)\b",
    re.I,
)

_STAGES = [
    "Reading PDF",
    "Understanding Structure",
    "Creating Semantic Chunks",
    "Building Embeddings",
    "Indexing Vector Database",
    "Analyzing Concepts",
    "Generating Notes",
    "Creating Flashcards",
    "Preparing Quiz",
    "Finding Videos",
    "Building Study Plan",
]


def initial_stages() -> list[dict[str, Any]]:
    return [{"name": name, "status": "pending"} for name in _STAGES]


def _get_retrieval_service():
    if is_pgvector_enabled():
        from core.pgvector_store import get_pgvector_store
        return get_pgvector_store()
    from ai.retrieval.retrieval_service import retrieval_service
    return retrieval_service


def materialize_pdf_path(pdf: dict[str, Any]) -> tuple[Path, bool]:
    """Return a readable local PDF path, downloading from Vercel Blob if needed."""
    raw_path = str(pdf.get("filePath") or "").strip()
    if raw_path:
        candidate = Path(raw_path)
        if candidate.is_file():
            return candidate, False

    blob_ref = pdf.get("blobUrl") or pdf.get("blobPathname")
    if blob_ref and is_blob_enabled():
        data = download_bytes(str(blob_ref))
        PDF_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        temp_name = f"blob-{uuid.uuid4().hex[:12]}.pdf"
        temp_path = PDF_UPLOAD_DIR / temp_name
        temp_path.write_bytes(data)
        return temp_path, True

    raise APIError("The requested PDF file is no longer available.", 404)


def _get_figure_extractor():
    from ai.ingestion.figure_extractor import figure_extractor
    return figure_extractor


def should_use_ocr(text: str, page_count: int) -> bool:
    if os.getenv("OCR_ENABLED", "true").strip().lower() == "false":
        return False
    if not isinstance(page_count, int) or page_count < 1:
        return False
    return len(str(text or "").strip()) < max(1000, page_count * 120)


def _resolve_tesseract() -> str | None:
    configured = os.getenv("TESSERACT_BIN", "").strip()
    for candidate in (configured, TESSERACT_DEFAULT_PATH, shutil.which("tesseract")):
        if candidate and Path(candidate).is_file():
            return str(candidate)
    return None


def extract_text_with_ocr(pdf_path: str | Path, total_pages: int) -> dict[str, Any]:
    tesseract = _resolve_tesseract()
    if not tesseract:
        return {"status": "unavailable", "text": "", "pages": []}

    try:
        max_pages = max(1, int(os.getenv("OCR_MAX_PAGES", "120")))
    except (TypeError, ValueError):
        max_pages = 120
    page_limit = min(int(total_pages or 0), max_pages)
    if page_limit < 1:
        return {"status": "no_pages", "text": "", "pages": []}

    temp_dir = OCR_UPLOAD_DIR / f"{int(utc_now().timestamp())}-{uuid.uuid4().hex[:8]}"
    temp_dir.mkdir(parents=True, exist_ok=True)
    pages: list[dict[str, Any]] = []
    try:
        doc = fitz.open(str(pdf_path))
        try:
            for idx in range(min(len(doc), page_limit)):
                page = doc.load_page(idx)
                pix = page.get_pixmap(dpi=200)
                img_path = temp_dir / f"page-{idx + 1}.png"
                out_base = temp_dir / f"page-{idx + 1}"
                pix.save(str(img_path))
                kwargs: dict[str, Any] = {"timeout": 60, "capture_output": True, "text": True}
                if os.name == "nt":
                    kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                subprocess.run([tesseract, str(img_path), str(out_base), "-l", "eng", "--psm", "6"], check=True, **kwargs)
                txt_path = temp_dir / f"page-{idx + 1}.txt"
                page_text = txt_path.read_text(encoding="utf-8", errors="replace").strip() if txt_path.exists() else ""
                if page_text:
                    pages.append({"page": idx + 1, "text": page_text})
        finally:
            doc.close()

        return {
            "status": "partial" if page_limit < int(total_pages) else "completed",
            "text": "\n\n".join(p["text"] for p in pages),
            "pages": pages,
        }
    except Exception as exc:
        logger.warning("OCR fallback failed: %s", exc)
        return {"status": "failed", "text": "", "pages": []}
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _image_tokens(value: Any) -> set[str]:
    tokens = set()
    for raw in re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).split():
        stem = re.sub(r"(ing|ed|es|s)$", "", raw)
        if len(stem) > 2 and stem not in _IMAGE_STOP_WORDS:
            tokens.add(stem)
    return tokens


def _token_coverage(query: str, candidate: str) -> float:
    q = _image_tokens(query)
    c = _image_tokens(candidate)
    if not q or not c:
        return 0.0
    return len(q & c) / len(q)


def _figure_pages(figure: dict[str, Any]) -> list[int]:
    raw_pages = figure.get("pages") if isinstance(figure.get("pages"), list) else [figure.get("page_number")]
    pages: list[int] = []
    for p in raw_pages:
        try:
            n = int(p)
            if n > 0:
                pages.append(n)
        except (TypeError, ValueError):
            continue
    return pages


def _page_proximity(figure: dict[str, Any], source_pages: list[int]) -> float:
    pages = [int(p) for p in (source_pages or []) if str(p).isdigit()]
    fig_pages = _figure_pages(figure)
    if not pages or not fig_pages:
        return 0.0
    dist = min(abs(fp - sp) for fp in fig_pages for sp in pages)
    if dist == 0:
        return 1.0
    if dist == 1:
        return 0.55
    if dist == 2:
        return 0.2
    return 0.0


def select_relevant_figures(
    *,
    figures: list[dict[str, Any]] | None = None,
    question: str = "",
    retrieved_context: str = "",
    source_pages: list[int] | None = None,
    user_id: Any = None,
    pdf_id: Any = None,
) -> list[dict[str, Any]]:
    if not str(user_id or "").strip() or not str(pdf_id or "").strip():
        return []
    try:
        threshold = min(1.0, max(0.0, float(os.getenv("IMAGE_RELEVANCE_THRESHOLD", "0.70"))))
    except (TypeError, ValueError):
        threshold = 0.70
    try:
        max_results = max(0, int(os.getenv("IMAGE_MAX_RESULTS", "2")))
    except (TypeError, ValueError):
        max_results = 2

    seen: set[str] = set()
    ranked: list[tuple[float, float, str, dict[str, Any]]] = []
    for fig in figures or []:
        if not isinstance(fig, dict) or not fig.get("image_path"):
            continue
        if fig.get("pdf_id") is not None and str(fig["pdf_id"]) != str(pdf_id):
            continue
        key = next(
            (str(fig.get(k) or "").strip().lower() for k in ("figure_id", "checksum", "file_checksum", "image_path") if str(fig.get(k) or "").strip()),
            f"{str(fig.get('caption') or '').strip().lower()}|{','.join(map(str, _figure_pages(fig)))}",
        )
        if key in seen:
            continue
        seen.add(key)

        caption = str(fig.get("caption") or "").strip()
        nearby = str(fig.get("nearby_text") or "").strip()
        section = str(fig.get("section") or fig.get("subsection") or fig.get("section_title") or fig.get("heading") or "").strip()
        combined = f"{caption} {nearby} {section}".strip()
        semantic_score = max(_token_coverage(question, combined), _token_coverage(retrieved_context, combined))
        caption_score = _token_coverage(question, caption)
        nearby_score = _token_coverage(question, nearby)
        proximity = _page_proximity(fig, source_pages or [])

        if not caption and nearby:
            w_sem, w_cap, w_near = 0.60, 0.00, 0.40
        elif caption and not nearby:
            w_sem, w_cap, w_near = 0.60, 0.40, 0.00
        else:
            w_sem, w_cap, w_near = 0.60, 0.20, 0.20

        final_score = min(1.0, w_sem * semantic_score + w_cap * caption_score + w_near * nearby_score)
        if final_score >= threshold:
            enriched = {**fig, "relevance": final_score, "finalScore": final_score}
            ranked.append((final_score, proximity, str(fig.get("figure_id") or ""), enriched))

    ranked.sort(key=lambda item: (-item[0], -item[1], item[2]))
    return [item[3] for item in ranked[:max_results]]


def _clean_question_text(value: Any) -> str:
    text = str(value or "")
    text = re.sub(r"Downloaded from\s+www\.stuhive\.in[^\n]*", " ", text, flags=re.I)
    text = re.sub(r"Prepared By:\s*StuHive\.in", " ", text, flags=re.I)
    text = re.sub(r"--\s*\d+\s+of\s+\d+\s*--", " ", text)
    text = re.sub(r"\s+", " ", text)
    return re.sub(r"^[-:.)\s]+|[-\s]+$", "", text).strip()


def _question_tokens(value: str) -> set[str]:
    ignored = {"what", "which", "explain", "describe", "write", "about", "with", "from", "that", "this"}
    return {w for w in re.findall(r"[a-z][a-z0-9-]{2,}", value.lower()) if w not in ignored}


def _is_valid_extracted_question(question: str) -> bool:
    letters = len(re.findall(r"[a-z]", question, re.I))
    symbols = len(re.findall(r"[^a-z0-9\s,;:()/\'\"?-]", question, re.I))
    return (
        10 <= len(question) <= 600
        and letters / max(len(question), 1) >= 0.45
        and symbols / max(len(question), 1) < 0.12
        and not _QUESTION_NOISE.search(question)
        and (bool(_QUESTION_LEAD.search(question)) or question.endswith("?"))
    )


def _is_duplicate_question(candidate: str, accepted: list[dict[str, Any]]) -> bool:
    left = _question_tokens(candidate)
    for item in accepted:
        right = _question_tokens(item["question"])
        overlap = len(left & right)
        if overlap / max(1, min(len(left), len(right))) >= 0.82:
            return True
    return False


def extract_questions_from_pages(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized_pages = [
        {"page": p.get("page"), "lines": [ln for ln in (_clean_question_text(x) for x in str(p.get("text") or "").splitlines()) if ln]}
        for p in (pages or [])
    ]
    repeated: dict[str, int] = {}
    for p in normalized_pages:
        for line in {ln.lower() for ln in p["lines"] if 3 < len(ln) < 120}:
            repeated[line] = repeated.get(line, 0) + 1

    accepted: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    def commit() -> None:
        nonlocal current
        if not current:
            return
        q = _clean_question_text(current["text"])
        if _is_valid_extracted_question(q) and not _is_duplicate_question(q, accepted):
            accepted.append({"question": q, "sourcePage": current["page"]})
        current = None

    for p in normalized_pages:
        page_num = p["page"]
        for line in p["lines"]:
            if _QUESTION_NOISE.search(line) or repeated.get(line.lower(), 0) >= 3:
                continue
            numbered = re.match(r"^(?:q(?:uestion)?\s*)?\(?\d{1,3}\)?\s*(?:\([a-z]\))?\s*[.)\-:]\s*(.+)$", line, re.I)
            bullet = re.match(r"^[-*]\s*(.+\?)$", line)
            continuation = bool(
                current
                and not re.search(r"[?.!]$", current["text"].strip())
                and re.match(r"^(?:and|or|with|that|which|how|why|when|where)\b", line, re.I)
            )
            standalone = not continuation and (bool(_QUESTION_LEAD.search(line)) or (line.endswith("?") and len(line) >= 10))
            if numbered or bullet or standalone:
                commit()
                current = {"page": page_num, "text": (numbered.group(1) if numbered else (bullet.group(1) if bullet else line))}
            elif current and len(line) > 2:
                current["text"] += f" {line}"
    commit()
    return accepted[:100]


def merge_question_blocks(*groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    accepted: list[dict[str, Any]] = []
    for group in groups:
        for item in group or []:
            q = _clean_question_text(item.get("question") if isinstance(item, dict) else "")
            if q and _is_valid_extracted_question(q) and not _is_duplicate_question(q, accepted):
                accepted.append({**item, "question": q})
                if len(accepted) >= 20:
                    return accepted
    return accepted


def to_public_pdf(pdf: dict[str, Any]) -> dict[str, Any]:
    meta = pdf.get("metadata") or {}
    chroma_status = str((meta.get("chromaSync") or {}).get("status") or "").lower()
    total_pages = int(pdf.get("totalPages") or pdf.get("pageCount") or 0)
    return {
        "_id": str(pdf["_id"]),
        "title": pdf.get("title", ""),
        "fileName": pdf.get("fileName", ""),
        "sourceFile": pdf.get("sourceFile") or pdf.get("fileName", ""),
        "fileType": pdf.get("fileType") or "pdf",
        "pageCount": int(pdf.get("pageCount") or total_pages),
        "totalPages": total_pages,
        "pages": total_pages,
        "size": meta.get("size") or pdf.get("fileSize") or 0,
        "status": pdf.get("status", "awaiting_setup"),
        "indexed": pdf.get("status") == "completed" and chroma_status == "ready",
        "ragReady": pdf.get("status") == "completed" and chroma_status == "ready",
        "createdAt": serialize_doc({"d": pdf.get("createdAt")})["d"],
        "updatedAt": serialize_doc({"d": pdf.get("updatedAt")})["d"],
    }


def upload_pdf(user_oid, file_storage) -> dict[str, Any]:
    if not file_storage or not file_storage.filename:
        raise APIError("No PDF file uploaded", 400)

    ext = Path(file_storage.filename).suffix.lower()
    if ext != ".pdf":
        raise APIError("Only PDF files are allowed.", 400)

    file_bytes = file_storage.read()
    if len(file_bytes) > 20 * 1024 * 1024:
        raise APIError("File size exceeds 20 MB limit.", 400)
    if len(file_bytes) < 5 or file_bytes[:5] != b"%PDF-":
        raise APIError("The uploaded file is not a valid PDF.", 422)

    checksum = hashlib.sha256(file_bytes).hexdigest()
    db = get_db()
    duplicate = db.pdfs.find_one({"user": user_oid, "checksum": checksum})
    if duplicate:
        return duplicate

    unique_name = f"{int(utc_now().timestamp() * 1000)}-{uuid.uuid4().hex[:10]}.pdf"
    dest_path = PDF_UPLOAD_DIR / unique_name
    blob_fields: dict[str, str] = {}
    if is_blob_enabled():
        uploaded = upload_bytes(f"pdfs/{unique_name}", file_bytes, content_type="application/pdf")
        blob_fields = {"blobUrl": uploaded["url"], "blobPathname": uploaded["pathname"]}
        if not IS_VERCEL:
            dest_path.write_bytes(file_bytes)
    else:
        dest_path.write_bytes(file_bytes)

    now = utc_now()
    title = Path(file_storage.filename).stem or "Study Material"
    doc = {
        "user": user_oid,
        "title": title,
        "fileName": unique_name,
        "filePath": str(dest_path),
        **blob_fields,
        "checksum": checksum,
        "fileType": "pdf",
        "sourceFile": file_storage.filename,
        "pageCount": 0,
        "totalPages": 0,
        "status": "awaiting_setup",
        "text": "",
        "extractedText": "",
        "ocrConfidence": None,
        "metadata": {"size": len(file_bytes), "mimeType": file_storage.mimetype or "application/pdf"},
        "createdAt": now,
        "updatedAt": now,
    }
    res = db.pdfs.insert_one(doc)
    doc["_id"] = res.inserted_id
    return doc


def create_learning_plan(setup: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": f"{setup.get('goal') or 'Personalized'} learning plan",
        "focus": setup.get("focusAreas") or ["Everything"],
        "outputs": setup.get("outputTypes") or ["Smart Notes", "Flashcards", "Quiz"],
        "studyTime": setup.get("studyTime") or "1 Hour",
        "deadline": setup.get("deadline"),
        "nextStep": "Review the generated notes, then complete flashcards and a quiz.",
        "stages": [
            "Reading PDF", "Understanding Concepts", "Creating Knowledge Graph",
            "Finding Important Topics", "Generating Notes", "Building Flashcards",
            "Creating Quiz", "Generating Revision Plan", "Almost Ready",
        ],
    }


def ensure_processed(record: dict[str, Any], *, local_path: Path | None = None) -> list[dict[str, Any]]:
    db = get_db()
    processed_pages: list[dict[str, Any]] = []
    ocr_status = "not_needed"
    temp_path: Path | None = None
    is_temp = False
    try:
        if local_path is not None:
            pdf_file = local_path
        else:
            pdf_file, is_temp = materialize_pdf_path(record)
            if is_temp:
                temp_path = pdf_file

        from ai.ingestion.pdf_processor import PDFProcessor

        processor = PDFProcessor()
        ext_result = processor.process_pdf(str(pdf_file))
        if ext_result.get("success"):
            doc_info = ext_result["document"]
            total_pages = int(doc_info["document_info"]["total_pages"] or 0)
            processed_pages = [
                {"page": p["page"], "text": p["text"], "tables": p.get("tables") or [], "has_tables": bool(p.get("has_tables"))}
                for p in doc_info["pages"]
            ]
            full_text = str(doc_info["full_text"] or "").strip()
        else:
            # Fallback to page count inspection for OCR retry on scanned/image-only PDFs.
            doc = fitz.open(str(pdf_file))
            try:
                total_pages = len(doc)
                processed_pages = [{"page": idx + 1, "text": ""} for idx in range(total_pages)]
            finally:
                doc.close()
            full_text = ""

        if should_use_ocr(full_text, total_pages):
            ocr_result = extract_text_with_ocr(pdf_file, total_pages)
            ocr_status = ocr_result["status"]
            if len(ocr_result["text"]) > max(300, int(len(full_text) * 1.1)):
                full_text = ocr_result["text"]
                processed_pages = ocr_result["pages"]
                ocr_status = "partial_used" if ocr_result["status"] == "partial" else "used"

        status = "completed" if full_text else "failed"
        pages_with_text = sum(1 for p in processed_pages if str(p.get("text") or "").strip())
        setup = (record.get("metadata") or {}).get("learningSetup") or {}
        is_q_source = setup.get("documentRole") == "question_source"
        q_blocks = extract_questions_from_pages(processed_pages) if is_q_source else []

        meta = dict(record.get("metadata") or {})
        if full_text:
            meta.pop("processingError", None)
            meta.pop("processingCode", None)
        else:
            meta["processingError"] = "PDF is valid but no readable text could be extracted."
            meta["processingCode"] = "NO_EXTRACTABLE_TEXT"

        meta["extraction"] = {
            "totalPages": total_pages,
            "pagesWithText": pages_with_text,
            "pagesWithoutText": max(0, total_pages - pages_with_text),
            "characters": len(full_text),
            "ocrStatus": ocr_status,
        }
        if is_q_source:
            meta["questionExtraction"] = {
                "status": "completed" if q_blocks else "no_questions",
                "questionCount": len(q_blocks),
                "questionBlocks": q_blocks,
            }

        record.update(
            {
                "text": full_text,
                "extractedText": full_text,
                "totalPages": total_pages,
                "pageCount": total_pages,
                "status": status,
                "questionBlocks": q_blocks if q_blocks else None,
                "metadata": meta,
                "updatedAt": utc_now(),
            }
        )
    except Exception as exc:
        logger.exception("PDF extraction failed for %s", record.get("_id"))
        meta = dict(record.get("metadata") or {})
        meta["processingError"] = "The uploaded file could not be opened as a valid PDF."
        meta["processingCode"] = "PDF_OPEN_FAILED"
        meta["extraction"] = {"totalPages": 0, "pagesWithText": 0, "pagesWithoutText": 0, "characters": 0}
        record.update({"status": "failed", "text": "", "totalPages": 0, "pageCount": 0, "metadata": meta, "updatedAt": utc_now()})
    finally:
        if is_temp and temp_path is not None:
            temp_path.unlink(missing_ok=True)

    db.pdfs.update_one(
        {"_id": record["_id"]},
        {
            "$set": {
                "text": record["text"],
                "extractedText": record.get("extractedText", ""),
                "totalPages": record["totalPages"],
                "pageCount": record["pageCount"],
                "status": record["status"],
                "questionBlocks": record.get("questionBlocks"),
                "metadata": record["metadata"],
                "updatedAt": record["updatedAt"],
            }
        },
    )
    return processed_pages


def process_pdf(pdf_oid, user_oid, setup: dict[str, Any]) -> None:
    db = get_db()
    pdf = db.pdfs.find_one({"_id": pdf_oid, "user": user_oid})
    if not pdf:
        return

    local_path: Path | None = None
    is_temp = False
    try:
        stages = initial_stages()

        def mark(name: str, status: str = "completed", **detail: Any) -> None:
            for s in stages:
                if s["name"] == name:
                    s["status"] = status
                    s["updatedAt"] = utc_now()
                    s.update(detail)
                    break
            db.pdfs.update_one({"_id": pdf_oid}, {"$set": {"metadata.processingStages": stages, "updatedAt": utc_now()}})

        mark("Reading PDF", "processing")
        local_path, is_temp = materialize_pdf_path(pdf)
        pages = ensure_processed(pdf, local_path=local_path)
        mark("Reading PDF", "completed")

        figures: list[dict[str, Any]] = []
        fig_diagnostics: dict[str, Any] = {}
        if pdf["status"] == "completed" and not IS_VERCEL:
            try:
                fig_res = _get_figure_extractor().extract_result(str(local_path), str(pdf_oid))
                figures = [f.to_dict() for f in fig_res.figures]
                fig_diagnostics = {
                    "image_extraction_count": fig_res.accepted,
                    "image_detected_count": fig_res.discovered,
                    "image_failed_count": fig_res.rejected,
                    "cache_hit": fig_res.cache_hit,
                }
            except Exception as exc:
                logger.warning("Figure extraction skipped for %s: %s", pdf_oid, exc)

        meta = dict(pdf.get("metadata") or {})
        meta["figures"] = figures
        meta["imageDiagnostics"] = fig_diagnostics
        db.pdfs.update_one({"_id": pdf_oid}, {"$set": {"metadata": meta, "updatedAt": utc_now()}})

        if pdf["status"] == "completed" and setup.get("documentRole") != "question_source":
            mark("Understanding Structure", "processing")
            analysis = analyze_document(pdf["text"])
            mark("Understanding Structure", "completed")

            mark("Creating Semantic Chunks", "processing")
            chunks = create_semantic_chunks(
                pdf["text"],
                pdf_id=pdf_oid,
                user_id=user_oid,
                total_pages=pdf["totalPages"],
                pages=pages,
                figures=figures,
                source=pdf.get("title", ""),
            )
            mark("Creating Semantic Chunks", "completed", count=len(chunks))

            mark("Building Embeddings", "processing")
            db.documentchunks.delete_many({"pdf": pdf_oid, "user": user_oid})
            if chunks:
                now = utc_now()
                db.documentchunks.insert_many(
                    [
                        {
                            "user": user_oid,
                            "pdf": pdf_oid,
                            "title": pdf.get("title", ""),
                            "chunkId": ch["chunkId"],
                            "index": ch["index"],
                            "text": ch["text"],
                            "metadata": ch["metadata"],
                            "embedding": [],
                            "createdAt": now,
                            "updatedAt": now,
                        }
                        for ch in chunks
                    ]
                )
            emb_provider, emb_dim = get_embedding_provider_info()
            mark("Building Embeddings", "completed", provider=emb_provider, dimension=emb_dim)

            mark("Indexing Vector Database", "processing")
            chroma_sync = {"indexed": 0, "status": "skipped"}
            if chunks:
                try:
                    retrieval = _get_retrieval_service()
                    retrieval.delete_by_pdf(str(pdf_oid), user_id=str(user_oid))
                    payload = [
                        {
                            "pdf_id": str(pdf_oid),
                            "chunk_id": ch["chunkId"],
                            "content": ch["text"],
                            "metadata": {
                                **ch["metadata"],
                                "pdf_id": str(pdf_oid),
                                "user_id": str(user_oid),
                                "chunk_id": ch["chunkId"],
                                "title": pdf.get("title", ""),
                            },
                        }
                        for ch in chunks
                    ]
                    retrieval.add_chunks(payload)
                    chroma_sync = {"indexed": len(payload), "status": "ready"}
                except Exception as exc:
                    logger.exception("ChromaDB indexing failed for %s", pdf_oid)
                    chroma_sync = {"indexed": 0, "status": "failed"}
                    meta["processingCode"] = "VECTOR_STORE_FAILED"
                    meta["processingError"] = f"Vector store update failed: {exc}"
            mark(
                "Indexing Vector Database",
                "failed" if chroma_sync["status"] == "failed" else "completed",
                indexedChunks=chroma_sync["indexed"],
            )

            mark("Analyzing Concepts", "processing")
            nodes = [{"id": c["term"], "label": c["term"], "weight": c["count"]} for c in analysis["concepts"][:12]]
            edges = analysis["relationships"]
            kg = {"nodeCount": len(nodes), "edgeCount": len(edges), "nodes": nodes, "edges": edges}
            mark("Analyzing Concepts", "completed")

            outputs = set(setup.get("outputTypes") or [])
            mark("Generating Notes", "ready" if outputs & {"Smart Notes", "Handwritten Notes", "Revision Notes"} else "skipped")
            mark("Creating Flashcards", "ready" if "Flashcards" in outputs else "skipped")
            mark("Preparing Quiz", "ready" if "Quiz" in outputs else "skipped")
            mark("Finding Videos", "ready" if "Video Recommendations" in outputs else "skipped")
            mark("Building Study Plan", "ready")

            meta.update(
                {
                    "analysis": analysis,
                    "chromaSync": chroma_sync,
                    "semanticIndex": {
                        "provider": emb_provider,
                        "dimension": emb_dim,
                        "chunkCount": len(chunks),
                        "indexedAt": utc_now(),
                    },
                    "knowledgeGraph": kg,
                    "processingStages": stages,
                    "pipelineStatus": "ready",
                }
            )
            db.pdfs.update_one({"_id": pdf_oid}, {"$set": {"metadata": meta, "updatedAt": utc_now()}})
            try:
                from services.notification_service import notify_material_prepared

                notify_material_prepared(
                    user_oid,
                    kind="pdf",
                    item_title=pdf.get("title") or pdf.get("fileName") or "Study Material PDF",
                    route="/library",
                    metadata={"pdfId": str(pdf_oid)},
                )
            except Exception as notif_exc:
                logger.warning("PDF ready notification skipped: %s", notif_exc)
        elif pdf["status"] != "completed":
            meta["pipelineStatus"] = "failed"
            db.pdfs.update_one({"_id": pdf_oid}, {"$set": {"metadata": meta, "updatedAt": utc_now()}})
        else:
            meta["pipelineStatus"] = "ready"
            meta["chromaSync"] = {"indexed": 0, "status": "skipped"}
            db.pdfs.update_one({"_id": pdf_oid}, {"$set": {"metadata": meta, "updatedAt": utc_now()}})
    except Exception as exc:
        logger.exception("Background PDF processing failed for %s", pdf_oid)
        db.pdfs.update_one(
            {"_id": pdf_oid, "user": user_oid},
            {
                "$set": {
                    "status": "failed",
                    "metadata.pipelineStatus": "failed",
                    "metadata.processingCode": "PROCESSING_FAILED",
                    "metadata.processingError": str(exc)[:500],
                    "updatedAt": utc_now(),
                }
            },
        )
    finally:
        if is_temp and local_path is not None:
            local_path.unlink(missing_ok=True)


def setup_pdf(pdf_id: str, user_oid, setup: dict[str, Any]) -> dict[str, Any]:
    if not setup or not setup.get("goal") or not setup.get("level") or not setup.get("explanationStyle"):
        raise APIError("Study goal, learning level, and explanation style are required.", 400)

    db = get_db()
    pdf_oid = to_object_id(pdf_id, "pdf id")
    pdf = db.pdfs.find_one({"_id": pdf_oid, "user": user_oid})
    if not pdf:
        raise APIError("PDF not found", 404)
    if pdf.get("status") == "processing":
        raise APIError("This PDF is already being processed.", 409)

    learning_plan = create_learning_plan(setup)
    meta = dict(pdf.get("metadata") or {})
    meta.update(
        {
            "learningSetup": setup,
            "learningPlan": learning_plan,
            "processingStages": initial_stages(),
            "pipelineStatus": "processing",
        }
    )
    meta.pop("processingError", None)
    meta.pop("processingCode", None)

    db.pdfs.update_one(
        {"_id": pdf_oid},
        {"$set": {"status": "processing", "metadata": meta, "updatedAt": utc_now()}},
    )
    db.users.update_one(
        {"_id": user_oid},
        {
            "$set": {
                "learningPreferences": {
                    "level": setup["level"],
                    "explanationStyle": setup["explanationStyle"],
                    "outputLanguage": setup.get("outputLanguage") or "English",
                    "aiPersonality": setup.get("aiPersonality") or "Friendly Teacher",
                }
            }
        },
    )

    if IS_VERCEL:
        process_pdf(pdf_oid, user_oid, setup)
    else:
        thread = threading.Thread(target=process_pdf, args=(pdf_oid, user_oid, setup), daemon=True)
        thread.start()

    updated = db.pdfs.find_one({"_id": pdf_oid})
    return {"pdf": updated, "learningPlan": learning_plan, "generated": {}, "pipeline": None}


def get_all_pdfs(user_oid) -> list[dict[str, Any]]:
    rows = list(get_db().pdfs.find({"user": user_oid}).sort("createdAt", -1))
    return [to_public_pdf(row) for row in rows]


def get_pdf_by_id(pdf_id: str, user_oid) -> dict[str, Any]:
    pdf_oid = to_object_id(pdf_id, "pdf id")
    pdf = get_db().pdfs.find_one({"_id": pdf_oid, "user": user_oid})
    if not pdf:
        raise APIError("PDF not found", 404)
    return pdf


def get_ready_pdf(pdf_id: str, user_oid) -> dict[str, Any]:
    pdf = get_pdf_by_id(pdf_id, user_oid)
    if pdf.get("status") == "awaiting_setup":
        raise APIError("Complete the AI study setup before generating resources.", 409)
    if pdf.get("status") != "completed" or not pdf.get("text"):
        ensure_processed(pdf)
    if pdf.get("status") != "completed" or not pdf.get("text"):
        raise APIError(
            "This PDF contains no machine-readable text. Handwritten or scanned PDFs require OCR before answers can be retrieved.",
            422,
        )
    return pdf


def get_pdf_download(pdf_id: str, user_oid) -> tuple[Path | bytes, str]:
    pdf = get_pdf_by_id(pdf_id, user_oid)
    safe_title = re.sub(r"[^a-z0-9_-]+", "-", str(pdf.get("title") or "study-material"), flags=re.I).strip("-")[:80] or "study-material"
    raw_path = str(pdf.get("filePath") or "").strip()
    if raw_path:
        file_path = Path(raw_path).resolve()
        try:
            file_path.relative_to(PDF_UPLOAD_DIR.resolve())
        except ValueError as exc:
            raise APIError("The stored PDF path is invalid.", 500) from exc
        if file_path.is_file():
            return file_path, f"{safe_title}.pdf"

    blob_ref = pdf.get("blobUrl") or pdf.get("blobPathname")
    if blob_ref and is_blob_enabled():
        return download_bytes(str(blob_ref)), f"{safe_title}.pdf"

    raise APIError("The requested PDF is no longer available.", 404)


def get_processing_status(pdf_id: str, user_oid) -> dict[str, Any]:
    pdf = get_pdf_by_id(pdf_id, user_oid)
    meta = pdf.get("metadata") or {}
    extraction = meta.get("extraction") or {}
    semantic = meta.get("semanticIndex") or {}
    chroma = meta.get("chromaSync") or {}
    stages = meta.get("processingStages") or []
    active_stage = next((s.get("name") for s in stages if s.get("status") == "processing"), None)
    q_ext = meta.get("questionExtraction")
    kg = meta.get("knowledgeGraph")

    return {
        "success": pdf.get("status") != "failed",
        "pdfId": str(pdf["_id"]),
        "filename": pdf.get("fileName"),
        "fileType": pdf.get("fileType") or "pdf",
        "sourceFile": pdf.get("sourceFile") or pdf.get("fileName"),
        "status": pdf.get("status"),
        "pipelineStatus": meta.get("pipelineStatus") or pdf.get("status"),
        "stage": active_stage,
        "stages": serialize_doc({"s": stages})["s"],
        "pages": extraction.get("totalPages") or pdf.get("pageCount") or pdf.get("totalPages") or 0,
        "pagesWithText": extraction.get("pagesWithText") or 0,
        "pagesWithoutText": extraction.get("pagesWithoutText") or 0,
        "characters": extraction.get("characters") or len(pdf.get("text") or ""),
        "ocrStatus": extraction.get("ocrStatus") or "not_recorded",
        "chunks": semantic.get("chunkCount") or 0,
        "embeddings": semantic.get("chunkCount") or 0,
        "vectorsStored": chroma.get("indexed") or 0 if chroma.get("status") == "ready" else 0,
        "vectorStoreStatus": chroma.get("status") or "pending",
        "questionExtraction": {"status": q_ext.get("status"), "questionCount": q_ext.get("questionCount") or 0} if q_ext else None,
        "error": (
            {"code": meta.get("processingCode") or "PROCESSING_FAILED", "message": meta.get("processingError") or "PDF processing failed."}
            if pdf.get("status") == "failed"
            else None
        ),
        "graph": {"nodes": kg.get("nodeCount"), "edges": kg.get("edgeCount")} if kg else None,
    }


def delete_pdf(pdf_id: str, user_oid) -> dict[str, str]:
    db = get_db()
    pdf = get_pdf_by_id(pdf_id, user_oid)
    pdf_oid = pdf["_id"]

    # Remove uploaded PDF file / Vercel Blob.
    file_path = Path(pdf.get("filePath") or "")
    if file_path.is_file():
        file_path.unlink(missing_ok=True)
    delete_blob(pdf.get("blobUrl") or pdf.get("blobPathname"))

    # Remove generated PDFs linked to Notes for this PDF.
    for note in db.notes.find({"pdf": pdf_oid, "user": user_oid}, {"pdfPath": 1, "blobUrl": 1, "blobPathname": 1}):
        if note.get("pdfPath"):
            Path(note["pdfPath"]).unlink(missing_ok=True)
        delete_blob(note.get("blobUrl") or note.get("blobPathname"))

    # Remove cached extracted figures if no other user's PDF shares the same checksum.
    checksum = pdf.get("checksum")
    if checksum and db.pdfs.count_documents({"checksum": checksum, "_id": {"$ne": pdf_oid}}) == 0:
        shutil.rmtree(FIGURES_UPLOAD_DIR / checksum, ignore_errors=True)

    # Remove ChromaDB vectors for this PDF/user.
    try:
        _get_retrieval_service().delete_by_pdf(str(pdf_oid), user_id=str(user_oid))
    except Exception as exc:
        logger.warning("Chroma vector cleanup skipped for %s: %s", pdf_oid, exc)

    # Invalidate cached RAG answers referencing this PDF.
    try:
        from services.rag_bridge import invalidate_pdf_cache
        invalidate_pdf_cache(str(pdf_oid))
    except Exception:
        pass

    db.notes.delete_many({"pdf": pdf_oid, "user": user_oid})
    db.quizzes.delete_many({"pdf": pdf_oid, "user": user_oid})
    db.flashcards.delete_many({"pdf": pdf_oid, "user": user_oid})
    db.chats.delete_many({"pdf": pdf_oid, "user": user_oid})
    db.documentchunks.delete_many({"pdf": pdf_oid, "user": user_oid})
    db.pdfs.delete_one({"_id": pdf_oid, "user": user_oid})

    return {"message": "PDF deleted successfully"}
