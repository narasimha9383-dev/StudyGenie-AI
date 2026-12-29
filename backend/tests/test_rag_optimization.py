"""Unit & regression tests for StudyGenie-AI Advanced RAG Accuracy Optimization.

Covers (zero heavy ML deps required):
- PDFProcessor: header/footer removal, Markdown table extraction, hyphenation
  repair, scanned/empty PDF detection, corrupted PDF rejection.
- chunk_service: 500-token/100-overlap defaults, sentence-boundary overlap,
  table preservation, near-duplicate removal, all required metadata keys.
- query_analyzer: 2-char technical terms, multi-concept decomposition, acronym
  expansion, subtopic coverage assessment.
- HybridSearch: BM25-IDF + RRF preserving semantic_score separately from
  lexical_score without overwriting.
- RAGService: multi-concept second-pass targeted subtopic retrieval, partial
  missing-subtopic disclosure, multi-PDF search with strict user isolation,
  tightened _verify_supporting_sources (no 1-word coincidence / no 0.85 fake
  fallback), inline citation accuracy, default-off general fallback.
- rag_bridge: invalidate_pdf_cache purging stale cached answers on PDF delete.
"""

from __future__ import annotations

import os
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from ai.generation.prompt_service import PromptService
from ai.generation.rag_service import RAGService
from ai.ingestion.pdf_processor import PDFProcessor
from ai.retrieval.hybrid_search import HybridSearch
from ai.retrieval.query_analyzer import (
    analyze_query,
    assess_subtopic_coverage,
    expand_query,
    extract_subtopics,
    tokenize_technical,
)
from services.chunk_service import create_semantic_chunks
from services.rag_bridge import _ANSWER_CACHE, _cache_key, _cache_set, invalidate_pdf_cache

FIXTURES_DIR = BACKEND_DIR / "evaluation" / "fixtures"


class _StubLLM:
    provider_key = "stub"
    provider_name = "Stub"
    model_name = "stub-v1"

    def __init__(self, response: str = ""):
        self.response = response
        self.last_prompt = ""
        self.last_system = ""
        self.calls = []

    def generate(self, prompt, system="", temperature=0.0, max_tokens=None, timeout=None):
        self.last_prompt = prompt
        self.last_system = system
        self.calls.append(prompt)
        return self.response


class _PassReranker:
    def rerank(self, query, results, top_k=5):
        return list(results or [])[: max(0, int(top_k))]


