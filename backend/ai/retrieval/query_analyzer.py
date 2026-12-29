"""Query preprocessing, subtopic decomposition, lightweight expansion, and coverage verification.

All functions are pure Python with zero external ML dependencies so they run
identically in local ChromaDB deployments and serverless pgvector builds.
Query expansions are used ONLY to improve retrieval recall and never injected
into generated answers as factual evidence.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Set

_STOP_WORDS: Set[str] = {
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "by", "can",
    "could", "describe", "detail", "details", "did", "differentiate", "discuss",
    "do", "does", "explain", "for", "from", "give", "how", "in", "into", "is",
    "it", "its", "list", "me", "mention", "of", "on", "or", "pdf", "please",
    "show", "state", "tell", "that", "the", "their", "them", "then", "there",
    "these", "they", "this", "to", "using", "used", "use", "vs", "versus",
    "was", "were", "what", "when", "where", "which", "who", "why", "will",
    "with", "would", "write", "about", "compare", "comparison", "difference",
    "between", "following", "briefly", "clearly", "short", "notes", "note",
    "according", "material", "document", "uploaded", "chapter", "unit",
    "section", "page", "pages", "example", "examples", "also", "all",
    "four", "three", "two", "five", "six", "seven", "key", "main", "major",
}

# Preserve 2-char technical acronyms/terms (OS, IP, RR, AI, ML, DB, WT, AT, BT, CT, 3G, L1).
_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_-]+")

# Domain acronym <-> expansion aliases used solely for retrieval recall & coverage matching.
_ACRONYM_EXPANSIONS: Dict[str, List[str]] = {
    "fcfs": ["first-come first-served", "first come first served"],
    "sjf": ["shortest job first"],
    "srtf": ["shortest remaining time first"],
    "rr": ["round robin"],
    "mlfq": ["multilevel feedback queue"],
    "tat": ["turnaround time"],
    "wt": ["waiting time"],
    "rt": ["response time"],
    "bt": ["burst time"],
    "at": ["arrival time"],
    "ct": ["completion time"],
    "os": ["operating system"],
    "cpu": ["central processing unit"],
    "fifo": ["first in first out"],
    "acid": ["atomicity consistency isolation durability"],
    "wal": ["write-ahead logging", "write ahead logging"],
    "mvcc": ["multiversion concurrency control"],
    "bcnf": ["boyce-codd normal form", "boyce codd normal form"],
    "1nf": ["first normal form"],
    "2nf": ["second normal form"],
    "3nf": ["third normal form"],
    "tcp": ["transmission control protocol"],
    "udp": ["user datagram protocol"],
    "ip": ["internet protocol"],
    "osi": ["open systems interconnection"],
    "dns": ["domain name system"],
    "http": ["hypertext transfer protocol"],
    "gan": ["generative adversarial network"],
    "vae": ["variational autoencoder"],
    "rag": ["retrieval augmented generation"],
    "llm": ["large language model"],
}

_STRIP_LEAD_RE = re.compile(
    r"^(?:please\s+)?(?:explain|describe|define|discuss|compare|contrast|"
    r"differentiate\s+between|list|state|summarize|outline|what\s+(?:is|are)|"
    r"how\s+(?:does|do|is|are)|which|where|why|when|write\s+(?:short\s+)?notes?\s+on|"
    r"give\s+(?:me\s+)?(?:the\s+)?|the\s+four|the\s+three|the\s+two|the\s+)\s*",
    re.IGNORECASE,
)

_TRAILING_NOISE_RE = re.compile(
    r"\s+(?:in\s+detail|with\s+(?:an?\s+)?examples?|with\s+the\s+example|"
    r"algorithms?|scheduling|normalization|properties|conditions|model|"
    r"in\s+cpu\s+scheduling|in\s+this\s+pdf|from\s+this\s+pdf|operates?)\s*[?.!]*$",
    re.IGNORECASE,
)


def tokenize_technical(text: str, *, include_stopwords: bool = False) -> List[str]:
    """Tokenize preserving 2-character technical terms and alphanumeric identifiers."""
    tokens = _TOKEN_RE.findall(str(text or "").lower())
    if include_stopwords:
        return tokens
    return [t for t in tokens if t not in _STOP_WORDS]


def preprocess_query(query: str) -> str:
    """Normalize whitespace and punctuation while keeping technical tokens intact."""
    cleaned = re.sub(r"[\r\n\t]+", " ", str(query or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _clean_subtopic(raw: str) -> str:
    s = re.sub(r"\s+", " ", str(raw or "")).strip(" \t\r\n.,;:!?\"'()")
    s = _STRIP_LEAD_RE.sub("", s).strip(" \t\r\n.,;:!?\"'()")
    # Remove trailing generic qualifiers when substantive words precede them.
    shortened = _TRAILING_NOISE_RE.sub("", s).strip(" \t\r\n.,;:!?\"'()")
    if shortened and len(tokenize_technical(shortened)) >= 1:
        s = shortened
    # Drop filler-only fragments.
    if not tokenize_technical(s):
        return ""
    if len(s) > 80:
        return ""
    return s


def _dedupe_subtopics(items: List[str]) -> List[str]:
    out: List[str] = []
    seen: Set[str] = set()
    for raw in items:
        cleaned = _clean_subtopic(raw)
        if not cleaned:
            continue
        key = " ".join(sorted(tokenize_technical(cleaned)))
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
    return out


def extract_subtopics(question: str) -> List[str]:
    """Decompose complex/multi-concept questions into distinct required subtopics.

    Examples:
        "Explain Process Scheduling Algorithms (FCFS, SJF, Priority, Round Robin)."
          -> ["FCFS", "SJF", "Priority", "Round Robin"]
        "Compare TCP and UDP and describe the TCP three-way handshake."
          -> ["TCP", "UDP", "TCP three-way handshake"]
        "Explain FCFS, SJF, Priority, Round Robin, and Multilevel Feedback Queue."
          -> ["FCFS", "SJF", "Priority", "Round Robin", "Multilevel Feedback Queue"]
    """
    q = preprocess_query(question)
    if not q:
        return []

    subtopics: List[str] = []

    # 1. Explicit parenthesized list, e.g. "(FCFS, SJF, Priority, Round Robin)"
    for paren in re.findall(r"\(([^()]{2,180})\)", q):
        if "," in paren or re.search(r"\b(?:and|or|vs\.?|versus)\b", paren, re.I):
            parts = re.split(r"\s*(?:,|;|/|\band\b|\bor\b|\bvs\.?\b|\bversus\b)\s*", paren, flags=re.I)
            subtopics.extend(parts)

    # Remove parenthesized list before parsing the remaining clause so we don't duplicate.
    q_no_paren = re.sub(r"\([^()]{2,180}\)", " ", q)
    q_no_paren = re.sub(r"\s+", " ", q_no_paren).strip(" ?.!")

    # 2. If a strong parenthesized list already enumerated >= 2 items, keep any
    # additional clause joined by "and" that wasn't part of the list header.
    if len(_dedupe_subtopics(subtopics)) >= 2:
        # Check for trailing clause after "and" outside the parens (e.g. "and Banker's Algorithm").
        tail_clauses = re.split(r"\s*;\s*|\s+(?:also|and\s+(?:explain|describe|state|list|compare))\s+", q_no_paren, flags=re.I)
        if len(tail_clauses) > 1:
            subtopics.extend(tail_clauses[1:])
        return _dedupe_subtopics(subtopics)

    # 3. Semicolon or comma-separated lists outside parens.
    body = _STRIP_LEAD_RE.sub("", q_no_paren).strip()
    if "," in body:
        # Split on commas and final ", and ..." / " and "
        parts = re.split(r"\s*,\s*(?:and\s+|or\s+)?|\s+\band\b\s+", body, flags=re.I)
        cleaned = _dedupe_subtopics(parts)
        if len(cleaned) >= 2:
            return cleaned

    # 4. Comparison patterns: "Compare X and Y" / "X vs Y" / "difference between X and Y"
    vs_split = re.split(r"\s+(?:vs\.?|versus)\s+", body, flags=re.I)
    if len(vs_split) >= 2:
        parts: List[str] = []
        for seg in vs_split:
            sub_segs = re.split(r"\s+\band\s+(?:describe|explain|how|what|state|list)?\s*", seg, flags=re.I)
            parts.extend(sub_segs)
        cleaned = _dedupe_subtopics(parts)
        if len(cleaned) >= 2:
            return cleaned

    # 5. Compound "X and Y" / "X and explain Y" clauses.
    and_parts = re.split(
        r"\s+\band\s+(?:(?:how\s+does|how\s+do|what\s+is|what\s+are|explain|describe|state|list|where|why)\s+)?",
        body,
        flags=re.I,
    )
    cleaned_and = _dedupe_subtopics(and_parts)
    if len(cleaned_and) >= 2:
        return cleaned_and

    return _dedupe_subtopics([body]) if len(tokenize_technical(body)) >= 1 else []


def expand_query(query: str) -> str:
    """Append compact domain-alias expansions for retrieval recall ONLY."""
    q = preprocess_query(query)
    if not q:
        return ""
    tokens = set(tokenize_technical(q))
    low = q.lower()
    additions: List[str] = []
    for abbr, expansions in _ACRONYM_EXPANSIONS.items():
        if abbr in tokens:
            for exp in expansions:
                if exp not in low:
                    additions.append(exp)
        else:
            for exp in expansions:
                if exp in low and abbr not in tokens:
                    additions.append(abbr)
    if not additions:
        return q
    # Keep expansion bounded so it never overwhelms the original query.
    return f"{q} " + " ".join(additions[:8])


def _subtopic_matches_text(subtopic: str, text_low: str, text_tokens: Set[str]) -> bool:
    sub_low = subtopic.lower().strip()
    if not sub_low:
        return False
    if sub_low in text_low:
        return True

    # Check known acronym <-> phrase aliases.
    sub_tokens = tokenize_technical(subtopic)
    if not sub_tokens:
        return False
    for tok in sub_tokens:
        for exp in _ACRONYM_EXPANSIONS.get(tok, ()):
            if exp in text_low:
                # If single-token subtopic (e.g. "RR"), alias match is sufficient.
                if len(sub_tokens) == 1:
                    return True
    # Reverse alias: phrase -> acronym in chunk.
    for abbr, exps in _ACRONYM_EXPANSIONS.items():
        if any(exp == sub_low for exp in exps) and abbr in text_tokens:
            return True

    # Require all meaningful tokens for multi-word subtopics (with simple plural trimming).
    def stem(t: str) -> str:
        return re.sub(r"(?:ing|ed|es|s)$", "", t) if len(t) > 4 else t

    chunk_stems = {stem(t) for t in text_tokens}
    hits = sum(1 for t in sub_tokens if t in text_tokens or stem(t) in chunk_stems)
    if len(sub_tokens) <= 2:
        return hits == len(sub_tokens)
    return (hits / len(sub_tokens)) >= 0.75


def assess_subtopic_coverage(subtopics: Iterable[str], chunks: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """Check which required subtopics are genuinely supported by retrieved chunks."""
    clean_subs = [str(s).strip() for s in (subtopics or []) if str(s).strip()]
    chunk_list = [c for c in (chunks or []) if isinstance(c, dict)]
    if not clean_subs:
        return {
            "subtopics": [],
            "supported": [],
            "missing": [],
            "coverage_ratio": 1.0 if chunk_list else 0.0,
            "per_subtopic_hits": {},
        }

    prepared = []
    for c in chunk_list:
        txt = str(c.get("content") or c.get("document") or c.get("text") or "")
        low = txt.lower()
        prepared.append((low, set(tokenize_technical(low))))

    supported: List[str] = []
    missing: List[str] = []
    hits_map: Dict[str, int] = {}

    for sub in clean_subs:
        count = sum(1 for low, toks in prepared if _subtopic_matches_text(sub, low, toks))
        hits_map[sub] = count
        if count > 0:
            supported.append(sub)
        else:
            missing.append(sub)

    ratio = len(supported) / len(clean_subs)
    return {
        "subtopics": clean_subs,
        "supported": supported,
        "missing": missing,
        "coverage_ratio": round(ratio, 4),
        "per_subtopic_hits": hits_map,
    }


def analyze_query(question: str) -> Dict[str, Any]:
    """Return normalized query, expanded query, and decomposed subtopics."""
    normalized = preprocess_query(question)
    subtopics = extract_subtopics(normalized)
    expanded = expand_query(normalized)
    return {
        "normalized": normalized,
        "expanded": expanded,
        "subtopics": subtopics,
        "is_multi_concept": len(subtopics) >= 2,
    }
