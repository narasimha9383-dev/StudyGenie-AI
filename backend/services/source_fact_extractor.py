"""Deterministic source-fact extractor for grounded quizzes and flashcards."""

from __future__ import annotations

import re
from typing import Any

_QUESTION_HEADING = re.compile(r"^\s*(?:#{1,6}\s*)?(?:what|why|when|where|who|which|how)\b", re.I)
_PROGRAM_COMMAND = re.compile(r"\b(?:write|implement|develop|create)\s+(?:a\s+)?program\b", re.I)
_UI_NOISE = re.compile(r"\b(?:flipmark|card\s*\d+)\b", re.I)
_METADATA_TERM = re.compile(
    r"\b(?:faculty|instructor|professor|prof\.?|lecturer|teacher|hod|dean|principal|"
    r"author|prepared\s+by|submitted\s+by|submitted\s+to|guided\s+by|edited\s+by|compiled\s+by|"
    r"student\s+name|your\s+name|roll\s*no|reg\.?\s*no|registration\s*no|hall\s*ticket|"
    r"course\s*(?:code|id|no|title|name)|subject\s*(?:code|id|no|name)|paper\s*code|"
    r"semester|sem\.?\s*\d|department|dept\.?|college|university|institute|school|academy|"
    r"branch|section|batch|academic\s+year|session|copyright|isbn|issn|edition|publisher|"
    r"email|e-mail|phone|mobile|contact|website|url|page\s*\d*|figure\s*\d*|table\s*\d*|"
    r"acknowledgements?|table\s+of\s+contents|syllabus\s+copy|total\s+marks|max\.?\s*marks|"
    r"duration|time\s+allowed|date\s+of|exam\s+date|signature|watermark|downloaded\s+from)\b",
    re.I,
)
_EMBEDDED_DEF = re.compile(r"\b(?:is|are|means|refers to|defined as)\b", re.I)
_LEADING_MARKER = re.compile(r"^\s*(?:[#*•●▪◦\-–—]+|\d+[.)]|[a-zA-Z][.)])\s+")
_QA_Q_LINE = re.compile(r"^\s*(?:Q(?:uestion)?\s*\d*\s*[:.)\-])\s*(.{8,400})$", re.I)
_QA_A_LINE = re.compile(r"^\s*(?:A(?:nswer)?\s*\d*\s*[:.)\-]|Ans\s*[:.)\-])\s*(.{6,500})$", re.I)
_COLON_LINE = re.compile(r"^\s*\*{0,2}([^:*\n]{2,70}?)\*{0,2}\s*[:–—]\s+(.{10,360})$")


def is_metadata_noise(text: str) -> bool:
    """Return True if a term or question refers to cover-page/header metadata rather than study content."""
    return bool(_METADATA_TERM.search(str(text or "")))