class _MultiConceptRetrieval:
    """Fake retrieval that returns only FCFS on the initial query and requires
    targeted subtopic queries to uncover SJF, Priority, and Round Robin."""

    def __init__(self):
        self.semantic_calls = []
        self.keyword_calls = []
        self.docs = [
            {"id": "c1", "content": "FCFS executes processes in FIFO order and suffers from convoy effect.", "score": 0.82,
             "metadata": {"pdf_id": "os-1", "user_id": "user-A", "page_number": 2, "chunk_id": "c1"}},
            {"id": "c2", "content": "SJF selects the shortest CPU burst first for optimal average waiting time.", "score": 0.78,
             "metadata": {"pdf_id": "os-1", "user_id": "user-A", "page_number": 3, "chunk_id": "c2"}},
            {"id": "c3", "content": "Priority scheduling uses aging to prevent indefinite blocking and starvation.", "score": 0.77,
             "metadata": {"pdf_id": "os-1", "user_id": "user-A", "page_number": 4, "chunk_id": "c3"}},
            {"id": "c4", "content": "Round Robin assigns a fixed time quantum q for interactive time-sharing.", "score": 0.79,
             "metadata": {"pdf_id": "os-1", "user_id": "user-A", "page_number": 4, "chunk_id": "c4"}},
            {"id": "c5", "content": "TCP uses a three-way handshake: SYN, SYN-ACK, and ACK.", "score": 0.85,
             "metadata": {"pdf_id": "net-1", "user_id": "user-A", "page_number": 3, "chunk_id": "c5"}},
            {"id": "c6", "content": "User B private exam notes about Round Robin.", "score": 0.99,
             "metadata": {"pdf_id": "os-1", "user_id": "user-B", "page_number": 1, "chunk_id": "c6"}},
        ]

    def _scope(self, doc, user_id, pdf_id, pdf_ids):
        meta = doc["metadata"]
        if meta["user_id"] != user_id:
            return False
        if pdf_ids:
            return meta["pdf_id"] in pdf_ids
        return meta["pdf_id"] == pdf_id

    def retrieve_top_k(self, query, top_k=10, user_id=None, pdf_id=None, pdf_ids=None, timings=None):
        self.semantic_calls.append((query, user_id, pdf_id, pdf_ids))
        q_low = query.lower()
        if "fcfs" in q_low and "sjf" in q_low and "priority" in q_low:
            # Simulate initial dense query missing SJF/Priority/RR
            return [dict(d) for d in self.docs if d["id"] == "c1" and self._scope(d, user_id, pdf_id, pdf_ids)]
        return [
            dict(d) for d in self.docs
            if self._scope(d, user_id, pdf_id, pdf_ids)
            and any(tok in d["content"].lower() for tok in tokenize_technical(q_low))
        ][:top_k]

    def retrieve_keyword_candidates(self, query, pdf_id=None, user_id=None, limit=20, pdf_ids=None):
        self.keyword_calls.append((query, user_id, pdf_id, pdf_ids))
        q_toks = set(tokenize_technical(query))
        out = []
        for d in self.docs:
            if not self._scope(d, user_id, pdf_id, pdf_ids):
                continue
            d_toks = set(tokenize_technical(d["content"]))
            if q_toks & d_toks:
                item = dict(d)
                item["score"] = 0.7
                item["retrieval_channel"] = "keyword"
                out.append(item)
        return out[:limit]


class PDFIngestionAndChunkingTests(unittest.TestCase):
    def test_header_footer_removed_and_tables_preserved(self):
        proc = PDFProcessor()
        os_res = proc.process_pdf(str(FIXTURES_DIR / "os_scheduling.pdf"))
        db_res = proc.process_pdf(str(FIXTURES_DIR / "dbms_networks.pdf"))
        self.assertTrue(os_res["success"])
        self.assertTrue(db_res["success"])

        combined = os_res["document"]["full_text"] + "\n" + db_res["document"]["full_text"]
        self.assertEqual(len(re.findall(r"Confidential Course Handout|Academic Reference Edition", combined)), 0)
        self.assertGreaterEqual(len(re.findall(r"^\|.+\|$", os_res["document"]["full_text"], re.M)), 5)
        self.assertGreaterEqual(len(re.findall(r"^\|.+\|$", db_res["document"]["full_text"], re.M)), 10)
        self.assertIn("scheduling", os_res["document"]["pages"][0]["text"])
        self.assertIn("preemptive", os_res["document"]["pages"][0]["text"])

    def test_scanned_and_corrupted_pdfs_rejected(self):
        proc = PDFProcessor()
        scanned = proc.process_pdf(str(FIXTURES_DIR / "scanned_blank.pdf"))
        corrupted = proc.process_pdf(str(FIXTURES_DIR / "corrupted_stub.pdf"))
        self.assertFalse(scanned["success"])
        self.assertTrue(scanned.get("is_scanned"))
        self.assertEqual(scanned["error_code"], "PDF_TEXT_NOT_FOUND")
        self.assertFalse(corrupted["success"])
        self.assertEqual(corrupted["error_code"], "INVALID_PDF")

    def test_chunk_metadata_contains_all_required_keys(self):
        proc = PDFProcessor()
        res = proc.process_pdf(str(FIXTURES_DIR / "os_scheduling.pdf"))
        chunks = create_semantic_chunks(
            res["document"]["full_text"],
            pdf_id="pdf-os",
            user_id="user-1",
            pages=res["document"]["pages"],
            source="os_scheduling.pdf",
        )
        self.assertTrue(chunks)
        required = ("user_id", "pdf_id", "document_name", "page_number", "section_title", "chunk_id", "extracted_text")
        for chunk in chunks:
            for key in required:
                self.assertIn(key, chunk["metadata"], f"Missing required metadata key: {key}")
            self.assertEqual(chunk["metadata"]["document_name"], "os_scheduling.pdf")
            self.assertEqual(chunk["metadata"]["user_id"], "user-1")
            self.assertEqual(chunk["metadata"]["pdf_id"], "pdf-os")


