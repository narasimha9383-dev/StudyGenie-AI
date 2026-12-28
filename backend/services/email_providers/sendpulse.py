"""SendPulse SMTP REST API adapter with cached OAuth2 client-credentials token.

API Docs: https://sendpulse.com/integrations/api/smtp
Token:    POST https://api.sendpulse.com/oauth/access_token
Send:     POST https://api.sendpulse.com/smtp/emails
"""

from __future__ import annotations

import base64
import json
import os
import threading
import time
from typing import List, Optional, Tuple

from .base import (
    EmailPayload,
    EmailProviderAdapter,
    ProviderSendResult,
    classify_http_error,
    extract_error_summary,
    https_request,
    redact_secret,
    timed_send_result,
)

SENDPULSE_TOKEN_URL = "https://api.sendpulse.com/oauth/access_token"
SENDPULSE_SEND_URL = "https://api.sendpulse.com/smtp/emails"


class SendPulseProvider(EmailProviderAdapter):
    key = "sendpulse"
    name = "SendPulse"
    default_priority = 2
    default_daily_limit = 400
    setup_notes = "Uses OAuth2 client credentials and requires a verified sender address. Account SMTP activation approval may be required."

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cached_token: str = ""
        self._token_expires_at: float = 0.0

    def env_var_names(self) -> List[str]:
        return ["SENDPULSE_CLIENT_ID", "SENDPULSE_CLIENT_SECRET"]

    def missing_env_vars(self) -> List[str]:
        missing = []
        if not os.getenv("SENDPULSE_CLIENT_ID", "").strip():
            missing.append("SENDPULSE_CLIENT_ID")
        if not os.getenv("SENDPULSE_CLIENT_SECRET", "").strip():
            missing.append("SENDPULSE_CLIENT_SECRET")
        return missing

    def _get_access_token(self, client_id: str, client_secret: str, timeout: float) -> Tuple[Optional[str], Optional[ProviderSendResult]]:
        now = time.monotonic()
        with self._lock:
            if self._cached_token and now < self._token_expires_at - 30:
                return self._cached_token, None

        token_body = json.dumps(
            {
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": client_secret,
            }
        ).encode("utf-8")

        status, text, err_cat, _uncertain = https_request(
            method="POST",
            url=SENDPULSE_TOKEN_URL,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            body=token_body,
            timeout=timeout,
        )
        # OAuth token failure happens before any email payload is sent, so never uncertain delivery.
        if status is None:
            return None, ProviderSendResult(
                ok=False,
                provider=self.key,
                error_category="connect_error" if err_cat == "connect_error" else "transient",
                error_message=redact_secret(f"SendPulse auth failed: {text}"),
                uncertain=False,
            )
        if not (200 <= status < 300):
            category, _perm, _unc = classify_http_error(status, text)
            if category == "timeout_uncertain":
                category = "transient"
            return None, ProviderSendResult(
                ok=False,
                provider=self.key,
                status_code=status,
                error_category=category,
                error_message=redact_secret(f"SendPulse auth error: {extract_error_summary(text, status)}"),
                uncertain=False,
            )
        try:
            parsed = json.loads(text)
            token = str(parsed.get("access_token") or "").strip()
            expires_in = int(parsed.get("expires_in") or 3600)
        except Exception as exc:
            return None, ProviderSendResult(
                ok=False,
                provider=self.key,
                status_code=status,
                error_category="auth_error",
                error_message=redact_secret(f"Invalid SendPulse token response: {exc}"),
                uncertain=False,
            )
        if not token:
            return None, ProviderSendResult(
                ok=False,
                provider=self.key,
                status_code=status,
                error_category="auth_error",
                error_message="SendPulse did not return an access token.",
                uncertain=False,
            )
        with self._lock:
            self._cached_token = token
            self._token_expires_at = time.monotonic() + max(60, expires_in)
        return token, None

    def send(self, payload: EmailPayload, *, timeout: float) -> ProviderSendResult:
        start = time.monotonic()
        client_id = os.getenv("SENDPULSE_CLIENT_ID", "").strip()
        client_secret = os.getenv("SENDPULSE_CLIENT_SECRET", "").strip()
        if not client_id or not client_secret:
            return timed_send_result(
                start,
                ProviderSendResult(
                    ok=False,
                    provider=self.key,
                    error_category="unconfigured",
                    error_message="SENDPULSE_CLIENT_ID or SENDPULSE_CLIENT_SECRET is not configured.",
                ),
            )

        token, auth_err = self._get_access_token(client_id, client_secret, timeout=min(timeout, 8.0))
        if auth_err is not None or not token:
            return timed_send_result(start, auth_err or ProviderSendResult(ok=False, provider=self.key, error_category="auth_error", error_message="SendPulse authentication failed."))

        html_b64 = base64.b64encode(payload.html_body.encode("utf-8")).decode("ascii")
        email_obj = {
            "html": html_b64,
            "text": payload.text_body,
            "subject": payload.subject,
            "from": {"name": payload.from_name, "email": payload.from_email},
            "to": [{"email": payload.to_email, **({"name": payload.to_name} if payload.to_name else {})}],
        }
        if payload.reply_to:
            email_obj["reply_to"] = payload.reply_to

        status, text, err_cat, uncertain = https_request(
            method="POST",
            url=SENDPULSE_SEND_URL,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            body=json.dumps({"email": email_obj}).encode("utf-8"),
            timeout=timeout,
        )
        if status is None:
            return timed_send_result(
                start,
                ProviderSendResult(
                    ok=False,
                    provider=self.key,
                    error_category=err_cat,
                    error_message=text,
                    uncertain=uncertain,
                ),
            )

        if 200 <= status < 300:
            msg_id = ""
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    if parsed.get("result") is False:
                        return timed_send_result(
                            start,
                            ProviderSendResult(
                                ok=False,
                                provider=self.key,
                                status_code=status,
                                error_category="provider_error",
                                error_message=extract_error_summary(text, status),
                            ),
                        )
                    msg_id = str(parsed.get("id") or "")
            except ValueError:
                pass
            return timed_send_result(start, ProviderSendResult(ok=True, provider=self.key, status_code=status, message_id=msg_id))

        if status == 401:
            with self._lock:
                self._cached_token = ""
                self._token_expires_at = 0.0

        category, perm_recipient, is_uncertain = classify_http_error(status, text)
        return timed_send_result(
            start,
            ProviderSendResult(
                ok=False,
                provider=self.key,
                status_code=status,
                error_category=category,
                error_message=extract_error_summary(text, status),
                uncertain=is_uncertain,
                permanent_recipient=perm_recipient,
            ),
        )
