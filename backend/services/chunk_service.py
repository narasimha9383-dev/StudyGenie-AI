"""Structure-aware, token-configurable semantic chunking and document analysis."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from typing import Any

from core.db import utc_now

# Match sentence boundaries without breaking common abbreviations (e.g., i.e., Fig. 1, decimals 3.14).
_ABBREV_RE = re.compile(r"\b(?:e\.g|i\.e|fig|eq|sec|no|vs|etc|dr|prof|mr|ms|al)\.", re.IGNORECASE)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9(\[])")
_LEGACY_SENTENCE_PATTERN = re.compile(r"[^.!?\n]+[.!?]+|[^.!?\n]+$")

# Approximate token -> character factor for English academic prose (~4 chars/token;
# word-level token counting is used directly for budget decisions).
DEFAULT_TARGET_TOKENS = 500
DEFAULT_OVERLAP_TOKENS = 100


def _estimate_tokens(text: str) -> int:
    """Estimate token count conservatively (1.3 * whitespace words for subword models)."""
    words = len(str(text or "").split())
    return max(0, int(round(words * 1.25)))


def _split_sentences_safe(paragraph: str) -> list[str]:
    """Split a paragraph into sentences while protecting abbreviations, formulas, and tables."""
    text = str(paragraph or "").strip()
    if not text:
        return []
    # Keep Markdown tables intact as a single unit whenever possible.
    if text.startswith("|") and "\n|" in text:
        return [text]
    # Keep formula lines intact.
    if re.search(r"[=≈≤≥√∑∫→]|->", text) and len(text) < 300 and "\n" not in text:
        return [text]

    placeholders: dict[str, str] = {}

    def mask(match: re.Match[str]) -> str:
        key = f"__ABBR_{len(placeholders)}__"
        placeholders[key] = match.group(0)
        return key

    protected = _ABBREV_RE.sub(mask, text)
    parts = _SENTENCE_SPLIT_RE.split(protected)
    sentences: list[str] = []
    for part in parts:
        restored = part
        for key, original in placeholders.items():
            restored = restored.replace(key, original)
        cleaned = restored.strip()
        if cleaned:
            sentences.append(cleaned)
    return sentences or [text]


def detect_heading(raw_line: str) -> dict[str, Any] | None:
    line = str(raw_line or "").strip()
    if not line or len(line) > 120 or line.startswith("|"):
        return None
    md = re.match(r"^(#{1,6})\s+(.*\S)\s*$", line)
    if md:
        return {"text": md.group(2).strip(), "level": len(md.group(1))}
    numbered = re.match(r"^(\d+(?:\.\d+)*)\.?\s+([A-Za-z].{1,98})$", line)
    if numbered and not re.search(r"[.!?]$", line):
        depth = len([p for p in numbered.group(1).split(".") if p])
        # Avoid mistaking numbered list sentences ("1. Mutual Exclusion: At least one...")
        if ":" in numbered.group(2) and len(numbered.group(2).split()) > 6:
            return None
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


def _build_sentence_overlap(units: list[str], overlap_tokens: int) -> list[str]:
    """Select trailing complete sentences/blocks up to ``overlap_tokens`` (never mid-word)."""
    if overlap_tokens <= 0 or not units:
        return []
    picked: list[str] = []
    acc = 0
    for unit in reversed(units):
        # Do not duplicate entire Markdown tables as overlap filler.
        if unit.startswith("|") and "\n|" in unit:
            break
        u_tok = _estimate_tokens(unit)
        if picked and acc + u_tok > overlap_tokens:
            break
        if u_tok > overlap_tokens * 1.5 and picked:
            break
        picked.append(unit)
        acc += u_tok
        if acc >= overlap_tokens:
            break
    picked.reverse()
    return picked


def _fingerprint(text: str) -> str:
    return re.sub(r"\W+", " ", str(text or "").lower()).strip()


def _is_near_duplicate(candidate: str, seen_fps: list[str], threshold: float = 0.92) -> bool:
    fp = _fingerprint(candidate)
    if not fp:
        return True
    if fp in seen_fps:
        return True
    c_words = set(fp.split())
    if len(c_words) < 8:
        return False
    for prev in seen_fps[-12:]:
        p_words = set(prev.split())
        if not p_words:
            continue
        inter = len(c_words & p_words)
        union = len(c_words | p_words)
        if union > 0 and (inter / union) >= threshold:
            return True
    return False


def create_semantic_chunks(
    text: str,
    *,
    pdf_id: Any,
    user_id: Any,
    total_pages: int = 0,
    pages: list[dict[str, Any]] | None = None,
    figures: list[dict[str, Any]] | None = None,
    source: str = "",
    max_characters: int | None = None,
    overlap: int | None = None,
    target_tokens: int = DEFAULT_TARGET_TOKENS,
    overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
) -> list[dict[str, Any]]:
    """Split extracted PDF pages into structure-, table-, and token-aware chunks.

    Default baseline: ``target_tokens=500``, ``overlap_tokens=100`` with sentence-
    and paragraph-boundary overlap. Passing ``max_characters`` / ``overlap``
    explicitly honors legacy character-budget callers.
    """
    use_char_budget = max_characters is not None
    eff_max_chars = int(max_characters) if max_characters is not None else max(1800, int(target_tokens * 5.2))
    eff_target_tokens = max(60, int(target_tokens)) if not use_char_budget else max(60, eff_max_chars // 5)
    eff_overlap_tokens = (
        max(0, int((overlap if overlap is not None else 160) // 5))
        if use_char_budget
        else max(0, min(int(overlap_tokens), eff_target_tokens // 2))
    )

    figures_by_page: dict[int, list[dict[str, Any]]] = {}
    for figure in figures or []:
        fig_pages = (
            figure.get("pages")
            if isinstance(figure.get("pages"), list) and figure.get("pages")
            else [figure.get("page_number")]
        )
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
    doc_name = str(source or "")

    def estimate_page(offset: int) -> int | None:
        if not total_pages:
            return None
        return max(1, int((offset / total_length) * total_pages + 0.999999))

    # Convert each page into structured units preserving Markdown tables and paragraphs.
    stream: list[dict[str, Any]] = []
    cursor = 0
    for unit in page_units:
        page_num = unit["page"]
        paragraphs = re.split(r"\n{2,}", unit["text"])
        for para in paragraphs:
            raw_para = para.strip()
            if not raw_para:
                continue
            # Check if paragraph is a Markdown table block.
            if raw_para.startswith("|") and "\n|" in raw_para:
                stream.append({
                    "kind": "table",
                    "text": raw_para,
                    "page": page_num,
                    "offset": cursor,
                })
                cursor += len(raw_para) + 2
                continue

            lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw_para.splitlines() if ln.strip()]
            para_buf: list[str] = []

            def emit_para_buf() -> None:
                nonlocal cursor
                if not para_buf:
                    return
                joined = " ".join(para_buf).strip()
                para_buf.clear()
                for sent in _split_sentences_safe(joined):
                    stream.append({
                        "kind": "sentence",
                        "text": sent,
                        "page": page_num,
                        "offset": cursor,
                    })
                    cursor += len(sent) + 1

            for line in lines:
                heading = detect_heading(line)
                if heading:
                    emit_para_buf()
                    stream.append({
                        "kind": "heading",
                        "heading": heading,
                        "text": heading["text"],
                        "page": page_num,
                        "offset": cursor,
                    })
                    cursor += len(line) + 1
                    continue
                asset = detect_asset(line)
                if asset:
                    emit_para_buf()
                    stream.append({
                        "kind": "asset",
                        "asset": asset,
                        "text": line,
                        "page": page_num,
                        "offset": cursor,
                    })
                    cursor += len(line) + 1
                    continue
                para_buf.append(line)
            emit_para_buf()
        stream.append({"kind": "page_break", "page": page_num, "text": "", "offset": cursor})

    chunks: list[dict[str, Any]] = []
    seen_fps: list[str] = []

    buf_units: list[str] = []
    buf_pages: list[int] = []
    buf_start = 0
    buf_section = ""
    buf_subsection = ""
    buf_level: int | None = None
    buf_asset: dict[str, str] | None = None
    buf_has_table = False
    section = ""
    subsection = ""
    section_level: int | None = None

    def buf_text() -> str:
        return "\n\n".join(u for u in buf_units if u.strip()).strip()

    def buf_tokens() -> int:
        return _estimate_tokens(buf_text())

    def reset_buf(start_offset: int, page: int | None) -> None:
        nonlocal buf_units, buf_pages, buf_start, buf_section, buf_subsection, buf_level, buf_asset, buf_has_table
        buf_units = []
        buf_pages = [page] if page is not None else []
        buf_start = start_offset
        buf_section = section
        buf_subsection = subsection
        buf_level = section_level
        buf_asset = None
        buf_has_table = False

    def flush(force_keep_heading: bool = False) -> None:
        nonlocal chunks
        body = buf_text()
        if not body:
            return
        if _is_near_duplicate(body, seen_fps):
            if not force_keep_heading:
                return
        seen_fps.append(_fingerprint(body))

        index = len(chunks)
        chunk_id = hashlib.sha1(f"{pdf_id}:{index}:{body}".encode("utf-8")).hexdigest()
        primary_page = buf_pages[0] if buf_pages else estimate_page(buf_start)
        unique_pages = sorted({p for p in buf_pages if p is not None})
        if primary_page is not None and not unique_pages:
            unique_pages = [primary_page]
        page_figs = figures_by_page.get(int(primary_page), []) if primary_page else []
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
        section_title = buf_subsection or buf_section or ""
        content_type = "table" if buf_has_table else (buf_asset["kind"] if buf_asset else "text")
        token_count = _estimate_tokens(body)

        chunks.append(
            {
                "chunkId": chunk_id,
                "index": index,
                "text": body,
                "metadata": {
                    # Required standardized metadata fields
                    "user_id": str(user_id),
                    "pdf_id": str(pdf_id),
                    "document_name": doc_name,
                    "page_number": primary_page,
                    "section_title": section_title,
                    "chunk_id": chunk_id,
                    "extracted_text": body,
                    # Extended traceability
                    "page_numbers_json": json.dumps(unique_pages),
                    "subsection": buf_subsection or "",
                    "parent_section": buf_section or "",
                    "heading_level": buf_level,
                    "content_type": content_type,
                    # Backward-compatible aliases
                    "pdfId": str(pdf_id),
                    "userId": str(user_id),
                    "document_id": str(pdf_id),
                    "source": doc_name,
                    "section": buf_section or "",
                    "page": primary_page,
                    "charStart": buf_start,
                    "charEnd": buf_start + len(body),
                    "tokenCount": token_count,
                    "figure_id": buf_asset["id"] if buf_asset and buf_asset["kind"] == "figure" else "",
                    "table_id": buf_asset["id"] if buf_asset and buf_asset["kind"] == "table" else "",
                    "caption": buf_asset["caption"] if buf_asset else "",
                    "images_json": json.dumps(images_meta),
                },
            }
        )

    def exceeds_budget(candidate_text: str) -> bool:
        if use_char_budget:
            return len(candidate_text) > eff_max_chars
        return _estimate_tokens(candidate_text) > eff_target_tokens

    def add_page(p: int | None) -> None:
        if p is not None and p not in buf_pages:
            buf_pages.append(p)

    # Walk structured stream.
    for item in stream:
        kind = item["kind"]
        item_page = item.get("page")

        if kind == "page_break":
            # Only flush at page boundary when the buffer already holds substantial content
            # (>= 65% of budget), so definitions/examples spanning pages stay together.
            if buf_units:
                if use_char_budget:
                    should_flush = len(buf_text()) >= int(eff_max_chars * 0.65)
                else:
                    should_flush = buf_tokens() >= int(eff_target_tokens * 0.65)
                if should_flush:
                    flush()
                    reset_buf(item["offset"], None)
            continue

        if kind == "heading":
            heading = item["heading"]
            current_body_tokens = buf_tokens()
            # Flush previous section only if it has meaningful body content (not an orphan heading).
            if buf_units and current_body_tokens >= (20 if heading["level"] <= 1 else 60):
                flush()
                reset_buf(item["offset"], item_page)
            elif not buf_units:
                reset_buf(item["offset"], item_page)

            if heading["level"] <= 1:
                section = heading["text"]
                section_level = heading["level"]
                subsection = ""
            else:
                subsection = heading["text"]
                if not section:
                    section_level = heading["level"]
            if not buf_section:
                buf_section = section
            buf_subsection = subsection
            buf_level = section_level
            buf_units.append(heading["text"])
            add_page(item_page)
            continue

        if kind == "asset":
            if not buf_asset:
                buf_asset = item["asset"]
            if not buf_units:
                reset_buf(item["offset"], item_page)
            buf_units.append(item["text"])
            add_page(item_page)
            continue

        piece = item["text"].strip()
        if not piece:
            continue

        if not buf_units:
            reset_buf(item["offset"], item_page)

        candidate = (buf_text() + "\n\n" + piece).strip() if buf_units else piece
        if buf_units and exceeds_budget(candidate):
            prev_units = list(buf_units)
            flush()
            overlap_units = _build_sentence_overlap(prev_units, eff_overlap_tokens)
            # If the table itself is new, attach only preceding context if compact.
            if kind == "table":
                overlap_units = overlap_units[-1:] if overlap_units else []
            reset_buf(item["offset"], item_page)
            buf_units.extend(overlap_units)
            # Ensure even with overlap we still make forward progress.
            if buf_units and exceeds_budget((buf_text() + "\n\n" + piece).strip()):
                buf_units = []
        buf_units.append(piece)
        if kind == "table":
            buf_has_table = True
        add_page(item_page)

    flush()

    for i, chunk in enumerate(chunks):
        chunk["metadata"]["previous_chunk_id"] = chunks[i - 1]["chunkId"] if i > 0 else ""
        chunk["metadata"]["next_chunk_id"] = chunks[i + 1]["chunkId"] if i < len(chunks) - 1 else ""

    return chunks


def analyze_document(text: str) -> dict[str, Any]:
    """Compute lightweight structural analysis & concept graph metadata."""
    normalized = re.sub(r"\s+", " ", str(text or "")).strip()
    sentences = [s.strip() for s in _LEGACY_SENTENCE_PATTERN.findall(normalized) if s.strip()]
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
