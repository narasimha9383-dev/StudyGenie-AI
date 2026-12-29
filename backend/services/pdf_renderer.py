"""ReportLab PDF renderer for study materials, Q&A, quizzes, and 10-mark exam answers."""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from PIL import Image as PILImage
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import (
    Image as RLImage,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
)

logger = logging.getLogger("StudyGenie.PDFRenderer")

EXAM_FIGURE_TYPES = {"figure", "image", "chart", "diagram", "table"}


def is_refusal_answer(text: Any) -> bool:
    return bool(
        re.search(
            r"couldn't find enough information|could not find enough information|"
            r"not enough information in the provided|does not contain enough information|"
            r"do not contain enough information|insufficient information|cannot find enough information",
            str(text or "").strip(),
            re.I,
        )
    )


def normalize_pdf_text(value: Any) -> str:
    text = str(value or "")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    text = re.sub(r"[\u00ad\u200b\u200c\u200d]", "", text)
    text = re.sub(r"ï¿¾|ï¿½|\ufffd", "-", text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_generated_content(value: Any) -> str:
    """Unwrap structured LLM responses recursively without leaking raw JSON."""
    seen: set[int] = set()

    def walk(item: Any, depth: int = 0) -> str:
        if item is None or depth > 12:
            return ""
        if isinstance(item, str):
            text = re.sub(r"^```(?:json|javascript|python)?\s*", "", item.strip(), flags=re.I)
            text = re.sub(r"\s*```$", "", text, flags=re.I).strip()
            if not text:
                return ""
            try:
                return walk(json.loads(text), depth + 1)
            except Exception:
                pass
            return text.replace("\\n", "\n").replace('\\"', '"')
        if isinstance(item, list):
            return "\n\n".join(filter(None, (walk(x, depth + 1) for x in item)))
        if isinstance(item, dict):
            if id(item) in seen:
                return ""
            seen.add(id(item))
            parts: list[str] = []
            for key in ("answer", "explanation", "content", "text", "summary", "body", "description"):
                if item.get(key) is not None:
                    part = walk(item[key], depth + 1)
                    if part:
                        parts.append(part)
            points = item.get("key_points") or item.get("keyPoints")
            if isinstance(points, list) and points:
                bullets = "\n".join(f"• {walk(p, depth + 1)}" for p in points if walk(p, depth + 1))
                if bullets:
                    parts.append(f"Key points:\n{bullets}")
            if parts:
                return "\n\n".join(parts)
            return "\n\n".join(
                filter(
                    None,
                    (walk(v, depth + 1) for k, v in item.items() if k not in {"sources", "images", "metadata"}),
                )
            )
        return str(item)

    result = walk(value)
    result = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u00ad\u200b\u200c\u200d]", "", result)
    result = re.sub(r"[ \t]+", " ", result)
    result = re.sub(r"\n{3,}", "\n\n", result)
    return result.strip()


def normalize_question_for_pdf(value: Any) -> str:
    q = re.sub(r"\s+in\s+this\s+PDF\s*\??$", "", normalize_pdf_text(value), flags=re.I).strip()
    if not q:
        return "Question?"
    q = q[0].upper() + q[1:]
    return q if q.endswith("?") else f"{q}?"


def is_exam_heading_line(line: str) -> bool:
    return bool(
        re.match(r"^#{1,6}\s+\S", line)
        or re.match(r"^\d+[.)]\s+[A-Za-z]", line)
        or re.match(r"^\*\*[^*]+\*\*:?\s*$", line)
    )


