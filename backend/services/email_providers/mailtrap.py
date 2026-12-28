"""Mailtrap Email Sending API adapter.

API Docs: https://api-docs.mailtrap.io/docs/mailtrap-api-docs/67f1d70aeb62c-send-email
Endpoint: POST https://send.api.mailtrap.io/api/send
Sandbox:  POST https://sandbox.api.mailtrap.io/api/send/{MAILTRAP_SANDBOX_INBOX_ID} (optional)
Auth:     Header `Authorization: Bearer <MAILTRAP_API_TOKEN>`
"""

from __future__ import annotations

import json
import os
import time
from typing import List

from .base import (
    EmailPayload,
    EmailProviderAdapter,
    ProviderSendResult,
    classify_http_error,
    extract_error_summary,
    https_request,
    timed_send_result,
)

MAILTRAP_SEND_ENDPOINT = "https://send.api.mailtrap.io/api/send"


class MailtrapProvider(EmailProviderAdapter):
    key = "mailtrap"
    name = "Mailtrap"
    default_priority = 5
    default_daily_limit = 100
    setup_notes = "Production sending requires domain verification and Mailtrap Sending approval. Optionally set MAILTRAP_SANDBOX_INBOX_ID for testing."

    def env_var_names(self) -> List[str]:
        return ["MAILTRAP_API_TOKEN"]

    def missing_env_vars(self) -> List[str]:
        return [] if os.getenv("MAILTRAP_API_TOKEN", "").strip() else ["MAILTRAP_API_TOKEN"]

    def _endpoint(self) -> str:
        inbox_id = os.getenv("MAILTRAP_SANDBOX_INBOX_ID", "").strip()
        if inbox_id.isdigit():
            return f"https://sandbox.api.mailtrap.io/api/send/{inbox_id}"
        return MAILTRAP_SEND_ENDPOINT

    def send(self, payload: EmailPayload, *, timeout: float) -> ProviderSendResult:
        start = time.monotonic()
        api_token = os.getenv("MAILTRAP_API_TOKEN", "").strip()
        if not api_token:
            return timed_send_result(
                start,
                ProviderSendResult(
                    ok=False,
                    provider=self.key,
                    error_category="unconfigured",
                    error_message="MAILTRAP_API_TOKEN is not configured.",
                ),
            )

        body = {
            "from": {"email": payload.from_email, "name": payload.from_name},
            "to": [{"email": payload.to_email, **({"name": payload.to_name} if payload.to_name else {})}],
            "subject": payload.subject,
            "text": payload.text_body,
            "html": payload.html_body,
        }
        if payload.tags:
            body["category"] = payload.tags[0][:64]

        status, text, err_cat, uncertain = https_request(
            method="POST",
            url=self._endpoint(),
            headers={
                "Authorization": f"Bearer {api_token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            body=json.dumps(body).encode("utf-8"),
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
                    if parsed.get("success") is False:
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
                    ids = parsed.get("message_ids") or []
                    if isinstance(ids, list) and ids:
                        msg_id = str(ids[0])
            except ValueError:
                pass
            return timed_send_result(start, ProviderSendResult(ok=True, provider=self.key, status_code=status, message_id=msg_id))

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
