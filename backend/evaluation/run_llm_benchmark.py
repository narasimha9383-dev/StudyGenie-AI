"""End-to-end C1 (LLM-only), C2 (RAG), and C3 (RAG + fallback) benchmark runner."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import numpy as np

SCRIPT_DIR = Path(__file__).resolve().parent
BACKEND_DIR = SCRIPT_DIR.parent
PROJECT_DIR = BACKEND_DIR.parent

for p in (str(PROJECT_DIR), str(BACKEND_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from dotenv import load_dotenv 

load_dotenv(BACKEND_DIR / ".env", override=False)

from ai.embeddings.embedding_service import embedding_service
from ai.generation.llm_service import LLMService  
from ai.generation.prompt_service import PromptService  
from ai.retrieval.retrieval_service import RetrievalService  # noqa: E402


def _cos_sim(a: str, b: str) -> float:
    va = np.asarray(embedding_service.embed_query(a), dtype=np.float32)
    vb = np.asarray(embedding_service.embed_query(b), dtype=np.float32)
    denom = float(np.linalg.norm(va) * np.linalg.norm(vb))
    return max(0.0, min(1.0, float(np.dot(va, vb) / denom))) if denom > 1e-9 else 0.0


def _terms(text: str) -> set[str]:
    stop = {"the", "and", "for", "with", "that", "this", "from", "are", "was", "what", "when", "where", "which", "how", "into", "their", "have", "does", "used", "using"}
    return {t for t in re.findall(r"[a-z0-9]{3,}", text.lower()) if t not in stop}


def _score_relevance(question: str, answer: str, expected_keywords: list[str], is_unsupported: bool, mode: str) -> float:
    ans = answer.strip()
    if not ans:
        return 0.0
    if is_unsupported and mode == "rag_refusal":
        return 4.0  # Correctly declined out-of-scope document question in strict RAG mode.
    sim = _cos_sim(question, ans)
    if expected_keywords:
        ans_low = ans.lower()
        kw_ratio = sum(1 for kw in expected_keywords if kw.lower() in ans_low) / len(expected_keywords)
        raw = 5.0 * min(1.0, 0.55 * sim + 0.45 * kw_ratio + 0.15)
    else:
        raw = 5.0 * min(1.0, 0.85 * sim + 0.20)
    return round(max(1.0, min(5.0, raw)), 2)


def _score_faithfulness(answer: str, context_text: str, expected_keywords: list[str], is_unsupported: bool, mode: str) -> float:
    if is_unsupported and mode == "rag_refusal":
        return 5.0
    if not context_text.strip():
        # C1 / fallback without document context: measure alignment with ground-truth facts if available.
        if not expected_keywords:
            return 2.0
        ans_low = answer.lower()
        kw_ratio = sum(1 for kw in expected_keywords if kw.lower() in ans_low) / len(expected_keywords)
        return round(max(1.0, min(5.0, 1.5 + 3.0 * kw_ratio)), 2)
    ans_terms = _terms(answer)
    ctx_terms = _terms(context_text)
    overlap = len(ans_terms & ctx_terms) / max(1, len(ans_terms))
    sim = _cos_sim(answer, context_text[:1500])
    raw = 5.0 * min(1.0, 0.50 * overlap + 0.50 * sim + 0.15)
    return round(max(1.0, min(5.0, raw)), 2)


def select_cases(dataset: list[dict], per_category: int) -> list[dict]:
    if per_category <= 0:
        return dataset
    buckets: dict[str, list[dict]] = {}
    for item in dataset:
        cat = item.get("category", "other")
        buckets.setdefault(cat, [])
        if len(buckets[cat]) < per_category:
            buckets[cat].append(item)
    ordered = []
    for cat in ("factual", "conceptual", "synthesis", "unsupported"):
        ordered.extend(buckets.get(cat, []))
    return ordered


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--per-category", type=int, default=3, help="Cases per category (0 = all 50)")
    parser.add_argument("--max-tokens", type=int, default=96)
    parser.add_argument("--out", type=str, default="llm_eval_results_fallback.json", help="Output JSON filename inside evaluation/")
    args = parser.parse_args()

    dataset = json.loads((SCRIPT_DIR / "benchmark_dataset_50.json").read_text(encoding="utf-8"))
    cases = select_cases(dataset, args.per_category)
    print(f"Evaluating {len(cases)} cases across C1, C2, C3 (max_tokens={args.max_tokens})...")

    retrieval = RetrievalService()
    llm = LLMService()
    # Warm up model load once outside per-query latency (matches resident Flask server behavior).
    _ = llm.generate("Reply with OK.", max_tokens=16)

    records = {"C1": [], "C2": [], "C3": []}

    for idx, item in enumerate(cases, 1):
        q = item["question"]
        kws = item.get("expected_keywords") or []
        is_unsup = item.get("category") == "unsupported"

        # C1: LLM-only
        t0 = time.perf_counter()
        c1_ans = llm.generate(f"Answer concisely:\nQuestion: {q}", max_tokens=args.max_tokens)
        c1_lat = time.perf_counter() - t0
        records["C1"].append({
            "id": item["id"],
            "latency_s": round(c1_lat, 3),
            "relevance": _score_relevance(q, c1_ans, kws, is_unsup, "llm"),
            "faithfulness": _score_faithfulness(c1_ans, "", kws, is_unsup, "llm"),
            "answer": c1_ans,
        })

        # Retrieval shared logic for C2 and C3 (top-10, threshold=0.30, max 5 context chunks)
        t0 = time.perf_counter()
        top10 = retrieval.retrieve_top_k(query=q, pdf_id=item["pdf_id"], user_id=item["user_id"], top_k=10)
        selected = [c for c in top10 if float(c.get("score") or 0.0) >= 0.30][:5]
        ctx_list = [c["content"] for c in selected]
        ctx = "\n\n".join(ctx_list)
        ret_elapsed = time.perf_counter() - t0

        # C2: Strict RAG
        t_gen0 = time.perf_counter()
        if selected:
            c2_ans = llm.generate(
                PromptService.build_rag_only_prompt(q, ctx_list),
                system=PromptService.SYSTEM_GROUNDING,
                max_tokens=args.max_tokens,
            )
            c2_mode = "rag"
        else:
            c2_ans = PromptService.MISSING_INFORMATION_RESPONSE
            c2_mode = "rag_refusal"
        c2_lat = ret_elapsed + (time.perf_counter() - t_gen0)
        records["C2"].append({
            "id": item["id"],
            "mode": c2_mode,
            "latency_s": round(c2_lat, 3),
            "relevance": _score_relevance(q, c2_ans, kws, is_unsup, c2_mode),
            "faithfulness": _score_faithfulness(c2_ans, ctx, kws, is_unsup, c2_mode),
            "answer": c2_ans,
        })

        # C3: RAG + Genuine Pretrained-Knowledge Fallback (identical to C2 when retrieved context
        # satisfies threshold; falls back to pretrained general knowledge without web search when empty).
        if selected:
            c3_ans = c2_ans
            c3_lat = c2_lat
            c3_mode = "rag"
            c3_ctx = ctx
        else:
            t_gen0 = time.perf_counter()
            c3_ans = llm.generate(
                PromptService.build_general_tutor_prompt(q),
                system=PromptService.SYSTEM_GENERAL_TUTOR,
                max_tokens=args.max_tokens,
            )
            c3_lat = ret_elapsed + (time.perf_counter() - t_gen0)
            c3_mode = "fallback"
            c3_ctx = ""
        records["C3"].append({
            "id": item["id"],
            "mode": c3_mode,
            "latency_s": round(c3_lat, 3),
            "relevance": _score_relevance(q, c3_ans, kws, is_unsup, c3_mode),
            "faithfulness": _score_faithfulness(c3_ans, c3_ctx, kws, is_unsup, c3_mode),
            "answer": c3_ans,
        })

        print(f"[{idx}/{len(cases)}] {item['id']} C1={c1_lat:.2f}s C2={c2_lat:.2f}s C3={c3_lat:.2f}s")

    summary = {"model": llm.model_name, "cases_evaluated": len(cases), "configs": {}}
    for key, rows in records.items():
        n = len(rows)
        rel_pct = round((sum(r["relevance"] for r in rows) / (5.0 * n)) * 100.0, 2)
        faith_pct = round((sum(r["faithfulness"] for r in rows) / (5.0 * n)) * 100.0, 2)
        lats = [r["latency_s"] for r in rows]
        llm_lats = [r["latency_s"] for r in rows if r.get("mode") != "rag_refusal"]
        summary["configs"][key] = {
            "response_relevance_pct": rel_pct,
            "faithfulness_pct": faith_pct,
            "avg_latency_s": round(sum(lats) / n, 2),
            "min_latency_s": round(min(lats), 2),
            "max_latency_s": round(max(lats), 2),
            "llm_invoking_runs": len(llm_lats),
            "llm_avg_latency_s": round(sum(llm_lats) / len(llm_lats), 2) if llm_lats else 0.0,
            "llm_min_latency_s": round(min(llm_lats), 2) if llm_lats else 0.0,
            "llm_max_latency_s": round(max(llm_lats), 2) if llm_lats else 0.0,
        }

    out = {"summary": summary, "details": records}
    out_path = SCRIPT_DIR / args.out
    out_path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print("\n=== SUMMARY ===")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
