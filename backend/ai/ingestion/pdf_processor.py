"""Safe PDF validation, structure-preserving extraction, and document analysis."""

from __future__ import annotations

import logging
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, cast

import pymupdf as fitz

logger = logging.getLogger(__name__)

_HYPHEN_WRAP_RE = re.compile(r"([A-Za-z]{2,})-\s*\n\s*([a-z]{2,})")
_PAGE_NUMBER_LINE_RE = re.compile(
    r"^(?:page\s*\d+(?:\s*(?:of|/)\s*\d+)?|\d+\s*(?:of|/)\s*\d+|-\s*\d+\s*-|\d{1,4})$",
    re.IGNORECASE,
)
_DIGIT_NORM_RE = re.compile(r"\d+")


class PDFProcessorError(Exception):
    """Base exception for PDF processing failures."""


class InvalidPDFError(PDFProcessorError):
    """Raised when a supplied path is not a valid PDF file."""


class PDFLoadError(PDFProcessorError):
    """Raised when a valid PDF cannot be opened or authenticated."""


def _normalize_hf_line(line: str) -> str:
    """Normalize a candidate header/footer line by stripping extra spaces & digits."""
    collapsed = re.sub(r"\s+", " ", line.strip().lower())
    return _DIGIT_NORM_RE.sub("#", collapsed)


def _repair_hyphenation(text: str) -> str:
    """Rejoin words split across lines with trailing hyphens (e.g. 'sched-\\nuling')."""
    if not text:
        return ""
    return _HYPHEN_WRAP_RE.sub(r"\1\2", text)


def _clean_whitespace(text: str) -> str:
    """Normalize invisible characters while preserving paragraph breaks and tables."""
    if not text:
        return ""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    cleaned = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    # Collapse 3+ consecutive blank lines down to a single paragraph break.
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return "\n".join(line.strip() for line in cleaned.split("\n")).strip()


def _format_table_markdown(rows: List[List[Any]]) -> str:
    """Format extracted PyMuPDF table rows as clean Markdown preserving headers."""
    cleaned_rows: List[List[str]] = []
    max_cols = 0
    for raw_row in rows or []:
        if not raw_row:
            continue
        cells = [re.sub(r"\s+", " ", str(cell or "")).strip().replace("|", "\\|") for cell in raw_row]
        if any(cells):
            cleaned_rows.append(cells)
            max_cols = max(max_cols, len(cells))
    if len(cleaned_rows) < 2 or max_cols < 2:
        return ""
    # Pad uneven rows to consistent width.
    padded = [r + [""] * (max_cols - len(r)) for r in cleaned_rows]
    header = "| " + " | ".join(padded[0]) + " |"
    separator = "| " + " | ".join("---" for _ in range(max_cols)) + " |"
    body = ["| " + " | ".join(row) + " |" for row in padded[1:]]
    return "\n".join([header, separator, *body])


def _rects_overlap(a: Tuple[float, float, float, float], b: Tuple[float, float, float, float], margin: float = 2.0) -> bool:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    return not (ax1 < bx0 - margin or bx1 < ax0 - margin or ay1 < by0 - margin or by1 < ay0 - margin)


def _strip_repeated_headers_footers(pages: List[Dict[str, Any]]) -> int:
    """Remove running headers/footers repeated across pages (only for 2+ page docs).

    Inspects the top 2 and bottom 2 non-empty lines of every page. Lines whose
    digit-masked lowercase form appears on >= 2 pages (and >= 50% of pages for
    docs with >= 4 pages, or >= 2 pages for 2-3 page docs) are stripped, along
    with standalone page-number lines in header/footer positions.
    """
    page_count = len(pages)
    if page_count < 2:
        return 0

    edge_counts: Counter[str] = Counter()
    page_lines_list: List[List[str]] = []
    for page in pages:
        lines = [ln for ln in str(page.get("text") or "").splitlines()]
        page_lines_list.append(lines)
        non_empty = [ln.strip() for ln in lines if ln.strip()]
        if not non_empty:
            continue
        candidates = non_empty[:2] + (non_empty[-2:] if len(non_empty) > 2 else [])
        seen_on_page = set()
        for ln in candidates:
            if len(ln) > 140 or ln.startswith("|"):
                continue
            norm = _normalize_hf_line(ln)
            if norm and norm not in seen_on_page:
                seen_on_page.add(norm)
                edge_counts[norm] += 1

    min_repeat = max(2, int(page_count * 0.5)) if page_count >= 4 else 2
    repeated = {norm for norm, count in edge_counts.items() if count >= min_repeat}

    removed_total = 0
    for page, lines in zip(pages, page_lines_list):
        non_empty_indices = [i for i, ln in enumerate(lines) if ln.strip()]
        if not non_empty_indices:
            continue
        edge_indices = set(non_empty_indices[:2] + non_empty_indices[-2:])
        kept_lines: List[str] = []
        removed_on_page = 0
        for idx, raw_ln in enumerate(lines):
            stripped = raw_ln.strip()
            if idx in edge_indices and stripped and not stripped.startswith("|"):
                norm = _normalize_hf_line(stripped)
                if norm in repeated or _PAGE_NUMBER_LINE_RE.match(stripped):
                    removed_on_page += 1
                    continue
            kept_lines.append(raw_ln)

        if removed_on_page > 0:
            cleaned = _clean_whitespace("\n".join(kept_lines))
            page["text"] = cleaned
            page["cleaned_text"] = cleaned
            page["characters"] = len(cleaned)
            page["words"] = len(cleaned.split())
            removed_total += removed_on_page

    return removed_total


