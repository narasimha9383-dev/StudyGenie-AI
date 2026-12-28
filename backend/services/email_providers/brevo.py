"""Brevo (formerly Sendinblue) transactional email API v3 adapter.

API Docs: https://developers.brevo.com/reference/sendtransacemail
Endpoint: POST https://api.brevo.com/v3/smtp/email
Auth:     Header `api-key: <BREVO_API_KEY>`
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

BREVO_ENDPOINT = "https://api.brevo.com/v3/smtp/email"


class BrevoProvider(EmailProviderAdapter):
    key = "brevo"
    name = "Brevo"
    default_priority = 1
    default_daily_limit = 300
    setup_notes = "Free tier allows 300 emails/day. Verify your sender email or domain in Brevo before sending."

    def env_var_names(self) -> List[str]:
        return ["BREVO_API_KEY"]

    def missing_env_vars(self) -> List[str]:
        return [] if os.getenv("BREVO_API_KEY", "").strip() else ["BREVO_API_KEY"]

    def send(self, payload: EmailPayload, *, timeout: float) -> ProviderSendResult:
        start = time.monotonic()
        api_key = os.getenv("BREVO_API_KEY", "").strip()
        if not api_key:
            return timed_send_result(
                start,
                ProviderSendResult(
                    ok=False,
                    provider=self.key,
                    error_category="unconfigured",
                    error_message="BREVO_API_KEY is not configured.",
                ),
            )

        body = {
            "sender": {"name": payload.from_name, "email": payload.from_email},
            "to": [{"email": payload.to_email, **({"name": payload.to_name} if payload.to_name else {})}],
            "subject": payload.subject,
            "htmlContent": payload.html_body,
            "textContent": payload.text_body,
        }
        if payload.reply_to:
            body["replyTo"] = {"email": payload.reply_to}
        if payload.tags:
            body["tags"] = list(payload.tags)

        status, text, err_cat, uncertain = https_request(
            method="POST",
            url=BREVO_ENDPOINT,
            headers={
                "api-key": api_key,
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
                    msg_id = str(parsed.get("messageId") or "")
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
