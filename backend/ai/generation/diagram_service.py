"""Intelligent diagram detection, PDF-first matching, strict web diagram verification,
and honest labelled original-schematic fallback generation.

Never asks the user whether they want a diagram.
Never forces unrelated example templates onto other questions.
Never labels an original schematic diagram as an authentic external source image.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from ai.core.logger import get_logger
from ai.retrieval.query_analyzer import tokenize_technical

logger = get_logger("StudyGenie.AI.diagram")

# Automatically detect diagram categories from natural academic questions.
_DIAGRAM_PATTERNS: List[tuple[str, re.Pattern[str]]] = [
    ("system_architecture", re.compile(r"\b(?:architecture|system\s+design|block\s+diagram|components?|layers?|framework|model\s+structure)\b", re.I)),
    ("data_flow", re.compile(r"\b(?:data\s*flow|dfd|handshake|packet\s+flow|request[- ]response|message\s+flow|sequence\s+diagram)\b", re.I)),
    ("network_circuit", re.compile(r"\b(?:network\s+topology|circuit|logic\s+gate|protocol\s+stack|osi\s+(?:model|layers?)|tcp/ip\s+(?:model|layers?))\b", re.I)),
    ("flowchart", re.compile(r"\b(?:flowchart|flow\s+chart|workflow|pipeline|working\s+process|working\s+principle|how\s+.*\bworks?|steps?\s+(?:of|in|for)|chaining|knowledge\s+acquisition|algorithm\s+flow|lifecycle|life\s+cycle)\b", re.I)),
    ("classification", re.compile(r"\b(?:classification|taxonomy|hierarchy|types\s+of|categories\s+of)\b", re.I)),
    ("graph_plot", re.compile(r"\b(?:graph|plot|curve|distribution|complexity\s+chart|time\s+complexity)\b", re.I)),
]

# Pure factual/numeric questions where a diagram adds no clarity.
_NON_DIAGRAM_CUES = re.compile(
    r"^\s*(?:when\s+was|who\s+invented|who\s+developed|what\s+year|how\s+many|define\s+the\s+term|give\s+the\s+formula\s+for|what\s+is\s+the\s+formula)\b",
    re.I,
)


def _canonical_specs_for_known_question(question: str) -> List[Dict[str, Any]]:
    """Return exact component specs ONLY when the question genuinely asks for that topic."""
    q = question.lower()
    specs: List[Dict[str, Any]] = []

    # 1. Expert System Architecture (only when actually asked)
    if re.search(r"\bexpert\s+system\b", q) and re.search(r"\b(?:architecture|components?|block|diagram|structure|explain|working)\b", q):
        specs.append({
            "title": "Expert System Architecture",
            "diagram_type": "system_architecture",
            "search_query": "Expert System Architecture diagram",
            "topic_terms": ["expert", "system", "architecture"],
            "expected_components": [
                "User Interface",
                "Knowledge Base",
                "Inference Engine",
                "Working Memory",
                "Explanation Facility",
            ],
            "forbidden_terms": ["neural network", "transformer", "cnn"],
            "direction": "User <-> User Interface <-> Inference Engine <-> Knowledge Base & Working Memory; Inference Engine -> Explanation Facility",
            "schematic_nodes": [
                {"id": "ui", "label": "User Interface"},
                {"id": "ef", "label": "Explanation Facility"},
                {"id": "ie", "label": "Inference Engine"},
                {"id": "wm", "label": "Working Memory"},
                {"id": "kb", "label": "Knowledge Base"},
            ],
            "schematic_edges": [
                ("ui", "ie", "query / facts"),
                ("ie", "ui", "advice / result"),
                ("ie", "kb", "rules lookup"),
                ("ie", "wm", "read / write facts"),
                ("ie", "ef", "reasoning trace"),
                ("ef", "ui", "explanation"),
            ],
        })

    # 2. Forward & Backward Chaining (SEPARATE flowcharts when both are requested!)
    has_chaining = bool(re.search(r"\bchain(?:ing)?\b", q))
    wants_forward = bool(re.search(r"\bforward\s+chain(?:ing)?\b", q)) or (has_chaining and bool(re.search(r"\bforward\b", q)))
    wants_backward = bool(re.search(r"\bbackward\s+chain(?:ing)?\b", q)) or (has_chaining and bool(re.search(r"\bbackward\b", q)))
    if wants_forward:
        specs.append({
            "title": "Forward Chaining Flowchart (Data-Driven Reasoning)",
            "diagram_type": "flowchart",
            "search_query": "Forward chaining inference flowchart diagram",
            "topic_terms": ["forward", "chaining"],
            "expected_components": ["Facts", "Rules", "Inference Engine", "Goal"],
            "forbidden_terms": ["backward chaining"],
            "direction": "Initial Facts -> Match Rules -> Fire Rule / Derive New Facts -> Repeat until Goal / Conclusion",
            "schematic_nodes": [
                {"id": "f0", "label": "Initial Facts (Working Memory)"},
                {"id": "mr", "label": "Match Applicable Rules (IF part)"},
                {"id": "fr", "label": "Fire Rule & Derive New Facts"},
                {"id": "gc", "label": "Goal / Conclusion Reached?"},
                {"id": "out", "label": "Output Conclusion"},
            ],
            "schematic_edges": [
                ("f0", "mr", "data-driven"),
                ("mr", "fr", "select rule"),
                ("fr", "gc", "update facts"),
                ("gc", "out", "Yes"),
                ("gc", "mr", "No (repeat)"),
            ],
        })
    if wants_backward:
        specs.append({
            "title": "Backward Chaining Flowchart (Goal-Driven Reasoning)",
            "diagram_type": "flowchart",
            "search_query": "Backward chaining inference flowchart diagram",
            "topic_terms": ["backward", "chaining"],
            "expected_components": ["Goal", "Rules", "Subgoal", "Facts"],
            "forbidden_terms": ["forward chaining"],
            "direction": "Hypothesis / Goal -> Find Rules Concluding Goal -> Check Subgoals -> Verify Known Facts",
            "schematic_nodes": [
                {"id": "g0", "label": "Target Goal / Hypothesis"},
                {"id": "fr", "label": "Find Rules Whose THEN Matches Goal"},
                {"id": "sg", "label": "Check IF Conditions (Subgoals)"},
                {"id": "kf", "label": "Facts Confirmed in Memory / User?"},
                {"id": "res", "label": "Goal Proven (True) / Failed"},
            ],
            "schematic_edges": [
                ("g0", "fr", "goal-driven"),
                ("fr", "sg", "decompose"),
                ("sg", "kf", "verify"),
                ("kf", "res", "Yes / No"),
                ("kf", "fr", "recurse subgoal"),
            ],
        })

    # 3. Knowledge Acquisition Process Flowchart (only when actually asked)
    if re.search(r"\bknowledge\s+acquisition\b", q):
        specs.append({
            "title": "Knowledge Acquisition Process Flowchart",
            "diagram_type": "flowchart",
            "search_query": "Knowledge acquisition process flowchart expert system",
            "topic_terms": ["knowledge", "acquisition"],
            "expected_components": ["Domain Expert", "Knowledge Engineer", "Knowledge Representation", "Knowledge Base"],
            "forbidden_terms": ["backward chaining"],
            "direction": "Domain Expert -> Knowledge Engineer -> Knowledge Representation -> Knowledge Base",
            "schematic_nodes": [
                {"id": "de", "label": "Domain Expert"},
                {"id": "ke", "label": "Knowledge Engineer"},
                {"id": "kr", "label": "Knowledge Representation"},
                {"id": "kb", "label": "Knowledge Base"},
            ],
            "schematic_edges": [
                ("de", "ke", "interviews / elicitation"),
                ("ke", "kr", "structure & formalize"),
                ("kr", "kb", "encode rules & facts"),
            ],
        })

    # 4. TCP Three-Way Handshake
    if re.search(r"\btcp\b", q) and re.search(r"\b(?:handshake|three[- ]way|3[- ]way|connection\s+establishment)\b", q):
        specs.append({
            "title": "TCP Three-Way Handshake Flow Diagram",
            "diagram_type": "data_flow",
            "search_query": "TCP three-way handshake SYN SYN-ACK ACK diagram",
            "topic_terms": ["tcp", "handshake", "syn"],
            "expected_components": ["SYN", "SYN-ACK", "ACK", "Client", "Server"],
            "forbidden_terms": ["udp", "osi"],
            "direction": "Client --SYN--> Server --SYN-ACK--> Client --ACK--> Server (ESTABLISHED)",
            "schematic_nodes": [
                {"id": "c1", "label": "Client (SYN-SENT)"},
                {"id": "s1", "label": "Server (SYN-RECEIVED)"},
                {"id": "c2", "label": "Client (ESTABLISHED)"},
                {"id": "s2", "label": "Server (ESTABLISHED)"},
            ],
            "schematic_edges": [
                ("c1", "s1", "1. SYN (seq=x)"),
                ("s1", "c2", "2. SYN-ACK (seq=y, ack=x+1)"),
                ("c2", "s2", "3. ACK (ack=y+1)"),
            ],
        })

    # 5. OSI 7-Layer Model
    if re.search(r"\bosi\b", q) and re.search(r"\b(?:model|layers?|reference|architecture|diagram)\b", q):
        specs.append({
            "title": "OSI Seven-Layer Reference Model",
            "diagram_type": "network_circuit",
            "search_query": "OSI model seven layers diagram",
            "topic_terms": ["osi", "layer", "model"],
            "expected_components": ["Physical", "Data Link", "Network", "Transport", "Session", "Presentation", "Application"],
            "forbidden_terms": ["tcp handshake"],
            "direction": "Application -> Presentation -> Session -> Transport -> Network -> Data Link -> Physical",
            "schematic_nodes": [
                {"id": "l7", "label": "7. Application"},
                {"id": "l6", "label": "6. Presentation"},
                {"id": "l5", "label": "5. Session"},
                {"id": "l4", "label": "4. Transport"},
                {"id": "l3", "label": "3. Network"},
                {"id": "l2", "label": "2. Data Link"},
                {"id": "l1", "label": "1. Physical"},
            ],
            "schematic_edges": [
                ("l7", "l6", "data"),
                ("l6", "l5", "encoded"),
                ("l5", "l4", "dialog"),
                ("l4", "l3", "segments"),
                ("l3", "l2", "packets"),
                ("l2", "l1", "frames -> bits"),
            ],
        })

    return specs


def _derive_generic_components(question: str, context_text: str) -> List[str]:
    """Extract plausible component labels ONLY from explicit text (never invented)."""
    comps: List[str] = []
    # Check explicit arrow chains in verified source text (A -> B -> C)
    arrow_m = re.search(r"([A-Za-z][A-Za-z0-9 /-]{2,30}(?:\s*(?:->|→)\s*[A-Za-z][A-Za-z0-9 /-]{2,30}){2,6})", context_text or "")
    if arrow_m:
        parts = [p.strip(" .,:;") for p in re.split(r"\s*(?:->|→)\s*", arrow_m.group(1)) if p.strip()]
        if 3 <= len(parts) <= 7:
            return parts

    # Extract concise heading/bullet labels if context provides numbered steps.
    for ln in (context_text or "").splitlines():
        m = re.match(r"^(?:\d+[.)]|[-*•])\s+([A-Z][A-Za-z0-9 /&()-]{2,42})(?::|\s*$)", ln.strip())
        if m:
            lbl = m.group(1).strip()
            if lbl not in comps:
                comps.append(lbl)
        if len(comps) >= 6:
            break
    return comps


def detect_diagram_plan(question: str, context_text: str = "") -> Dict[str, Any]:
    """Automatically determine whether a question requires one or more diagrams."""
    q = str(question or "").strip()
    if not q:
        return {"needs_diagram": False, "diagram_types": [], "specs": []}

    # Exact domain-matched specs (including separate Forward/Backward Chaining diagrams).
    canonical = _canonical_specs_for_known_question(q)
    if canonical:
        return {
            "needs_diagram": True,
            "diagram_types": sorted({s["diagram_type"] for s in canonical}),
            "specs": canonical,
        }

    if _NON_DIAGRAM_CUES.match(q) and not re.search(r"\b(?:diagram|flowchart|architecture|plot|graph)\b", q, re.I):
        return {"needs_diagram": False, "diagram_types": [], "specs": []}

    matched_types: List[str] = []
    for dtype, pattern in _DIAGRAM_PATTERNS:
        if pattern.search(q):
            matched_types.append(dtype)

    if not matched_types:
        return {"needs_diagram": False, "diagram_types": [], "specs": []}

    primary_type = matched_types[0]
    topic_tokens = tokenize_technical(q)[:5]
    derived_comps = _derive_generic_components(q, context_text)
    clean_title = re.sub(r"^(?:explain|describe|draw|show|illustrate|what\s+is|how\s+does)\s+", "", q, flags=re.I).strip(" ?.!")[:70]
    label_suffix = primary_type.replace("_", " ").title()

    return {
        "needs_diagram": True,
        "diagram_types": matched_types,
        "specs": [
            {
                "title": f"{clean_title} ({label_suffix})" if clean_title else label_suffix,
                "diagram_type": primary_type,
                "search_query": f"{' '.join(topic_tokens)} {primary_type.replace('_', ' ')}",
                "topic_terms": topic_tokens,
                "expected_components": derived_comps,
                "forbidden_terms": [],
                "direction": "",
                "schematic_nodes": [],
                "schematic_edges": [],
            }
        ],
    }


def _build_mermaid(nodes: List[Dict[str, str]], edges: List[tuple[str, str, str]], diagram_type: str) -> str:
    orientation = "TD" if diagram_type in {"network_circuit", "classification"} else "LR"
    lines = [f"flowchart {orientation}"]
    for node in nodes:
        safe_label = str(node["label"]).replace('"', "'")
        lines.append(f'    {node["id"]}["{safe_label}"]')
    for src, dst, lbl in edges:
        if lbl:
            safe_lbl = str(lbl).replace('"', "'")
            lines.append(f'    {src} -->|"{safe_lbl}"| {dst}')
        else:
            lines.append(f"    {src} --> {dst}")
    return "\n".join(lines)


def _build_original_schematic(spec: Dict[str, Any], verified_text: str) -> Optional[Dict[str, Any]]:
    """Create an honestly labelled original schematic ONLY from verified structure."""
    nodes = spec.get("schematic_nodes") or []
    edges = spec.get("schematic_edges") or []
    if not nodes or not edges:
        # Attempt dynamic chain ONLY if explicitly present in verified PDF/researched text.
        derived = _derive_generic_components(spec.get("title", ""), verified_text)
        if len(derived) < 3:
            return None
        nodes = [{"id": f"n{i}", "label": lbl} for i, lbl in enumerate(derived)]
        edges = [(f"n{i}", f"n{i + 1}", "") for i in range(len(derived) - 1)]

    mermaid = _build_mermaid(nodes, edges, spec["diagram_type"])
    return {
        "title": spec["title"],
        "diagram_type": spec["diagram_type"],
        "is_external_source": False,
        "diagram_origin": "original_schematic",
        "verification_status": "original_schematic_from_verified_structure",
        "image_url": "",
        "source_url": "",
        "source_title": "Original schematic (no verified external diagram found)",
        "attribution": "Generated schematic — NOT an external source diagram",
        "matched_components": [n["label"] for n in nodes],
        "missing_components": [],
        "direction": spec.get("direction") or " -> ".join(n["label"] for n in nodes),
        "mermaid": mermaid,
        "nodes": nodes,
        "edges": [{"from": s, "to": d, "label": lbl} for s, d, lbl in edges],
        "note": (
            "No sufficiently verified external diagram image was found. "
            "Below is a labelled original schematic constructed strictly from the verified concept structure."
        ),
    }


def _match_pdf_figure(spec: Dict[str, Any], pdf_figures: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Check uploaded PDF's extracted figures first before making any external call."""
    if not pdf_figures:
        return None
    topic_set = {t.lower() for t in (spec.get("topic_terms") or []) if len(t) >= 2}
    if not topic_set:
        return None
    best_fig = None
    best_score = 0.0
    for fig in pdf_figures:
        if not isinstance(fig, dict):
            continue
        text = " ".join([
            str(fig.get("caption") or ""),
            str(fig.get("nearby_text") or ""),
            str(fig.get("section") or fig.get("section_title") or ""),
        ]).lower()
        if not text.strip():
            continue
        fig_tokens = set(tokenize_technical(text))
        overlap = len(topic_set & fig_tokens) / max(len(topic_set), 1)
        if overlap >= 0.68 and overlap > best_score:
            best_score = overlap
            best_fig = fig
    if not best_fig:
        return None
    return {
        "title": str(best_fig.get("caption") or spec["title"]),
        "diagram_type": spec["diagram_type"],
        "is_external_source": False,
        "diagram_origin": "uploaded_pdf",
        "verification_status": "from_uploaded_pdf",
        "image_url": str(best_fig.get("image_path") or best_fig.get("url") or ""),
        "source_url": "",
        "source_title": f"Uploaded Study Material (Page {best_fig.get('page_number') or '?'})",
        "page_number": best_fig.get("page_number"),
        "attribution": "Extracted from your uploaded PDF",
        "matched_components": [],
        "missing_components": [],
        "verification_score": round(best_score, 4),
    }


