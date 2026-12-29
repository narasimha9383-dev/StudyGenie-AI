"""
============================================================
StudyGenie AI
RAG Service
------------------------------------------------------------
Responsibilities
------------------------------------------------------------
1. Retrieve Relevant Context
2. Build RAG Prompt
3. Generate AI Response
4. Format Final Output
5. Logging
6. Error Handling
7. Statistics

Author : StudyGenie AI
============================================================
"""

from __future__ import annotations

import os
import re
import sys
import time
import math
from typing import Any, Dict, List

from dotenv import load_dotenv

from ai.core.logger import get_logger

try:
    from ai.retrieval.retrieval_service import (RetrievalService, RetrievalError)
except ImportError:  # Serverless builds omit chromadb / sentence-transformers
    RetrievalService = None  # type: ignore[assignment,misc]

    class RetrievalError(RuntimeError):  # type: ignore[no-redef]
        """Fallback retrieval error when local RetrievalService deps are absent."""

from ai.retrieval.hybrid_search import HybridSearch
from ai.retrieval.reranker_service import RerankerService

from ai.generation.prompt_service import PromptService

from ai.generation.llm_service import (LLMService, LLMGenerationError)

from ai.generation.response_formatter import (ResponseFormatter, ResponseFormatterError)

from ai.generation.web_search_service import WebSearchService

# Load Environment Variables

load_dotenv()

# Logger

logger = get_logger("StudyGenie.AI.rag")

# Custom Exceptions

class RAGServiceError(Exception):
    """Base Exception for RAG Service."""

class ContextGenerationError(RAGServiceError):
    """Raised when context generation fails."""

class AnswerGenerationError(RAGServiceError):
    """Raised when answer generation fails."""

# RAG Service

