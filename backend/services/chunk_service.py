"""Structure-aware semantic chunking and lightweight document analysis."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from typing import Any

from core.db import utc_now

_SENTENCE_PATTERN = re.compile(r"[^.!?\n]+[.!?]+|[^.!?\n]+$")


def detect_heading(raw_line: str) -> dict[str, Any] | None:
    line = str(raw_line or "").strip()
    if not line or len(line) > 120:
        return None
    md = re.match(r"^(#{1,6})\s+(.*\S)\s*$", line)
    if md:
        return {"text": md.group(2).strip(), "level": len(md.group(1))}
    numbered = re.match(r"^(\d+(?:\.\d+)*)\.?\s+([A-Za-z].{1,98})$", line)
    if numbered and not re.search(r"[.!?]$", line):
        depth = len([p for p in numbered.group(1).split(".") if p])
        return {"text": f"{numbered.group(1)} {numbered.group(2).strip()}", "level": min(depth, 6)}
    if re.match(r"^(chapter|unit|section|part|module|lesson)\b", line, re.I) and len(line) <= 100 and not re.search(r"[.!?]$", line):
        return {"text": line, "level": 1}
    if (
        line == line.upper()
        and re.search(r"[A-Z]", line)
        and len(re.sub(r"[^A-Za-z]", "", line)) >= 3
        and len(line.split()) <= 10
        and not re.search(r"[.!?]$", line)
    ):
        return {"text": line, "level": 2}
    return None


def detect_asset(raw_line: str) -> dict[str, str] | None:
    m = re.match(
        r"^(figure|fig\.?|table|diagram|chart)\s*([0-9]+(?:\.[0-9]+)?)\b\s*[:.\-–]?\s*(.*)$",
        str(raw_line or "").strip(),
        re.I,
    )
    if not m:
        return None
    kind = "table" if re.match(r"^table", m.group(1), re.I) else "figure"
    asset_id = f"{'Table' if kind == 'table' else 'Figure'} {m.group(2)}"
    rest = (m.group(3) or "").strip()
    return {"kind": kind, "id": asset_id, "caption": f"{asset_id}: {rest}" if rest else asset_id}


def create_semantic_chunks(
    text: str,
    *,
    pdf_id: Any,
    user_id: Any,
    total_pages: int = 0,
    pages: list[dict[str, Any]] | None = None,
    figures: list[dict[str, Any]] | None = None,
    source: str = "",
    max_characters: int = 1200,
    overlap: int = 160,
) -> list[dict[str, Any]]:
    """Split extracted PDF pages into structure- and figure-aware retrieval chunks."""
    figures_by_page: dict[int, list[dict[str, Any]]] = {}
    for figure in figures or []:
        fig_pages = figure.get("pages") if isinstance(figure.get("pages"), list) and figure.get("pages") else [figure.get("page_number")]
        for p in fig_pages:
            try:
                page_num = int(p)
            except (TypeError, ValueError):
                continue
            figures_by_page.setdefault(page_num, []).append(figure)

    if pages:
        page_units = [
            {
                "page": int(p["page"]) if isinstance(p, dict) and str(p.get("page", "")).isdigit() else idx + 1,
                "text": str((p.get("text") if isinstance(p, dict) else p) or "").replace("\r", ""),
            }
            for idx, p in enumerate(pages)
        ]
        page_units = [u for u in page_units if u["text"].strip()]
    else:
        flattened = str(text or "").replace("\r", "").strip()
        page_units = [{"page": None, "text": flattened}] if flattened else []

    if not page_units:
        return []

    total_length = max(sum(len(u["text"]) for u in page_units), 1)

    def estimate_page(offset: int) -> int | None:
        if not total_pages:
            return None
        return max(1, int((offset / total_length) * total_pages + 0.999999))

    chunks: list[dict[str, Any]] = []
    cursor = 0
    buffer = ""
    buffer_start = 0
    buffer_page = page_units[0]["page"]
    section = ""
    section_level: int | None = None
    subsection = ""
    buffer_section = ""
    buffer_subsection = ""
    buffer_level: int | None = None
    buffer_asset: dict[str, str] | None = None

    def reset_buffer(start_offset: int, page: int | None) -> None:
        nonlocal buffer, buffer_start, buffer_page, buffer_section, buffer_subsection, buffer_level, buffer_asset
        buffer = ""
        buffer_start = start_offset
        buffer_page = page
        buffer_section = section
        buffer_subsection = subsection
        buffer_level = section_level
        buffer_asset = None

    def flush() -> None:
        body = buffer.strip()
        if not body:
            return
        index = len(chunks)
        chunk_id = hashlib.sha1(f"{pdf_id}:{index}:{body}".encode("utf-8")).hexdigest()
        page_number = buffer_page if buffer_page is not None else estimate_page(buffer_start)
        page_figs = figures_by_page.get(int(page_number), []) if page_number else []
        images_meta = [
            {
                "image_id": fig.get("figure_id"),
                "image_path": fig.get("image_path"),
                "page_number": fig.get("page_number"),
                "image_type": fig.get("figure_kind") or "image",
                "caption": fig.get("caption") or "",
                "bbox": fig.get("bbox"),
                "width": fig.get("width"),
                "height": fig.get("height"),
            }
            for fig in page_figs
        ]
        chunks.append(
            {
                "chunkId": chunk_id,
                "index": index,
                "text": body,
                "metadata": {
                    "pdfId": str(pdf_id),
                    "userId": str(user_id),
                    "pdf_id": str(pdf_id),
                    "user_id": str(user_id),
                    "charStart": buffer_start,
                    "charEnd": buffer_start + len(body),
                    "page": page_number,
                    "page_number": page_number,
                    "tokenCount": len(body.split()),
                    "document_id": str(pdf_id),
                    "chunk_id": chunk_id,
                    "section": buffer_section or "",
                    "subsection": buffer_subsection or "",
                    "parent_section": buffer_section or "",
                    "heading_level": buffer_level,
                    "content_type": buffer_asset["kind"] if buffer_asset else "text",
                    "source": str(source or ""),
                    "figure_id": buffer_asset["id"] if buffer_asset and buffer_asset["kind"] == "figure" else "",
                    "table_id": buffer_asset["id"] if buffer_asset and buffer_asset["kind"] == "table" else "",
                    "caption": buffer_asset["caption"] if buffer_asset else "",
                    "images_json": json.dumps(images_meta),
                },
            }
        )

    for unit in page_units:
        lines = unit["text"].split("\n")
        started = False
        if not buffer:
            reset_buffer(cursor, unit["page"])
        elif buffer_page is None:
            buffer_page = unit["page"]

        for raw_line in lines:
            line = re.sub(r"\s+", " ", raw_line).strip()
            line_len = len(raw_line) + 1
            if not line:
                cursor += line_len
                continue

            heading = detect_heading(line)
            if heading:
                flush()
                if heading["level"] <= 1:
                    section = heading["text"]
                    section_level = heading["level"]
                    subsection = ""
                else:
                    subsection = heading["text"]
                    if not section:
                        section_level = heading["level"]
                reset_buffer(cursor, unit["page"])
                buffer = heading["text"]
                started = True
                cursor += line_len
                continue

            asset = detect_asset(line)
            if asset and not buffer_asset:
                buffer_asset = asset

            pieces = _SENTENCE_PATTERN.findall(line) or [line]
            for piece in pieces:
                sentence = piece.strip()
                if not sentence:
                    continue
                candidate = f"{buffer} {sentence}" if buffer else sentence
                if buffer and len(candidate) > max_characters:
                    flush()
                    tail = buffer[max(0, len(buffer) - overlap):]
                    reset_buffer(max(0, cursor - len(tail)), unit["page"])
                    buffer = f"{tail} {sentence}".strip()
                else:
                    buffer = candidate
                started = True
            cursor += line_len

        if started or buffer.strip():
            flush()
            reset_buffer(cursor, None)

    flush()

    for i, chunk in enumerate(chunks):
        chunk["metadata"]["previous_chunk_id"] = chunks[i - 1]["chunkId"] if i > 0 else ""
        chunk["metadata"]["next_chunk_id"] = chunks[i + 1]["chunkId"] if i < len(chunks) - 1 else ""

    return chunks


def analyze_document(text: str) -> dict[str, Any]:
    """Compute lightweight structural analysis & concept graph metadata."""
    normalized = re.sub(r"\s+", " ", str(text or "")).strip()
    sentences = [s.strip() for s in _SENTENCE_PATTERN.findall(normalized) if s.strip()]
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]

    chapters = [
        ln
        for ln in lines
        if re.match(r"^(chapter|unit|module|lesson|[0-9]+[.)])", ln, re.I)
        or (len(ln) < 90 and re.match(r"^[A-Z][A-Za-z\s:-]{4,}$", ln))
    ][:20]

    stop_words = {
        "this", "that", "with", "from", "have", "will", "which", "when", "where",
        "there", "their", "about", "would", "should", "these", "those", "into",
        "than", "then", "also", "using", "used", "such", "each", "more", "other",
        "been", "being", "they", "them", "your", "what", "does", "data",
    }
    words = [w for w in re.findall(r"[a-z][a-z-]{3,}", normalized.lower()) if w not in stop_words]
    counts = Counter(words)
    concepts = [{"term": term, "count": count} for term, count in counts.most_common(18)]

    definitions = [
        s for s in sentences
        if re.search(r"\b(is defined as|refers to|is called|means|is a|are a)\b", s, re.I)
    ][:12]
    formulas = [
        ln for ln in lines
        if re.search(r"[=≈≤≥√∑∫]|\b(formula|equation|theorem)\b", ln, re.I)
    ][:12]
    algorithms = [
        s for s in sentences
        if re.search(r"\b(algorithm|procedure|step [0-9]|complexity|pseudocode)\b", s, re.I)
    ][:12]
    relationships = [
        {
            "source": c["term"],
            "target": concepts[(idx + 1) % max(len(concepts), 1)]["term"],
            "type": "related",
        }
        for idx, c in enumerate(concepts[:8])
    ]

    difficulty = (
        "Advanced"
        if len(normalized) > 18000 or len(formulas) > 4 or len(algorithms) > 4
        else "Intermediate" if len(normalized) > 7000 else "Beginner"
    )
    return {
        "subject": chapters[0] if chapters else (concepts[0]["term"] if concepts else "Study material"),
        "chapters": chapters,
        "concepts": concepts,
        "definitions": definitions,
        "formulas": formulas,
        "algorithms": algorithms,
        "relationships": relationships,
        "difficulty": difficulty,
        "estimatedReadingMinutes": max(1, (len(words) + 219) // 220),
        "keySentences": sentences[:18],
        "analyzedAt": utc_now(),
    }


def build_bounded_materials_content(
    chunks: list[dict[str, Any]],
    *,
    max_chars: int = 8000,
    max_chunks: int = 12,
) -> dict[str, Any]:
    """Sample evenly across chunks within a deterministic character budget."""
    usable = [
        c for c in (chunks or [])
        if isinstance(c, dict) and isinstance(c.get("text"), str) and c["text"].strip()
    ]
    if not usable:
        return {"content": "", "chunkCountTotal": 0, "chunkCountUsed": 0, "contextChars": 0, "truncated": False}

    target = min(max(1, max_chunks), len(usable))
    if target == len(usable):
        selected = usable
    elif target == 1:
        selected = [usable[0]]
    else:
        indices = sorted({round(i * (len(usable) - 1) / (target - 1)) for i in range(target)})
        selected = [usable[i] for i in indices]

    parts: list[str] = []
    used = 0
    budget = max(500, max_chars)
    truncated = len(selected) < len(usable)

    for chunk in selected:
        meta = chunk.get("metadata") or {}
        page = meta.get("page_number") or meta.get("page")
        label = f"[Page {page}] " if page else ""
        block = f"{label}{chunk['text'].strip()}"
        if used + len(block) + 2 > budget:
            remaining = budget - used
            if remaining >= 200:
                parts.append(block[:remaining].rstrip())
            truncated = True
            break
        parts.append(block)
        used += len(block) + 2

    content = "\n\n".join(parts)
    return {
        "content": content,
        "chunkCountTotal": len(usable),
        "chunkCountUsed": len(parts),
        "contextChars": len(content),
        "truncated": truncated,
    }