class PDFProcessor:
    """Process text, tables, images, metadata, and layout structure from PDFs."""

    SUPPORTED_EXTENSION = ".pdf"
    MAX_FILE_SIZE_BYTES = int(os.getenv("AI_MAX_PDF_BYTES", str(20 * 1024 * 1024)))

    def __init__(self) -> None:
        self.document: Optional[fitz.Document] = None
        self.file_path: Optional[str] = None

    def validate_pdf(self, file_path: str) -> bool:
        """Validate path, size, extension, and the PDF file signature."""
        if not file_path or not isinstance(file_path, (str, os.PathLike)):
            raise InvalidPDFError("PDF path is empty.")

        path = Path(file_path)
        if not path.exists():
            raise InvalidPDFError(f"PDF not found: {path}")
        if not path.is_file():
            raise InvalidPDFError("Provided PDF path is not a file.")
        if path.suffix.lower() != self.SUPPORTED_EXTENSION:
            raise InvalidPDFError("Only PDF files are supported.")

        file_size = path.stat().st_size
        if file_size == 0:
            raise InvalidPDFError("PDF file is empty.")
        if file_size > self.MAX_FILE_SIZE_BYTES:
            raise InvalidPDFError("PDF file exceeds the maximum supported size.")

        with path.open("rb") as file_handle:
            if file_handle.read(5) != b"%PDF-":
                raise InvalidPDFError("The uploaded file is not a valid PDF.")

        logger.info("Validated PDF %s (%.2f MB)", path.name, file_size / (1024 * 1024))
        return True

    def load_pdf(self, file_path: str) -> fitz.Document:
        """Validate and open a PDF, authenticating only with an empty password."""
        self.validate_pdf(file_path)
        try:
            self.document = fitz.open(str(file_path))
            self.file_path = str(file_path)
            if self.document.is_encrypted and not self.document.authenticate(""):
                self.close()
                raise PDFLoadError("Password-protected PDFs are not supported.")
            logger.info("Loaded PDF %s", file_path)
            return self.document
        except PDFLoadError:
            raise
        except Exception as error:
            self.close()
            logger.exception("Failed to load PDF %s", file_path)
            raise PDFLoadError(f"Unable to open PDF: {error}") from error

    def is_loaded(self) -> bool:
        """Return whether a document is currently open."""
        return self.document is not None

    def close(self) -> None:
        """Close the current document and clear its reference."""
        if self.document is not None:
            self.document.close()
            self.document = None
        self.file_path = None

    def extract_metadata(self) -> Dict[str, str]:
        """Return standard PDF metadata fields."""
        if self.document is None:
            raise PDFLoadError("PDF is not loaded.")
        metadata = self.document.metadata or {}
        return {
            "title": metadata.get("title", "") or "",
            "author": metadata.get("author", "") or "",
            "subject": metadata.get("subject", "") or "",
            "keywords": metadata.get("keywords", "") or "",
            "creator": metadata.get("creator", "") or "",
            "producer": metadata.get("producer", "") or "",
            "creation_date": metadata.get("creationDate", "") or "",
            "modified_date": metadata.get("modDate", "") or "",
        }

    def extract_document_info(self) -> Dict[str, Any]:
        """Return document information without relying on version-specific APIs."""
        if self.document is None or self.file_path is None:
            raise PDFLoadError("PDF is not loaded.")

        pdf_version = None
        version_reader = getattr(self.document, "pdf_version", None)
        if callable(version_reader):
            try:
                pdf_version = version_reader()
            except Exception:
                logger.debug("PDF version is unavailable", exc_info=True)

        return {
            "filename": Path(self.file_path).name,
            "filepath": self.file_path,
            "total_pages": len(self.document),
            "is_encrypted": bool(self.document.is_encrypted),
            "pdf_version": pdf_version,
        }

    def _extract_page_tables(self, page: fitz.Page) -> Tuple[List[Tuple[Tuple[float, float, float, float], str]], List[str]]:
        """Extract structured tables using PyMuPDF's table finder when available."""
        finder = getattr(page, "find_tables", None)
        if not callable(finder):
            return [], []
        entries: List[Tuple[Tuple[float, float, float, float], str]] = []
        markdown_tables: List[str] = []
        try:
            found = finder()
            for tbl in getattr(found, "tables", None) or []:
                md = _format_table_markdown(tbl.extract())
                if not md:
                    continue
                bbox = tuple(float(v) for v in tbl.bbox)
                entries.append((bbox, md))
                markdown_tables.append(md)
        except Exception as exc:
            logger.debug("Table extraction skipped on page: %s", exc)
        return entries, markdown_tables

    def extract_page_text(self, page_number: int) -> Dict[str, Any]:
        """Extract reading-order text, structured tables, and stats for one 0-based page."""
        if self.document is None:
            raise PDFLoadError("PDF is not loaded.")
        if not isinstance(page_number, int) or isinstance(page_number, bool):
            raise ValueError("Page number must be an integer.")
        if page_number < 0 or page_number >= len(self.document):
            raise ValueError(f"Invalid page number: {page_number}")

        page = self.document.load_page(page_number)
        raw_text = cast(str, page.get_text("text", sort=True))
        blocks = page.get_text("blocks", sort=True) or []
        image_count = len(page.get_images(full=True))

        table_entries, markdown_tables = self._extract_page_tables(page)
        ordered_items: List[Tuple[float, float, str]] = []
        for bbox, md in table_entries:
            ordered_items.append((bbox[1], bbox[0], md))
        for blk in blocks:
            if len(blk) < 7 or int(blk[6]) != 0:  # 0 = text block
                continue
            b_rect = (float(blk[0]), float(blk[1]), float(blk[2]), float(blk[3]))
            if table_entries and any(_rects_overlap(b_rect, tb_rect) for tb_rect, _ in table_entries):
                continue
            blk_text = _repair_hyphenation(str(blk[4] or "")).strip()
            if blk_text:
                ordered_items.append((b_rect[1], b_rect[0], blk_text))
        if ordered_items:
            ordered_items.sort(key=lambda item: (round(item[0], 1), round(item[1], 1)))
            structured_text = _clean_whitespace("\n\n".join(item[2] for item in ordered_items))
        else:
            structured_text = _clean_whitespace(_repair_hyphenation(raw_text))

        return {
            "page": page_number + 1,
            "text": structured_text,
            "raw_text": raw_text,
            "cleaned_text": structured_text,
            "characters": len(structured_text),
            "words": len(structured_text.split()),
            "blocks": len(blocks),
            "has_images": image_count > 0,
            "image_count": image_count,
            "has_tables": bool(markdown_tables),
            "table_count": len(markdown_tables),
            "tables": markdown_tables,
            "has_diagrams": False,
        }

    def extract_all_pages(self) -> List[Dict[str, Any]]:
        """Extract every page in reading order and strip repeated running headers/footers."""
        if self.document is None:
            raise PDFLoadError("PDF is not loaded.")
        pages: List[Dict[str, Any]] = []
        for page_number in range(len(self.document)):
            pages.append(self.extract_page_text(page_number))
        removed = _strip_repeated_headers_footers(pages)
        if removed:
            logger.info("Removed %d repeated header/footer line(s) across %d page(s).", removed, len(pages))
        return pages

    def extract_full_text(self) -> str:
        """Join all extracted page text in document order."""
        return "\n\n".join(page["text"] for page in self.extract_all_pages() if page.get("text")).strip()

    def get_statistics(self) -> Dict[str, Any]:
        """Calculate aggregate page, character, and word statistics."""
        pages = self.extract_all_pages()
        page_count = len(pages)
        characters = sum(page["characters"] for page in pages)
        words = sum(page["words"] for page in pages)
        return {
            "pages": page_count,
            "characters": characters,
            "words": words,
            "average_words_per_page": round(words / max(page_count, 1), 2),
            "average_characters_per_page": round(characters / max(page_count, 1), 2),
            "table_count": sum(page.get("table_count", 0) for page in pages),
        }

    def is_scanned_pdf(self, pages: Optional[List[Dict[str, Any]]] = None) -> bool:
        """Detect image-only or nearly-empty scanned PDFs across ALL pages."""
        if self.document is None and pages is None:
            raise PDFLoadError("PDF is not loaded.")
        if pages is not None:
            page_count = max(len(pages), 1)
            total_words = sum(int(p.get("words") or 0) for p in pages)
            total_chars = sum(int(p.get("characters") or 0) for p in pages)
            has_images = any(bool(p.get("has_images")) for p in pages)
        else:
            assert self.document is not None
            page_count = max(len(self.document), 1)
            has_images = False
            total_words = 0
            total_chars = 0
            for page_number in range(len(self.document)):
                page = self.document.load_page(page_number)
                text = cast(str, page.get_text("text"))
                total_words += len(text.split())
                total_chars += len(text.strip())
                has_images = has_images or bool(page.get_images(full=True))

        avg_chars = total_chars / page_count
        return (total_words == 0 and has_images) or (avg_chars < 25 and has_images)

    def extract_images(self) -> List[Dict[str, Any]]:
        """Return image metadata for every page."""
        if self.document is None:
            raise PDFLoadError("PDF is not loaded.")
        images: List[Dict[str, Any]] = []
        for page_number in range(len(self.document)):
            page = self.document.load_page(page_number)
            for image_number, image in enumerate(page.get_images(full=True), start=1):
                images.append({
                    "page": page_number + 1,
                    "image_number": image_number,
                    "xref": image[0],
                    "width": image[2],
                    "height": image[3],
                    "colorspace": image[5] if len(image) > 5 else None,
                })
        return images

    def detect_tables(self) -> List[int]:
        """Return 1-based page numbers that contain detected tables or heavy line grids."""
        if self.document is None:
            raise PDFLoadError("PDF is not loaded.")
        table_pages: List[int] = []
        for page_number in range(len(self.document)):
            page = self.document.load_page(page_number)
            finder = getattr(page, "find_tables", None)
            found_structured = False
            if callable(finder):
                try:
                    found_structured = bool(getattr(finder(), "tables", None))
                except Exception:
                    found_structured = False
            if found_structured or len(page.get_drawings()) > 20:
                table_pages.append(page_number + 1)
        return table_pages

    def analyze_pages(self) -> List[Dict[str, Any]]:
        """Return text, block, table, and image counts for every page."""
        if self.document is None:
            raise PDFLoadError("PDF is not loaded.")
        analysis: List[Dict[str, Any]] = []
        for page_number in range(len(self.document)):
            page = self.document.load_page(page_number)
            text = cast(str, page.get_text("text"))
            analysis.append({
                "page": page_number + 1,
                "word_count": len(text.split()),
                "character_count": len(text),
                "has_text": bool(text.strip()),
                "image_count": len(page.get_images(full=True)),
                "block_count": len(page.get_text("blocks") or []),
            })
        return analysis

    def process_pdf(self, file_path: str) -> Dict[str, Any]:
        """Run the complete structure-preserving extraction pipeline and always close the PDF."""
        try:
            self.load_pdf(file_path)
            metadata = self.extract_metadata()
            document_info = self.extract_document_info()
            pages = self.extract_all_pages()
            full_text = "\n\n".join(page["text"] for page in pages if page.get("text")).strip()
            page_count = len(pages)
            characters = sum(page["characters"] for page in pages)
            words = sum(page["words"] for page in pages)
            table_count = sum(page.get("table_count", 0) for page in pages)
            statistics = {
                "pages": page_count,
                "characters": characters,
                "words": words,
                "table_count": table_count,
                "average_words_per_page": round(words / max(page_count, 1), 2),
                "average_characters_per_page": round(characters / max(page_count, 1), 2),
            }
            images = self.extract_images()
            tables = [p["page"] for p in pages if p.get("has_tables")] or self.detect_tables()
            analysis = [
                {
                    "page": p["page"],
                    "word_count": p["words"],
                    "character_count": p["characters"],
                    "has_text": bool(p["cleaned_text"]),
                    "image_count": p["image_count"],
                    "table_count": p.get("table_count", 0),
                    "block_count": p["blocks"],
                }
                for p in pages
            ]
            scanned = self.is_scanned_pdf(pages=pages)

            if not full_text or scanned:
                return {
                    "success": False,
                    "error": "Unable to extract readable text from the uploaded PDF.",
                    "error_code": "PDF_TEXT_NOT_FOUND",
                    "is_scanned": scanned,
                }

            return {
                "success": True,
                "document": {
                    "metadata": metadata,
                    "document_info": document_info,
                    "statistics": statistics,
                    "pages": pages,
                    "full_text": full_text,
                    "images": images,
                    "table_pages": tables,
                    "page_analysis": analysis,
                    "is_scanned": scanned,
                },
            }
        except InvalidPDFError as error:
            logger.warning("PDF validation failed: %s", error)
            return {"success": False, "error": str(error), "error_code": "INVALID_PDF"}
        except PDFLoadError as error:
            logger.warning("PDF loading failed: %s", error)
            return {"success": False, "error": str(error), "error_code": "PDF_LOAD_ERROR"}
        except Exception as error:
            logger.exception("PDF processing failed")
            return {
                "success": False,
                "error": "PDF preprocessing failed. Verify that the file is readable and try again.",
                "error_code": type(error).__name__.upper(),
            }
        finally:
            self.close()
