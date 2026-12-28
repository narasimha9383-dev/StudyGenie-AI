"""Mailgun Messages API v3 adapter.

API Docs: https://documentation.mailgun.com/docs/mailgun/api-reference/send/mailgun/messages/post-v3--domain-name--messages
Endpoint: POST https://api.mailgun.net/v3/{MAILGUN_DOMAIN}/messages (or api.eu.mailgun.net)
Auth:     HTTP Basic (`api:<MAILGUN_API_KEY>`)
"""

from __future__ import annotations

import base64
import json
import os
import time
from typing import List
from urllib.parse import urlencode

from .base import (
    EmailPayload,
    EmailProviderAdapter,
    ProviderSendResult,
    classify_http_error,
    extract_error_summary,
    https_request,
    timed_send_result,
)


class MailgunProvider(EmailProviderAdapter):
    key = "mailgun"
    name = "Mailgun"
    default_priority = 6
    default_daily_limit = 100
    setup_notes = "Free sandbox domain only sends to authorized recipients. Verify a custom domain (and set MAILGUN_REGION=eu for EU domains) for production."

    def env_var_names(self) -> List[str]:
        return ["MAILGUN_API_KEY", "MAILGUN_DOMAIN"]

    def missing_env_vars(self) -> List[str]:
        missing = []
        if not os.getenv("MAILGUN_API_KEY", "").strip():
            missing.append("MAILGUN_API_KEY")
        if not os.getenv("MAILGUN_DOMAIN", "").strip():
            missing.append("MAILGUN_DOMAIN")
        return missing

    def send(self, payload: EmailPayload, *, timeout: float) -> ProviderSendResult:
        start = time.monotonic()
        api_key = os.getenv("MAILGUN_API_KEY", "").strip()
        domain = os.getenv("MAILGUN_DOMAIN", "").strip()
        if not api_key or not domain:
            return timed_send_result(
                start,
                ProviderSendResult(
                    ok=False,
                    provider=self.key,
                    error_category="unconfigured",
                    error_message="MAILGUN_API_KEY or MAILGUN_DOMAIN is not configured.",
                ),
            )

        region = os.getenv("MAILGUN_REGION", "us").strip().lower()
        base_host = "api.eu.mailgun.net" if region == "eu" else "api.mailgun.net"
        url = f"https://{base_host}/v3/{domain}/messages"

        from_header = f"{payload.from_name} <{payload.from_email}>" if payload.from_name else payload.from_email
        form_data = {
            "from": from_header,
            "to": payload.to_email,
            "subject": payload.subject,
            "text": payload.text_body,
            "html": payload.html_body,
        }
        if payload.reply_to:
            form_data["h:Reply-To"] = payload.reply_to
        if payload.tags:
            form_data["o:tag"] = payload.tags[0][:64]

        basic = base64.b64encode(f"api:{api_key}".encode("utf-8")).decode("ascii")
        status, text, err_cat, uncertain = https_request(
            method="POST",
            url=url,
            headers={
                "Authorization": f"Basic {basic}",
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            body=urlencode(form_data).encode("utf-8"),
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
