"""Authoritative web research and strict diagram-search service for StudyGenie-AI.

Architecture:
    RAGService / DiagramService
        |
        v
    WebSearchService
        +-- Authoritative text research (Wikipedia, OpenAlex, arXiv, optional Tavily/Serper/Brave)
        +-- Strict diagram image search + actual byte/SVG-label inspection (Wikimedia Commons, Wikipedia)
        +-- Domain authority scoring & SEO/blog blocklist
        +-- Bounded TTL cache (prevents redundant external lookups)

Safety & Honesty Guarantees:
- Never fabricates search results, citations, URLs, or diagram verification claims.
- Respects ALLOW_ONLINE_SEARCH gating: when disabled, returns empty results immediately.
- Prefers independent authoritative educational, university, standards, and official docs domains.
- Rejects SEO farms, unreliable blogs, paid-homework sites, and stock-photo watermarks.
- Inspects actual image headers/dimensions and SVG <text> labels before accepting a diagram.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import struct
import threading
import time
import xml.etree.ElementTree as ET
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

from ai.core.logger import get_logger
from ai.retrieval.query_analyzer import tokenize_technical

logger = get_logger("StudyGenie.AI.search")

_USER_AGENT = "StudyGenie-AI/2.0 (Academic RAG Research Assistant; https://github.com/narasimha9383-dev/StudyGenie-AI)"

# Domains strictly excluded (SEO farms, unreliable blogs, homework-paywalls, stock-watermark hosts).
_BLOCKED_DOMAINS = {
    "medium.com", "substack.com", "blogspot.com", "wordpress.com", "wixsite.com",
    "quora.com", "reddit.com", "pinterest.com", "facebook.com", "instagram.com",
    "tiktok.com", "twitter.com", "x.com", "tumblr.com",
    "javatpoint.com", "tutorialspoint.com", "w3schools.com", "programiz.com",
    "brainly.com", "brainly.in", "chegg.com", "coursehero.com", "studocu.com",
    "slideshare.net", "scribd.com", "toppr.com", "byjus.com", "vedantu.com",
    "shutterstock.com", "istockphoto.com", "vecteezy.com", "freepik.com",
    "dreamstime.com", "gettyimages.com", "alamy.com", "123rf.com", "depositphotos.com",
    "stock.adobe.com", "canva.com", "flaticons.net", "flaticon.com", "icons8.com",
}

# Tier 1: Universities, standards bodies, open textbooks, peer-reviewed research.
_TIER1_DOMAINS = {
    "nist.gov", "ietf.org", "rfc-editor.org", "w3.org", "arxiv.org",
    "ieee.org", "ieeexplore.ieee.org", "acm.org", "dl.acm.org",
    "openstax.org", "britannica.com", "nature.com", "sciencedirect.com",
    "springer.com", "link.springer.com", "wiley.com", "cambridge.org",
    "oxfordreference.com", "plato.stanford.edu", "ncbi.nlm.nih.gov",
    "pmc.ncbi.nlm.nih.gov", "openalex.org", "doi.org", "nptel.ac.in",
    "ocw.mit.edu", "stanford.edu", "cmu.edu", "berkeley.edu", "harvard.edu",
    "princeton.edu", "cornell.edu", "ox.ac.uk", "cam.ac.uk", "ethz.ch",
}

# Tier 2: Established encyclopedias, Wikimedia Commons, and official technical docs.
_TIER2_DOMAINS = {
    "en.wikipedia.org", "wikipedia.org", "commons.wikimedia.org", "upload.wikimedia.org",
    "developer.mozilla.org", "docs.python.org", "python.org", "docs.oracle.com",
    "learn.microsoft.com", "microsoft.com", "ibm.com", "aws.amazon.com",
    "cloud.google.com", "developers.google.com", "ai.google.dev",
    "kubernetes.io", "postgresql.org", "mysql.com", "mongodb.com",
    "tensorflow.org", "pytorch.org", "scikit-learn.org", "huggingface.co",
    "mathworks.com", "wolfram.com", "mathworld.wolfram.com", "khanacademy.org",
}

_ACADEMIC_SUFFIX_RE = re.compile(r"\.(?:edu|ac\.[a-z]{2}|gov|gov\.[a-z]{2}|edu\.[a-z]{2})$", re.IGNORECASE)
_IMAGE_ALLOWED_MIMES = {"image/svg+xml", "image/png", "image/jpeg", "image/jpg", "image/webp"}
_BAD_IMAGE_TITLE_RE = re.compile(
    r"\b(?:logo|icon|favicon|avatar|portrait|headshot|photo|photograph|selfie|poster|"
    r"banner|screenshot|meme|cartoon|flag|map of|coat of arms|emblem|seal|stamp|coin|book cover)\b",
    re.IGNORECASE,
)


def _extract_host(url: str) -> str:
    try:
        host = (urlsplit(str(url or "")).hostname or "").strip().lower()
        return host[4:] if host.startswith("www.") else host
    except Exception:
        return ""


def _host_matches(host: str, domain_set: set[str]) -> bool:
    if not host:
        return False
    if host in domain_set:
        return True
    parts = host.split(".")
    for i in range(1, len(parts) - 1):
        if ".".join(parts[i:]) in domain_set:
            return True
    return False


def score_source_authority(url: str) -> Tuple[float, str, bool]:
    """Return ``(score, tier_label, allowed)`` for an external URL."""
    host = _extract_host(url)
    if not host or urlsplit(str(url or "")).scheme not in {"http", "https"}:
        return 0.0, "invalid", False
    if _host_matches(host, _BLOCKED_DOMAINS):
        return 0.0, "blocked", False
    if _host_matches(host, _TIER1_DOMAINS) or _ACADEMIC_SUFFIX_RE.search(host):
        return 1.0, "tier1_academic", True
    if _host_matches(host, _TIER2_DOMAINS):
        return 0.85, "tier2_reference", True
    # Unknown domains are excluded from strict authoritative research by default
    # unless explicitly allowed via ONLINE_SEARCH_ALLOW_GENERAL_DOMAINS=true.
    allow_general = os.getenv("ONLINE_SEARCH_ALLOW_GENERAL_DOMAINS", "false").strip().lower() in {"1", "true", "yes", "on"}
    if allow_general:
        return 0.50, "tier3_general", True
    return 0.0, "untrusted_or_unknown", False


def _strip_html(raw: str) -> str:
    text = re.sub(r"<[^>]+>", " ", str(raw or ""))
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _extract_svg_text_labels(svg_bytes: bytes) -> List[str]:
    """Safely extract visible <text>/<tspan> labels from SVG XML without DTD/entity expansion."""
    try:
        raw = svg_bytes.decode("utf-8", errors="ignore")
        # Refuse/strip DTD and entity declarations to prevent XXE.
        raw = re.sub(r"<!DOCTYPE[^>]*>", "", raw, flags=re.IGNORECASE | re.DOTALL)
        raw = re.sub(r"<!ENTITY[^>]*>", "", raw, flags=re.IGNORECASE | re.DOTALL)
        root = ET.fromstring(raw)
        labels: List[str] = []
        for elem in root.iter():
            tag = elem.tag.split("}")[-1].lower()
            if tag in {"text", "tspan", "title", "desc"}:
                chunk = " ".join(t.strip() for t in elem.itertext() if t and t.strip())
                chunk = re.sub(r"\s+", " ", chunk).strip()
                if chunk and len(chunk) <= 120:
                    labels.append(chunk)
        # Preserve order, deduplicate.
        seen = set()
        out = []
        for lbl in labels:
            key = lbl.lower()
            if key not in seen:
                seen.add(key)
                out.append(lbl)
        return out
    except Exception:
        # Safe regex fallback for slightly malformed real-world SVGs.
        raw = svg_bytes.decode("utf-8", errors="ignore")
        matches = re.findall(r"<text[^>]*>(.*?)</text>", raw, flags=re.IGNORECASE | re.DOTALL)
        cleaned = [_strip_html(m) for m in matches]
        return [c for c in cleaned if c and len(c) <= 120][:80]


def _extract_svg_dimensions(svg_bytes: bytes) -> Tuple[int, int]:
    head = svg_bytes[:4096].decode("utf-8", errors="ignore")
    w_m = re.search(r'\bwidth=["\']([0-9.]+)', head, re.I)
    h_m = re.search(r'\bheight=["\']([0-9.]+)', head, re.I)
    if w_m and h_m:
        try:
            return int(float(w_m.group(1))), int(float(h_m.group(1)))
        except ValueError:
            pass
    vb_m = re.search(r'\bviewBox=["\']\s*[0-9.-]+[\s,]+[0-9.-]+[\s,]+([0-9.]+)[\s,]+([0-9.]+)', head, re.I)
    if vb_m:
        try:
            return int(float(vb_m.group(1))), int(float(vb_m.group(2)))
        except ValueError:
            pass
    return 0, 0


def _read_image_dimensions(data: bytes, mime: str) -> Tuple[int, int]:
    """Read real pixel dimensions from SVG/PNG/JPEG/WEBP bytes."""
    if not data:
        return 0, 0
    low_mime = (mime or "").lower()
    if "svg" in low_mime or data[:64].lstrip().startswith((b"<svg", b"<?xml")):
        return _extract_svg_dimensions(data)
    # PNG IHDR
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        w, h = struct.unpack(">II", data[16:24])
        return int(w), int(h)
    # JPEG SOF marker scan
    if data[:2] == b"\xff\xd8":
        idx = 2
        while idx + 9 < len(data):
            if data[idx] != 0xFF:
                idx += 1
                continue
            marker = data[idx + 1]
            if marker in (0xC0, 0xC1, 0xC2):
                h, w = struct.unpack(">HH", data[idx + 5:idx + 9])
                return int(w), int(h)
            if idx + 4 > len(data):
                break
            seg_len = struct.unpack(">H", data[idx + 2:idx + 4])[0]
            if seg_len < 2:
                break
            idx += 2 + seg_len
    # Fallback to Pillow if installed
    try:
        from io import BytesIO
        from PIL import Image
        with Image.open(BytesIO(data)) as im:
            return int(im.width), int(im.height)
    except Exception:
        return 0, 0


def _reconstruct_openalex_abstract(inverted_index: Any) -> str:
    if not isinstance(inverted_index, dict) or not inverted_index:
        return ""
    pos_map: Dict[int, str] = {}
    for word, positions in inverted_index.items():
        if not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int) and pos < 400:
                pos_map[pos] = str(word)
    if not pos_map:
        return ""
    return " ".join(pos_map[i] for i in sorted(pos_map)).strip()[:900]


@dataclass(frozen=True)
class SearchResult:
    title: str
    snippet: str
    url: str
    source: str = "ONLINE_SEARCH"
    authority_tier: str = "tier2_reference"
    authority_score: float = 0.85


@dataclass(frozen=True)
class ImageSearchResult:
    title: str
    image_url: str
    source_url: str = ""
    thumbnail_url: str = ""
    source: str = "ONLINE_SEARCH_IMAGE"
    attribution: str = ""
    verification_status: str = "unverified"


class WebSearchConfig:
    """Centralized web-search and diagram-search configuration."""

    def __init__(self) -> None:
        self.enabled = self._read_bool("ALLOW_ONLINE_SEARCH", default=False)
        self.provider = os.getenv("ONLINE_SEARCH_PROVIDER", "builtin").strip().lower() or "builtin"
        self.api_key = os.getenv("ONLINE_SEARCH_API_KEY", "").strip()
        self.default_max_results = self._read_positive_int("ONLINE_SEARCH_MAX_RESULTS", default=5)
        self.default_max_images = self._read_positive_int("ONLINE_IMAGE_SEARCH_MAX_RESULTS", default=5)
        self.timeout_s = max(2.0, min(15.0, float(os.getenv("ONLINE_SEARCH_TIMEOUT_SECONDS", "6.0") or 6.0)))
        self.cache_ttl_s = max(60.0, float(os.getenv("ONLINE_RESEARCH_CACHE_TTL_S", "21600") or 21600))
        self.cache_max_entries = self._read_positive_int("ONLINE_RESEARCH_CACHE_MAX_ENTRIES", default=200)
        self.inspect_images = self._read_bool("ONLINE_DIAGRAM_INSPECT_BYTES", default=True)

    @staticmethod
    def _read_bool(name: str, default: bool) -> bool:
        value = os.getenv(name)
        if value is None:
            return default
        return value.strip().lower() in {"1", "true", "yes", "on"}

    @staticmethod
    def _read_positive_int(name: str, default: int) -> int:
        try:
            return max(1, int(os.getenv(name, str(default))))
        except (TypeError, ValueError):
            logger.warning("Invalid %s. Using %s.", name, default)
            return default

    @property
    def available(self) -> bool:
        if not self.enabled:
            return False
        if self.provider in {"builtin", "wikipedia", "academic", "auto"}:
            return True
        if self.provider in {"tavily", "serper", "brave"}:
            # Built-in authoritative providers still work even without a paid key.
            return True
        return bool(self.provider and self.api_key)


class WebSearchService:
    """Authoritative academic web research and inspected diagram-search service."""

    SOURCE_TEXT = "ONLINE_SEARCH"
    SOURCE_IMAGE = "ONLINE_SEARCH_IMAGE"

    def __init__(self, config: Optional[WebSearchConfig] = None) -> None:
        self.config = config or WebSearchConfig()
        self._cache_lock = threading.RLock()
        self._cache: OrderedDict[str, Tuple[float, Any]] = OrderedDict()
        logger.info(
            "[SEARCH] configured enabled=%s provider=%s available=%s",
            self.config.enabled,
            self.config.provider or "none",
            self.config.available,
        )

    def is_enabled(self) -> bool:
        return self.config.enabled

    def is_available(self) -> bool:
        return self.config.available

    # ---- Bounded TTL Cache -------------------------------------------------

    def _cache_key(self, kind: str, query: str, extra: str = "") -> str:
        norm = re.sub(r"\s+", " ", str(query or "").strip().lower())
        return hashlib.sha256(f"{kind}:{norm}:{extra}".encode("utf-8")).hexdigest()

    def _cache_get(self, key: str) -> Optional[Any]:
        with self._cache_lock:
            entry = self._cache.get(key)
            if not entry:
                return None
            ts, value = entry
            if time.monotonic() - ts > self.config.cache_ttl_s:
                self._cache.pop(key, None)
                return None
            self._cache.move_to_end(key)
            return value

    def _cache_set(self, key: str, value: Any) -> None:
        with self._cache_lock:
            self._cache[key] = (time.monotonic(), value)
            self._cache.move_to_end(key)
            while len(self._cache) > self.config.cache_max_entries:
                self._cache.popitem(last=False)

    # ---- Low-level HTTP helpers --------------------------------------------

    def _http_get_json(self, url: str, headers: Optional[Dict[str, str]] = None, timeout: Optional[float] = None) -> Any:
        req_headers = {"User-Agent": _USER_AGENT, "Accept": "application/json"}
        if headers:
            req_headers.update(headers)
        req = Request(url, headers=req_headers, method="GET")
        with urlopen(req, timeout=timeout or self.config.timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))

    def _http_post_json(self, url: str, payload: Dict[str, Any], headers: Optional[Dict[str, str]] = None) -> Any:
        req_headers = {"User-Agent": _USER_AGENT, "Content-Type": "application/json", "Accept": "application/json"}
        if headers:
            req_headers.update(headers)
        req = Request(url, data=json.dumps(payload).encode("utf-8"), headers=req_headers, method="POST")
        with urlopen(req, timeout=self.config.timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))

    def _http_get_bytes(self, url: str, max_bytes: int = 4 * 1024 * 1024) -> Tuple[bytes, str, str]:
        req = Request(url, headers={"User-Agent": _USER_AGENT, "Accept": "image/*,*/*;q=0.5"}, method="GET")
        with urlopen(req, timeout=self.config.timeout_s) as resp:
            final_url = resp.geturl() or url
            ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                return b"", ctype, final_url
            return data, ctype, final_url

    # ---- Authoritative Text Providers -------------------------------------

    def _search_wikipedia(self, query: str, limit: int) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        try:
            params = urlencode({
                "action": "query",
                "generator": "search",
                "gsrsearch": query,
                "gsrlimit": min(limit + 2, 6),
                "prop": "extracts|info",
                "exintro": "1",
                "explaintext": "1",
                "exchars": "900",
                "inprop": "url",
                "format": "json",
                "origin": "*",
            })
            data = self._http_get_json(f"https://en.wikipedia.org/w/api.php?{params}")
            pages = (data.get("query") or {}).get("pages") or {}
            ordered = sorted(pages.values(), key=lambda p: int(p.get("index", 999)))
            for page in ordered:
                title = str(page.get("title") or "").strip()
                snippet = re.sub(r"\s+", " ", str(page.get("extract") or "")).strip()
                url = str(page.get("fullurl") or f"https://en.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}")
                if not title or len(snippet) < 40:
                    continue
                results.append({"title": f"{title} — Wikipedia", "snippet": snippet, "url": url, "provider": "wikipedia"})
                if len(results) >= limit:
                    break
        except Exception as exc:
            logger.debug("[SEARCH] wikipedia search skipped: %s", type(exc).__name__)
        return results

    def _search_openalex(self, query: str, limit: int) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        try:
            params = urlencode({
                "search": query,
                "per-page": min(limit, 5),
                "sort": "relevance_score:desc",
            })
            data = self._http_get_json(f"https://api.openalex.org/works?{params}")
            for work in (data.get("results") or [])[:limit]:
                title = str(work.get("display_name") or work.get("title") or "").strip()
                abstract = _reconstruct_openalex_abstract(work.get("abstract_inverted_index"))
                doi = str(work.get("doi") or "").strip()
                primary_loc = work.get("primary_location") or {}
                url = str(primary_loc.get("landing_page_url") or doi or work.get("id") or "").strip()
                year = work.get("publication_year")
                if not title or not url or len(abstract) < 40:
                    continue
                label = f"{title} ({year})" if year else title
                results.append({"title": label, "snippet": abstract, "url": url, "provider": "openalex"})
        except Exception as exc:
            logger.debug("[SEARCH] openalex search skipped: %s", type(exc).__name__)
        return results

    def _search_arxiv(self, query: str, limit: int) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        try:
            params = urlencode({
                "search_query": f"all:{query}",
                "start": 0,
                "max_results": min(limit, 4),
            })
            req = Request(f"https://export.arxiv.org/api/query?{params}", headers={"User-Agent": _USER_AGENT})
            with urlopen(req, timeout=self.config.timeout_s) as resp:
                raw_xml = resp.read().decode("utf-8", errors="replace")
            raw_xml = re.sub(r"<!DOCTYPE[^>]*>", "", raw_xml, flags=re.I | re.S)
            root = ET.fromstring(raw_xml)
            ns = {"a": "http://www.w3.org/2005/Atom"}
            for entry in root.findall("a:entry", ns)[:limit]:
                title = re.sub(r"\s+", " ", (entry.findtext("a:title", "", ns) or "")).strip()
                summary = re.sub(r"\s+", " ", (entry.findtext("a:summary", "", ns) or "")).strip()[:850]
                link = (entry.findtext("a:id", "", ns) or "").strip()
                if title and summary and link.startswith("http"):
                    results.append({"title": f"{title} — arXiv", "snippet": summary, "url": link, "provider": "arxiv"})
        except Exception as exc:
            logger.debug("[SEARCH] arxiv search skipped: %s", type(exc).__name__)
        return results

    def _search_tavily(self, query: str, limit: int) -> List[Dict[str, Any]]:
        if not self.config.api_key:
            return []
        try:
            data = self._http_post_json(
                "https://api.tavily.com/search",
                {
                    "api_key": self.config.api_key,
                    "query": query,
                    "max_results": min(limit + 3, 10),
                    "search_depth": "advanced",
                    "exclude_domains": sorted(_BLOCKED_DOMAINS)[:20],
                },
            )
            return [
                {
                    "title": str(r.get("title") or "").strip(),
                    "snippet": str(r.get("content") or "").strip()[:900],
                    "url": str(r.get("url") or "").strip(),
                    "provider": "tavily",
                }
                for r in (data.get("results") or [])
                if r.get("url") and r.get("content")
            ]
        except Exception as exc:
            logger.debug("[SEARCH] tavily search failed: %s", type(exc).__name__)
            return []

    def _search_serper(self, query: str, limit: int) -> List[Dict[str, Any]]:
        if not self.config.api_key:
            return []
        try:
            data = self._http_post_json(
                "https://google.serper.dev/search",
                {"q": f"{query} (site:.edu OR site:.gov OR site:wikipedia.org OR site:openstax.org OR site:ieee.org)", "num": min(limit + 3, 10)},
                headers={"X-API-KEY": self.config.api_key},
            )
            return [
                {
                    "title": str(r.get("title") or "").strip(),
                    "snippet": str(r.get("snippet") or "").strip()[:900],
                    "url": str(r.get("link") or "").strip(),
                    "provider": "serper",
                }
                for r in (data.get("organic") or [])
                if r.get("link") and r.get("snippet")
            ]
        except Exception as exc:
            logger.debug("[SEARCH] serper search failed: %s", type(exc).__name__)
            return []

    def _search_brave(self, query: str, limit: int) -> List[Dict[str, Any]]:
        if not self.config.api_key:
            return []
        try:
            params = urlencode({"q": query, "count": min(limit + 3, 10)})
            data = self._http_get_json(
                f"https://api.search.brave.com/res/v1/web/search?{params}",
                headers={"X-Subscription-Token": self.config.api_key},
            )
            items = ((data.get("web") or {}).get("results") or [])
            return [
                {
                    "title": str(r.get("title") or "").strip(),
                    "snippet": _strip_html(r.get("description") or "")[:900],
                    "url": str(r.get("url") or "").strip(),
                    "provider": "brave",
                }
                for r in items
                if r.get("url") and r.get("description")
            ]
        except Exception as exc:
            logger.debug("[SEARCH] brave search failed: %s", type(exc).__name__)
            return []

    # ---- Filtering, Relevance & Cross-Checking -----------------------------

    @staticmethod
    def _relevance_score(query: str, title: str, snippet: str) -> float:
        q_toks = set(tokenize_technical(query))
        if not q_toks:
            return 0.0
        text_toks = set(tokenize_technical(f"{title} {snippet}"))
        title_toks = set(tokenize_technical(title))
        hit_ratio = len(q_toks & text_toks) / len(q_toks)
        title_bonus = 0.20 * (len(q_toks & title_toks) / len(q_toks))
        return min(1.0, hit_ratio + title_bonus)

    def _filter_and_rank_results(self, query: str, raw_results: List[Dict[str, Any]], limit: int) -> List[Dict[str, Any]]:
        seen_urls: set[str] = set()
        accepted: List[Dict[str, Any]] = []
        for item in raw_results:
            url = str(item.get("url") or "").strip()
            title = str(item.get("title") or "").strip()
            snippet = str(item.get("snippet") or "").strip()
            if not url or not title or not snippet:
                continue
            canon_url = url.split("#")[0].rstrip("/")
            if canon_url in seen_urls:
                continue
            auth_score, tier, allowed = score_source_authority(url)
            if not allowed:
                logger.debug("[SEARCH] rejected non-authoritative url=%s tier=%s", url, tier)
                continue
            rel = self._relevance_score(query, title, snippet)
            if rel < 0.25:
                continue
            seen_urls.add(canon_url)
            combined = round(0.55 * rel + 0.45 * auth_score, 4)
            accepted.append({
                "title": title,
                "snippet": snippet,
                "url": url,
                "domain": _extract_host(url),
                "source": self.SOURCE_TEXT,
                "source_type": self.SOURCE_TEXT,
                "provider": item.get("provider") or "builtin",
                "authority_tier": tier,
                "authority_score": auth_score,
                "relevance_score": round(rel, 4),
                "combined_score": combined,
            })

        accepted.sort(key=lambda r: r["combined_score"], reverse=True)
        # Prefer domain diversity in top results so claims are cross-checked across independent sources.
        diverse: List[Dict[str, Any]] = []
        overflow: List[Dict[str, Any]] = []
        seen_domains: set[str] = set()
        for r in accepted:
            dom = r["domain"]
            if dom not in seen_domains:
                seen_domains.add(dom)
                diverse.append(r)
            else:
                overflow.append(r)
        return (diverse + overflow)[:limit]

    # ---- Public Text Search & Research -------------------------------------

    def search(self, query: str, max_results: Optional[int] = None) -> List[Dict[str, Any]]:
        """Search authoritative external sources and return ranked, filtered results."""
        clean_q = self._validate_query(query)
        if not clean_q:
            return []
        if not self.config.enabled:
            logger.info("[SEARCH] text search disabled")
            return []
        if not self.config.available:
            logger.info("[SEARCH] enabled but provider unavailable")
            return []

        limit = max(1, int(max_results if max_results is not None else self.config.default_max_results))
        ck = self._cache_key("text", clean_q, f"{limit}:{self.config.provider}")
        cached = self._cache_get(ck)
        if cached is not None:
            logger.info("[SEARCH] cache hit query=%r results=%d", clean_q[:60], len(cached))
            return cached

        raw: List[Dict[str, Any]] = []
        if self.config.provider == "tavily" and self.config.api_key:
            raw.extend(self._search_tavily(clean_q, limit))
        elif self.config.provider == "serper" and self.config.api_key:
            raw.extend(self._search_serper(clean_q, limit))
        elif self.config.provider == "brave" and self.config.api_key:
            raw.extend(self._search_brave(clean_q, limit))

        # Built-in authoritative educational/research sources (also acts as cross-check layer).
        if len(raw) < limit:
            raw.extend(self._search_wikipedia(clean_q, min(3, limit)))
            raw.extend(self._search_openalex(clean_q, min(3, limit)))
            if len(raw) < limit + 1:
                raw.extend(self._search_arxiv(clean_q, 2))

        ranked = self._filter_and_rank_results(clean_q, raw, limit)
        self._cache_set(ck, ranked)
        logger.info(
            "[SEARCH] text query=%r raw=%d accepted=%d domains=%s",
            clean_q[:60], len(raw), len(ranked), sorted({r["domain"] for r in ranked}),
        )
        return ranked

    def research(self, query: str, *, subtopics: Optional[List[str]] = None, max_results: int = 5) -> Dict[str, Any]:
        """Conduct authoritative cross-checked research for a question or missing subtopics."""
        if not self.config.enabled:
            return {"sources": [], "independent_domains": [], "cross_checked": False, "cache_hit": False}

        all_raw: List[Dict[str, Any]] = []
        targets = [q for q in (subtopics or []) if str(q).strip()][:4] or [query]
        # Always include overall query if subtopics are targeted and concise.
        if subtopics and len(targets) > 1:
            targets = list(targets) + [query]

        for target in targets:
            hits = self.search(target, max_results=max(3, max_results))
            all_raw.extend(hits)

        deduped = self._filter_and_rank_results(query, all_raw, max_results=max_results)
        domains = sorted({r["domain"] for r in deduped if r.get("domain")})
        return {
            "sources": deduped,
            "independent_domains": domains,
            "cross_checked": len(domains) >= 2,
        }

    # ---- Strict Diagram Search & Actual Inspection -------------------------

    def _search_wikimedia_commons_diagrams(self, query: str, limit: int = 8) -> List[Dict[str, Any]]:
        candidates: List[Dict[str, Any]] = []
        try:
            search_q = f"{query} filetype:drawing|bitmap"
            params = urlencode({
                "action": "query",
                "generator": "search",
                "gsrnamespace": "6",  # File namespace
                "gsrsearch": search_q,
                "gsrlimit": min(limit, 10),
                "prop": "imageinfo",
                "iiprop": "url|size|mime|extmetadata",
                "iiurlwidth": "1200",
                "format": "json",
                "origin": "*",
            })
            data = self._http_get_json(f"https://commons.wikimedia.org/w/api.php?{params}")
            pages = (data.get("query") or {}).get("pages") or {}
            for page in pages.values():
                title = str(page.get("title") or "").replace("File:", "").strip()
                infos = page.get("imageinfo") or []
                if not infos:
                    continue
                info = infos[0]
                ext = info.get("extmetadata") or {}
                desc = _strip_html((ext.get("ImageDescription") or {}).get("value") or "")
                artist = _strip_html((ext.get("Artist") or {}).get("value") or "")
                license_name = _strip_html((ext.get("LicenseShortName") or {}).get("value") or "")
                img_url = str(info.get("url") or "").strip()
                thumb_url = str(info.get("thumburl") or img_url).strip()
                page_url = str(info.get("descriptionurl") or "").strip()
                mime = str(info.get("mime") or "").lower()
                w = int(info.get("width") or 0)
                h = int(info.get("height") or 0)
                if not img_url or not page_url:
                    continue
                candidates.append({
                    "title": title,
                    "description": desc,
                    "image_url": img_url,
                    "thumbnail_url": thumb_url,
                    "source_url": page_url,
                    "source_title": f"Wikimedia Commons: {title}",
                    "mime": mime,
                    "width": w,
                    "height": h,
                    "attribution": " · ".join(p for p in [artist[:80], license_name[:40], "Wikimedia Commons"] if p),
                    "provider": "wikimedia_commons",
                })
        except Exception as exc:
            logger.debug("[SEARCH] wikimedia commons diagram search skipped: %s", type(exc).__name__)
        return candidates

    def _search_serper_images(self, query: str, limit: int = 6) -> List[Dict[str, Any]]:
        if self.config.provider != "serper" or not self.config.api_key:
            return []
        try:
            data = self._http_post_json(
                "https://google.serper.dev/images",
                {"q": f"{query} diagram", "num": min(limit, 8)},
                headers={"X-API-KEY": self.config.api_key},
            )
            out = []
            for r in (data.get("images") or []):
                src_url = str(r.get("link") or "").strip()
                img_url = str(r.get("imageUrl") or "").strip()
                if not src_url or not img_url:
                    continue
                _, tier, allowed = score_source_authority(src_url)
                if not allowed:
                    continue
                out.append({
                    "title": str(r.get("title") or "").strip(),
                    "description": "",
                    "image_url": img_url,
                    "thumbnail_url": str(r.get("thumbnailUrl") or img_url).strip(),
                    "source_url": src_url,
                    "source_title": str(r.get("title") or _extract_host(src_url)),
                    "mime": "",
                    "width": int(r.get("imageWidth") or 0),
                    "height": int(r.get("imageHeight") or 0),
                    "attribution": f"{_extract_host(src_url)} ({tier})",
                    "provider": "serper_images",
                })
            return out
        except Exception as exc:
            logger.debug("[SEARCH] serper image search failed: %s", type(exc).__name__)
            return []

    def _inspect_and_verify_diagram(
        self,
        candidate: Dict[str, Any],
        *,
        topic_terms: List[str],
        expected_components: List[str],
        forbidden_terms: List[str],
    ) -> Optional[Dict[str, Any]]:
        """Actually inspect image headers/dimensions/SVG text labels and reject mismatches."""
        title = str(candidate.get("title") or "")
        desc = str(candidate.get("description") or "")
        img_url = str(candidate.get("image_url") or "")
        src_url = str(candidate.get("source_url") or "")

        if not img_url.startswith("http") or not src_url.startswith("http"):
            return None
        _, tier, allowed = score_source_authority(src_url)
        if not allowed:
            return None
        if _BAD_IMAGE_TITLE_RE.search(title):
            return None

        meta_text = f"{title} {desc}".lower()
        # Reject visually similar but wrong concept (e.g., Backward Chaining when searching Forward Chaining).
        for neg in forbidden_terms or []:
            neg_low = neg.lower().strip()
            if neg_low and neg_low in title.lower() and not any(t in title.lower() for t in topic_terms if t != neg_low):
                return None

        width = int(candidate.get("width") or 0)
        height = int(candidate.get("height") or 0)
        mime = str(candidate.get("mime") or "").lower()
        svg_labels: List[str] = []
        verification_status = "metadata_only"

        if self.config.inspect_images:
            try:
                raw_bytes, resp_mime, final_url = self._http_get_bytes(img_url)
                if not raw_bytes:
                    return None
                if not _host_matches(_extract_host(final_url), _BLOCKED_DOMAINS):
                    effective_mime = resp_mime or mime
                    if effective_mime and effective_mime not in _IMAGE_ALLOWED_MIMES and not effective_mime.startswith("image/"):
                        return None
                    mime = effective_mime or mime
                    dw, dh = _read_image_dimensions(raw_bytes, mime)
                    if dw > 0 and dh > 0:
                        width, height = dw, dh
                    if "svg" in mime or raw_bytes[:64].lstrip().startswith((b"<svg", b"<?xml")):
                        svg_labels = _extract_svg_text_labels(raw_bytes)
                        verification_status = "inspected_svg_labels" if svg_labels else "inspected_image_bytes"
                    else:
                        verification_status = "inspected_image_bytes"
                else:
                    return None
            except (HTTPError, URLError, OSError, TimeoutError) as exc:
                logger.debug("[SEARCH] diagram byte inspection skipped for %s: %s", img_url[:60], type(exc).__name__)
                # Do NOT mark uninspected image as verified when inspection fails!
                return None

        # Dimension & aspect sanity checks (block tiny icons and extreme banners).
        if width > 0 and height > 0:
            if width < 260 or height < 160:
                return None
            aspect = max(width / height, height / width)
            if aspect > 4.5:
                return None

        combined_text = (meta_text + " " + " ".join(svg_labels)).lower()
        combined_tokens = set(tokenize_technical(combined_text))

        # Check topic match strictly.
        clean_topic = [t.lower() for t in (topic_terms or []) if len(t) >= 2]
        if clean_topic:
            topic_hits = sum(1 for t in clean_topic if t in combined_text or t in combined_tokens)
            if topic_hits == 0 or (len(clean_topic) >= 2 and (topic_hits / len(clean_topic)) < 0.50):
                return None

        # Check expected components (especially strong when inspected from SVG <text> nodes!).
        matched_components: List[str] = []
        missing_components: List[str] = []
        for comp in expected_components or []:
            c_low = comp.lower().strip()
            c_toks = set(tokenize_technical(c_low))
            if c_low in combined_text or (c_toks and len(c_toks & combined_tokens) >= max(1, int(len(c_toks) * 0.75))):
                matched_components.append(comp)
            else:
                missing_components.append(comp)

        comp_ratio = (len(matched_components) / len(expected_components)) if expected_components else 0.75
        # For SVG where we inspected exact text labels inside the diagram, require >= 50%
        # of expected core components when 3+ components are specified.
        if expected_components and len(expected_components) >= 3:
            if verification_status == "inspected_svg_labels" and comp_ratio < 0.50:
                return None
            if verification_status != "inspected_svg_labels" and comp_ratio < 0.34:
                return None

        # Check forbidden terms inside SVG labels specifically (catches wrong diagram with neutral filename!).
        if svg_labels and forbidden_terms:
            lbl_low = " ".join(svg_labels).lower()
            if any(neg.lower() in lbl_low for neg in forbidden_terms) and not all(
                t in lbl_low for t in clean_topic[:2]
            ):
                return None

        score = round(0.45 * comp_ratio + 0.30 * (1.0 if verification_status == "inspected_svg_labels" else 0.7) + 0.25 * (1.0 if tier == "tier1_academic" else 0.85), 4)
        return {
            "title": title,
            "image_url": candidate.get("thumbnail_url") if "svg" not in mime and candidate.get("thumbnail_url") else img_url,
            "full_image_url": img_url,
            "source_url": src_url,
            "source_title": candidate.get("source_title") or title,
            "attribution": candidate.get("attribution") or _extract_host(src_url),
            "authority_tier": tier,
            "mime": mime,
            "width": width,
            "height": height,
            "is_external_source": True,
            "verification_status": verification_status,
            "inspected_labels_sample": svg_labels[:25],
            "matched_components": matched_components,
            "missing_components": missing_components,
            "verification_score": score,
            "source": self.SOURCE_IMAGE,
        }

    def search_images(self, query: str, max_results: Optional[int] = None) -> List[Dict[str, Any]]:
        """Public image search interface compatible with existing WebSearchService callers."""
        return self.search_diagrams(query=query, max_results=max_results or self.config.default_max_images)

    def search_diagrams(
        self,
        query: str,
        *,
        topic_terms: Optional[List[str]] = None,
        expected_components: Optional[List[str]] = None,
        forbidden_terms: Optional[List[str]] = None,
        max_results: int = 2,
    ) -> List[Dict[str, Any]]:
        """Search authoritative sources and return strictly inspected matching diagrams."""
        clean_q = self._validate_query(query)
        if not clean_q or not self.config.enabled or not self.config.available:
            return []

        eff_topic = list(topic_terms or tokenize_technical(clean_q))
        ck = self._cache_key("diagram", clean_q, ",".join(sorted(expected_components or [])))
        cached = self._cache_get(ck)
        if cached is not None:
            return cached[:max_results]

        raw_candidates: List[Dict[str, Any]] = []
        raw_candidates.extend(self._search_wikimedia_commons_diagrams(clean_q, limit=8))
        raw_candidates.extend(self._search_serper_images(clean_q, limit=6))

        verified: List[Dict[str, Any]] = []
        for cand in raw_candidates:
            checked = self._inspect_and_verify_diagram(
                cand,
                topic_terms=eff_topic,
                expected_components=expected_components or [],
                forbidden_terms=forbidden_terms or [],
            )
            if checked:
                verified.append(checked)
            if len(verified) >= max_results + 2:
                break

        verified.sort(key=lambda d: d["verification_score"], reverse=True)
        final = verified[:max_results]
        self._cache_set(ck, final)
        logger.info(
            "[SEARCH] diagram query=%r candidates=%d verified=%d",
            clean_q[:60], len(raw_candidates), len(final),
        )
        return final

    @staticmethod
    def _validate_query(query: Any) -> str:
        if not isinstance(query, str):
            logger.warning("[SEARCH] invalid query type")
            return ""
        query = query.strip()
        if not query:
            logger.warning("[SEARCH] empty search query")
            return ""
        return query

    def get_service_information(self) -> Dict[str, Any]:
        return {
            "service": "WebSearchService",
            "enabled": self.config.enabled,
            "provider": self.config.provider or None,
            "available": self.config.available,
            "text_search": True,
            "image_search": True,
            "implemented": True,
            "cache_entries": len(self._cache),
        }

    def health_check(self) -> bool:
        if not self.config.enabled:
            return True
        return self.config.available


web_search_service = WebSearchService()