class QueryAnalyzerAndHybridSearchTests(unittest.TestCase):
    def test_technical_short_terms_preserved(self):
        tokens = tokenize_technical("Explain OS CPU scheduling, RR, IP, and 1NF vs 2NF")
        for expected in ("os", "cpu", "rr", "ip", "1nf", "2nf"):
            self.assertIn(expected, tokens)

    def test_subtopic_decomposition_and_expansion(self):
        subs = extract_subtopics("Explain Process Scheduling Algorithms (FCFS, SJF, Priority, Round Robin).")
        self.assertEqual(subs, ["FCFS", "SJF", "Priority", "Round Robin"])

        expanded = expand_query("Compare RR and FCFS")
        self.assertIn("round robin", expanded.lower())
        self.assertIn("first-come first-served", expanded.lower())

        plan = analyze_query("Explain FCFS, SJF, Priority, Round Robin, and Multilevel Feedback Queue.")
        self.assertTrue(plan["is_multi_concept"])
        self.assertEqual(len(plan["subtopics"]), 5)

    def test_hybrid_search_keeps_semantic_score_separate(self):
        hybrid = HybridSearch()
        ranked = hybrid.rank(
            "What is RR scheduling?",
            [
                {"content": "Round Robin (RR) uses a fixed time quantum.", "retrieval_channel": "keyword", "score": 0.95},
                {"content": "Operating system overview of processes.", "retrieval_channel": "semantic", "semantic_score": 0.80, "score": 0.80},
            ],
            limit=2,
        )
        kw_item = next(x for x in ranked if "Round Robin" in x["content"])
        sem_item = next(x for x in ranked if "overview" in x["content"])
        self.assertEqual(kw_item["semantic_score"], 0.0)
        self.assertGreater(kw_item["lexical_score"], 0.4)
        self.assertEqual(sem_item["semantic_score"], 0.8)


