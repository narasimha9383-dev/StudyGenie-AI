"""Hybrid BM25-IDF lexical and semantic ranking with Reciprocal Rank Fusion (RRF)."""

from __future__ import annotations

import math
from collections import Counter
from typing import Any, Dict, Iterable, List

from ai.retrieval.query_analyzer import expand_query, tokenize_technical


def _unit_score(value: Any) -> float:
    """Coerce untrusted store scores to [0, 1] without breaking a user query."""
    try:
        score = float(value)
    except (TypeError, ValueError):
        return 0.0
    if score != score:  # NaN
        return 0.0
    return max(0.0, min(1.0, score))


class HybridSearch:
    """Combine dense semantic similarity and BM25 lexical relevance via weighted RRF."""

    def __init__(
        self,
        lexical_weight: float = 0.40,
        semantic_weight: float = 0.60,
        rrf_k: int = 60,
        bm25_k1: float = 1.5,
        bm25_b: float = 0.75,
    ) -> None:
        total = float(lexical_weight) + float(semantic_weight)
        if total <= 0:
            raise ValueError("At least one search weight must be greater than zero.")

        self.lexical_weight = float(lexical_weight) / total
        self.semantic_weight = float(semantic_weight) / total
        self.rrf_k = max(1, int(rrf_k))
        self.bm25_k1 = float(bm25_k1)
        self.bm25_b = float(bm25_b)

    def _compute_bm25_scores(self, query_tokens: List[str], doc_tokens_list: List[List[str]]) -> List[float]:
        n_docs = len(doc_tokens_list)
        if n_docs == 0 or not query_tokens:
            return [0.0] * n_docs

        tfs = [Counter(dt) for dt in doc_tokens_list]
        avg_dl = sum(len(dt) for dt in doc_tokens_list) / max(n_docs, 1)
        df: Counter[str] = Counter()
        for tf in tfs:
            for term in tf:
                df[term] += 1

        q_unique = set(query_tokens)
        scores: List[float] = []
        for tf in tfs:
            dl = sum(tf.values())
            score = 0.0
            for qt in q_unique:
                freq = tf.get(qt, 0)
                if freq == 0:
                    continue
                idf = math.log(1.0 + (n_docs - df[qt] + 0.5) / (df[qt] + 0.5))
                denom = freq + self.bm25_k1 * (1.0 - self.bm25_b + self.bm25_b * (dl / max(avg_dl, 1.0)))
                score += idf * (freq * (self.bm25_k1 + 1.0)) / max(denom, 1e-9)
            scores.append(score)
        return scores

    def rank(
        self,
        query: str,
        candidates: Iterable[Dict[str, Any]],
        limit: int = 5,
    ) -> List[Dict[str, Any]]:
        """Rank candidates using BM25 + semantic similarity + Reciprocal Rank Fusion."""
        if not query or not str(query).strip() or limit <= 0:
            return []

        expanded = expand_query(query)
        query_tokens = tokenize_technical(expanded)
        raw_query_tokens = tokenize_technical(query)
        query_term_set = set(raw_query_tokens or query_tokens)
        phrase_low = " ".join(query.strip().lower().split())

        items: List[Dict[str, Any]] = []
        doc_tokens_list: List[List[str]] = []
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            item = dict(candidate)
            text = str(item.get("content") or item.get("document") or item.get("text") or "").strip()
            if not text:
                continue
            items.append(item)
            doc_tokens_list.append(tokenize_technical(text))

        if not items:
            return []

        raw_bm25 = self._compute_bm25_scores(query_tokens, doc_tokens_list)
        max_bm25 = max(raw_bm25) if raw_bm25 else 0.0

        # Compute independent dense and lexical rankings for RRF.
        sem_scores: List[float] = []
        lex_scores: List[float] = []
        for idx, (item, doc_toks, bm25_val) in enumerate(zip(items, doc_tokens_list, raw_bm25)):
            doc_term_set = set(doc_toks)
            coverage = len(query_term_set & doc_term_set) / max(len(query_term_set), 1)
            norm_bm25 = (bm25_val / max_bm25) if max_bm25 > 0 else 0.0
            # Light phrase bonus if an exact multi-word phrase from query appears.
            text_low = str(item.get("content") or item.get("document") or item.get("text") or "").lower()
            phrase_bonus = 0.08 if (len(phrase_low) >= 8 and phrase_low in text_low) else 0.0
            lexical_score = min(1.0, 0.55 * norm_bm25 + 0.45 * coverage + phrase_bonus)

            # Never let a keyword-only channel overwrite a true semantic score with fake 0.9.
            has_sem = "semantic_score" in item and item.get("retrieval_channel") != "keyword"
            if has_sem:
                semantic_score = _unit_score(item.get("semantic_score"))
            elif "semantic" in (item.get("retrieval_channels") or []):
                semantic_score = _unit_score(item.get("semantic_score", item.get("score", 0.0)))
            elif item.get("retrieval_channel") == "keyword":
                semantic_score = 0.0
            else:
                semantic_score = _unit_score(item.get("score", 0.0))

            sem_scores.append(semantic_score)
            lex_scores.append(lexical_score)
            item["bm25_score"] = round(bm25_val, 6)
            item["lexical_score"] = round(lexical_score, 6)
            item["semantic_score"] = round(semantic_score, 6)

        sem_order = sorted(range(len(items)), key=lambda i: sem_scores[i], reverse=True)
        lex_order = sorted(range(len(items)), key=lambda i: lex_scores[i], reverse=True)
        sem_rank = {idx: rank + 1 for rank, idx in enumerate(sem_order)}
        lex_rank = {idx: rank + 1 for rank, idx in enumerate(lex_order)}
        # Maximum possible RRF contribution for normalizing back to [0, 1].
        max_rrf = (self.semantic_weight + self.lexical_weight) / (self.rrf_k + 1.0)

        for idx, item in enumerate(items):
            weighted_linear = self.semantic_weight * sem_scores[idx] + self.lexical_weight * lex_scores[idx]
            rrf_raw = (
                self.semantic_weight / (self.rrf_k + sem_rank[idx])
                + self.lexical_weight / (self.rrf_k + lex_rank[idx])
            )
            rrf_norm = rrf_raw / max(max_rrf, 1e-9)
            # Blend calibrated linear magnitude (preserves threshold honesty!) with RRF rank consensus.
            final_score = max(0.0, min(1.0, 0.70 * weighted_linear + 0.30 * rrf_norm * max(sem_scores[idx], lex_scores[idx])))
            item["rrf_score"] = round(rrf_norm, 6)
            item["hybrid_score"] = round(final_score, 6)
            item["score"] = item["hybrid_score"]

        items.sort(key=lambda x: x["score"], reverse=True)
        return items[:limit]