def strip_inline_markdown(value: str) -> str:
    text = normalize_pdf_text(value)
    text = re.sub(r"^#{1,6}\s+", "", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    return text.replace("*", "").strip()


def is_useful_figure_caption(value: Any) -> bool:
    caption = normalize_pdf_text(value)
    if not caption:
        return False
    if re.match(r"^(?:source\s*)?(?:fig(?:ure)?|image|diagram|chart|table)\.?$", caption, re.I):
        return False
    return len(re.sub(r"[^a-z0-9]", "", caption, flags=re.I)) >= 5


def _styles():
    base = getSampleStyleSheet()
    green = colors.HexColor("#12351d")
    dark = colors.HexColor("#222222")
    body_color = colors.HexColor("#333333")
    muted = colors.HexColor("#666666")
    return {
        "brand": ParagraphStyle("Brand", parent=base["Title"], fontName="Helvetica-Bold", fontSize=26, leading=32, alignment=1, textColor=green),
        "cover_sub": ParagraphStyle("CoverSub", parent=base["Heading1"], fontName="Helvetica-Bold", fontSize=19, leading=24, alignment=1, textColor=dark),
        "cover_meta": ParagraphStyle("CoverMeta", parent=base["Normal"], fontName="Helvetica", fontSize=11.5, leading=16, alignment=1, textColor=muted),
        "h1": ParagraphStyle("H1", parent=base["Heading1"], fontName="Helvetica-Bold", fontSize=15, leading=20, textColor=green, spaceBefore=10, spaceAfter=6),
        "h2": ParagraphStyle("H2", parent=base["Heading2"], fontName="Helvetica-Bold", fontSize=12.5, leading=16, textColor=green, spaceBefore=10, spaceAfter=4),
        "h3": ParagraphStyle("H3", parent=base["Heading3"], fontName="Helvetica-Bold", fontSize=11, leading=15, textColor=green, spaceBefore=8, spaceAfter=3),
        "body": ParagraphStyle("Body", parent=base["Normal"], fontName="Helvetica", fontSize=10.5, leading=14.5, textColor=body_color, spaceAfter=4),
        "bullet": ParagraphStyle("Bullet", parent=base["Normal"], fontName="Helvetica", fontSize=10.5, leading=14.5, leftIndent=12, textColor=body_color, spaceAfter=3),
        "caption": ParagraphStyle("Caption", parent=base["Normal"], fontName="Helvetica-Oblique", fontSize=9, leading=12, textColor=muted, spaceAfter=6),
        "source": ParagraphStyle("Source", parent=base["Normal"], fontName="Helvetica", fontSize=9, leading=12, textColor=muted, spaceBefore=4, spaceAfter=8),
    }


def _draw_footer(canvas, doc) -> None:
    canvas.saveState()
    canvas.setFillColor(colors.HexColor("#777777"))
    canvas.setFont("Helvetica", 8.5)
    canvas.drawString(doc.leftMargin, 28, "StudyGenie-AI")
    canvas.drawRightString(doc.pagesize[0] - doc.rightMargin, 28, str(doc.page))
    canvas.restoreState()


def _append_image_flowables(story: list[Any], images: list[dict[str, Any]], max_width: float, st: dict[str, ParagraphStyle]) -> None:
    for image in images or []:
        image_path = image.get("image_path") or image.get("imagePath")
        if not image_path or not Path(image_path).is_file():
            continue
        try:
            with PILImage.open(image_path) as pil_img:
                w, h = pil_img.size
            if w <= 0 or h <= 0:
                continue
            scale = min(max_width / w, 260.0 / h, 1.0)
            story.append(Spacer(1, 4))
            story.append(RLImage(str(image_path), width=w * scale, height=h * scale))
            story.append(Spacer(1, 4))
            if is_useful_figure_caption(image.get("caption")):
                story.append(Paragraph(escape(f"Figure: {normalize_pdf_text(image['caption'])}"), st["caption"]))
        except Exception as exc:
            logger.warning("Failed to embed figure %s: %s", image_path, exc)


def render_study_material_pdf(
    *,
    file_path: str | Path,
    title: str,
    notes: dict[str, Any] | None = None,
    questions: list[dict[str, Any]] | None = None,
    generation_type: str = "qa",
) -> None:
    t0 = time.perf_counter()
    notes = notes or {}
    questions = questions or []
    st = _styles()

    out_path = Path(file_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    doc = SimpleDocTemplate(
        str(out_path),
        pagesize=A4,
        leftMargin=58,
        rightMargin=58,
        topMargin=58,
        bottomMargin=52,
        title=normalize_pdf_text(title or "StudyGenie-AI"),
    )
    avail_width = A4[0] - 116
    story: list[Any] = [Spacer(1, 140), Paragraph("STUDYGENIE-AI", st["brand"]), Spacer(1, 12)]

    subtitle = (
        "Assessment Quiz"
        if generation_type == "quiz"
        else "Comprehensive Study Material" if generation_type == "notes" else "Descriptive Questions & Answers"
    )
    story.append(Paragraph(escape(subtitle), st["cover_sub"]))
    story.append(Spacer(1, 10))
    story.append(Paragraph(escape(f"Subject: {normalize_pdf_text(title)}"), st["cover_meta"]))
    story.append(PageBreak())

    if generation_type == "notes":
        story.append(Paragraph(escape(normalize_pdf_text(notes.get("title") or "1. Study Notes")), st["h1"]))
        if notes.get("summary"):
            story.append(Paragraph("Overview", st["h2"]))
            story.append(Paragraph(escape(normalize_pdf_text(notes["summary"])), st["body"]))
        for sec_idx, section in enumerate(notes.get("sections") or [], start=1):
            if not isinstance(section, dict):
                continue
            heading = normalize_pdf_text(section.get("heading") or f"Section {sec_idx}")
            story.append(Paragraph(escape(f"{sec_idx}. {heading}"), st["h2"]))
            if section.get("explanation"):
                story.append(Paragraph(escape(normalize_pdf_text(section["explanation"])), st["body"]))
            for pt in section.get("key_points") or []:
                cleaned_pt = normalize_generated_content(pt)
                if cleaned_pt:
                    story.append(Paragraph(escape(f"• {cleaned_pt}"), st["bullet"]))
        for label, key in (
            ("Important Concepts", "key_concepts"),
            ("Important Points", "important_points"),
            ("Revision Tips", "revision_tips"),
        ):
            items = notes.get(key) or []
            if items:
                story.append(Paragraph(escape(label), st["h2"]))
                for item in items:
                    if isinstance(item, str):
                        text = item
                    elif isinstance(item, dict):
                        term = normalize_pdf_text(item.get("term") or item.get("name") or item.get("title") or "")
                        detail = normalize_pdf_text(
                            item.get("definition") or item.get("description") or item.get("explanation") or item.get("text") or ""
                        )
                        text = f"{term}: {detail}" if (term and detail) else (term or detail)
                    else:
                        text = str(item)
                    cleaned = normalize_generated_content(text)
                    if cleaned:
                        story.append(Paragraph(escape(f"• {cleaned}"), st["bullet"]))

    if generation_type != "notes" and questions:
        heading_label = "1. Quiz" if generation_type == "quiz" else "1. Questions & Answers"
        story.append(Paragraph(heading_label, st["h1"]))
        for idx, item in enumerate(questions, start=1):
            question = normalize_question_for_pdf(item.get("question"))
            raw_answer = normalize_generated_content(item.get("answer") or item.get("explanation") or item)
            diff_label = f" ({str(item.get('difficulty')).title()})" if (generation_type == "quiz" and item.get("difficulty")) else ""
            story.append(Paragraph(escape(f"Q{idx:02d}{diff_label}"), st["h2"]))
            story.append(Paragraph(escape(question), st["body"]))

            if generation_type == "quiz" and item.get("options"):
                for opt_idx, opt in enumerate(item["options"]):
                    story.append(Paragraph(escape(f"{chr(65 + opt_idx)}) {normalize_pdf_text(opt)}"), st["bullet"]))

            story.append(Paragraph("ANSWER", st["h3"]))
            figures_rendered = False
            for raw_line in raw_answer.splitlines():
                line = raw_line.strip()
                if not line:
                    continue
                if not figures_rendered and re.match(r"^2[.)]\s+(?:point[- ]wise|detailed|main)\s+", line, re.I):
                    _append_image_flowables(story, item.get("images") or [], avail_width, st)
                    figures_rendered = True
                if is_exam_heading_line(line):
                    story.append(Paragraph(escape(strip_inline_markdown(line)), st["h3"]))
                elif re.match(r"^[-*•]\s+", line):
                    story.append(Paragraph(escape(f"• {strip_inline_markdown(re.sub(r'^[-*•]\s+', '', line))}"), st["bullet"]))
                else:
                    story.append(Paragraph(escape(strip_inline_markdown(line)), st["body"]))
            if generation_type == "quiz" and item.get("explanation"):
                exp_text = normalize_generated_content(item["explanation"])
                if exp_text and exp_text.strip() != raw_answer.strip():
                    story.append(Paragraph(escape(f"Explanation: {exp_text}"), st["body"]))
            if not figures_rendered:
                _append_image_flowables(story, item.get("images") or [], avail_width, st)

            key_points = item.get("key_points") or []
            if key_points:
                story.append(Paragraph("Key points:", st["h3"]))
                for kp in key_points:
                    story.append(Paragraph(escape(f"• {normalize_generated_content(kp)}"), st["bullet"]))

            refusal = is_refusal_answer(raw_answer) or item.get("rag_supported") is False or item.get("mode") == "insufficient_context"
            valid_pages = [] if refusal else [int(p) for p in (item.get("source_pages") or []) if str(p).isdigit() and int(p) > 0]
            if valid_pages:
                story.append(Paragraph(escape(f"Source: Uploaded Study Material, p. {', '.join(map(str, valid_pages))}"), st["source"]))

    doc.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer)
    logger.info("PDF rendering completed in %.2fs -> %s", time.perf_counter() - t0, out_path.name)


def render_exam_answer_pdf(
    *,
    file_path: str | Path,
    title: str,
    question: str,
    answer: str,
    sources: list[dict[str, Any]] | None = None,
    source_pages: list[int] | None = None,
) -> None:
    t0 = time.perf_counter()
    st = _styles()
    out_path = Path(file_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    doc = SimpleDocTemplate(
        str(out_path),
        pagesize=A4,
        leftMargin=58,
        rightMargin=58,
        topMargin=58,
        bottomMargin=52,
        title=normalize_pdf_text(title or "Exam Answer"),
    )
    avail_width = A4[0] - 116
    story: list[Any] = [
        Spacer(1, 120),
        Paragraph("STUDYGENIE-AI", st["brand"]),
        Spacer(1, 12),
        Paragraph("Exam Answer (10 Marks)", st["cover_sub"]),
        Spacer(1, 10),
        Paragraph(escape(f"Subject: {normalize_pdf_text(title)}"), st["cover_meta"]),
        PageBreak(),
        Paragraph("Question", st["h1"]),
        Paragraph(escape(normalize_pdf_text(question)), st["body"]),
        Spacer(1, 8),
        Paragraph("Answer", st["h1"]),
    ]

    for raw_line in str(answer or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if is_exam_heading_line(line):
            story.append(Paragraph(escape(strip_inline_markdown(line)), st["h2"]))
        elif re.match(r"^[-*•]\s+", line):
            story.append(Paragraph(escape(f"• {strip_inline_markdown(re.sub(r'^[-*•]\s+', '', line))}"), st["bullet"]))
        else:
            story.append(Paragraph(escape(strip_inline_markdown(line)), st["body"]))

    figures = [
        src
        for src in (sources or [])
        if isinstance(src, dict)
        and str(src.get("asset_type") or "").lower() in EXAM_FIGURE_TYPES
        and (src.get("image_path") or src.get("imagePath"))
        and Path(src.get("image_path") or src.get("imagePath")).is_file()
    ]
    if figures:
        story.append(Paragraph("Figures referenced", st["h2"]))
        _append_image_flowables(story, figures, avail_width, st)

    if not is_refusal_answer(answer):
        valid_pages = [int(p) for p in (source_pages or []) if str(p).isdigit() and int(p) > 0]
        if valid_pages:
            story.append(Paragraph("Source references", st["h2"]))
            story.append(Paragraph(escape(f"Uploaded study material, p. {', '.join(map(str, valid_pages))}"), st["source"]))

    doc.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer)
    logger.info("Exam PDF rendering completed in %.2fs -> %s", time.perf_counter() - t0, out_path.name)
