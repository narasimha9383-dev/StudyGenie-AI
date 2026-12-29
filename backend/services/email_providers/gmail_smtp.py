"""Gmail SMTP provider adapter using a Google Account + 16-char App Password.

Why this exists:
- Sending from a dedicated Google Account directly via smtp.gmail.com:465 (SSL)
  avoids Brevo's shared ``@*.brevosend.com`` sender rewrite.
- Gmail automatically shows that Google Account's profile picture as the
  circular sender logo inside recipients' inboxes for free.
- Never hardcode credentials; set ``GMAIL_SMTP_USER`` and
  ``GMAIL_SMTP_APP_PASSWORD`` in environment variables.
"""

from __future__ import annotations

import os
import smtplib
import socket
import ssl
import time
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from typing import List

from .base import (
    EmailPayload,
    EmailProviderAdapter,
    ProviderSendResult,
    redact_secret,
    timed_send_result,
)

GMAIL_SMTP_HOST = "smtp.gmail.com"
GMAIL_SMTP_PORT = 465


def _get_gmail_creds() -> tuple[str, str]:
    user = os.getenv("GMAIL_SMTP_USER", "").strip()
    raw_pw = os.getenv("GMAIL_SMTP_APP_PASSWORD", "").strip()
    # Google displays 16-char App Passwords in 4-char groups with spaces; strip whitespace safely.
    app_password = "".join(raw_pw.split())
    return user, app_password


class GmailSMTPProvider(EmailProviderAdapter):
    key = "gmail_smtp"
    name = "Gmail SMTP"
    default_priority = 0
    default_daily_limit = 450
    setup_notes = (
        "Enable 2-Step Verification on your StudyGenie Google Account, set the StudyGenie AI logo "
        "as its profile photo, create an App Password, and set GMAIL_SMTP_USER and GMAIL_SMTP_APP_PASSWORD."
    )

    def env_var_names(self) -> List[str]:
        return ["GMAIL_SMTP_USER", "GMAIL_SMTP_APP_PASSWORD"]

    def missing_env_vars(self) -> List[str]:
        user, app_password = _get_gmail_creds()
        missing: List[str] = []
        if not user:
            missing.append("GMAIL_SMTP_USER")
        if not app_password:
            missing.append("GMAIL_SMTP_APP_PASSWORD")
        return missing

    def send(self, payload: EmailPayload, *, timeout: float) -> ProviderSendResult:
        start = time.monotonic()
        user, app_password = _get_gmail_creds()
        if not user or not app_password:
            return timed_send_result(
                start,
                ProviderSendResult(
                    ok=False,
                    provider=self.key,
                    error_category="unconfigured",
                    error_message="Gmail SMTP credentials are not configured.",
                ),
            )

        msg_id = make_msgid(domain=user.split("@")[-1] if "@" in user else "gmail.com")
        msg = EmailMessage()
        msg["Subject"] = payload.subject
        # Always send from the authenticated Google Account so Gmail preserves the profile avatar.
        msg["From"] = formataddr((payload.from_name or "StudyGenie AI", user))
        msg["To"] = formataddr((payload.to_name, payload.to_email)) if payload.to_name else payload.to_email
        if payload.reply_to:
            msg["Reply-To"] = payload.reply_to
        msg["Message-ID"] = msg_id
        msg.set_content(payload.text_body or "")
        if payload.html_body:
            msg.add_alternative(payload.html_body, subtype="html")

        sent_data = False
        smtp: smtplib.SMTP_SSL | None = None
        try:
            ctx = ssl.create_default_context()
            smtp = smtplib.SMTP_SSL(GMAIL_SMTP_HOST, GMAIL_SMTP_PORT, timeout=timeout, context=ctx)
            smtp.login(user, app_password)
            sent_data = True
            refused = smtp.send_message(msg, from_addr=user, to_addrs=[payload.to_email])
            if refused:
                return timed_send_result(
                    start,
                    ProviderSendResult(
                        ok=False,
                        provider=self.key,
                        error_category="permanent_recipient",
                        error_message=redact_secret("Recipient address was refused by Gmail SMTP.", (app_password,)),
                        permanent_recipient=True,
                    ),
                )
            return timed_send_result(
                start,
                ProviderSendResult(
                    ok=True,
                    provider=self.key,
                    status_code=250,
                    message_id=msg_id,
                ),
            )
        except smtplib.SMTPAuthenticationError as exc:
            return timed_send_result(
                start,
                ProviderSendResult(
                    ok=False,
                    provider=self.key,
                    status_code=getattr(exc, "smtp_code", 535),
                    error_category="auth_error",
                    error_message=redact_secret(
                        "Gmail SMTP authentication failed. Check GMAIL_SMTP_USER and 16-char GMAIL_SMTP_APP_PASSWORD.",
                        (app_password,),
                    ),
                ),
            )
        except smtplib.SMTPRecipientsRefused as exc:
            return timed_send_result(
                start,
                ProviderSendResult(
                    ok=False,
                    provider=self.key,
                    status_code=550,
                    error_category="permanent_recipient",
                    error_message=redact_secret(f"Recipient rejected: {exc}", (app_password,)),
                    permanent_recipient=True,
                ),
            )
        except smtplib.SMTPResponseException as exc:
            code = int(getattr(exc, "smtp_code", 0) or 0)
            raw_err = getattr(exc, "smtp_error", exc)
            err_text = raw_err.decode("utf-8", errors="replace") if isinstance(raw_err, bytes) else str(raw_err)
            lowered = err_text.lower()
            if code in (421, 450, 451, 452) or "daily user sending limit" in lowered or "quota" in lowered or "5.4.5" in lowered:
                category = "rate_limit"
            elif code in (550, 551, 553) and any(k in lowered for k in ("does not exist", "user unknown", "no such user", "invalid")):
                return timed_send_result(
                    start,
                    ProviderSendResult(
                        ok=False,
                        provider=self.key,
                        status_code=code,
                        error_category="permanent_recipient",
                        error_message=redact_secret(err_text, (app_password,)),
                        permanent_recipient=True,
                    ),
                )
            elif 500 <= code < 600:
                category = "provider_error"
            else:
                category = "transient"
            return timed_send_result(
                start,
                ProviderSendResult(
                    ok=False,
                    provider=self.key,
                    status_code=code or None,
                    error_category=category,
                    error_message=redact_secret(err_text, (app_password,)),
                ),
            )
        except (socket.timeout, TimeoutError, smtplib.SMTPServerDisconnected, ConnectionResetError, BrokenPipeError) as exc:
            if sent_data:
                return timed_send_result(
                    start,
                    ProviderSendResult(
                        ok=False,
                        provider=self.key,
                        error_category="timeout_uncertain",
                        error_message=redact_secret(f"Gmail SMTP timed out after send: {exc}", (app_password,)),
                        uncertain=True,
                    ),
                )
            return timed_send_result(
                start,
                ProviderSendResult(
                    ok=False,
                    provider=self.key,
                    error_category="connect_error",
                    error_message=redact_secret(f"Gmail SMTP connection failed: {exc}", (app_password,)),
                ),
            )
        except (socket.gaierror, ConnectionRefusedError, ssl.SSLError, OSError, smtplib.SMTPException) as exc:
            return timed_send_result(
                start,
                ProviderSendResult(
                    ok=False,
                    provider=self.key,
                    error_category="connect_error",
                    error_message=redact_secret(f"Gmail SMTP error: {exc}", (app_password,)),
                ),
            )
        finally:
            if smtp is not None:
                try:
                    smtp.quit()
                except Exception:
                    try:
                        smtp.close()
                    except Exception:
                        pass
