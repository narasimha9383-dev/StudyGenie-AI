"""Tests for PDF-first research, authoritative filtering, diagram inspection, and 9-point exam formatting."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from ai.generation.diagram_service import detect_diagram_plan, resolve_diagrams
from ai.generation.prompt_service import PromptService
from ai.generation.rag_service import RAGService
from ai.generation.web_search_service import (
    WebSearchConfig,
    WebSearchService,
    _extract_svg_text_labels,
    score_source_authority,
)
from ai.retrieval.hybrid_search import HybridSearch
from services.rag_bridge import _ANSWER_CACHE, _cache_get, _cache_key, _cache_set


class _PassReranker:
    def rerank(self, query, results, top_k=5):
        return list(results or [])[: max(0, int(top_k))]


class _StubLLM:
    provider_key = "stub"
    provider_name = "Stub"
    model_name = "stub-v1"

    def __init__(self, response: str = ""):
        self.response = response
        self.last_prompt = ""
        self.calls = []

    def generate(self, prompt, system="", temperature=0.0, max_tokens=None, timeout=None):
        self.last_prompt = prompt
        self.calls.append(prompt)
        return self.response


class _FakeRetrieval:
    def __init__(self, docs):
        self.docs = docs

    def retrieve_top_k(self, query, top_k=10, user_id=None, pdf_id=None, pdf_ids=None, timings=None):
        return [dict(d) for d in self.docs][:top_k]

    def retrieve_keyword_candidates(self, query, pdf_id=None, user_id=None, limit=20, pdf_ids=None):
        return []


class _FakeResearchService:
    def __init__(self, text_results=None, diagram_results=None):
        self.text_results = text_results or []
        self.diagram_results = diagram_results or []
        self.research_calls = []
        self.diagram_calls = []

    def search(self, query, max_results=5):
        self.research_calls.append(("search", query))
        return list(self.text_results)[:max_results]

    def research(self, query, subtopics=None, max_results=5):
        self.research_calls.append(("research", query, subtopics))
        domains = sorted({r.get("domain", "") for r in self.text_results if r.get("domain")})
        return {
            "sources": list(self.text_results)[:max_results],
            "independent_domains": domains,
            "cross_checked": len(domains) >= 2,
        }

    def search_diagrams(self, query, topic_terms=None, expected_components=None, forbidden_terms=None, max_results=2):
        self.diagram_calls.append((query, expected_components, forbidden_terms))
        return list(self.diagram_results)[:max_results]


class AuthorityAndInspectionTests(unittest.TestCase):
    def test_authority_scoring_and_seo_blocklist(self):
        self.assertEqual(score_source_authority("https://plato.stanford.edu/entries/ai/")[1], "tier1_academic")
        self.assertEqual(score_source_authority("https://www.nist.gov/publications/")[1], "tier1_academic")
        self.assertEqual(score_source_authority("https://arxiv.org/abs/2301.00001")[1], "tier1_academic")
        self.assertEqual(score_source_authority("https://en.wikipedia.org/wiki/Expert_system")[1], "tier2_reference")
        self.assertEqual(score_source_authority("https://commons.wikimedia.org/wiki/File:Test.svg")[1], "tier2_reference")

        for bad in (
            "https://medium.com/some-seo-post",
            "https://www.javatpoint.com/expert-system",
            "https://www.tutorialspoint.com/ai/index.htm",
            "https://www.shutterstock.com/image-vector/diagram",
            "https://www.quora.com/What-is-AI",
            "https://education-seo-spam.com/fake-edu",
        ):
            score, _tier, allowed = score_source_authority(bad)
            self.assertFalse(allowed, f"Should have blocked {bad}")
            self.assertEqual(score, 0.0)

    def test_svg_label_inspection_accepts_match_and_rejects_wrong_diagram(self):
        expert_svg = (
            b'<svg width="600" height="400" xmlns="http://www.w3.org/2000/svg">'
            b'<text>Expert System Architecture</text>'
            b'<text>User Interface</text>'
            b'<text>Knowledge Base</text>'
            b'<text>Inference Engine</text>'
            b'<text>Working Memory</text>'
            b'<text>Explanation Facility</text>'
            b'</svg>'
        )
        labels = _extract_svg_text_labels(expert_svg)
        self.assertIn("Inference Engine", labels)
        self.assertIn("Explanation Facility", labels)

        with patch.dict(os.environ, {"ALLOW_ONLINE_SEARCH": "true"}, clear=False):
            svc = WebSearchService(WebSearchConfig())

        with patch.object(svc, "_http_get_bytes", return_value=(expert_svg, "image/svg+xml", "https://upload.wikimedia.org/a.svg")):
            accepted = svc._inspect_and_verify_diagram(
                {
                    "title": "Expert_system_architecture.svg",
                    "description": "Architecture of a classic rule-based expert system",
                    "image_url": "https://upload.wikimedia.org/a.svg",
                    "source_url": "https://commons.wikimedia.org/wiki/File:Expert_system_architecture.svg",
                    "mime": "image/svg+xml",
                },
                topic_terms=["expert", "system", "architecture"],
                expected_components=["User Interface", "Knowledge Base", "Inference Engine", "Working Memory", "Explanation Facility"],
                forbidden_terms=["neural network"],
            )
            self.assertIsNotNone(accepted)
            self.assertEqual(accepted["verification_status"], "inspected_svg_labels")
            self.assertEqual(len(accepted["matched_components"]), 5)

        wrong_svg = (
            b'<svg width="600" height="400" xmlns="http://www.w3.org/2000/svg">'
            b'<text>Backward Chaining Flowchart</text><text>Goal</text><text>Hypothesis</text>'
            b'</svg>'
        )
        with patch.object(svc, "_http_get_bytes", return_value=(wrong_svg, "image/svg+xml", "https://upload.wikimedia.org/b.svg")):
            rejected = svc._inspect_and_verify_diagram(
                {
                    "title": "Inference_flow.svg",
                    "description": "Inference reasoning flow",
                    "image_url": "https://upload.wikimedia.org/b.svg",
                    "source_url": "https://commons.wikimedia.org/wiki/File:Inference_flow.svg",
                    "mime": "image/svg+xml",
                },
                topic_terms=["forward", "chaining"],
                expected_components=["Facts", "Rules", "Inference Engine", "Goal"],
                forbidden_terms=["backward chaining"],
            )
            self.assertIsNone(rejected)

        tiny_svg = b'<svg width="64" height="64"><text>Expert System</text></svg>'
        with patch.object(svc, "_http_get_bytes", return_value=(tiny_svg, "image/svg+xml", "https://upload.wikimedia.org/c.svg")):
            self.assertIsNone(
                svc._inspect_and_verify_diagram(
                    {
                        "title": "Expert_icon.svg",
                        "image_url": "https://upload.wikimedia.org/c.svg",
                        "source_url": "https://commons.wikimedia.org/wiki/File:Expert_icon.svg",
                        "mime": "image/svg+xml",
                    },
                    topic_terms=["expert", "system"],
                    expected_components=[],
                    forbidden_terms=[],
                )
            )

    def test_search_cache_avoids_duplicate_external_calls(self):
        with patch.dict(os.environ, {"ALLOW_ONLINE_SEARCH": "true"}, clear=False):
            svc = WebSearchService(WebSearchConfig())
        sample = [{
            "title": "Expert system — Wikipedia",
            "snippet": "An expert system emulates the decision-making ability of a human expert using a knowledge base and inference engine.",
            "url": "https://en.wikipedia.org/wiki/Expert_system",
            "provider": "wikipedia",
        }]
        with patch.object(svc, "_search_wikipedia", return_value=sample) as wp_mock, \
             patch.object(svc, "_search_openalex", return_value=[]), \
             patch.object(svc, "_search_arxiv", return_value=[]):
            r1 = svc.search("expert system", max_results=3)
            r2 = svc.search("expert system", max_results=3)
        self.assertEqual(len(r1), 1)
        self.assertEqual(r1, r2)
        self.assertEqual(wp_mock.call_count, 1)


class DiagramDetectionTests(unittest.TestCase):
    def test_expert_system_architecture_spec(self):
        plan = detect_diagram_plan("Explain Expert System Architecture.")
        self.assertTrue(plan["needs_diagram"])
        self.assertEqual(len(plan["specs"]), 1)
        comps = plan["specs"][0]["expected_components"]
        for req in ("User Interface", "Knowledge Base", "Inference Engine", "Working Memory", "Explanation Facility"):
            self.assertIn(req, comps)

    def test_forward_and_backward_chaining_produce_separate_diagrams(self):
        plan = detect_diagram_plan("Explain Forward and Backward Chaining.")
        self.assertTrue(plan["needs_diagram"])
        self.assertEqual(len(plan["specs"]), 2)
        titles = [s["title"] for s in plan["specs"]]
        self.assertTrue(any("Forward Chaining" in t for t in titles))
        self.assertTrue(any("Backward Chaining" in t for t in titles))

    def test_knowledge_acquisition_flowchart_spec(self):
        plan = detect_diagram_plan("Explain Knowledge Acquisition.")
        self.assertTrue(plan["needs_diagram"])
        self.assertEqual(
            plan["specs"][0]["expected_components"],
            ["Domain Expert", "Knowledge Engineer", "Knowledge Representation", "Knowledge Base"],
        )

    def test_formula_only_question_skips_forced_diagrams(self):
        plan = detect_diagram_plan("What is the formula for Turnaround Time?")
        self.assertFalse(plan["needs_diagram"])
        self.assertEqual(plan["specs"], [])

    def test_original_schematic_fallback_is_honestly_labeled(self):
        _plan, diagrams, decisions = resolve_diagrams(
            "Explain Knowledge Acquisition.",
            verified_text="Expert to Knowledge Engineer to Knowledge Representation to Knowledge Base.",
            pdf_figures=[],
            web_search_service=_FakeResearchService(diagram_results=[]),
            allow_online_search=True,
        )
        self.assertEqual(len(diagrams), 1)
        self.assertFalse(diagrams[0]["is_external_source"])
        self.assertEqual(diagrams[0]["diagram_origin"], "original_schematic")
        self.assertIn("NOT an external source diagram", diagrams[0]["attribution"])
        self.assertIn("original_schematic", decisions[0])


class PdfFirstResearchFlowTests(unittest.TestCase):
    def test_sufficient_pdf_skips_web_text_search_and_prefers_pdf_figure(self):
        ws = _FakeResearchService(
            text_results=[{"title": "Web", "snippet": "Should not run", "url": "https://en.wikipedia.org/wiki/Expert_system", "domain": "en.wikipedia.org"}]
        )
        docs = [
            {"id": "c1", "content": "An expert system architecture has a User Interface, Knowledge Base, Inference Engine, Working Memory, and Explanation Facility.", "score": 0.90,
             "metadata": {"pdf_id": "p1", "page_number": 2, "chunk_id": "c1"}},
            {"id": "c2", "content": "The Inference Engine applies rules from the Knowledge Base to facts in Working Memory.", "score": 0.88,
             "metadata": {"pdf_id": "p1", "page_number": 3, "chunk_id": "c2"}},
        ]
        pdf_figs = [{
            "caption": "Figure 2.1: Expert System Architecture",
            "nearby_text": "User Interface, Knowledge Base, Inference Engine, Working Memory, Explanation Facility",
            "page_number": 2,
            "image_path": "/figures/expert.png",
        }]
        llm = _StubLLM("An expert system architecture includes a User Interface, Knowledge Base, Inference Engine, Working Memory, and Explanation Facility [Page 2].")
        with patch.dict(os.environ, {"RAG_WARMUP_ON_INIT": "false", "ALLOW_ONLINE_SEARCH": "true"}, clear=False):
            svc = RAGService(retrieval_service=_FakeRetrieval(docs), hybrid_search=HybridSearch(), reranker_service=_PassReranker(), llm_service=llm, web_search_service=ws)
            res = svc.ask_question("Explain Expert System Architecture.", user_id="u1", pdf_id="p1", pdf_figures=pdf_figs)
        data = res["data"]
        self.assertEqual(data["mode"], "rag")
        self.assertEqual(ws.research_calls, [])
        self.assertEqual(ws.diagram_calls, [])
        self.assertEqual(data["diagrams"][0]["diagram_origin"], "uploaded_pdf")

    def test_partial_pdf_researches_missing_parts_and_separates_sections(self):
        ws = _FakeResearchService(
            text_results=[
                {"title": "Stanford AI", "snippet": "Backward chaining starts from a goal and checks subgoals until facts are verified.", "url": "https://stanford.edu/ai/chaining", "domain": "stanford.edu", "authority_tier": "tier1_academic"},
                {"title": "Chaining — Wikipedia", "snippet": "Backward chaining is goal-driven inference.", "url": "https://en.wikipedia.org/wiki/Backward_chaining", "domain": "en.wikipedia.org", "authority_tier": "tier2_reference"},
            ]
        )
        docs = [
            {"id": "c1", "content": "Forward chaining is data-driven reasoning starting from known facts to derive new facts.", "score": 0.85,
             "metadata": {"pdf_id": "p1", "page_number": 4, "chunk_id": "c1"}},
        ]
        llm = _StubLLM(
            "### A. From Uploaded Study Material\n"
            "Forward chaining is data-driven reasoning starting from known facts [Page 4].\n\n"
            "### B. Additional Researched Information\n"
            "Backward chaining is goal-driven reasoning starting from a hypothesis ([Stanford AI](https://stanford.edu/ai/chaining))."
        )
        with patch.dict(os.environ, {"RAG_WARMUP_ON_INIT": "false", "ALLOW_ONLINE_SEARCH": "true"}, clear=False):
            svc = RAGService(retrieval_service=_FakeRetrieval(docs), hybrid_search=HybridSearch(), reranker_service=_PassReranker(), llm_service=llm, web_search_service=ws)
            res = svc.ask_question("Explain Forward and Backward Chaining.", user_id="u1", pdf_id="p1")
        data = res["data"]
        self.assertEqual(data["mode"], "rag_enriched")
        self.assertEqual(data["answer_source"], "PDF_RAG_AND_RESEARCH")
        self.assertTrue(data["cross_checked"])
        self.assertEqual(len(data["external_sources"]), 2)
        self.assertEqual(len(data["diagrams"]), 2)
        self.assertIn("A. From Uploaded Study Material", llm.last_prompt)
        self.assertIn("B. Additional Researched Information", llm.last_prompt)

    def test_no_pdf_evidence_runs_authoritative_research_and_attaches_diagrams(self):
        ws = _FakeResearchService(
            text_results=[
                {"title": "Knowledge Acquisition — MIT", "snippet": "Knowledge acquisition transfers expertise from a domain expert via a knowledge engineer into a knowledge base.", "url": "https://ocw.mit.edu/ai/ka", "domain": "ocw.mit.edu", "authority_tier": "tier1_academic"},
                {"title": "Knowledge engineering — Wikipedia", "snippet": "Knowledge engineers formalize expert rules for knowledge representation.", "url": "https://en.wikipedia.org/wiki/Knowledge_engineering", "domain": "en.wikipedia.org", "authority_tier": "tier2_reference"},
            ]
        )
        llm = _StubLLM("### Additional Researched Information\nKnowledge acquisition elicits rules from a domain expert ([Knowledge Acquisition — MIT](https://ocw.mit.edu/ai/ka)).")
        with patch.dict(os.environ, {"RAG_WARMUP_ON_INIT": "false", "ALLOW_ONLINE_SEARCH": "true"}, clear=False):
            svc = RAGService(retrieval_service=_FakeRetrieval([]), hybrid_search=HybridSearch(), reranker_service=_PassReranker(), llm_service=llm, web_search_service=ws)
            res = svc.ask_question("Explain Knowledge Acquisition.", user_id="u1", pdf_id="p1", question_type="10_mark")
        data = res["data"]
        self.assertEqual(data["mode"], "online_search")
        self.assertEqual(data["answer_source"], "ONLINE_SEARCH")
        self.assertTrue(data["cross_checked"])
        self.assertEqual(data["questionType"], "10_mark")
        self.assertEqual(len(data["diagrams"]), 1)
        self.assertIn("9. Conclusion", llm.last_prompt)

    def test_ten_mark_prompt_has_all_9_sections(self):
        p = PromptService.build_ten_mark_prompt("Explain TCP.", ["TCP is reliable."])
        for heading in (
            "1. Introduction",
            "2. Definition",
            "3. Main Components / Main Points",
            "4. Detailed Explanation",
            "5. Architecture / Diagram / Flowchart",
            "6. Working Process",
            "7. Suitable Examples",
            "8. Advantages and Limitations",
            "9. Conclusion",
        ):
            self.assertIn(heading, p)

    def test_rag_bridge_caches_online_search_answers(self):
        _ANSWER_CACHE.clear()
        k = _cache_key("u1", "p1", "Explain Expert System Architecture.", None, "gateway", [])
        val = {
            "mode": "online_search",
            "sources": [{"url": "https://en.wikipedia.org/wiki/Expert_system", "title": "Expert system"}],
            "externalSources": [{"url": "https://en.wikipedia.org/wiki/Expert_system", "title": "Expert system"}],
            "diagrams": [],
        }
        _cache_set(k, val)
        self.assertIsNotNone(_cache_get(k))
        _ANSWER_CACHE.clear()


if __name__ == "__main__":
    unittest.main()
