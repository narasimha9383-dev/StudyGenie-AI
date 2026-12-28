"""Resend transactional email API adapter.

API Docs: https://resend.com/docs/api-reference/emails/send-email
Endpoint: POST https://api.resend.com/emails
Auth:     Header `Authorization: Bearer <RESEND_API_KEY>`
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

RESEND_ENDPOINT = "https://api.resend.com/emails"


class ResendProvider(EmailProviderAdapter):
    key = "resend"
    name = "Resend"
    default_priority = 4
    default_daily_limit = 100
    setup_notes = "Free tier allows 100 emails/day (3,000/month). Verify your custom domain in Resend to send to arbitrary recipients."

    def env_var_names(self) -> List[str]:
        return ["RESEND_API_KEY"]

    def missing_env_vars(self) -> List[str]:
        return [] if os.getenv("RESEND_API_KEY", "").strip() else ["RESEND_API_KEY"]

    def send(self, payload: EmailPayload, *, timeout: float) -> ProviderSendResult:
        start = time.monotonic()
        api_key = os.getenv("RESEND_API_KEY", "").strip()
        if not api_key:
            return timed_send_result(
                start,
                ProviderSendResult(
                    ok=False,
                    provider=self.key,
                    error_category="unconfigured",
                    error_message="RESEND_API_KEY is not configured.",
                ),
            )

        from_header = f"{payload.from_name} <{payload.from_email}>" if payload.from_name else payload.from_email
        body = {
            "from": from_header,
            "to": [payload.to_email],
            "subject": payload.subject,
            "html": payload.html_body,
            "text": payload.text_body,
        }
        if payload.reply_to:
            body["reply_to"] = payload.reply_to
        if payload.tags:
            body["tags"] = [{"name": "category", "value": tag[:64]} for tag in payload.tags[:3]]

        status, text, err_cat, uncertain = https_request(
            method="POST",
            url=RESEND_ENDPOINT,
            headers={
                "Authorization": f"Bearer {api_key}",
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
                    msg_id = str(parsed.get("id") or "")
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
