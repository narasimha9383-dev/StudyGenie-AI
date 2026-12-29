"""Shared types, error classification, secret redaction, and HTTPS client for email providers."""

from __future__ import annotations

import http.client
import json
import os
import socket
import ssl
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

PERMANENT_RECIPIENT_KEYWORDS = (
    "invalid email",
    "invalid recipient",
    "invalid address",
    "malformed email",
    "recipient address rejected",
    "mailbox does not exist",
    "user unknown",
    "does not exist",
    "suppressed",
    "blocklisted",
    "blacklisted",
    "bounced",
    "unsubscribed",
    "invalid 'to'",
    "invalid \"to\"",
    "valid 'to'",
)


@dataclass(frozen=True)
class EmailPayload:
    to_email: str
    subject: str
    html_body: str
    text_body: str
    from_email: str
    from_name: str = "StudyGenie AI"
    to_name: str = ""
    reply_to: str = ""
    tags: Tuple[str, ...] = ()


@dataclass
class ProviderSendResult:
    ok: bool
    provider: str
    status_code: Optional[int] = None
    message_id: str = ""
    error_category: str = ""
    # Error categories: "", "unconfigured", "rate_limit", "auth_error",
    # "permanent_recipient", "timeout_uncertain", "connect_error",
    # "transient", "provider_error", "daily_limit"
    error_message: str = ""
    uncertain: bool = False
    permanent_recipient: bool = False
    duration_ms: int = 0
    raw_meta: Dict[str, Any] = field(default_factory=dict)


def _known_secret_values() -> List[str]:
    env_keys = (
        "GMAIL_SMTP_APP_PASSWORD",
        "BREVO_API_KEY",
        "SENDPULSE_CLIENT_ID",
        "SENDPULSE_CLIENT_SECRET",
        "MAILJET_API_KEY",
        "MAILJET_SECRET_KEY",
        "RESEND_API_KEY",
        "MAILTRAP_API_TOKEN",
        "MAILGUN_API_KEY",
    )
    vals = []
    for key in env_keys:
        val = os.getenv(key, "").strip()
        if len(val) >= 6:
            vals.append(val)
            compact = "".join(val.split())
            if compact != val and len(compact) >= 6:
                vals.append(compact)
    return vals


def redact_secret(text: str, extra_secrets: Tuple[str, ...] = ()) -> str:
    """Strip configured API keys/tokens and truncate error messages safely."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    for secret in (*_known_secret_values(), *(s for s in extra_secrets if s and len(s) >= 6)):
        cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = " ".join(cleaned.split())
    return cleaned[:260]


def classify_http_error(status_code: int, response_text: str) -> Tuple[str, bool, bool]:
    """Return (error_category, is_permanent_recipient, is_uncertain)."""
    lowered = (response_text or "").lower()
    if status_code == 429:
        return "rate_limit", False, False
    if status_code in (401, 403):
        return "auth_error", False, False
    if status_code in (400, 422):
        if any(kw in lowered for kw in PERMANENT_RECIPIENT_KEYWORDS):
            return "permanent_recipient", True, False
        return "provider_error", False, False
    if status_code in (408, 504):
        return "timeout_uncertain", False, True
    if 500 <= status_code < 600:
        return "transient", False, False
    return "provider_error", False, False


def extract_error_summary(response_text: str, status_code: int) -> str:
    """Extract a short, readable error message from JSON or text API responses."""
    raw = (response_text or "").strip()
    if not raw:
        return f"HTTP {status_code}"
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            for field_name in ("message", "error", "ErrorMessage", "detail", "title"):
                val = parsed.get(field_name)
                if isinstance(val, str) and val.strip():
                    return redact_secret(val)
                if isinstance(val, dict) and isinstance(val.get("message"), str):
                    return redact_secret(val["message"])
            errors = parsed.get("errors")
            if isinstance(errors, list) and errors:
                first = errors[0]
                if isinstance(first, str):
                    return redact_secret(first)
                if isinstance(first, dict):
                    msg = first.get("message") or first.get("ErrorMessage") or str(first)
                    return redact_secret(str(msg))
    except (ValueError, TypeError):
        pass
    return redact_secret(raw)


def https_request(
    *,
    method: str,
    url: str,
    headers: Dict[str, str],
    body: bytes,
    timeout: float,
) -> Tuple[Optional[int], str, str, bool]:
    """Execute an HTTPS request, distinguishing connect vs post-send failures.

    Returns: (status_code, response_text, error_category, uncertain)
    - If status_code is not None, a response was received from the provider.
    - If status_code is None, error_category is 'connect_error' (safe to failover)
      or 'timeout_uncertain' (bytes were sent before timeout/disconnect; do NOT
      blindly retry across providers to avoid duplicate OTP emails).
    """
    parsed = urlparse(url)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    kwargs: Dict[str, Any] = {"timeout": timeout}
    if parsed.scheme == "https":
        kwargs["context"] = ssl.create_default_context()

    conn = conn_cls(host, port, **kwargs)
    sent_payload = False
    try:
        # Phase 1: TCP/TLS connect — failures here mean ZERO bytes sent (definite non-send).
        try:
            conn.connect()
        except (socket.gaierror, ConnectionRefusedError, OSError, TimeoutError, ssl.SSLError) as exc:
            return None, redact_secret(f"Connection failed: {exc}"), "connect_error", False

        # Phase 2: Send request headers + body, then await response.
        conn.putrequest(method.upper(), path)
        for key, value in headers.items():
            conn.putheader(key, value)
        if body and "content-length" not in {k.lower() for k in headers}:
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders()
        if body:
            conn.send(body)
        sent_payload = True

        resp = conn.getresponse()
        raw_bytes = resp.read()
        text = raw_bytes.decode("utf-8", errors="replace")
        return resp.status, text, "", False
    except (socket.timeout, TimeoutError, http.client.HTTPException, ConnectionResetError, BrokenPipeError, OSError) as exc:
        if sent_payload:
            return (
                None,
                redact_secret(f"Request timed out or dropped after send: {exc}"),
                "timeout_uncertain",
                True,
            )
        return None, redact_secret(f"Connection failed: {exc}"), "connect_error", False
    finally:
        try:
            conn.close()
        except Exception:
            pass


def timed_send_result(start: float, result: ProviderSendResult) -> ProviderSendResult:
    result.duration_ms = int((time.monotonic() - start) * 1000)
    return result


class EmailProviderAdapter(ABC):
    """Base contract for all transactional email provider adapters."""

    key: str
    name: str
    default_priority: int
    default_daily_limit: int
    setup_notes: str = ""

    @abstractmethod
    def missing_env_vars(self) -> List[str]:
        """Return list of required env var names that are currently unset."""

    def is_configured(self) -> bool:
        return len(self.missing_env_vars()) == 0

    def env_var_names(self) -> List[str]:
        """All env vars referenced by this provider (names only, never values)."""
        return self.missing_env_vars()

    @abstractmethod
    def send(self, payload: EmailPayload, *, timeout: float) -> ProviderSendResult:
        """Send a single email via the provider's documented HTTP API."""