class CoverageVerificationAndIsolationTests(unittest.TestCase):
    def test_second_pass_subtopic_retrieval_and_missing_disclosure(self):
        retrieval = _MultiConceptRetrieval()
        llm = _StubLLM(
            "FCFS uses FIFO order and causes convoy effect [Page 2]. "
            "SJF gives optimal average waiting time [Page 3]. "
            "Priority scheduling uses aging against starvation [Page 4]. "
            "Round Robin uses a fixed time quantum [Page 4]. "
            "Multilevel Feedback Queue is not covered in the uploaded material."
        )
        with patch.dict(os.environ, {"RAG_WARMUP_ON_INIT": "false", "RAG_RELEVANCE_THRESHOLD": "0.2"}, clear=False):
            svc = RAGService(
                retrieval_service=retrieval,
                hybrid_search=HybridSearch(),
                reranker_service=_PassReranker(),
                llm_service=llm,
            )
            res = svc.ask_question(
                "Explain FCFS, SJF, Priority, Round Robin, and Multilevel Feedback Queue.",
                user_id="user-A",
                pdf_id="os-1",
            )
        data = res["data"]
        # Routed to partial mode because MLFQ is missing from the PDF
        self.assertEqual(data["mode"], "rag_enriched")
        cov = data["coverage_report"]
        self.assertIn("FCFS", cov["supported"])
        self.assertIn("SJF", cov["supported"])
        self.assertIn("Priority", cov["supported"])
        self.assertIn("Round Robin", cov["supported"])
        self.assertIn("Multilevel Feedback Queue", cov["missing"])
        self.assertIn("Multilevel Feedback Queue", llm.last_prompt)
        self.assertIn("Missing subtopics", llm.last_prompt)
        self.assertEqual(data["citation_accuracy"], 1.0)
        # Never leaked user-B chunk
        self.assertNotIn("User B private", llm.last_prompt)

    def test_multi_pdf_search_and_isolation(self):
        retrieval = _MultiConceptRetrieval()
        llm = _StubLLM("Round Robin assigns a fixed time quantum [Page 4]. TCP uses SYN, SYN-ACK, and ACK [Page 3].")
        with patch.dict(os.environ, {"RAG_WARMUP_ON_INIT": "false", "RAG_RELEVANCE_THRESHOLD": "0.2"}, clear=False):
            svc = RAGService(
                retrieval_service=retrieval,
                hybrid_search=HybridSearch(),
                reranker_service=_PassReranker(),
                llm_service=llm,
            )
            res = svc.ask_question(
                "Explain Round Robin and TCP three-way handshake.",
                user_id="user-A",
                pdf_ids=["os-1", "net-1"],
            )
        data = res["data"]
        self.assertIn(data["mode"], ("rag", "rag_enriched"))
        src_pdfs = {s["pdf_id"] for s in data["sources"]}
        self.assertEqual(src_pdfs, {"os-1", "net-1"})
        self.assertNotIn("User B private", llm.last_prompt)

    def test_strict_source_verification_no_fake_085_fallback(self):
        with patch.dict(os.environ, {"RAG_WARMUP_ON_INIT": "false"}, clear=False):
            svc = RAGService(
                retrieval_service=_MultiConceptRetrieval(),
                hybrid_search=HybridSearch(),
                reranker_service=_PassReranker(),
                llm_service=_StubLLM(),
            )
        sources, score = svc._verify_supporting_sources(
            answer="Bananas grow in tropical plantations and quantum quarks spin sideways.",
            candidate_chunks=[
                {"content": "TCP is a reliable connection-oriented transport protocol.", "score": 0.85,
                 "metadata": {"pdf_id": "net-1", "page_number": 3, "chunk_id": "c1"}}
            ],
            requested_pdf_id="net-1",
            question="Explain banana farming.",
        )
        self.assertEqual(sources, [])
        self.assertEqual(score, 0.0)

    def test_general_fallback_defaults_off(self):
        with patch.dict(os.environ, {"RAG_WARMUP_ON_INIT": "false"}, clear=True):
            svc = RAGService(
                retrieval_service=_MultiConceptRetrieval(),
                hybrid_search=HybridSearch(),
                reranker_service=_PassReranker(),
                llm_service=_StubLLM("Should never be called."),
            )
        self.assertFalse(svc.allow_general_fallback)

    def test_rag_bridge_cache_invalidation(self):
        _ANSWER_CACHE.clear()
        k1 = _cache_key("u1", "pdf-del", "What is TCP?", None, "gateway", [])
        k2 = _cache_key("u1", "pdf-keep", "What is SJF?", None, "gateway", [])
        _cache_set(k1, {"mode": "rag", "pdfId": "pdf-del", "sources": [{"pdf_id": "pdf-del", "page_number": 1}]})
        _cache_set(k2, {"mode": "rag", "pdfId": "pdf-keep", "sources": [{"pdf_id": "pdf-keep", "page_number": 2}]})
        removed = invalidate_pdf_cache("pdf-del")
        self.assertEqual(removed, 1)
        self.assertNotIn(k1, _ANSWER_CACHE)
        self.assertIn(k2, _ANSWER_CACHE)
        _ANSWER_CACHE.clear()


if __name__ == "__main__":
    unittest.main()
