"""Lightweight Vercel AI Gateway HTTP client (stdlib only, zero ML deps).

Uses OpenAI-compatible ``/v1/chat/completions`` and ``/v1/embeddings`` endpoints
on ``https://ai-gateway.vercel.sh/v1``. On deployed Vercel Functions, authenticates
automatically via the per-request ``x-vercel-oidc-token`` header, falling back to
``AI_GATEWAY_API_KEY`` or ``VERCEL_OIDC_TOKEN`` outside a request context.
"""

from __future__ import annotations

import json
import logging
import math
import os
import socket
import time
from typing import Any, Dict, List, Optional, Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from core.config import (
    IS_VERCEL,
    get_ai_gateway_embedding_model,
    get_ai_gateway_model,
)

logger = logging.getLogger("StudyGenie.AIGateway")

DEFAULT_BASE_URL = "https://ai-gateway.vercel.sh/v1"
GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
_EMBED_BATCH_SIZE = 64
_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
_MAX_RETRY_ATTEMPTS = 4


class AIGatewayError(RuntimeError):
    """Raised when a Vercel AI Gateway request fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        unavailable: bool = False,
        timeout: bool = False,
        no_retry: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.unavailable = unavailable
        self.timeout = timeout
        self.no_retry = no_retry


def _using_gemini_endpoint() -> bool:
    explicit_base = os.getenv("AI_GATEWAY_BASE_URL", "").strip().lower()
    if "generativelanguage.googleapis.com" in explicit_base:
        return True
    if explicit_base:
        return False
    return bool(os.getenv("GEMINI_API_KEY", "").strip())


def get_base_url() -> str:
    explicit = os.getenv("AI_GATEWAY_BASE_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")
    if os.getenv("GEMINI_API_KEY", "").strip():
        return GEMINI_OPENAI_BASE_URL
    return DEFAULT_BASE_URL


def resolve_ai_gateway_token() -> str:
    """Resolve the best available bearer token without caching request tokens."""
    if _using_gemini_endpoint():
        gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
        if gemini_key:
            return gemini_key
        env_key = os.getenv("AI_GATEWAY_API_KEY", "").strip()
        if env_key:
            return env_key
        return ""

    try:
        from flask import has_request_context, request

        if has_request_context():
            header_token = str(request.headers.get("x-vercel-oidc-token") or "").strip()
            if header_token:
                return header_token
    except Exception:
        pass

    env_key = os.getenv("AI_GATEWAY_API_KEY", "").strip()
    if env_key:
        return env_key

    return os.getenv("VERCEL_OIDC_TOKEN", "").strip()


def is_ai_gateway_enabled() -> bool:
    provider = os.getenv("LLM_PROVIDER", "").strip().lower()
    if provider in {"gateway", "ai-gateway", "vercel", "gemini"}:
        return True
    if provider in {"qwen", "local"}:
        return False
    flag = os.getenv("AI_GATEWAY_ENABLED", "").strip().lower()
    if flag in {"1", "true", "yes", "on"}:
        return True
    if os.getenv("GEMINI_API_KEY", "").strip():
        return True
    return IS_VERCEL


def _redact(text: str, token: str) -> str:
    if token:
        return text.replace(token, "[REDACTED]")
    return text


def _friendly_http_error(status: int, detail: str) -> tuple[str, bool]:
    """Return ``(message, no_retry)`` for common provider HTTP status codes."""
    provider = "Gemini API" if _using_gemini_endpoint() else "AI Gateway"
    if status == 401:
        if _using_gemini_endpoint():
            return (
                "Gemini API authentication failed. Verify GEMINI_API_KEY in Vercel Environment Variables.",
                True,
            )
        return (
            "Vercel AI Gateway authentication failed. Ensure OIDC is enabled on Vercel "
            "or set AI_GATEWAY_API_KEY.",
            True,
        )
    if status == 402:
        return (
            f"{provider} rejected the request (402): {detail or 'Payment required.'}",
            True,
        )
    if status == 403:
        return (
            f"{provider} rejected the request (403): {detail or 'Forbidden'}",
            True,
        )
    if status == 429:
        return (
            f"{provider} rate limit exceeded. Please try again shortly.",
            False,
        )
    return (f"{provider} HTTP error {status}: {detail}", status < 500)


def _extract_error_detail(error: HTTPError, token: str) -> str:
    try:
        raw = error.read().decode("utf-8", errors="replace")[:500]
        payload = json.loads(raw)
        err = payload.get("error", {})
        if isinstance(err, dict):
            detail = str(err.get("message") or raw)
        else:
            detail = str(err or raw)
    except Exception:
        detail = str(error.reason)
    return _redact(detail, token)


def _post_json(endpoint: str, body: Dict[str, Any], *, timeout: float) -> Dict[str, Any]:
    token = resolve_ai_gateway_token()
    if not token:
        if _using_gemini_endpoint():
            raise AIGatewayError(
                "GEMINI_API_KEY is missing. Create a free key at https://aistudio.google.com/apikey "
                "and add it as GEMINI_API_KEY in Vercel Environment Variables.",
                status_code=401,
                unavailable=True,
                no_retry=True,
            )
        raise AIGatewayError(
            "Vercel AI Gateway token is missing. Set GEMINI_API_KEY or AI_GATEWAY_API_KEY.",
            status_code=401,
            unavailable=True,
            no_retry=True,
        )

    url = f"{get_base_url()}/{endpoint.lstrip('/')}"
    encoded_body = json.dumps(body).encode("utf-8")
    raw = ""
    last_error: Optional[AIGatewayError] = None

    max_attempts = 2 if IS_VERCEL else _MAX_RETRY_ATTEMPTS
    for attempt in range(max_attempts):
        req = Request(
            url,
            data=encoded_body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
            },
            method="POST",
        )
        try:
            with urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
            last_error = None
            break
        except HTTPError as exc:
            detail = _extract_error_detail(exc, token)
            msg, no_retry = _friendly_http_error(exc.code, detail)
            last_error = AIGatewayError(msg, status_code=exc.code, no_retry=no_retry)
            if exc.code in _RETRYABLE_STATUS_CODES and attempt < max_attempts - 1:
                delay = min(3.0, 0.6 * (2 ** attempt))
                logger.warning(
                    "Transient AI provider HTTP %s on %s (attempt %d/%d); retrying in %.1fs",
                    exc.code, endpoint, attempt + 1, _MAX_RETRY_ATTEMPTS, delay,
                )
                time.sleep(delay)
                continue
            raise last_error from exc
        except (TimeoutError, socket.timeout) as exc:
            last_error = AIGatewayError(
                f"Vercel AI Gateway request timed out after {timeout:.0f}s.",
                timeout=True,
            )
            if attempt < max_attempts - 1:
                time.sleep(min(3.0, 0.6 * (2 ** attempt)))
                continue
            raise last_error from exc
        except (URLError, OSError) as exc:
            reason = _redact(str(getattr(exc, "reason", exc)), token)
            last_error = AIGatewayError(
                f"Vercel AI Gateway connection failed: {reason}",
                unavailable=True,
            )
            if attempt < max_attempts - 1:
                time.sleep(min(3.0, 0.6 * (2 ** attempt)))
                continue
            raise last_error from exc

    if last_error is not None:
        raise last_error

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AIGatewayError("Vercel AI Gateway returned invalid JSON.", no_retry=True) from exc

    if not isinstance(payload, dict):
        raise AIGatewayError("Vercel AI Gateway returned an unexpected payload shape.", no_retry=True)
    if payload.get("error"):
        err = payload["error"]
        msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
        raise AIGatewayError(f"Vercel AI Gateway error: {_redact(str(msg), token)}", no_retry=True)
    return payload


def _normalize_vector(vec: Sequence[Any]) -> List[float]:
    values: List[float] = []
    for item in vec:
        num = float(item)
        if not math.isfinite(num):
            raise AIGatewayError("Embedding vector contains non-finite values.", no_retry=True)
        values.append(num)
    norm = math.sqrt(sum(v * v for v in values))
    if norm > 0.0:
        values = [v / norm for v in values]
    return values


def embed_texts(
    texts: Sequence[str],
    *,
    model: Optional[str] = None,
    timeout: float = 45.0,
) -> List[List[float]]:
    """Generate L2-normalized embeddings via Vercel AI Gateway."""
    clean = [str(t or "").strip() for t in texts]
    if not clean:
        return []
    if any(not t for t in clean):
        raise AIGatewayError("Cannot embed empty text.", no_retry=True)

    active_model = (model or get_ai_gateway_embedding_model()).strip()
    vectors: List[List[float]] = []

    for start in range(0, len(clean), _EMBED_BATCH_SIZE):
        batch = clean[start:start + _EMBED_BATCH_SIZE]
        req_body: Dict[str, Any] = {"model": active_model, "input": batch}
        if _using_gemini_endpoint():
            from core.config import get_pgvector_dimension

            req_body["dimensions"] = get_pgvector_dimension()
        payload = _post_json(
            "/embeddings",
            req_body,
            timeout=timeout,
        )
        data = payload.get("data")
        if not isinstance(data, list) or len(data) != len(batch):
            raise AIGatewayError(
                f"Vercel AI Gateway returned {len(data) if isinstance(data, list) else 0} "
                f"embeddings for {len(batch)} inputs.",
                no_retry=True,
            )
        ordered = sorted(data, key=lambda item: int(item.get("index", 0)))
        for item in ordered:
            emb = item.get("embedding") if isinstance(item, dict) else None
            if not isinstance(emb, list) or not emb:
                raise AIGatewayError("Vercel AI Gateway returned an invalid embedding entry.", no_retry=True)
            vectors.append(_normalize_vector(emb))

    return vectors


def chat_completion(
    messages: List[Dict[str, Any]],
    *,
    model: Optional[str] = None,
    temperature: float = 0.2,
    max_tokens: int = 1024,
    json_mode: bool = False,
    timeout: float = 55.0,
) -> str:
    """Call Vercel AI Gateway chat completions and return the assistant text."""
    active_model = (model or get_ai_gateway_model()).strip()
    body: Dict[str, Any] = {
        "model": active_model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}

    payload = _post_json("/chat/completions", body, timeout=timeout)
    try:
        choice = payload["choices"][0]
        message = choice["message"]
        content = message.get("content")
    except (KeyError, IndexError, TypeError) as exc:
        raise AIGatewayError("Vercel AI Gateway returned an invalid completion response.", no_retry=True) from exc

    if isinstance(content, str):
        text = content.strip()
    elif isinstance(content, list):
        text = "".join(
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict)
        ).strip()
    else:
        text = ""

    if not text:
        refusal = message.get("refusal")
        if refusal:
            raise AIGatewayError(f"Vercel AI Gateway refused the request: {refusal}", no_retry=True)
        finish_reason = choice.get("finish_reason") or "unknown"
        raise AIGatewayError(f"Vercel AI Gateway returned empty content (finish_reason={finish_reason}).", no_retry=True)
    return text
