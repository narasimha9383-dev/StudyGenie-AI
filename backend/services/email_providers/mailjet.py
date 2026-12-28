"""Mailjet Send API v3.1 adapter.

API Docs: https://dev.mailjet.com/email/guides/send-api-v31/
Endpoint: POST https://api.mailjet.com/v3.1/send
Auth:     HTTP Basic (`MAILJET_API_KEY:MAILJET_SECRET_KEY`)
"""

from __future__ import annotations

import base64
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

MAILJET_ENDPOINT = "https://api.mailjet.com/v3.1/send"


class MailjetProvider(EmailProviderAdapter):
    key = "mailjet"
    name = "Mailjet"
    default_priority = 3
    default_daily_limit = 200
    setup_notes = "Free tier allows 200 emails/day (6,000/month). Validate your sender address or domain in Mailjet."

    def env_var_names(self) -> List[str]:
        return ["MAILJET_API_KEY", "MAILJET_SECRET_KEY"]

    def missing_env_vars(self) -> List[str]:
        missing = []
        if not os.getenv("MAILJET_API_KEY", "").strip():
            missing.append("MAILJET_API_KEY")
        if not os.getenv("MAILJET_SECRET_KEY", "").strip():
            missing.append("MAILJET_SECRET_KEY")
        return missing

    def send(self, payload: EmailPayload, *, timeout: float) -> ProviderSendResult:
        start = time.monotonic()
        api_key = os.getenv("MAILJET_API_KEY", "").strip()
        secret_key = os.getenv("MAILJET_SECRET_KEY", "").strip()
        if not api_key or not secret_key:
            return timed_send_result(
                start,
                ProviderSendResult(
                    ok=False,
                    provider=self.key,
                    error_category="unconfigured",
                    error_message="MAILJET_API_KEY or MAILJET_SECRET_KEY is not configured.",
                ),
            )

        basic = base64.b64encode(f"{api_key}:{secret_key}".encode("utf-8")).decode("ascii")
        message = {
            "From": {"Email": payload.from_email, "Name": payload.from_name},
            "To": [{"Email": payload.to_email, **({"Name": payload.to_name} if payload.to_name else {})}],
            "Subject": payload.subject,
            "TextPart": payload.text_body,
            "HTMLPart": payload.html_body,
        }
        if payload.reply_to:
            message["ReplyTo"] = {"Email": payload.reply_to}

        status, text, err_cat, uncertain = https_request(
            method="POST",
            url=MAILJET_ENDPOINT,
            headers={
                "Authorization": f"Basic {basic}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            body=json.dumps({"Messages": [message]}).encode("utf-8"),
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
                messages = parsed.get("Messages") if isinstance(parsed, dict) else None
                if isinstance(messages, list) and messages:
                    first = messages[0]
                    if str(first.get("Status", "")).lower() == "error":
                        err_summary = extract_error_summary(json.dumps(first.get("Errors") or first), status)
                        cat, perm, is_unc = classify_http_error(400, err_summary)
                        return timed_send_result(
                            start,
                            ProviderSendResult(
                                ok=False,
                                provider=self.key,
                                status_code=status,
                                error_category=cat,
                                error_message=err_summary,
                                uncertain=is_unc,
                                permanent_recipient=perm,
                            ),
                        )
                    to_list = first.get("To") or []
                    if to_list and isinstance(to_list[0], dict):
                        msg_id = str(to_list[0].get("MessageID") or "")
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