def resolve_diagrams(
    question: str,
    *,
    verified_text: str = "",
    pdf_figures: Optional[List[Dict[str, Any]]] = None,
    web_search_service: Any = None,
    allow_online_search: bool = False,
) -> tuple[Dict[str, Any], List[Dict[str, Any]], List[str]]:
    """Detect required diagrams and resolve each: PDF figure -> inspected web image -> honest schematic."""
    plan = detect_diagram_plan(question, verified_text)
    decision_log: List[str] = []
    if not plan["needs_diagram"]:
        return plan, [], ["no_diagram_required"]

    resolved: List[Dict[str, Any]] = []
    for spec in plan["specs"]:
        # 1. PDF-first diagram selection
        pdf_match = _match_pdf_figure(spec, pdf_figures or [])
        if pdf_match:
            resolved.append(pdf_match)
            decision_log.append(f"pdf_figure:{spec['title']}:page={pdf_match.get('page_number')}")
            continue

        # 2. Strict web diagram search + actual byte/SVG-label inspection
        web_match = None
        if allow_online_search and web_search_service is not None:
            search_fn = getattr(web_search_service, "search_diagrams", None)
            if callable(search_fn):
                try:
                    hits = search_fn(
                        spec["search_query"],
                        topic_terms=spec["topic_terms"],
                        expected_components=spec["expected_components"],
                        forbidden_terms=spec["forbidden_terms"],
                        max_results=1,
                    )
                    if hits:
                        web_match = dict(hits[0])
                        web_match["diagram_type"] = spec["diagram_type"]
                        web_match["diagram_origin"] = "external_verified"
                except Exception as exc:
                    logger.debug("[DIAGRAM] external diagram search skipped: %s", type(exc).__name__)

        if web_match:
            resolved.append(web_match)
            decision_log.append(
                f"web_verified:{spec['title']}:status={web_match.get('verification_status')}:url={web_match.get('source_url')}"
            )
            continue

        # 3. Honest labelled original schematic ONLY when structure is verified
        schematic = _build_original_schematic(spec, verified_text)
        if schematic:
            resolved.append(schematic)
            decision_log.append(f"original_schematic:{spec['title']}")
        else:
            decision_log.append(f"none_verified:{spec['title']}")

    return plan, resolved, decision_log