def normalize(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _clean_segment(value: Any) -> str:
    cleaned = re.sub(r"\s+", " ", str(value or ""))
    cleaned = cleaned.replace("**", "").replace("__", "")
    cleaned = re.sub(r"^[\s\-–—•●▪◦:;,.#*]+|[\s:;,.]+$", "", cleaned)
    return cleaned.strip()


def _strip_leading_marker(text: str) -> str:
    prev = None
    cur = str(text or "").strip()
    while cur != prev:
        prev = cur
        cur = _LEADING_MARKER.sub("", cur).strip()
    return cur


def _split_sentences(content: str) -> list[str]:
    normalized = re.sub(r"\s+", " ", str(content or ""))
    return [
        _strip_leading_marker(s.strip())
        for s in re.split(r"(?<=[.!?])\s+|\n+", normalized)
        if 20 <= len(s.strip()) <= 520
    ]


def _is_usable_term(term: str) -> bool:
    clean = _clean_segment(term)
    words = [w for w in clean.split() if w]
    return (
        2 <= len(clean) <= 80
        and len(words) <= 10
        and not _QUESTION_HEADING.search(clean)
        and not _PROGRAM_COMMAND.search(clean)
        and not _UI_NOISE.search(clean)
        and not is_metadata_noise(clean)
        and not clean.lower().startswith(("http://", "https://", "page ", "figure ", "table "))
        and clean.lower() not in {"note", "notes", "example", "summary", "answer", "question", "unit", "chapter", "name", "date", "time", "marks", "topic", "title", "subject", "course", "class", "code", "credits", "hours"}
    )


def _display_term(term: str) -> str:
    return re.sub(r"^(A|An|The)\b", lambda m: m.group(1).lower(), str(term or ""))


def _base_verb(verb: str) -> str:
    norm = str(verb or "").lower()
    if norm == "has":
        return "have"
    return norm[:-1] if norm.endswith("s") else norm


def _make_fact(*, term: str, answer: str, question: str, statement: str, kind: str) -> dict[str, str] | None:
    clean_term = _clean_segment(term)
    clean_answer = _clean_segment(answer)
    if not _is_usable_term(clean_term) or not (6 <= len(clean_answer) <= 400):
        return None
    return {
        "term": clean_term,
        "answer": clean_answer,
        "question": question,
        "statement": str(statement or "").strip(),
        "kind": kind,
    }


def extract_facts_from_lines(content: str) -> list[dict[str, str]]:
    """Extract grounded facts from explicit Q&A blocks and Term: Definition / bullet lines."""
    lines = [ln.strip() for ln in str(content or "").splitlines() if ln.strip()]
    facts: list[dict[str, str]] = []
    pending_q = ""

    for raw_line in lines:
        if _UI_NOISE.search(raw_line) or is_metadata_noise(raw_line):
            pending_q = ""
            continue

        qm = _QA_Q_LINE.match(raw_line)
        if qm:
            pending_q = _clean_segment(qm.group(1))
            if pending_q and not pending_q.endswith("?"):
                pending_q = f"{pending_q}?"
            continue

        am = _QA_A_LINE.match(raw_line)
        if am and pending_q:
            ans = _clean_segment(am.group(1))
            if 6 <= len(ans) <= 400 and not _PROGRAM_COMMAND.search(pending_q):
                facts.append(
                    {
                        "term": pending_q[:60],
                        "answer": ans,
                        "question": pending_q,
                        "statement": f"{pending_q} {ans}",
                        "kind": "qa",
                    }
                )
            pending_q = ""
            continue

        # Reset dangling Q if a new heading/bullet starts without an answer line.
        pending_q = ""
        stripped = _strip_leading_marker(raw_line)
        cm = _COLON_LINE.match(stripped)
        if cm:
            term, definition = cm.group(1), cm.group(2)
            clean_term = _clean_segment(term)
            if (
                clean_term
                and not clean_term.lower().startswith(("http", "note", "fig", "page"))
                and not _EMBEDDED_DEF.search(clean_term)
                and "?" not in clean_term
            ):
                fact = _make_fact(
                    term=clean_term,
                    answer=definition,
                    question=f"What is {_display_term(clean_term)}?",
                    statement=f"{clean_term}: {_clean_segment(definition)}",
                    kind="definition",
                )
                if fact:
                    facts.append(fact)

    return facts


def extract_fact_from_sentence(sentence: str) -> dict[str, str] | None:
    statement = _strip_leading_marker(str(sentence or "").strip())
    without_terminal = re.sub(r"[.!?]+$", "", statement).strip()

    if (
        "?" in statement
        or _QUESTION_HEADING.search(without_terminal)
        or _PROGRAM_COMMAND.search(without_terminal)
        or _UI_NOISE.search(without_terminal)
    ):
        return None

    if re.match(r"^(?:this|the)\s+(?:sentence|text|document|material)\b", without_terminal, re.I) or re.search(
        r"\b(?:no explicit teachable|should not become)\b", without_terminal, re.I
    ):
        return None

    m = re.match(r"^(.{2,80}?)\s+(is|are)\s+used\s+(to|for)\s+(.{8,360})$", without_terminal, re.I)
    if m and not _EMBEDDED_DEF.search(m.group(1)):
        term, be_verb, prep, purpose = m.groups()
        return _make_fact(
            term=term,
            answer=f"used {prep.lower()} {purpose}",
            question=f"What {be_verb.lower()} {_display_term(_clean_segment(term))} used for?",
            statement=statement,
            kind="purpose",
        )

    m = re.match(r"^(.{2,80}?)\s+(consists of|includes|contains|has)\s+(.{8,360})$", without_terminal, re.I)
    if m and not _EMBEDDED_DEF.search(m.group(1)):
        term, verb, detail = m.groups()
        q_verb = "consist of" if verb.lower() == "consists of" else _base_verb(verb)
        return _make_fact(
            term=term,
            answer=detail,
            question=f"What does {_display_term(_clean_segment(term))} {q_verb}?",
            statement=statement,
            kind="composition",
        )

    m = re.match(
        r"^(.{2,80}?)\s+(allows?|enables?|helps?|provides?|performs?|stores?|controls?|manages?|converts?|transforms?|produces?|causes?|supports?|requires?|involves?|follows?|combines?)\s+(.{8,360})$",
        without_terminal,
        re.I,
    )
    if m and not _EMBEDDED_DEF.search(m.group(1)):
        term, verb, detail = m.groups()
        return _make_fact(
            term=term,
            answer=detail,
            question=f"According to the study material, what does {_display_term(_clean_segment(term))} {_base_verb(verb)}?",
            statement=statement,
            kind="relationship",
        )

    m = re.match(r"^(.{2,80}?)\s+(is defined as|refers to|means|is|are)\s+(.{8,360})$", without_terminal, re.I)
    if m:
        term, verb, definition = m.groups()
        clean_term = _clean_segment(term)
        be_verb = "are" if verb.lower() == "are" else "is"
        return _make_fact(
            term=clean_term,
            answer=definition,
            question=f"What {be_verb} {_display_term(clean_term)}?",
            statement=statement,
            kind="definition",
        )

    return None


def extract_source_facts(content: str) -> list[dict[str, str]]:
    seen: set[str] = set()
    facts: list[dict[str, str]] = []
    # Check structured line-based patterns (Q&A blocks, bulleted Term: Definition) first
    for fact in extract_facts_from_lines(content):
        key = f"{normalize(fact['term'])}|{normalize(fact['answer'])}"
        if key and key not in seen:
            seen.add(key)
            facts.append(fact)

    for sentence in _split_sentences(content):
        fact = extract_fact_from_sentence(sentence)
        if not fact:
            continue
        key = f"{normalize(fact['term'])}|{normalize(fact['answer'])}"
        if not key or key in seen:
            continue
        seen.add(key)
        facts.append(fact)
    return facts


def select_distributed(items: list[Any], requested_count: int) -> list[Any]:
    target = min(max(int(requested_count or 0), 0), len(items))
    if not target:
        return []
    if target == len(items):
        return list(items)
    if target == 1:
        return [items[len(items) // 2]]

    selected: list[Any] = []
    used: set[int] = set()
    for idx in range(target):
        pos = round(idx * (len(items) - 1) / (target - 1))
        if pos not in used:
            selected.append(items[pos])
            used.add(pos)
    for idx, item in enumerate(items):
        if len(selected) >= target:
            break
        if idx not in used:
            selected.append(item)
            used.add(idx)
    return selected


def build_grounded_questions(text: str, requested_count: int = 5) -> list[dict[str, Any]]:
    candidates = extract_source_facts(text)
    if len(candidates) < 4:
        return []
    target = min(max(int(requested_count or 0), 1), len(candidates))
    questions: list[dict[str, Any]] = []
    seen: set[str] = set()

    for idx, correct in enumerate(select_distributed(candidates, target)):
        options = [correct["answer"]]
        origin = candidates.index(correct)
        for offset in range(1, len(candidates)):
            if len(options) >= 4:
                break
            cand = candidates[(origin + offset) % len(candidates)]
            if not any(normalize(opt) == normalize(cand["answer"]) for opt in options):
                options.append(cand["answer"])
        if len(options) != 4:
            continue

        key = f"{normalize(correct['term'])}|{normalize(correct['answer'])}"
        if key in seen:
            continue
        seen.add(key)

        rotated = [options[(i + idx) % 4] for i in range(4)]
        questions.append(
            {
                "question": correct["question"],
                "options": rotated,
                "answer": correct["answer"],
                "explanation": correct["statement"],
            }
        )
    return questions


def build_grounded_flashcards(text: str, count: int = 20) -> list[dict[str, str]]:
    target = min(max(1, int(count or 20)), 50)
    facts = extract_source_facts(text)
    if not facts:
        return []

    cards: list[dict[str, str]] = []
    seen_q: set[str] = set()
    seen_a: set[str] = set()
    for fact in select_distributed(facts, target):
        q_key = normalize(fact["question"])
        a_key = normalize(fact["answer"])
        if q_key in seen_q or a_key in seen_a:
            continue
        seen_q.add(q_key)
        seen_a.add(a_key)
        diff = "Easy" if fact["kind"] == "definition" else ("Medium" if fact["kind"] in {"purpose", "composition"} else "Hard")
        cards.append({"question": fact["question"], "answer": fact["answer"], "difficulty": diff})
    return cards