class RAGService:
    """
    Production Retrieval-Augmented Generation Service.

    Workflow
    --------
    User Question
            │
            ▼
    Retrieval Service
            │
            ▼
    Prompt Service
            │
            ▼
    LLM Service
            │
            ▼
    Response Formatter
            │
            ▼
    Final Response
    """

    # Constructor

    def __init__(
        self,
        retrieval_service=None,
        hybrid_search=None,
        reranker_service=None,
        prompt_service=None,
        llm_service=None,
        response_formatter=None,
        web_search_service=None,
    ):
        logger.info("=" * 60)
        logger.info("Initializing RAG Service...")
        logger.info("=" * 60)

        self.max_context_chunks = int(os.getenv("RAG_MAX_CONTEXT_CHUNKS", "5"))

        try:
            self.relevance_threshold = float(
                os.getenv("RAG_RELEVANCE_THRESHOLD", os.getenv("VECTOR_SCORE_THRESHOLD", "0.3"))
            )
        except (TypeError, ValueError):
            logger.warning("Invalid RAG relevance threshold; using 0.3.")
            self.relevance_threshold = 0.3

        self.relevance_threshold = min(max(self.relevance_threshold, 0.0), 1.0)

        # Partial-evidence band (§7 recall/relevance decoupling). Recall now
        # returns low-scoring candidates too, so grading here decides keep vs
        # drop. This is the floor at/above which evidence may be used as
        # PARTIAL (grounded, rag_supported=True, labelled partial) instead of
        # dropped to "none". Defaults to relevance_threshold, so default
        # behaviour is byte-identical; an operator may LOWER it (never above the
        # sufficient bar) to allow honest partial grounding of mid-score
        # evidence — the "sufficient" bar itself still requires the full
        # relevance_threshold.
        try:
            self.partial_relevance_threshold = float(
                os.getenv("RAG_PARTIAL_SCORE_THRESHOLD", str(self.relevance_threshold))
            )
        except (TypeError, ValueError):
            self.partial_relevance_threshold = (self.relevance_threshold)

        self.partial_relevance_threshold = min(
            max(self.partial_relevance_threshold, 0.0),
            self.relevance_threshold,
        )

        # Hard cap on retrieved context characters.
        try:
            self.max_context_chars = max(500, int(os.getenv("RAG_MAX_CONTEXT_CHARS", "6000")))
        except (TypeError, ValueError):
            logger.warning("Invalid RAG_MAX_CONTEXT_CHARS; using 6000.")
            self.max_context_chars = 6000

        try:
            self.context_max_tokens = max(256, int(os.getenv("RAG_CONTEXT_MAX_TOKENS", "2200")))
        except (TypeError, ValueError):
            self.context_max_tokens = 2200

        try:
            self.min_relevant_chunks = max(1, int(os.getenv("RAG_MIN_RELEVANT_CHUNKS", "1")))
        except (TypeError, ValueError):
            self.min_relevant_chunks = 1

        # Online search is disabled by default.
        self.allow_online_search = (
            str(os.getenv("ALLOW_ONLINE_SEARCH", "false"))
            .strip()
            .lower()
            == "true"
        )

        # Pretrained general-knowledge fallback is OFF by default so missing PDF
        # information is never silently filled with external knowledge. Explicit
        # env opt-in (RAG_GENERAL_KNOWLEDGE_FALLBACK=true) remains supported.
        self.allow_general_fallback = (
            str(os.getenv("RAG_GENERAL_KNOWLEDGE_FALLBACK", "false"))
            .strip()
            .lower()
            in {"1", "true", "yes", "on"}
        )

        self.total_requests = 0
        self.successful_requests = 0
        self.failed_requests = 0

        # Initialize Services

        if retrieval_service is not None:
            self.retrieval_service = retrieval_service
        elif RetrievalService is not None:
            self.retrieval_service = RetrievalService()
        else:
            raise RAGServiceError(
                "Local RetrievalService is unavailable; pass a cloud retrieval adapter."
            )

        self.hybrid_search = (hybrid_search or HybridSearch())

        self.reranker_service = (reranker_service or RerankerService())

        self.prompt_service = (prompt_service or PromptService())

        self.llm_service = (llm_service or LLMService())

        self.response_formatter = (response_formatter or ResponseFormatter())

        self.web_search_service = (web_search_service or WebSearchService())

        # Warm the embedding model once at start-up (opt out via env) so the
        # first user query does not pay the model cold-start (~69s observed,
        # folded into the first retrieve). Best-effort: never blocks start-up.
        warmup_on_init = (str(os.getenv("RAG_WARMUP_ON_INIT", "true")).strip().lower() != "false")

        if warmup_on_init:
            try:
                self.retrieval_service.warmup()
            except Exception as error:
                logger.warning("Embedding warmup skipped: %s", error)

        logger.info("RAG Service initialized successfully.")

    # Validate Question

    def validate_question(self, question: str) -> None:
        """Validate user question."""

        if not isinstance(question, str):
            raise RAGServiceError("Question must be a string.")

        if not question.strip():
            raise RAGServiceError("Question cannot be empty.")

    @staticmethod
    def _normalise_conversation_history(history: Any) -> List[Dict[str, str]]:
        """Keep only a bounded, document-scoped follow-up window.

        The Node controller scopes this data to the selected PDF. This second
        defensive bound prevents an oversized request from crowding source
        evidence out of the prompt when the service is used directly.
        """
        if not isinstance(history, list):
            return []

        normalised: List[Dict[str, str]] = []

        for item in history[-3:]:
            if not isinstance(item, dict):
                continue

            prior_question = str(item.get("question") or "").strip()[:600]
            prior_answer = str(item.get("answer") or "").strip()[:1200]

            if prior_question and prior_answer:
                normalised.append({"question": prior_question, "answer": prior_answer})

        return normalised

    @staticmethod
    def _follow_up_retrieval_query(question: str, history: List[Dict[str, str]]) -> str:
        """Use the prior topic only to resolve a short follow-up reference.

        The previous answer is deliberately never added to the retrieval query:
        it is not source evidence and could bias retrieval toward an earlier
        mistake. The selected PDF remains the only retrievable corpus.
        """
        if not history:
            return question

        lowered = str(question or "").lower()
        has_reference = bool(re.search(
            r"\b(?:that|this|these|those|it|again|previous|above|same)\b"
            r"|\b(?:explain|elaborate)\s+(?:more|further)\b",
            lowered,
        ))

        # Students often omit pronouns in short follow-ups (for example,
        # "What is a GAN?" -> "Explain the generator."). Keep these focused
        # concept questions tied to the active topic without changing the
        # question shown to the user.
        short_concept_follow_up = (
            len(re.findall(r"\S+", lowered)) <= 8
            and bool(re.search(
                r"\b(?:generator|discriminator|encoder|decoder|component|"
                r"part|mechanism|architecture|working|advantages?|"
                r"limitations?|process|steps?)\b",
                lowered,
            ))
        )

        has_reference = has_reference or short_concept_follow_up

        if not has_reference:
            return question

        prior_question = history[-1].get("question", "").strip()
        return (
            f"{question}\nPrevious tutor topic: {prior_question}"
            if prior_question
            else question
        )

    # Service Information

    def get_service_information(self) -> Dict:
        """Return service configuration."""

        return {
            "service": "StudyGenie RAG",
            "max_context_chunks": self.max_context_chunks,
            "total_requests": self.total_requests,
            "successful_requests": self.successful_requests,
            "failed_requests": self.failed_requests,
        }

    # Build Context

    def build_context(self, retrieved_chunks: List[Dict]) -> List[str]:
        """Extract document text from retrieved chunks."""

        logger.info("Building retrieval context...")

        context = []

        for chunk in retrieved_chunks:
            document = (chunk.get("content") or chunk.get("document") or chunk.get("text") or "")

            if not document:
                continue

            metadata: Dict[str, Any] = (self._get_metadata(chunk))

            page = (metadata.get("page_number") or metadata.get("page"))

            section = (
                metadata.get("section")
                or metadata.get("chapter")
                or metadata.get("unit")
                or ""
            )

            subsection = (metadata.get("subsection") or "")

            asset_type = str(
                metadata.get("content_type")
                or metadata.get("type")
                or metadata.get("asset_type")
                or ""
            ).lower()

            caption = (metadata.get("caption") or "")

            header: List[str] = []

            if page:
                header.append(f"[PAGE {page}]")

            if section:
                header.append(f"## {section}")

            if (subsection and subsection != section):
                header.append(f"### {subsection}")

            if (asset_type in {"figure", "image", "chart", "diagram", "table"} and caption):
                header.append(f"[{asset_type.upper()}] {caption}")

            context.append("\n".join(header + [document]) if header else document)

        logger.info("Context built with %d chunks.", len(context))

        return context

    # Build Prompt

    def build_prompt(self, question: str, context: List[str]) -> str:
        """Build RAG prompt."""

        logger.info("Building RAG prompt...")

        return self.prompt_service.build_rag_prompt(question=question, context=context)

    # Question Terms

    @staticmethod
    def _question_terms(question: str) -> set[str]:
        stop_words = {
            "a",
            "an",
            "and",
            "are",
            "by",
            "can",
            "do",
            "does",
            "for",
            "from",
            "how",
            "is",
            "it",
            "of",
            "on",
            "or",
            "the",
            "their",
            "this",
            "to",
            "what",
            "when",
            "why",
            "with",
            "your",
        }

        return {
            term
            for term in re.findall(r"[a-z0-9]{2,}", question.lower())
            if term not in stop_words
        }

    # Chunk Text

    @staticmethod
    def _chunk_text(chunk: Dict) -> str:
        value = (chunk.get("content") or chunk.get("document") or chunk.get("text") or "")

        return re.sub(r"\s+", " ", str(value)).strip()

    # Prepare Evidence

    @staticmethod
    def _evidence_score(chunk: Dict[str, Any]) -> float:
        """Return the score used for grounding decisions.

        Cross-encoder rerankers commonly return raw logits rather than a
        probability. Prefer that score when available and map it to 0..1;
        otherwise retain the semantic/vector score supplied by retrieval.
        """
        try:
            if chunk.get("rerank_score") is not None:
                value = float(chunk.get("rerank_score") or 0.0)
                if value < 0.0 or value > 1.0:
                    if value >= 0.0:
                        value = 1.0 / (1.0 + math.exp(-value))
                    else:
                        exp_value = math.exp(value)
                        value = exp_value / (1.0 + exp_value)
            else:
                sem = float(chunk.get("semantic_score", chunk.get("score", 0.0)) or 0.0)
                channels = set(chunk.get("retrieval_channels") or [])
                if chunk.get("retrieval_channel"):
                    channels.add(str(chunk.get("retrieval_channel")))
                if sem <= 0.0 and "keyword" in channels:
                    value = float(chunk.get("lexical_score", chunk.get("hybrid_score", chunk.get("score", 0.0))) or 0.0)
                else:
                    value = sem
        except (TypeError, ValueError, OverflowError):
            value = 0.0
        return max(0.0, min(value, 1.0))

    def _prepare_evidence(self, question: str, retrieved_chunks: List[Dict]) -> List[Dict]:
        """Remove empty/duplicate evidence."""

        prepared = []
        seen = set()

        terms = self._question_terms(question)

        for chunk in retrieved_chunks or []:
            if not isinstance(chunk, dict):
                continue

            text = self._chunk_text(chunk)

            if not text:
                continue

            if terms:
                chunk_terms = set(re.findall(r"[a-z0-9]{2,}", text.lower()))

                lexical_overlap = (terms.intersection(chunk_terms))

                score = self._evidence_score(chunk)

                if (not lexical_overlap and score < max(self.relevance_threshold + 0.2, 0.75)):
                    continue

            key = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()

            if not key or key in seen:
                continue

            seen.add(key)

            normalized = dict(chunk)
            normalized["content"] = text

            prepared.append(normalized)

        return prepared

    # Classify Evidence

    def classify_evidence(
        self,
        question: str,
        retrieved_chunks: List[Dict],
    ) -> tuple[str, List[Dict], float]:
        evidence = self._prepare_evidence(question, retrieved_chunks)

        if not evidence:
            return ("none", [], 0.0)

        scores = []

        for chunk in evidence:
            scores.append(self._evidence_score(chunk))

        best_score = max(scores, default=0.0)

        if (best_score < self.partial_relevance_threshold):
            return ("none", [], round(max(0.0, min(best_score, 1.0)), 4))

        terms = self._question_terms(question)

        combined_text = " ".join(chunk["content"].lower() for chunk in evidence)
        context_terms = set(re.findall(r"[a-z0-9]{2,}", combined_text))

        covered_terms = {term for term in terms if term in context_terms}

        coverage = (len(covered_terms) / len(terms) if terms else 1.0)

        complex_question = bool(
            re.search(
                r"\b("
                r"why|how|explain|compare|"
                r"difference|advantages?|"
                r"limitations?|steps?"
                r")\b",
                question.lower(),
            )
        )

        evidence_words = len(combined_text.split())

        if (
            coverage >= 0.75
            and best_score
            >= self.relevance_threshold
            and (not complex_question or (len(evidence) >= 2 and evidence_words >= 20))
        ):
            return ("sufficient", evidence, round(max(0.0, min(best_score, 1.0)), 4))

        return ("partial", evidence, round(max(0.0, min(best_score, 1.0)), 4))

    # Evidence Answer

    def _evidence_answer(self, evidence: List[Dict]) -> str:
        return (
            "According to your uploaded material:\n\n"
            + "\n\n".join(chunk["content"] for chunk in evidence)
        )

    # Truncate Context

    def _truncate_context(self, context: List[str], budget: int | None = None) -> List[str]:
        budget = (budget or self.max_context_chars)

        kept: List[str] = []
        used = 0
        token_used = 0

        for block in context:
            if not block:
                continue

            block_tokens = len(re.findall(r"\S+", block))
            if used + len(block) <= budget and token_used + block_tokens <= self.context_max_tokens:
                kept.append(block)
                used += len(block)
                token_used += block_tokens
                continue

            remaining = (budget - used)

            if remaining >= 200:
                kept.append(block[:remaining].rstrip() + " …")

            break

        return kept

    # Get Metadata

    @staticmethod
    def _get_metadata(chunk: Any) -> Dict[str, Any]:
        """
        Return a chunk's metadata as a plain dict.

        Handles:
        - invalid chunks
        - missing metadata
        - None metadata
        - non-dict metadata
        """

        if not isinstance(chunk, dict):
            return {}

        metadata = chunk.get("metadata")

        return (metadata if isinstance(metadata, dict) else {})

    # Normalize Fetched Chunks

    @staticmethod
    def _normalize_fetched_chunks(fetched: Any) -> List[Dict[str, Any]]:
        """
        Convert fetched chunks into internal chunk format.
        """

        if isinstance(fetched, list):
            return [item for item in fetched if isinstance(item, dict)]

        if isinstance(fetched, dict):
            ids = (fetched.get("ids") or [])

            documents = (fetched.get("documents") or [])

            metadatas = (fetched.get("metadatas") or [])

            normalized = []

            for (item_id, content, metadata) in zip(ids, documents, metadatas):
                normalized.append(
                    {
                        "id": item_id,
                        "content": content,
                        "document": content,
                        "metadata": (metadata if isinstance(metadata, dict) else {}),
                        "score": 0.0,
                    }
                )

            return normalized

        return []

    # Expand Context

    def _expand_context(
        self,
        evidence: List[Dict],
        user_id: str | None = None,
        pdf_id: str | None = None,
        neighbors: int = 1,
    ) -> List[Dict]:
        """Pull up to ``neighbors`` document-order neighbours per chunk, safely grouped by pdf_id."""

        if not evidence or neighbors <= 0:
            return evidence

        fetch = getattr(self.retrieval_service, "fetch_by_chunk_ids", None)
        if not callable(fetch):
            return evidence

        have = set()
        for chunk in evidence:
            cid = (self._get_metadata(chunk).get("chunk_id") or chunk.get("id"))
            if cid:
                have.add(str(cid))

        expanded = list(evidence)
        frontier = list(evidence)

        for _hop in range(neighbors):
            wanted_by_pdf: Dict[str, List[str]] = {}
            for chunk in frontier:
                meta = self._get_metadata(chunk)
                chunk_pdf = str(meta.get("pdf_id") or meta.get("pdfId") or pdf_id or "").strip()
                if not chunk_pdf:
                    continue
                for key in ("previous_chunk_id", "next_chunk_id"):
                    neighbour_id = str(meta.get(key) or "").strip()
                    if neighbour_id and neighbour_id not in have:
                        bucket = wanted_by_pdf.setdefault(chunk_pdf, [])
                        if neighbour_id not in bucket:
                            bucket.append(neighbour_id)

            if not wanted_by_pdf:
                break

            new_frontier: List[Dict] = []
            for target_pdf, wanted_ids in wanted_by_pdf.items():
                try:
                    neighbours = self._normalize_fetched_chunks(fetch(target_pdf, wanted_ids, user_id=user_id))
                except Exception:
                    logger.warning("[RAG] context expansion failed for pdf=%s -> skipping", target_pdf)
                    continue

                for neighbour in neighbours:
                    cid = (self._get_metadata(neighbour).get("chunk_id") or neighbour.get("id"))
                    if cid and str(cid) not in have:
                        have.add(str(cid))
                        neighbour.setdefault("semantic_score", 0.0)
                        neighbour["is_context_expansion"] = True
                        expanded.append(neighbour)
                        new_frontier.append(neighbour)

            if not new_frontier:
                break
            frontier = new_frontier

        return expanded

    # ORDER CONTEXT

    @staticmethod
    def _order_for_context(chunks: List[Dict]) -> List[Dict]:
        """
        Present context in document order.

        Sort order:
        1. Page number
        2. Character start position

        Missing or invalid metadata is handled safely.
        """

        def sort_key(chunk: Dict) -> tuple[int, int]:
            # Always get a safe dictionary.
            metadata = (RAGService._get_metadata(chunk))

            # Page number

            page = 10**6

            value = metadata.get("page_number")

            if value is None:
                value = metadata.get("page")

            try:
                if value is not None:
                    page = int(value)

            except (TypeError, ValueError):
                page = 10**6

            # Character start

            start = 0

            value = metadata.get("charStart")

            try:
                if value is not None:
                    start = int(value)

            except (TypeError, ValueError):
                start = 0

            return page, start

        return sorted(chunks or [], key=sort_key)

    # Source Record

    @staticmethod
    def _source_record(chunk: Dict, requested_pdf_id: str | None = None) -> Dict:
        metadata = (RAGService._get_metadata(chunk))

        pdf_id = (metadata.get("pdf_id") or metadata.get("pdfId") or requested_pdf_id)

        chunk_id = (metadata.get("chunk_id") or metadata.get("chunkId") or chunk.get("id"))

        page_number = (metadata.get("page_number") or metadata.get("page"))

        score = chunk.get("semantic_score", chunk.get("score", 0.0))

        try:
            score = round(min(max(float(score), 0.0), 1.0), 4)

        except (TypeError, ValueError):
            score = 0.0

        asset_type = str(metadata.get("type") or metadata.get("asset_type") or "text").lower()

        return {
            "pdf_id": (str(pdf_id) if pdf_id is not None else None),
            "chunk_id": (str(chunk_id) if chunk_id is not None else None),
            "page_number": page_number,
            "document_name": (
                metadata.get("source")
                or metadata.get("file_name")
                or metadata.get("title")
            ),
            "score": score,
            "source_type": "PDF_RAG",
            "asset_type": asset_type,
            "caption": (metadata.get("caption") or None),
        }

    # Related Concepts

    @staticmethod
    def _related_concepts(evidence: List[Dict]) -> List[str]:
        concepts: List[str] = []
        seen = set()

        for chunk in evidence:
            metadata = (RAGService._get_metadata(chunk))

            label = (metadata.get("section") or metadata.get("chapter") or metadata.get("unit"))

            if (label and str(label).strip() and str(label).lower() not in seen):
                seen.add(str(label).lower())

                concepts.append(str(label).strip())

            if len(concepts) >= 5:
                break

        return concepts

    # Supporting Source Verification & Grounding

    _STOP_WORDS = {
        "a", "about", "above", "after", "again", "against", "all", "am", "an",
        "and", "any", "are", "aren't", "as", "at", "be", "because", "been",
        "before", "being", "below", "between", "both", "but", "by", "can't",
        "cannot", "could", "couldn't", "did", "didn't", "do", "does", "doesn't",
        "doing", "don't", "down", "during", "each", "few", "for", "from",
        "further", "had", "hadn't", "has", "hasn't", "have", "haven't", "having",
        "he", "he'd", "he'll", "he's", "her", "here", "here's", "hers", "herself",
        "him", "himself", "his", "how", "how's", "i", "i'd", "i'll", "i'm",
        "i've", "if", "in", "into", "is", "isn't", "it", "it's", "its", "itself",
        "let's", "me", "more", "most", "mustn't", "my", "myself", "no", "nor",
        "not", "of", "off", "on", "once", "only", "or", "other", "ought", "our",
        "ours", "ourselves", "out", "over", "own", "same", "shan't", "she",
        "she'd", "she'll", "she's", "should", "shouldn't", "so", "some", "such",
        "than", "that", "that's", "the", "their", "theirs", "them", "themselves",
        "then", "there", "there's", "these", "they", "they'd", "they'll", "they're",
        "they've", "this", "those", "through", "to", "too", "under", "until", "up",
        "very", "was", "wasn't", "we", "we'd", "we'll", "we're", "we've", "were",
        "weren't", "what", "what's", "when", "when's", "where", "where's", "which",
        "while", "who", "who's", "whom", "why", "why's", "with", "won't", "would",
        "wouldn't", "you", "you'd", "you'll", "you're", "you've", "your", "yours",
        "yourself", "yourselves", "explain", "describe", "define", "discuss",
        "answer", "question", "according", "material", "study", "provided", "document",
    }

    @classmethod
    def _is_insufficient_information_answer(cls, answer: str) -> bool:
        """Return True if the text represents a refusal or insufficient evidence response."""
        if not answer or not isinstance(answer, str):
            return True
        text = answer.strip().lower()
        if not text:
            return True
        canonical_missing = PromptService.MISSING_INFORMATION_RESPONSE.lower()
        if canonical_missing in text:
            return True
        refusal_patterns = [
            r"couldn'?t find enough information",
            r"could not find enough information",
            r"not enough information in the provided",
            r"does not contain enough information",
            r"do not contain enough information",
            r"insufficient (?:context|information|evidence)",
            r"cannot answer (?:this|the question) based on the provided",
            r"can't answer (?:this|the question) based on the provided",
            r"provided study material does not (?:contain|mention|explain|provide)",
            r"provided (?:text|document) does not (?:contain|mention|explain|provide)",
            r"not mentioned in the provided",
            r"cannot be answered using the provided",
            r"no information (?:was )?found in the provided",
            r"i (?:could not|couldn't) find (?:any|relevant|specific) information",
        ]
        return any(re.search(pat, text) for pat in refusal_patterns)

    @staticmethod
    def _verify_inline_citations(answer: str, verified_sources: List[Dict]) -> float:
        """Measure fraction of inline [Page X] citations backed by verified source pages."""
        cited = [int(p) for p in re.findall(r"\[(?:Source:[^,\]]+,\s*)?Page\s*(\d+)\]", answer or "", flags=re.I)]
        if not cited:
            return 1.0 if verified_sources else 0.0
        allowed = {
            int(s["page_number"])
            for s in (verified_sources or [])
            if str(s.get("page_number") or "").isdigit()
        }
        if not allowed:
            return 0.0
        return round(sum(1 for p in cited if p in allowed) / len(cited), 4)

    def _verify_supporting_sources(
        self,
        answer: str,
        candidate_chunks: List[Dict],
        requested_pdf_id: str | None = None,
        question: str = "",
        requested_pdf_ids: List[str] | None = None,
    ) -> tuple[List[Dict], float]:
        """Strictly verify cited sources and claim-level grounding against retrieved chunks."""
        from ai.retrieval.query_analyzer import tokenize_technical

        if self._is_insufficient_information_answer(answer):
            return [], 0.0

        allowed_pdf_set = {str(p).strip() for p in (requested_pdf_ids or []) if str(p).strip()}
        if not allowed_pdf_set and requested_pdf_id:
            allowed_pdf_set = {str(requested_pdf_id).strip()}

        raw_answer = re.sub(r"```.*?```", " ", answer, flags=re.DOTALL)
        raw_answer = re.sub(r"\[(?:Source:[^\]]+|Page\s*\d+[^\]]*)\]", " ", raw_answer, flags=re.I)
        raw_answer = re.sub(r"[#*`_>-]", " ", raw_answer)
        def _norm_terms(raw_txt: str, *, drop_stop: bool = False) -> set[str]:
            base = set(tokenize_technical(raw_txt))
            expanded: set[str] = set()
            for t in base:
                if drop_stop and (t in self._STOP_WORDS or t.isdigit()):
                    continue
                expanded.add(t)
                if len(t) > 4:
                    expanded.add(re.sub(r"(?:ing|es|ed|s)$", "", t))
                if "-" in t:
                    for part in t.split("-"):
                        if len(part) >= 2 and (not drop_stop or part not in self._STOP_WORDS):
                            expanded.add(part)
            return expanded

        answer_terms = _norm_terms(raw_answer, drop_stop=True)
        query_terms = _norm_terms(question, drop_stop=True)

        valid_chunks: List[Dict] = []
        verified_sources: List[Dict] = []
        seen_keys = set()
        debug_candidates = []

        for index, chunk in enumerate(candidate_chunks or []):
            if not isinstance(chunk, dict):
                continue

            metadata = self._get_metadata(chunk)
            chunk_pdf_id = (metadata.get("pdf_id") or metadata.get("pdfId") or chunk.get("pdf_id"))
            page_number = (
                metadata.get("page_number")
                or metadata.get("page")
                or chunk.get("page_number")
                or chunk.get("page")
            )
            chunk_id = (
                metadata.get("chunk_id")
                or metadata.get("chunkId")
                or chunk.get("chunk_id")
                or chunk.get("id")
            )

            # Security & Isolation: must belong to the authorized requested PDF(s)
            if allowed_pdf_set and chunk_pdf_id and str(chunk_pdf_id).strip() not in allowed_pdf_set:
                continue

            chunk_text = self._chunk_text(chunk).lower()
            if not chunk_text:
                continue

            chunk_terms = _norm_terms(chunk_text, drop_stop=False)
            answer_overlap = answer_terms.intersection(chunk_terms)
            query_overlap = query_terms.intersection(chunk_terms)

            sim_score = float(chunk.get("semantic_score", chunk.get("score", 0.0)) or 0.0)
            if chunk.get("rerank_score") is not None:
                rerank_score = self._evidence_score({"rerank_score": chunk.get("rerank_score")})
            else:
                rerank_score = sim_score

            # Require meaningful evidence overlap (avoid single-word coincidences):
            min_ans_hits = 1 if len(answer_terms) <= 4 else 2
            ans_ratio = len(answer_overlap) / max(len(answer_terms), 1)
            is_valid = False
            if len(answer_overlap) >= min_ans_hits or (answer_overlap and ans_ratio >= 0.35):
                is_valid = True
            elif len(query_overlap) >= min(2, max(1, len(query_terms))) and (
                sim_score >= self.partial_relevance_threshold or rerank_score >= 0.50
            ):
                is_valid = True

            debug_candidates.append({
                "index": index + 1,
                "chunk_id": chunk_id or f"chunk_{index+1}",
                "page": page_number if page_number is not None else "?",
                "section": metadata.get("section_title") or metadata.get("section") or metadata.get("chapter") or "N/A",
                "similarity": sim_score,
                "rerank": rerank_score,
                "decision": "VALID" if is_valid else "INVALID",
            })

            if is_valid:
                valid_chunks.append(chunk)
                dedup_key = (
                    str(chunk_pdf_id or requested_pdf_id),
                    str(page_number) if page_number is not None else str(chunk_id),
                )
                if dedup_key not in seen_keys:
                    seen_keys.add(dedup_key)
                    rec = self._source_record(chunk, str(chunk_pdf_id) if chunk_pdf_id else requested_pdf_id)
                    verified_sources.append(rec)

        # Claim-based grounding score: genuine ratio with NO hardcoded 0.85 fallback.
        # Protect numbered-list markers ("1.", "2.") and decimals ("3.14") from splitting claims mid-sentence.
        protected_answer = re.sub(r"(?<!\d)(\d{1,2})\.(?=\s)", r"\1__DOT__", raw_answer)
        claims = [
            c.replace("__DOT__", ".").strip()
            for c in re.split(r"(?<=[.!?])\s+|\n+", protected_answer)
            if len(c.strip()) > 5
        ]
        if claims and valid_chunks:
            all_valid_text = " ".join([self._chunk_text(c).lower() for c in valid_chunks]) + " " + (question or "").lower()
            all_valid_terms = _norm_terms(all_valid_text, drop_stop=False)
            supported_claims = 0
            for claim in claims:
                claim_low = claim.lower()
                if any(
                    phrase in claim_low
                    for phrase in ("not covered in the uploaded material", "not found in the uploaded material", "does not contain enough detail")
                ):
                    supported_claims += 1
                    continue
                claim_terms = _norm_terms(claim_low, drop_stop=True)
                if not claim_terms:
                    supported_claims += 1
                    continue
                overlap_count = len(claim_terms.intersection(all_valid_terms))
                min_claim_hits = 1 if len(claim_terms) <= 2 else 2
                if overlap_count >= min_claim_hits or (overlap_count / len(claim_terms)) >= 0.45:
                    supported_claims += 1
            grounding_score = round(supported_claims / len(claims), 4)
        else:
            grounding_score = 1.0 if valid_chunks and not claims else 0.0

        rag_debug_lines = [f"[RAG]\nQuery: {question or 'N/A'}"]
        for cand in debug_candidates:
            cand_str = (
                f"Candidate {cand['index']}:\n"
                f"chunk_id={cand['chunk_id']}\n"
                f"page={cand['page']}\n"
                f"section={cand['section']}\n"
                f"similarity={cand['similarity']:.2f}\n"
                f"rerank={cand['rerank']:.2f}\n"
                f"evidence={cand['decision']}"
            )
            rag_debug_lines.append(cand_str)
        final_pages = [str(s.get("page_number")) for s in verified_sources if s.get("page_number") is not None]
        final_pages_str = ", ".join(final_pages) if final_pages else "none"
        rag_debug_lines.append(f"Final evidence:\npage={final_pages_str}")
        rag_debug_lines.append(f"Final citations:\npage={final_pages_str}")
        logger.info("\n\n".join(rag_debug_lines))

        return verified_sources, grounding_score

    # Uploaded Material Detection

    _UPLOADED_MATERIAL_CUES = re.compile(
        r"\b("
        r"this pdf|the pdf|this document|the document|"
        r"this file|the file|uploaded|my (?:notes?|material|"
        r"document|pdf|file|book|slides?)|in (?:the|this) "
        r"(?:document|pdf|material|notes?|text|chapter|book|paper|slides?)|"
        r"according to (?:the|this|my) "
        r"(?:material|document|notes?|pdf|text|book|chapter)|"
        r"as (?:shown|described|mentioned|explained|stated|given) "
        r"(?:in|on|above|below)|"
        r"figure|fig\.?|diagram|table|chart|graph|illustration|image|"
        r"chapter|section|unit|page\s*\d+"
        r")\b",
        re.IGNORECASE,
    )

    # References Uploaded Material

    @classmethod
    def _references_uploaded_material(cls, question: str) -> bool:
        return bool(cls._UPLOADED_MATERIAL_CUES.search(question or ""))

    # Classify Query Intent

    _OVERVIEW_QUERY_CUES = re.compile(
        r"^\s*(?:please\s+)?(?:"
        r"summarize(?:\s+(?:this|the|my))?(?:\s+(?:pdf|document|material|notes?|file|chapter|unit))?(?:\s+(?:most\s+important|key|main)\s+(?:concepts?|topics?|points?|ideas?))?(?:\s+(?:in|from|of)\s+(?:this|the|my)\s+(?:pdf|document|material|notes?|file|chapter|unit))?"
        r"|list\s+(?:the\s+)?(?:key|main|important)\s+(?:topics?|concepts?|points?|definitions?)(?:\s+(?:and\s+examples?|covered|explained))?(?:\s+(?:in|from|of)\s+(?:this|the|my)\s+(?:pdf|document|material|notes?|file|chapter|unit))?"
        r"|give\s+me\s+(?:an?\s+overview|a\s+summary|key\s+(?:definitions?|points?|concepts?|topics?)(?:\s+and\s+examples?)?)(?:\s+(?:in|from|of)\s+(?:this|the|my)\s+(?:pdf|document|material|notes?|file|chapter|unit))?"
        r"|what\s+are\s+the\s+(?:main|key|important)\s+(?:topics?|concepts?|points?)(?:\s+(?:in|from|of|covered\s+in)\s+(?:this|the|my)\s+(?:pdf|document|material|notes?|file|chapter|unit))?"
        r"|overview\s+of\s+(?:this|the|my)\s+(?:pdf|document|material|notes?|file|chapter|unit)"
        r")\s*[?.!]*\s*$",
        re.IGNORECASE,
    )

    @classmethod
    def _is_overview_query(cls, question: str) -> bool:
        return bool(cls._OVERVIEW_QUERY_CUES.match(question or ""))

    def _select_overview_evidence(self, chunks: List[Dict], limit: int) -> List[Dict]:
        ordered = [c for c in (chunks or []) if isinstance(c, dict) and self._chunk_text(c)]
        ordered.sort(
            key=lambda c: (
                int((self._get_metadata(c).get("page_number") or self._get_metadata(c).get("page") or c.get("page_number") or 0) or 0),
                int((self._get_metadata(c).get("chunk_index") or self._get_metadata(c).get("index") or 0) or 0),
            )
        )
        cap = max(1, int(limit or self.max_context_chunks))
        if len(ordered) <= cap:
            return ordered
        if cap == 1:
            return [ordered[0]]
        step = (len(ordered) - 1) / (cap - 1)
        picked = []
        seen_idx = set()
        for i in range(cap):
            idx = round(i * step)
            if idx not in seen_idx:
                seen_idx.add(idx)
                picked.append(ordered[idx])
        return picked

    @classmethod
    def classify_query_intent(cls, question: str) -> str:
        return ("pdf" if cls._references_uploaded_material(question) else "general")

    # Figure Grounding Note

    @staticmethod
    def _figure_grounding_note(evidence: List[Dict]) -> str | None:
        for chunk in evidence:
            metadata = (RAGService._get_metadata(chunk))

            asset_type = str(metadata.get("type") or "").lower()

            if asset_type in {"figure", "image", "chart", "diagram"}:
                return (
                    "\n\n"
                    "_Note: this refers to a "
                    "figure/diagram. I answered "
                    "from its caption and the "
                    "surrounding text, not from "
                    "reading the image itself._"
                )

        return None

    # Pipeline Logger

    @staticmethod
    def _log_pipeline(message: str) -> None:
        logger.info(message)

        print(message, file=sys.stderr, flush=True)

    _STRICT_PDF_ONLY_CUES = re.compile(
        r"\b(?:only\s+(?:from|in|using)\s+(?:this|the|my)\s+(?:pdf|document|material|notes?)|strictly\s+from\s+(?:this|the|my)\s+(?:pdf|document|material))\b",
        re.IGNORECASE,
    )

    @classmethod
    def _is_strict_pdf_only(cls, question: str) -> bool:
        return bool(cls._STRICT_PDF_ONLY_CUES.search(question or ""))

    # Online Search

    def _maybe_online_search(self, question: str) -> List[Dict]:
        if not self.allow_online_search:
            return []

        try:
            return (self.web_search_service.search(question) or [])

        except Exception:
            logger.warning("[SEARCH] online search failed " "-> treating as no results")

            return []

    def _research_external(
        self,
        question: str,
        *,
        missing_subtopics: Optional[List[str]] = None,
        max_results: int = 5,
    ) -> Dict[str, Any]:
        """Run authoritative cross-checked web research when ALLOW_ONLINE_SEARCH is enabled."""
        if not self.allow_online_search:
            return {"sources": [], "independent_domains": [], "cross_checked": False}

        research_fn = getattr(self.web_search_service, "research", None)
        if callable(research_fn):
            try:
                res = research_fn(question, subtopics=missing_subtopics or None, max_results=max_results)
                if isinstance(res, dict) and isinstance(res.get("sources"), list):
                    return res
            except Exception as exc:
                logger.warning("[SEARCH] research failed -> falling back to search(): %s", type(exc).__name__)

        hits = self._maybe_online_search(" ".join(missing_subtopics) if missing_subtopics else question)
        domains = sorted({str(r.get("domain") or "") for r in hits if isinstance(r, dict) and r.get("domain")})
        return {
            "sources": hits,
            "independent_domains": domains,
            "cross_checked": len(domains) >= 2,
        }

    @staticmethod
    def _format_external_sources(results: List[Dict]) -> List[Dict[str, Any]]:
        formatted: List[Dict[str, Any]] = []
        for r in results or []:
            if not isinstance(r, dict):
                continue
            url = str(r.get("url") or "").strip()
            if not url:
                continue
            formatted.append({
                "source_type": "ONLINE_SEARCH",
                "url": url,
                "title": str(r.get("title") or url).strip(),
                "domain": r.get("domain") or "",
                "authority_tier": r.get("authority_tier") or "reference",
                "provider": r.get("provider") or "web",
            })
        return formatted

    # Answer From Search

    def _answer_from_search(
        self,
        question: str,
        results: List[Dict],
        pdf_id: str | None,
        *,
        is_ten_mark: bool = False,
        cross_checked: bool = False,
        max_tokens: int | None = None,
        pdf_figures: Optional[List[Dict]] = None,
    ) -> Dict:
        from ai.generation.diagram_service import resolve_diagrams

        web_blocks = [
            f"[Source: {r.get('title') or r.get('url')} | {r.get('url')}]\n{str(r.get('snippet') or '').strip()}"
            for r in results
            if isinstance(r, dict) and (r.get("snippet") or r.get("title"))
        ]
        context_text = "\n\n".join(web_blocks)[: self.max_context_chars]
        ext_sources = self._format_external_sources(results)

        prompt = (
            self.prompt_service.build_researched_answer_prompt(
                question,
                web_blocks,
                ext_sources,
                is_ten_mark=is_ten_mark,
            )
            if context_text
            else self.prompt_service.build_llm_only_prompt(question)
        )

        self._log_pipeline(
            f"[SEARCH] using {len(results)} authoritative external result(s) "
            f"cross_checked={cross_checked} -> ONLINE_SEARCH answer"
        )

        try:
            answer = self.generate_answer(
                prompt,
                system=(
                    "You are StudyGenie AI, an academic research assistant. "
                    "Use ONLY the verified authoritative sources supplied below. "
                    "Cite exact URLs provided. Never fabricate citations, facts, or diagram claims."
                ),
                max_tokens=max_tokens,
            ).strip()
            llm_used = bool(answer)
        except AnswerGenerationError:
            answer = ""
            llm_used = False

        if not answer:
            # Synthesize clean direct summary from verified authoritative snippets rather than refusing.
            lines = ["### Additional Researched Information"]
            for r in results[:4]:
                snip = str(r.get("snippet") or "").strip()
                title = str(r.get("title") or r.get("url") or "Source").strip()
                url = str(r.get("url") or "").strip()
                if snip:
                    lines.append(f"- {snip} ([{title}]({url}))" if url else f"- {snip}")
            answer = "\n\n".join(lines) if len(lines) > 1 else ""
            llm_used = False

        if not answer:
            return self._insufficient_context_response(question, pdf_id)

        diagram_plan, diagrams, diagram_decisions = resolve_diagrams(
            question,
            verified_text=context_text + "\n" + answer,
            pdf_figures=pdf_figures or [],
            web_search_service=self.web_search_service,
            allow_online_search=self.allow_online_search,
        )
        self._log_pipeline(f"[DIAGRAM] decisions={diagram_decisions}")

        self.successful_requests += 1
        payload: Dict[str, Any] = {
            "question": question,
            "answer": answer,
            "mode": "online_search",
            "llm_used": llm_used,
            "rag_supported": False,
            "rag_complete": False,
            "is_from_pdf": False,
            "confidence": 0.0,
            "sources": ext_sources,
            "external_sources": ext_sources,
            "cross_checked": bool(cross_checked),
            "diagrams": diagrams,
            "diagram_plan": diagram_plan,
            "diagram_decisions": diagram_decisions,
            "relatedConcepts": [],
            "retrievalMethod": "authoritative-web-research",
            "answer_source": "ONLINE_SEARCH",
            "pdfId": pdf_id,
        }
        if is_ten_mark:
            payload["questionType"] = "10_mark"
        return self.response_formatter.success(payload)

    # Insufficient Context Response

    _UNRELIABLE_GENERAL_CUES = re.compile(
        r"\b("
        r"stock price|share price|closing price|live score|weather (?:today|tomorrow|now)|"
        r"exchange rate today|breaking news|today'?s news|current president|"
        r"my (?:bank|password|ssn|phone number|email|address|grades?)|"
        r"exact lottery|tomorrow'?s"
        r")\b",
        re.IGNORECASE,
    )

    @classmethod
    def _is_unreliable_general_query(cls, question: str) -> bool:
        return bool(cls._UNRELIABLE_GENERAL_CUES.search(question or ""))

    def _should_use_general_fallback(self, question: str, *, is_ten_mark: bool = False) -> bool:
        if not self.allow_general_fallback or is_ten_mark:
            return False
        if self.classify_query_intent(question) == "pdf":
            return False
        if self._is_unreliable_general_query(question):
            return False
        return True

    def _general_tutor_response(
        self,
        question: str,
        pdf_id: str | None = None,
        best_score: float = 0.0,
        max_tokens: int | None = None,
    ) -> Dict:
        """Use the LLM only after PDF retrieval has no usable evidence.

        This is deliberately a separate mode: its answer is never marked as
        PDF-grounded and the client can show that distinction to the student.
        """
        tutor_max_tokens = min(int(max_tokens), 400) if max_tokens else 400
        try:
            answer = self.generate_answer(
                self.prompt_service.build_general_tutor_prompt(question),
                system=self.prompt_service.SYSTEM_GENERAL_TUTOR,
                max_tokens=tutor_max_tokens,
            ).strip()
        except AnswerGenerationError:
            answer = ""

        if not answer or self._is_insufficient_information_answer(answer):
            return self._insufficient_context_response(question, pdf_id, best_score)

        self.successful_requests += 1
        self._log_pipeline("[RAG] mode=GENERAL_TUTOR (no PDF evidence)")
        return self.response_formatter.success(
            {
                "question": question,
                "answer": answer,
                "mode": "general_tutor",
                "llm_used": True,
                "rag_supported": False,
                "rag_complete": False,
                "is_from_pdf": False,
                "confidence": best_score,
                "sources": [],
                "relatedConcepts": [],
                "retrievalMethod": "general-knowledge-fallback",
                "answer_source": "GENERAL_TUTOR",
                "pdfId": pdf_id,
            }
        )

    def _insufficient_context_response(
        self,
        question: str,
        pdf_id: str | None = None,
        best_score: float = 0.0,
    ) -> Dict:
        self.successful_requests += 1

        self._log_pipeline(
            "[RAG] mode=INSUFFICIENT_CONTEXT "
            "(pdf question, no relevant evidence)"
        )

        return self.response_formatter.success(
            {
                "question": question,
                "answer": self.prompt_service.MISSING_INFORMATION_RESPONSE,
                "mode": "insufficient_context",
                "llm_used": False,
                "rag_supported": False,
                "rag_complete": False,
                # The selected PDF was searched and scoped to this document.
                "is_from_pdf": bool(pdf_id),
                "confidence": best_score,
                "sources": [],
                "relatedConcepts": [],
                "retrievalMethod": ("chroma-hybrid-reranked"),
                "answer_source": ("INSUFFICIENT_CONTEXT"),
                "pdfId": pdf_id,
            }
        )

    # Retrieval System Failure Response

    def _retrieval_failure_response(self, question: str, pdf_id: str | None = None) -> Dict:
        """Explicit, distinguishable response for a retrieval-infrastructure
        failure (Chroma / embedding model).

        This is deliberately NOT "no information found" and NOT an LLM-only
        answer: retrieval could not run, so the system makes no claim about the
        material either way. Counted as a failed request and tagged so the
        Node layer and diagnostics can tell it apart from a genuine no-evidence
        result. No underlying error text is echoed (avoids leaking content).
        """

        self.failed_requests += 1

        self._log_pipeline(
            "[RAG] mode=RETRIEVAL_SYSTEM_FAILURE "
            "(retrieval infrastructure error; "
            "not a no-evidence result)"
        )

        return self.response_formatter.success(
            {
                "question": question,
                "answer": (
                    "The study material could not "
                    "be searched right now due to "
                    "a temporary system error, so "
                    "no answer was generated. This "
                    "does not mean the material "
                    "lacks the information — please "
                    "try again in a moment."
                ),
                "mode": "retrieval_error",
                "llm_used": False,
                "rag_supported": False,
                "rag_complete": False,
                # Retrieval did not complete, but the request was scoped to the PDF.
                "is_from_pdf": bool(pdf_id),
                "confidence": 0.0,
                "sources": [],
                "relatedConcepts": [],
                "retrievalMethod": ("chroma-hybrid-reranked"),
                "answer_source": ("RETRIEVAL_SYSTEM_FAILURE"),
                "retrieval_status": ("system_failure"),
                "pdfId": pdf_id,
            }
        )

    # Answer Without Context

    def _answer_without_context(
        self,
        question: str,
        pdf_id: str | None = None,
        best_score: float = 0.0,
        reason: str = "no_evidence",
    ) -> Dict:
        # In document-grounded mode, a missing retrieval result is not a
        # license to use model knowledge. Returning the deterministic fallback
        # also avoids a needless CPU-bound llama.cpp call.
        logger.info("[RAG] no evidence (reason=%s); returning safe fallback", reason)
        return self._insufficient_context_response(question, pdf_id, best_score)

    # Generate Answer

    def generate_answer(
        self,
        prompt: str,
        system: str | None = None,
        max_tokens: int | None = None,
    ) -> str:
        logger.info("Generating AI response...")

        try:
            extra: Dict[str, Any] = ({"max_tokens": max_tokens} if max_tokens else {})

            answer = self.llm_service.generate(prompt=prompt, system=system, **extra)

            logger.info("AI response generated successfully.")

            return answer

        except LLMGenerationError as error:
            logger.exception("LLM generation failed.")

            raise AnswerGenerationError(str(error))

    # Ask Question

    @staticmethod
    def _resolve_funnel(is_ten_mark: bool, base_top_k: int) -> tuple[int, int, int, int]:
        """Resolve the §7 retrieve-many -> rerank -> select funnel sizes from env.

        Returns ``(retrieval_top_k, hybrid_top_k, rerank_top_k, neighbors)``.

        The defaults reproduce the previous single-``top_k`` behaviour exactly, so
        the funnel only widens when these variables are set (opt-in, §16):

        * RAG_RETRIEVAL_TOP_K  — how many chunks the vector store returns (retrieve
          MANY). 10-mark override: RAG_TEN_MARK_RETRIEVAL_TOP_K.
        * RAG_HYBRID_TOP_K     — how many survive hybrid (semantic+keyword) ranking.
        * RAG_RERANK_TOP_K     — how many survive reranking (SELECT few).
        * RAG_CONTEXT_NEIGHBORS — ±N document-order neighbours added per match.

        Each has a RAG_TEN_MARK_* variant that wins for 10-mark answers.
        """

        def _envint(names: tuple[str, ...], default: int) -> int:
            for name in names:
                raw = os.getenv(name)
                if raw is not None and str(raw).strip():
                    try:
                        return max(1, int(raw))
                    except (TypeError, ValueError):
                        logger.warning("Invalid %s; ignoring.", name)
            return default

        if is_ten_mark:
            retrieval = _envint(("RAG_TEN_MARK_RETRIEVAL_TOP_K", "RAG_RETRIEVAL_TOP_K"), max(base_top_k * 3, 24))
            hybrid = _envint(("RAG_TEN_MARK_HYBRID_TOP_K", "RAG_HYBRID_TOP_K"), max(base_top_k * 2, 16))
            rerank = _envint(("RAG_TEN_MARK_RERANK_TOP_K", "RAG_RERANK_TOP_K"), base_top_k)
            neighbors = _envint(("RAG_TEN_MARK_CONTEXT_NEIGHBORS", "RAG_CONTEXT_NEIGHBORS"), 1)
        else:
            retrieval = _envint(("RAG_RETRIEVAL_TOP_K",), max(base_top_k * 3, 18))
            hybrid = _envint(("RAG_HYBRID_TOP_K",), max(base_top_k * 2, 12))
            rerank = _envint(("RAG_RERANK_TOP_K",), max(base_top_k, 6))
            neighbors = _envint(("RAG_CONTEXT_NEIGHBORS",), 1)

        # Keep the stages coherent: never rank/rerank more than were retrieved.
        retrieval = max(retrieval, rerank, hybrid)
        hybrid = max(hybrid, rerank)
        return retrieval, hybrid, rerank, max(0, neighbors)

    @staticmethod
    def _merge_retrieval_channels(*groups: List[Dict]) -> List[Dict]:
        """Deduplicate semantic and lexical candidates while preserving independent channel scores."""
        merged: List[Dict] = []
        positions: Dict[str, int] = {}
        for group in groups:
            for candidate in group or []:
                if not isinstance(candidate, dict):
                    continue
                content = RAGService._chunk_text(candidate)
                metadata = RAGService._get_metadata(candidate)
                key = str(metadata.get("chunk_id") or "") or re.sub(r"\W+", " ", content.lower())[:500]
                if not key:
                    continue
                item = dict(candidate)
                channel = str(item.get("retrieval_channel") or "semantic")
                channels = set(item.get("retrieval_channels") or [])
                channels.add(channel)
                item["retrieval_channels"] = sorted(channels)

                # Track semantic vs lexical score independently (never copy keyword score into semantic_score).
                if channel == "keyword":
                    item.setdefault("lexical_score", item.get("score", 0.0))
                    item.setdefault("semantic_score", 0.0)
                else:
                    item["semantic_score"] = item.get("semantic_score", item.get("score", 0.0))

                if key in positions:
                    current = merged[positions[key]]
                    current_channels = set(current.get("retrieval_channels") or []) | channels
                    current["retrieval_channels"] = sorted(current_channels)
                    try:
                        cur_sem = float(current.get("semantic_score", 0.0) or 0.0)
                        new_sem = float(item.get("semantic_score", 0.0) or 0.0)
                        if new_sem > cur_sem:
                            current["semantic_score"] = new_sem
                            current["score"] = max(float(current.get("score", 0.0) or 0.0), new_sem)
                    except (TypeError, ValueError):
                        pass
                    try:
                        cur_lex = float(current.get("lexical_score", 0.0) or 0.0)
                        new_lex = float(item.get("lexical_score", 0.0) or 0.0)
                        if new_lex > cur_lex:
                            current["lexical_score"] = new_lex
                    except (TypeError, ValueError):
                        pass
                    if item.get("bm25_score") is not None:
                        current["bm25_score"] = max(
                            float(current.get("bm25_score", 0.0) or 0.0),
                            float(item.get("bm25_score", 0.0) or 0.0),
                        )
                    if item.get("subtopic_match"):
                        current["subtopic_match"] = item["subtopic_match"]
                    continue
                positions[key] = len(merged)
                merged.append(item)
        return merged

    def ask_question(
        self,
        question: str,
        user_id: str | None = None,
        pdf_id: str | None = None,
        pdf_ids: List[str] | None = None,
        question_type: str | None = None,
        max_answer_tokens: int | None = None,
        conversation_history: List[Dict[str, str]] | None = None,
        pdf_figures: List[Dict[str, Any]] | None = None,
    ) -> Dict:
        from ai.retrieval.query_analyzer import analyze_query, assess_subtopic_coverage

        logger.info("=" * 60)
        logger.info("Processing user question...")
        logger.info("=" * 60)

        self.total_requests += 1

        request_start = (time.perf_counter())

        try:
            # Validate

            self.validate_question(question)

            conversation_window = self._normalise_conversation_history(conversation_history)
            retrieval_query = self._follow_up_retrieval_query(question, conversation_window)
            query_plan = analyze_query(question)
            subtopics = query_plan["subtopics"]

            clean_pdf_ids = [
                str(pid).strip() for pid in (pdf_ids or []) if pid is not None and str(pid).strip()
            ]
            effective_pdf_ids: List[str] | None = clean_pdf_ids if clean_pdf_ids else None
            is_multi_pdf = bool(effective_pdf_ids and len(effective_pdf_ids) > 1)
            single_pdf_id = effective_pdf_ids[0] if (effective_pdf_ids and len(effective_pdf_ids) == 1) else pdf_id

            # User Isolation (fail closed unless user_id AND at least one authorized PDF are specified)

            if not user_id or not (single_pdf_id or effective_pdf_ids):
                logger.warning(
                    "[RAG] missing user_id/pdf_id "
                    "-> isolation enforced, "
                    "retrieval skipped"
                )

                return self._answer_without_context(question, pdf_id=pdf_id, reason="isolation")

            # 10-Mark Mode

            is_ten_mark = (
                str(question_type or "")
                .strip()
                .lower()
                in {"10_mark", "10-mark", "ten_mark", "10mark", "exam"}
            )

            context_budget = (
                max(self.max_context_chars, 9000)
                if is_ten_mark
                else self.max_context_chars
            )

            try:
                answer_max_tokens = (
                    int(os.getenv("RAG_TEN_MARK_MAX_TOKENS", "1500"))
                    if is_ten_mark
                    else None
                )

            except (TypeError, ValueError):
                answer_max_tokens = (1500 if is_ten_mark else None)

            # An explicit caller override (e.g. the batch Q&A path, which answers
            # 20+ questions per subprocess) wins over the env default so a long
            # per-answer budget cannot make a large set time out.
            if max_answer_tokens is not None:
                answer_max_tokens = max_answer_tokens

            # §7 funnel: retrieve MANY -> hybrid rank -> rerank to a SELECT few.
            base_top_k = (
                max(self.max_context_chunks, 8)
                if is_ten_mark
                else self.max_context_chunks
            )
            (
                retrieval_top_k,
                hybrid_top_k,
                rerank_top_k,
                context_neighbors,
            ) = self._resolve_funnel(is_ten_mark, base_top_k)

            self._log_pipeline(
                "[RAG] funnel retrieve=%d hybrid=%d rerank=%d neighbors=%d"
                % (retrieval_top_k, hybrid_top_k, rerank_top_k, context_neighbors)
            )

            # Multi-stage Retrieval

            timings: Dict[str, float] = {}

            def log_answer_perf() -> None:
                total_ms = int((time.perf_counter() - request_start) * 1000)
                self._log_pipeline(
                    "[ANSWER-PERF] "
                    f"query_embedding={timings.get('embedding_ms', 0) / 1000:.2f}s "
                    f"chroma_retrieval={timings.get('chroma_ms', 0) / 1000:.2f}s "
                    f"filtering={timings.get('classify_ms', 0) / 1000:.2f}s "
                    f"ranking={(timings.get('rank_ms', 0) + timings.get('rerank_ms', 0)) / 1000:.2f}s "
                    f"context_building={timings.get('context_ms', 0) / 1000:.2f}s "
                    f"prompt_construction={timings.get('prompt_ms', 0) / 1000:.2f}s "
                    f"llm_generation={timings.get('llm_ms', 0) / 1000:.2f}s "
                    f"response_parsing={timings.get('response_ms', 0) / 1000:.2f}s "
                    f"total={total_ms / 1000:.2f}s"
                )
                self._log_pipeline(f"[PERF] retrieval: {timings.get('retrieve_ms', 0) / 1000:.1f}s")
                self._log_pipeline(f"[PERF] reranking: {timings.get('rerank_ms', 0) / 1000:.1f}s")
                self._log_pipeline(f"[PERF] LLM prompt construction: {timings.get('prompt_ms', 0) / 1000:.2f}s")
                self._log_pipeline(f"[PERF] LLM generation: {timings.get('llm_ms', 0) / 1000:.1f}s")

            stage_start = (time.perf_counter())

            def _call_semantic(q_text: str, k_val: int) -> List[Dict]:
                kwargs: Dict[str, Any] = {
                    "query": q_text,
                    "top_k": k_val,
                    "user_id": user_id,
                    "pdf_id": single_pdf_id,
                    "timings": timings,
                }
                if is_multi_pdf and effective_pdf_ids:
                    kwargs["pdf_ids"] = effective_pdf_ids
                    kwargs["pdf_id"] = None
                try:
                    res = self.retrieval_service.retrieve_top_k(**kwargs)
                except TypeError:
                    # Backwards compatibility with test doubles lacking pdf_ids param.
                    kwargs.pop("pdf_ids", None)
                    kwargs["pdf_id"] = single_pdf_id or (effective_pdf_ids[0] if effective_pdf_ids else None)
                    res = self.retrieval_service.retrieve_top_k(**kwargs)
                return res if isinstance(res, list) else []

            def _call_keyword(q_text: str, k_val: int) -> List[Dict]:
                keyword_retrieval = getattr(self.retrieval_service, "retrieve_keyword_candidates", None)
                if not callable(keyword_retrieval) or not (single_pdf_id or effective_pdf_ids):
                    return []
                kw_kwargs: Dict[str, Any] = {
                    "pdf_id": None if is_multi_pdf else single_pdf_id,
                    "user_id": user_id,
                    "limit": k_val,
                }
                if is_multi_pdf and effective_pdf_ids:
                    kw_kwargs["pdf_ids"] = effective_pdf_ids
                try:
                    res = keyword_retrieval(q_text, **kw_kwargs)
                except TypeError:
                    kw_kwargs.pop("pdf_ids", None)
                    kw_kwargs["pdf_id"] = single_pdf_id or (effective_pdf_ids[0] if effective_pdf_ids else None)
                    res = keyword_retrieval(q_text, **kw_kwargs)
                return res if isinstance(res, list) else []

            try:
                retrieved_chunks = _call_semantic(retrieval_query, retrieval_top_k)
            except Exception as error:
                if not (isinstance(error, RetrievalError) or getattr(error, "is_retrieval_error", False)):
                    raise
                timings["retrieve_ms"] = int((time.perf_counter() - stage_start) * 1000)
                self._log_pipeline(
                    "[RAG] retrieval_status=SYSTEM_FAILURE "
                    "retrieve_ms=%d error=%s"
                    % (timings["retrieve_ms"], type(error).__name__)
                )
                return self._retrieval_failure_response(question, pdf_id=single_pdf_id)

            # Channel 2: PDF-scoped BM25 keyword retrieval (preserves 2-char acronyms & subtopics).
            keyword_chunks: List[Dict] = []
            try:
                keyword_chunks = _call_keyword(retrieval_query, hybrid_top_k)
            except Exception as error:
                logger.warning(
                    "[RAG] keyword retrieval failed; continuing semantic-only: %s",
                    type(error).__name__,
                )
            retrieved_chunks = self._merge_retrieval_channels(retrieved_chunks, keyword_chunks)

            # Second-pass targeted subtopic retrieval when a multi-concept query has uncovered subtopics.
            if query_plan["is_multi_concept"] and subtopics and retrieved_chunks:
                first_pass_cov = assess_subtopic_coverage(subtopics, retrieved_chunks)
                extra_groups: List[List[Dict]] = []
                for missing_sub in first_pass_cov["missing"][:6]:
                    try:
                        sub_sem = _call_semantic(missing_sub, 4)
                    except Exception:
                        sub_sem = []
                    try:
                        sub_kw = _call_keyword(missing_sub, 4)
                    except Exception:
                        sub_kw = []
                    sub_hits = self._merge_retrieval_channels(sub_sem, sub_kw)
                    # Only keep chunks that genuinely mention the missing subtopic (no filler padding).
                    verified_sub_hits = [
                        h for h in sub_hits
                        if assess_subtopic_coverage([missing_sub], [h])["coverage_ratio"] > 0.0
                    ]
                    if verified_sub_hits:
                        for h in verified_sub_hits[:2]:
                            h["subtopic_match"] = missing_sub
                        extra_groups.append(verified_sub_hits[:2])
                if extra_groups:
                    retrieved_chunks = self._merge_retrieval_channels(retrieved_chunks, *extra_groups)

            timings["retrieve_ms"] = int((time.perf_counter() - stage_start) * 1000)

            # Hybrid Search (preserves independent semantic_score & lexical_score)

            stage_start = (time.perf_counter())

            # Keep subtopic-matched hits protected during hybrid cutoff so multi-concept questions
            # never drop the sole chunk covering 1 of 4 requested algorithms.
            protected_subtopic_hits = [
                c for c in retrieved_chunks if isinstance(c, dict) and c.get("subtopic_match")
            ]

            try:
                retrieved_chunks = self.hybrid_search.rank(
                    retrieval_query,
                    retrieved_chunks,
                    limit=hybrid_top_k,
                )
            except Exception as error:
                logger.warning("[RAG] hybrid ranking failed; using retrieval order: %s", type(error).__name__)
                retrieved_chunks = retrieved_chunks[:hybrid_top_k]

            if not isinstance(retrieved_chunks, list):
                retrieved_chunks = []

            if protected_subtopic_hits:
                retrieved_chunks = self._merge_retrieval_channels(retrieved_chunks, protected_subtopic_hits)

            timings["rank_ms"] = int((time.perf_counter() - stage_start) * 1000)

            # Reranker

            stage_start = (time.perf_counter())

            try:
                rerank_limit = max(rerank_top_k, len(subtopics)) if query_plan["is_multi_concept"] else rerank_top_k
                retrieved_chunks = self.reranker_service.rerank(
                    retrieval_query,
                    retrieved_chunks,
                    top_k=rerank_limit,
                )
            except Exception as error:
                logger.warning("[RAG] reranking failed; using hybrid ranking: %s", type(error).__name__)
                retrieved_chunks = retrieved_chunks[:max(rerank_top_k, len(protected_subtopic_hits))]

            if not isinstance(retrieved_chunks, list):
                retrieved_chunks = []

            timings["rerank_ms"] = int((time.perf_counter() - stage_start) * 1000)

            # Evidence Classification & Subtopic Coverage

            stage_start = (time.perf_counter())

            evidence_query = retrieval_query if conversation_history else question
            (
                evidence_level,
                evidence,
                best_score,
            ) = self.classify_evidence(evidence_query, retrieved_chunks)

            # Ensure verified targeted subtopic hits stay in evidence even if their combined
            # global query score was diluted across 4+ distinct concepts.
            if evidence_level != "none" and protected_subtopic_hits:
                evidence = self._merge_retrieval_channels(evidence, protected_subtopic_hits)

            coverage_report = assess_subtopic_coverage(subtopics, evidence) if subtopics else {
                "subtopics": [],
                "supported": [],
                "missing": [],
                "coverage_ratio": 1.0 if evidence else 0.0,
                "per_subtopic_hits": {},
            }
            # When a multi-concept question has BOTH supported and genuinely missing subtopics,
            # mark as partial so the answer discloses the missing subtopic explicitly.
            if (
                evidence_level == "sufficient"
                and query_plan["is_multi_concept"]
                and coverage_report["supported"]
                and coverage_report["missing"]
            ):
                evidence_level = "partial"

            timings["classify_ms"] = int((time.perf_counter() - stage_start) * 1000)

            query_intent = self.classify_query_intent(question)

            self._log_pipeline(
                "[RAG] query=\"%s\" | "
                "intent=%s | mode10=%s | "
                "retrieved=%d | "
                "best_score=%.2f | "
                "evidence=%s"
                % (
                    (question or "")[:60].replace("\n", " "),
                    query_intent,
                    is_ten_mark,
                    len(retrieved_chunks),
                    best_score,
                    evidence_level,
                )
            )

            self._log_pipeline(
                "[RAG] timings "
                "retrieve_ms=%d "
                "embedding_ms=%d "
                "chroma_ms=%d "
                "rank_ms=%d "
                "rerank_ms=%d "
                "classify_ms=%d"
                % (
                    timings["retrieve_ms"],
                    timings.get("embedding_ms", 0),
                    timings.get("chroma_ms", 0),
                    timings["rank_ms"],
                    timings["rerank_ms"],
                    timings["classify_ms"],
                )
            )

            # Sources

            sources = [self._source_record(chunk, pdf_id) for chunk in evidence]

            resolved_pdf_id = (pdf_id or (sources[0].get("pdf_id") if sources else None))

            related_concepts = (self._related_concepts(evidence))

            # Whole-document overview/summary prompts lack entity terms, so cross-encoder
            # lexical scoring can return "none" even when the PDF has indexed chunks.
            if evidence_level == "none" and pdf_id and retrieved_chunks and self._is_overview_query(question):
                overview_chunks = self._select_overview_evidence(retrieved_chunks, self.max_context_chunks)
                if overview_chunks:
                    evidence = overview_chunks
                    evidence_level = "sufficient"
                    best_score = round(
                        max((float(c.get("semantic_score", c.get("score", 0.0)) or 0.0) for c in evidence), default=0.0),
                        4,
                    )
                    sources = [self._source_record(chunk, pdf_id) for chunk in evidence]
                    resolved_pdf_id = (pdf_id or (sources[0].get("pdf_id") if sources else None))
                    related_concepts = self._related_concepts(evidence)
                    logger.info(
                        "[RAG] overview query fallback selected %d representative chunk(s) from pdf_id=%s",
                        len(evidence),
                        pdf_id,
                    )

            # No Relevant Evidence -> Authoritative Web Research (when enabled), then General Tutor / Insufficient Context

            if evidence_level == "none":
                if (
                    self.allow_online_search
                    and not self._is_unreliable_general_query(question)
                    and not self._is_strict_pdf_only(question)
                ):
                    research_res = self._research_external(question, max_results=5)
                    web_hits = research_res.get("sources") or []
                    if web_hits:
                        result = self._answer_from_search(
                            question,
                            web_hits,
                            pdf_id=pdf_id,
                            is_ten_mark=is_ten_mark,
                            cross_checked=bool(research_res.get("cross_checked")),
                            max_tokens=answer_max_tokens,
                            pdf_figures=pdf_figures,
                        )
                        log_answer_perf()
                        return result

                if self._should_use_general_fallback(question, is_ten_mark=is_ten_mark):
                    result = self._general_tutor_response(
                        question,
                        pdf_id=pdf_id,
                        best_score=best_score,
                        max_tokens=answer_max_tokens,
                    )
                    log_answer_perf()
                    return result

                # Strict PDF mode / explicit document question / unreliable query / offline:
                log_answer_perf()
                return self._insufficient_context_response(
                    question,
                    pdf_id=pdf_id,
                    best_score=best_score,
                )

            # Context Expansion

            stage_start = (time.perf_counter())

            context_chunks = (
                self._order_for_context(
                    self._expand_context(
                        evidence,
                        user_id=user_id,
                        pdf_id=resolved_pdf_id,
                        neighbors=context_neighbors,
                    )
                )
            )

            timings["expand_ms"] = int((time.perf_counter() - stage_start) * 1000)

            # Build Context

            stage_start = time.perf_counter()
            context = (
                self._truncate_context(self.build_context(context_chunks), budget=context_budget)
            )
            timings["context_ms"] = int((time.perf_counter() - stage_start) * 1000)

            logger.info(
                "[RAG] context_blocks=%d "
                "context_chars=%d "
                "expand_ms=%d",
                len(context),
                sum(len(block) for block in context),
                timings["expand_ms"],
            )

            # RAG ONLY

            if evidence_level == "sufficient":
                logger.info("[RAG] mode=RAG_ONLY " "(sufficient) -> " "LLM grounded in context")

                self._log_pipeline(
                    "[LLM] generating grounded "
                    "answer (mode=RAG_ONLY%s)"
                    % ("/10_mark" if is_ten_mark else "")
                )

                stage_start = time.perf_counter()
                prompt = (
                    self.prompt_service
                    .build_ten_mark_prompt(
                        question,
                        context,
                        partial=False,
                        conversation_history=conversation_window,
                        coverage_report=coverage_report,
                    )
                    if is_ten_mark
                    else self.prompt_service
                    .build_rag_only_prompt(
                        question,
                        context,
                        conversation_history=conversation_window,
                        coverage_report=coverage_report,
                    )
                )
                timings["prompt_ms"] = int((time.perf_counter() - stage_start) * 1000)

                gen_start = (time.perf_counter())

                try:
                    answer = (
                        self.generate_answer(
                            prompt,
                            system=(self.prompt_service.SYSTEM_GROUNDING),
                            max_tokens=(answer_max_tokens),
                        )
                        .strip()
                    )

                    if not answer:
                        raise AnswerGenerationError("LLM returned an " "empty grounded answer.")

                    llm_used = True
                    answer_error = None

                except AnswerGenerationError as error:
                    logger.warning("[RAG] RAG_ONLY LLM failed " "-> returning evidence text")

                    answer = (self._evidence_answer(evidence))

                    llm_used = False
                    answer_error = str(error)

                self._log_pipeline(
                    "[LLM] timings "
                    "generate_ms=%d "
                    "total_ms=%d "
                    "mode=rag"
                    % (
                        int((time.perf_counter() - gen_start) * 1000),
                        int((time.perf_counter() - request_start) * 1000),
                    )
                )
                timings["llm_ms"] = int((time.perf_counter() - gen_start) * 1000)

                # Check for refusal / insufficient evidence in generated answer
                if llm_used and self._is_insufficient_information_answer(answer):
                    log_answer_perf()
                    return self._insufficient_context_response(
                        question,
                        pdf_id=resolved_pdf_id,
                        best_score=best_score,
                    )

                # Strictly verify supporting sources against answer claims
                if not llm_used and answer_error:
                    verified_sources = [self._source_record(c, resolved_pdf_id) for c in evidence]
                    grounding_score = 1.0
                else:
                    verified_sources, grounding_score = self._verify_supporting_sources(
                        answer=answer,
                        candidate_chunks=context_chunks,
                        requested_pdf_id=None if is_multi_pdf else resolved_pdf_id,
                        requested_pdf_ids=effective_pdf_ids,
                        question=evidence_query,
                    )

                if not verified_sources or grounding_score < 0.60:
                    logger.info(
                        "[RAG] Insufficient verified grounding in RAG mode (grounding=%.2f, sources=%d). Refusing ungrounded answer.",
                        grounding_score,
                        len(verified_sources),
                    )
                    log_answer_perf()
                    return self._insufficient_context_response(
                        question,
                        pdf_id=resolved_pdf_id,
                        best_score=best_score,
                    )

                # Figure note for verified figures only
                figure_note = (self._figure_grounding_note(verified_sources))

                if figure_note:
                    answer = (f"{answer}" f"{figure_note}")

                from ai.generation.diagram_service import resolve_diagrams

                diagram_plan, diagrams, diagram_decisions = resolve_diagrams(
                    question,
                    verified_text="\n".join(context) + "\n" + answer,
                    pdf_figures=pdf_figures or [],
                    web_search_service=self.web_search_service,
                    allow_online_search=self.allow_online_search and not self._is_strict_pdf_only(question),
                )
                self._log_pipeline(
                    f"[SOURCES] pdf_pages={[s.get('page_number') for s in verified_sources]} "
                    f"external=0 diagrams={diagram_decisions}"
                )

                self.successful_requests += 1
                citation_acc = self._verify_inline_citations(answer, verified_sources)
                ret_lat_ms = round(
                    timings.get("retrieve_ms", 0) + timings.get("rank_ms", 0) + timings.get("rerank_ms", 0) + timings.get("classify_ms", 0),
                    2,
                )
                gen_lat_ms = round(timings.get("prompt_ms", 0) + timings.get("llm_ms", 0), 2)

                provider_key = getattr(self.llm_service, "provider_key", None) or getattr(self.llm_service, "provider_name", None)
                provider_model = getattr(self.llm_service, "model_name", None)
                payload = {
                    "question": question,
                    "answer": answer,
                    "mode": "rag",
                    "llm_used": llm_used,
                    "llm_provider": provider_key,
                    "llm_model": provider_model,
                    "rag_supported": True,
                    "rag_complete": True,
                    "is_from_pdf": True,
                    "confidence": best_score,
                    "grounding_score": round(grounding_score, 4),
                    "citation_accuracy": citation_acc,
                    "coverage_report": coverage_report,
                    "retrieval_latency_ms": ret_lat_ms,
                    "generation_latency_ms": gen_lat_ms,
                    "sources": verified_sources,
                    "external_sources": [],
                    "cross_checked": False,
                    "diagrams": diagrams,
                    "diagram_plan": diagram_plan,
                    "diagram_decisions": diagram_decisions,
                    "relatedConcepts": (related_concepts),
                    "retrievalMethod": ("chroma-hybrid-reranked"),
                    "answer_source": "PDF_RAG",
                    "pdfId": resolved_pdf_id,
                }

                if is_ten_mark:
                    payload["questionType"] = "10_mark"

                if answer_error:
                    payload["answer_error"] = answer_error

                response_start = time.perf_counter()
                formatted = (self.response_formatter.success(payload))
                timings["response_ms"] = int((time.perf_counter() - response_start) * 1000)
                log_answer_perf()
                return formatted

            # RAG + LLM (Partial PDF evidence -> research missing parts when allowed, clearly separated)

            from ai.generation.diagram_service import resolve_diagrams

            research_hits: List[Dict] = []
            ext_sources: List[Dict] = []
            web_blocks: List[str] = []
            cross_checked = False
            if (
                self.allow_online_search
                and not self._is_unreliable_general_query(question)
                and not self._is_strict_pdf_only(question)
            ):
                research_res = self._research_external(
                    question,
                    missing_subtopics=coverage_report.get("missing") or None,
                    max_results=4,
                )
                research_hits = research_res.get("sources") or []
                cross_checked = bool(research_res.get("cross_checked"))
                ext_sources = self._format_external_sources(research_hits)
                web_blocks = [
                    f"[Source: {r.get('title') or r.get('url')} | {r.get('url')}]\n{str(r.get('snippet') or '').strip()}"
                    for r in research_hits
                    if isinstance(r, dict) and (r.get("snippet") or r.get("title"))
                ]

            logger.info(
                "[RAG] mode=RAG_PLUS_LLM (partial) external_sources=%d cross_checked=%s",
                len(ext_sources),
                cross_checked,
            )

            self._log_pipeline(
                "[LLM] generating grounded answer (mode=RAG_PLUS_LLM%s%s)"
                % ("/10_mark" if is_ten_mark else "", "+RESEARCH" if ext_sources else "")
            )

            stage_start = time.perf_counter()
            if ext_sources and web_blocks:
                prompt = self.prompt_service.build_hybrid_pdf_research_prompt(
                    question,
                    context,
                    web_blocks,
                    ext_sources,
                    is_ten_mark=is_ten_mark,
                    coverage_report=coverage_report,
                    conversation_history=conversation_window,
                )
            elif is_ten_mark:
                prompt = self.prompt_service.build_ten_mark_prompt(
                    question,
                    context,
                    partial=True,
                    conversation_history=conversation_window,
                    coverage_report=coverage_report,
                )
            else:
                prompt = self.prompt_service.build_partial_prompt(
                    question,
                    context,
                    conversation_history=conversation_window,
                    coverage_report=coverage_report,
                )
            timings["prompt_ms"] = int((time.perf_counter() - stage_start) * 1000)

            gen_start = (time.perf_counter())

            try:
                answer = (
                    self.generate_answer(
                        prompt,
                        system=(self.prompt_service.SYSTEM_GROUNDING),
                        max_tokens=(answer_max_tokens),
                    )
                    .strip()
                )

                if not answer:
                    raise AnswerGenerationError("LLM returned an " "empty answer.")

                llm_used = True
                answer_error = None

            except AnswerGenerationError as error:
                logger.warning("[RAG] partial LLM failed " "-> returning evidence text")

                if ext_sources and research_hits:
                    web_summary = "\n".join(
                        f"- {str(r.get('snippet') or '').strip()} ([{r.get('title') or r.get('url')}]({r.get('url')}))"
                        for r in research_hits[:3]
                        if r.get("snippet")
                    )
                    answer = (
                        f"### A. From Uploaded Study Material\n\n{self._evidence_answer(evidence)}\n\n"
                        f"### B. Additional Researched Information\n\n{web_summary}"
                    )
                else:
                    answer = (
                        f"{self._evidence_answer(evidence)}\n\n"
                        "I found the information above "
                        "in your uploaded material, but "
                        "it does not contain enough detail "
                        "to fully answer the question."
                    )

                llm_used = False
                answer_error = str(error)

            self._log_pipeline(
                "[LLM] timings "
                "generate_ms=%d "
                "total_ms=%d "
                "mode=rag_enriched"
                % (
                    int((time.perf_counter() - gen_start) * 1000),
                    int((time.perf_counter() - request_start) * 1000),
                )
            )
            timings["llm_ms"] = int((time.perf_counter() - gen_start) * 1000)

            # Check for refusal / insufficient evidence in generated answer
            if llm_used and self._is_insufficient_information_answer(answer):
                log_answer_perf()
                return self._insufficient_context_response(
                    question,
                    pdf_id=resolved_pdf_id,
                    best_score=best_score,
                )

            # Strictly verify PDF supporting sources against PDF claims (keep Section A honest).
            verify_text = answer
            if ext_sources:
                sec_a = re.split(r"###?\s*B\.\s*Additional\s+Researched", answer, maxsplit=1, flags=re.I)[0]
                if sec_a.strip():
                    verify_text = sec_a

            if not llm_used and answer_error:
                verified_sources = [self._source_record(c, resolved_pdf_id) for c in evidence]
                grounding_score = 1.0
            else:
                verified_sources, grounding_score = self._verify_supporting_sources(
                    answer=verify_text,
                    candidate_chunks=context_chunks,
                    requested_pdf_id=None if is_multi_pdf else resolved_pdf_id,
                    requested_pdf_ids=effective_pdf_ids,
                    question=evidence_query,
                )

            if not verified_sources or grounding_score < 0.60:
                if ext_sources and research_hits:
                    return self._answer_from_search(
                        question,
                        research_hits,
                        pdf_id=resolved_pdf_id,
                        is_ten_mark=is_ten_mark,
                        cross_checked=cross_checked,
                        max_tokens=answer_max_tokens,
                        pdf_figures=pdf_figures,
                    )
                logger.info(
                    "[RAG] Insufficient verified grounding in enriched mode (grounding=%.2f, sources=%d). Refusing ungrounded answer.",
                    grounding_score,
                    len(verified_sources),
                )
                log_answer_perf()
                return self._insufficient_context_response(
                    question,
                    pdf_id=resolved_pdf_id,
                    best_score=best_score,
                )

            # Figure note for verified figures only
            figure_note = (self._figure_grounding_note(verified_sources))

            if figure_note:
                answer = (f"{answer}" f"{figure_note}")

            diagram_plan, diagrams, diagram_decisions = resolve_diagrams(
                question,
                verified_text="\n".join(context + web_blocks) + "\n" + answer,
                pdf_figures=pdf_figures or [],
                web_search_service=self.web_search_service,
                allow_online_search=self.allow_online_search and not self._is_strict_pdf_only(question),
            )
            self._log_pipeline(
                f"[SOURCES] pdf_pages={[s.get('page_number') for s in verified_sources]} "
                f"external={[s.get('domain') for s in ext_sources]} diagrams={diagram_decisions}"
            )

            self.successful_requests += 1
            citation_acc = self._verify_inline_citations(verify_text, verified_sources)
            ret_lat_ms = round(
                timings.get("retrieve_ms", 0) + timings.get("rank_ms", 0) + timings.get("rerank_ms", 0) + timings.get("classify_ms", 0),
                2,
            )
            gen_lat_ms = round(timings.get("prompt_ms", 0) + timings.get("llm_ms", 0), 2)

            logger.info("Question answered successfully.")

            provider_key = getattr(self.llm_service, "provider_key", None) or getattr(self.llm_service, "provider_name", None)
            provider_model = getattr(self.llm_service, "model_name", None)
            payload = {
                "question": question,
                "answer": answer,
                "mode": "rag_enriched",
                "llm_used": llm_used,
                "llm_provider": provider_key,
                "llm_model": provider_model,
                "rag_supported": True,
                "rag_complete": False,
                "is_from_pdf": True,
                "confidence": best_score,
                "grounding_score": round(grounding_score, 4),
                "citation_accuracy": citation_acc,
                "coverage_report": coverage_report,
                "retrieval_latency_ms": ret_lat_ms,
                "generation_latency_ms": gen_lat_ms,
                "sources": verified_sources,
                "external_sources": ext_sources,
                "cross_checked": cross_checked,
                "diagrams": diagrams,
                "diagram_plan": diagram_plan,
                "diagram_decisions": diagram_decisions,
                "relatedConcepts": (related_concepts),
                "retrievalMethod": ("chroma-hybrid-reranked+research" if ext_sources else "chroma-hybrid-reranked"),
                "answer_source": "PDF_RAG_AND_RESEARCH" if ext_sources else "PDF_RAG",
                "pdfId": resolved_pdf_id,
            }

            if is_ten_mark:
                payload["questionType"] = "10_mark"

            if answer_error:
                payload["answer_error"] = answer_error

            response_start = time.perf_counter()
            formatted = (self.response_formatter.success(payload))
            timings["response_ms"] = int((time.perf_counter() - response_start) * 1000)
            log_answer_perf()
            return formatted

        except Exception as error:
            self.failed_requests += 1

            logger.exception("RAG pipeline failed.")

            return (self.response_formatter.error(str(error)))

    # Health Check

    def health_check(self) -> bool:
        """Verify all RAG components are available."""

        logger.info("Running RAG Service health check...")

        try:
            retrieval_ok = (self.retrieval_service.health_check())

            llm_ok = (self.llm_service.health_check())

            if (retrieval_ok and llm_ok):
                logger.info("RAG Service is healthy.")

                return True

            logger.warning("One or more services " "are unavailable.")

            return False

        except Exception:
            logger.exception("Health check failed.")

            return False

    # Get Statistics

    def get_statistics(self) -> Dict:
        """Return RAG service statistics."""

        return {
            "service": "RAG Service",
            "total_requests": (self.total_requests),
            "successful_requests": (self.successful_requests),
            "failed_requests": (self.failed_requests),
            "success_rate": round(
                (self.successful_requests / max(self.total_requests, 1))
                * 100,
                2,
            ),
            "max_context_chunks": (self.max_context_chunks),
        }

    # Reset Statistics

    def reset_statistics(self) -> None:
        """Reset request statistics."""

        logger.info("Resetting RAG statistics...")

        self.total_requests = 0
        self.successful_requests = 0
        self.failed_requests = 0

    # Close Resources

    def close(self) -> None:
        """
        Release resources.

        Reserved for future implementations.
        """

        logger.info("Closing RAG Service...")

        try:
            self.retrieval_service.close()

        except Exception:
            logger.warning("Retrieval Service close skipped.")

    # Callable Interface

    def __call__(self, question: str) -> Dict:
        """
        Allow direct invocation.

        Example:
            response = rag_service(
                "What is Machine Learning?"
            )
        """

        return self.ask_question(question)
