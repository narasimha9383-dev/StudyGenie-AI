"""Unit tests for Gmail SMTP (App Password) provider adapter and Brevo failover."""

from __future__ import annotations

import os
import smtplib
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-1234567890-abcdef")

import core.db as core_db  # noqa: E402
from services.email_providers import build_default_providers  # noqa: E402
from services.email_providers.base import EmailPayload, ProviderSendResult, redact_secret  # noqa: E402
from services.email_providers.gmail_smtp import GmailSMTPProvider  # noqa: E402
from services.email_service import EmailService  # noqa: E402
from tests.test_flask_backend import FakeDB  # noqa: E402


class GmailSMTPProviderTests(unittest.TestCase):
    def test_gmail_is_first_in_default_priority(self):
        providers = build_default_providers()
        self.assertEqual(providers[0].key, "gmail_smtp")
        self.assertEqual(providers[1].key, "brevo")

    def test_unconfigured_gmail_reports_missing_env_vars(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GMAIL_SMTP_USER", None)
            os.environ.pop("GMAIL_SMTP_APP_PASSWORD", None)
            adapter = GmailSMTPProvider()
            self.assertFalse(adapter.is_configured())
            self.assertEqual(adapter.missing_env_vars(), ["GMAIL_SMTP_USER", "GMAIL_SMTP_APP_PASSWORD"])

    def test_send_strips_app_password_spaces_and_uses_google_from(self):
        mock_smtp = MagicMock()
        mock_smtp.send_message.return_value = {}

        payload = EmailPayload(
            to_email="student@example.com",
            to_name="Student",
            subject="StudyGenie AI OTP",
            html_body="<p>123456</p>",
            text_body="123456",
            from_email="old@brevo.example",
            from_name="StudyGenie AI",
        )
        with patch.dict(
            os.environ,
            {
                "GMAIL_SMTP_USER": "studygenie.official@gmail.com",
                "GMAIL_SMTP_APP_PASSWORD": "abcd efgh ijkl mnop",
            },
        ), patch("services.email_providers.gmail_smtp.smtplib.SMTP_SSL", return_value=mock_smtp) as ssl_cls:
            result = GmailSMTPProvider().send(payload, timeout=15.0)

        self.assertTrue(result.ok)
        self.assertEqual(result.provider, "gmail_smtp")
        ssl_cls.assert_called_once()
        mock_smtp.login.assert_called_once_with("studygenie.official@gmail.com", "abcdefghijklmnop")
        sent_msg = mock_smtp.send_message.call_args.args[0]
        self.assertIn("studygenie.official@gmail.com", sent_msg["From"])
        self.assertIn("StudyGenie AI", sent_msg["From"])

    def test_redacts_gmail_app_password_both_spaced_and_compact(self):
        with patch.dict(os.environ, {"GMAIL_SMTP_APP_PASSWORD": "abcd efgh ijkl mnop"}):
            cleaned = redact_secret("Login failed for abcdefghijklmnop and abcd efgh ijkl mnop")
            self.assertNotIn("abcdefghijklmnop", cleaned)
            self.assertNotIn("abcd efgh ijkl mnop", cleaned)
            self.assertIn("[REDACTED]", cleaned)

    def test_failover_from_gmail_auth_error_to_brevo(self):
        db = FakeDB()
        gmail_adapter = GmailSMTPProvider()
        brevo_adapter = MagicMock()
        brevo_adapter.key = "brevo"
        brevo_adapter.name = "Brevo"
        brevo_adapter.default_priority = 1
        brevo_adapter.default_daily_limit = 300
        brevo_adapter.is_configured.return_value = True
        brevo_adapter.send.return_value = ProviderSendResult(ok=True, provider="brevo", status_code=201, message_id="b-1")

        service = EmailService(providers={"gmail_smtp": gmail_adapter, "brevo": brevo_adapter})
        with patch.object(core_db, "_db", db), patch(
            "services.email_service.get_db", return_value=db
        ), patch.dict(
            os.environ,
            {
                "GMAIL_SMTP_USER": "studygenie.official@gmail.com",
                "GMAIL_SMTP_APP_PASSWORD": "abcd efgh ijkl mnop",
            },
        ), patch(
            "services.email_providers.gmail_smtp.smtplib.SMTP_SSL",
            side_effect=smtplib.SMTPAuthenticationError(535, b"Bad credentials"),
        ):
            res = service.send_email(
                to_email="student@example.com",
                subject="Test",
                html_body="<p>Hi</p>",
                text_body="Hi",
                purpose="register",
            )

        self.assertTrue(res.ok)
        self.assertEqual(res.provider_used, "brevo")
        brevo_adapter.send.assert_called_once()


if __name__ == "__main__":
    unittest.main()
