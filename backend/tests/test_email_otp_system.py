"""Comprehensive automated tests for the 6-provider Email OTP & failover system.

Covers all 10 required scenarios plus adapter contract tests, secret redaction,
permanent recipient short-circuiting, HTTP-only cookies, password reset token
invalidation, and admin monitoring/configuration endpoints.
"""

from __future__ import annotations

import os
import re
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import core.db as core_db  # noqa: E402
from app import create_app  # noqa: E402
from core.db import utc_now  # noqa: E402
from services.email_providers import (  # noqa: E402
    BrevoProvider,
    EmailPayload,
    EmailProviderAdapter,
    MailgunProvider,
    MailjetProvider,
    MailtrapProvider,
    ProviderSendResult,
    ResendProvider,
    SendPulseProvider,
)
from services.email_providers.base import redact_secret  # noqa: E402
from services.email_service import (  # noqa: E402
    EmailService,
    set_email_service_for_testing,
)
from tests.test_flask_backend import FakeDB  # noqa: E402


class _MockProvider(EmailProviderAdapter):
    def __init__(
        self,
        key: str,
        name: str,
        priority: int,
        outcome: ProviderSendResult | None = None,
        configured: bool = True,
    ) -> None:
        self.key = key
        self.name = name
        self.default_priority = priority
        self.default_daily_limit = 100
        self._outcome = outcome or ProviderSendResult(ok=True, provider=key, status_code=200, message_id=f"msg-{key}")
        self._configured = configured
        self.calls: list[EmailPayload] = []

    def missing_env_vars(self) -> list[str]:
        return [] if self._configured else [f"{self.key.upper()}_API_KEY"]

    def send(self, payload: EmailPayload, *, timeout: float) -> ProviderSendResult:
        self.calls.append(payload)
        return self._outcome


def _extract_otp(payload: EmailPayload) -> str:
    match = re.search(r"Your verification code:\s*(\d{6})", payload.text_body)
    assert match, f"OTP not found in email body: {payload.text_body}"
    return match.group(1)


class EmailOtpSystemTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env_patch = patch.dict(
            os.environ,
            {
                "JWT_SECRET": "test-jwt-secret-key-for-otp-system-1234567890",
                "SESSION_SECRET": "test-session-secret-key-for-otp-system-1234567890",
                "OTP_HASH_SECRET": "test-otp-hash-secret-key-for-otp-system-1234567890",
                "OTP_EXPIRY_SECONDS": "300",
                "OTP_MAX_ATTEMPTS": "5",
                "OTP_RESEND_COOLDOWN_SECONDS": "60",
                "OTP_IP_LIMIT_PER_WINDOW": "20",
                "OTP_EMAIL_LIMIT_PER_WINDOW": "10",
                "ADMIN_EMAILS": "admin@studygenie.test",
                "BREVO_API_KEY": "brevo-secret-test-value-999",
                "SENDPULSE_CLIENT_ID": "sp-id-123456",
                "SENDPULSE_CLIENT_SECRET": "sp-secret-123456",
                "MAILJET_API_KEY": "mj-key-123456",
                "MAILJET_SECRET_KEY": "mj-secret-123456",
                "RESEND_API_KEY": "re_secret_test_value_999",
                "MAILTRAP_API_TOKEN": "mt-secret-123456",
                "MAILGUN_API_KEY": "mg-secret-123456",
                "MAILGUN_DOMAIN": "mg.studygenie.test",
                "SESSION_COOKIE_SECURE": "false",
            },
            clear=False,
        )
        self.env_patch.start()

        self.prev_db = core_db._db
        self.fake_db = FakeDB()
        core_db._db = self.fake_db

        self.providers = {
            "brevo": _MockProvider("brevo", "Brevo", 1),
            "sendpulse": _MockProvider("sendpulse", "SendPulse", 2),
            "mailjet": _MockProvider("mailjet", "Mailjet", 3),
            "resend": _MockProvider("resend", "Resend", 4),
            "mailtrap": _MockProvider("mailtrap", "Mailtrap", 5),
            "mailgun": _MockProvider("mailgun", "Mailgun", 6),
        }
        self.email_service = EmailService(providers=self.providers)
        set_email_service_for_testing(self.email_service)

        self.app = create_app(testing=True)
        self.client = self.app.test_client()

    def tearDown(self) -> None:
        set_email_service_for_testing(None)
        core_db._db = self.prev_db
        self.env_patch.stop()

    def _register_and_verify(self, email: str = "user@example.com", password: str = "Password123!") -> tuple[dict, str]:
        reg = self.client.post(
            "/api/auth/register",
            json={"name": "Aarav", "email": email, "password": password},
        )
        self.assertEqual(reg.status_code, 201, reg.get_data(as_text=True))
        self.assertTrue(reg.get_json()["requiresOtp"])
        self.assertNotIn("token", reg.get_json())
        otp = _extract_otp(self.providers["brevo"].calls[-1])

        verify = self.client.post(
            "/api/auth/verify-registration-otp",
            json={"email": email, "otp": otp},
        )
        self.assertEqual(verify.status_code, 200, verify.get_data(as_text=True))
        # Ensure HTTP-only session cookie is set
        set_cookie = verify.headers.get("Set-Cookie", "")
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("studygenie_session=", set_cookie)
        data = verify.get_json()
        return data["user"], data["token"]

    # Scenario 1: Brevo works normally (no backup providers called)
    def test_01_brevo_primary_success_no_parallel_sends(self) -> None:
        res = self.email_service.send_otp_email(
            to_email="student@example.com",
            user_name="Narasimha",
            otp_code="123456",
            purpose="register",
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.provider_used, "brevo")
        self.assertEqual(len(self.providers["brevo"].calls), 1)
        for backup in ("sendpulse", "mailjet", "resend", "mailtrap", "mailgun"):
            self.assertEqual(len(self.providers[backup].calls), 0)
        # Ensure OTP is never stored in delivery logs
        logs = list(self.fake_db.emaillogs.find({}))
        self.assertEqual(len(logs), 1)
        self.assertNotIn("123456", str(logs[0]))

    # Scenario 2: Brevo fails and SendPulse works
    def test_02_brevo_fails_sendpulse_succeeds(self) -> None:
        self.providers["brevo"]._outcome = ProviderSendResult(
            ok=False, provider="brevo", status_code=503, error_category="transient", error_message="Service unavailable"
        )
        res = self.email_service.send_otp_email(
            to_email="student@example.com", user_name="Priya", otp_code="654321", purpose="login"
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.provider_used, "sendpulse")
        self.assertEqual(len(self.providers["brevo"].calls), 1)
        self.assertEqual(len(self.providers["sendpulse"].calls), 1)
        self.assertEqual(len(self.providers["mailjet"].calls), 0)

    # Scenario 3: First three providers fail and Resend works
    def test_03_first_three_fail_resend_succeeds(self) -> None:
        self.providers["brevo"]._outcome = ProviderSendResult(
            ok=False, provider="brevo", status_code=429, error_category="rate_limit", error_message="Rate limit hit"
        )
        self.providers["sendpulse"]._outcome = ProviderSendResult(
            ok=False, provider="sendpulse", status_code=401, error_category="auth_error", error_message="Bad token"
        )
        self.providers["mailjet"]._outcome = ProviderSendResult(
            ok=False, provider="mailjet", status_code=500, error_category="transient", error_message="Upstream error"
        )
        res = self.email_service.send_otp_email(
            to_email="student@example.com", user_name="Diya", otp_code="111222", purpose="reset_password"
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.provider_used, "resend")
        self.assertEqual(len(self.providers["brevo"].calls), 1)
        self.assertEqual(len(self.providers["sendpulse"].calls), 1)
        self.assertEqual(len(self.providers["mailjet"].calls), 1)
        self.assertEqual(len(self.providers["resend"].calls), 1)
        self.assertEqual(len(self.providers["mailtrap"].calls), 0)
        self.assertEqual(len(self.providers["mailgun"].calls), 0)

        # Verify rate limit counter recorded on Brevo
        brevo_doc = self.fake_db.emailproviders.find_one({"key": "brevo"})
        self.assertEqual(brevo_doc["rateLimitErrors"], 1)

    # Scenario 4: All six providers fail
    def test_04_all_six_providers_fail(self) -> None:
        for key, provider in self.providers.items():
            provider._outcome = ProviderSendResult(
                ok=False,
                provider=key,
                status_code=503,
                error_category="transient",
                error_message=f"{key} down with brevo-secret-test-value-999",
            )
        reg = self.client.post(
            "/api/auth/register",
            json={"name": "Rohan", "email": "rohan@example.com", "password": "Password123!"},
        )
        self.assertEqual(reg.status_code, 503)
        body_text = reg.get_data(as_text=True)
        self.assertNotIn("brevo-secret-test-value-999", body_text)
        for p in self.providers.values():
            self.assertEqual(len(p.calls), 1)

    # Scenario 5: OTP expires after 5 minutes
    def test_05_otp_expires(self) -> None:
        self.client.post(
            "/api/auth/register",
            json={"name": "Ananya", "email": "ananya@example.com", "password": "Password123!"},
        )
        otp = _extract_otp(self.providers["brevo"].calls[-1])
        # Expire the challenge manually
        self.fake_db.otpchallenges.update_one(
            {"email": "ananya@example.com", "purpose": "register"},
            {"$set": {"expiresAt": utc_now() - timedelta(seconds=1)}},
        )
        resp = self.client.post(
            "/api/auth/verify-registration-otp",
            json={"email": "ananya@example.com", "otp": otp},
        )
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.get_json()["code"], "otp_expired")

    # Scenario 6: Incorrect OTP entered five times locks challenge
    def test_06_five_wrong_otp_attempts_locks_challenge(self) -> None:
        self.client.post(
            "/api/auth/register",
            json={"name": "Vikram", "email": "vikram@example.com", "password": "Password123!"},
        )
        real_otp = _extract_otp(self.providers["brevo"].calls[-1])
        wrong_otp = "000000" if real_otp != "000000" else "999999"

        for i in range(4):
            resp = self.client.post(
                "/api/auth/verify-registration-otp",
                json={"email": "vikram@example.com", "otp": wrong_otp},
            )
            self.assertEqual(resp.status_code, 400)
            self.assertIn(f"{4 - i} attempt", resp.get_json()["message"])

        fifth = self.client.post(
            "/api/auth/verify-registration-otp",
            json={"email": "vikram@example.com", "otp": wrong_otp},
        )
        self.assertEqual(fifth.status_code, 429)
        self.assertEqual(fifth.get_json()["code"], "otp_locked")

        # Even the real OTP is now rejected
        after_lock = self.client.post(
            "/api/auth/verify-registration-otp",
            json={"email": "vikram@example.com", "otp": real_otp},
        )
        self.assertEqual(after_lock.status_code, 400)

    # Scenario 7: OTP resend cooldown (60 seconds)
    def test_07_otp_resend_cooldown(self) -> None:
        self.client.post(
            "/api/auth/register",
            json={"name": "Meera", "email": "meera@example.com", "password": "Password123!"},
        )
        too_soon = self.client.post(
            "/api/auth/resend-otp",
            json={"email": "meera@example.com", "purpose": "register"},
        )
        self.assertEqual(too_soon.status_code, 429)
        self.assertEqual(too_soon.get_json()["code"], "resend_cooldown")

        # Advance createdAt past 60s cooldown -> resend succeeds & old OTP invalidated
        first_otp = _extract_otp(self.providers["brevo"].calls[-1])
        self.fake_db.otpchallenges.update_one(
            {"email": "meera@example.com", "purpose": "register"},
            {"$set": {"createdAt": utc_now() - timedelta(seconds=61)}},
        )
        ok_resend = self.client.post(
            "/api/auth/resend-otp",
            json={"email": "meera@example.com", "purpose": "register"},
        )
        self.assertEqual(ok_resend.status_code, 200)
        self.assertEqual(len(self.providers["brevo"].calls), 2)

        # Previous OTP is invalidated
        old_try = self.client.post(
            "/api/auth/verify-registration-otp",
            json={"email": "meera@example.com", "otp": first_otp},
        )
        if first_otp != _extract_otp(self.providers["brevo"].calls[-1]):
            self.assertEqual(old_try.status_code, 400)

    # Scenario 8: Duplicate request protection via idempotency key
    def test_08_duplicate_request_idempotency(self) -> None:
        headers = {"Idempotency-Key": "req-dup-001"}
        r1 = self.client.post(
            "/api/auth/register",
            headers=headers,
            json={"name": "Karan", "email": "karan@example.com", "password": "Password123!"},
        )
        r2 = self.client.post(
            "/api/auth/register",
            headers=headers,
            json={"name": "Karan", "email": "karan@example.com", "password": "Password123!"},
        )
        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.get_json()["duplicateRequest"])
        self.assertEqual(len(self.providers["brevo"].calls), 1)

    # Scenario 9: Provider timeout with uncertain delivery stops failover
    def test_09_uncertain_timeout_prevents_duplicate_delivery(self) -> None:
        self.providers["brevo"]._outcome = ProviderSendResult(
            ok=False,
            provider="brevo",
            status_code=None,
            error_category="timeout_uncertain",
            error_message="Request timed out after send",
            uncertain=True,
        )
        resp = self.client.post(
            "/api/auth/register",
            json={"name": "Sneha", "email": "sneha@example.com", "password": "Password123!"},
        )
        self.assertEqual(resp.status_code, 504)
        self.assertEqual(resp.get_json()["code"], "email_delivery_uncertain")
        self.assertEqual(len(self.providers["brevo"].calls), 1)
        # MUST NOT call any backup provider when delivery is uncertain
        for backup in ("sendpulse", "mailjet", "resend", "mailtrap", "mailgun"):
            self.assertEqual(len(self.providers[backup].calls), 0)

    # Scenario 10: Successful login after OTP verification + password reset invalidates old session
    def test_10_successful_login_after_otp_and_password_reset_flow(self) -> None:
        user, reg_token = self._register_and_verify("login@example.com", "Password123!")
        self.assertEqual(user["email"], "login@example.com")
        self.assertTrue(user["emailVerified"])

        # Step 1: login returns requiresOtp (no session yet)
        login_resp = self.client.post(
            "/api/auth/login",
            json={"email": "login@example.com", "password": "Password123!"},
        )
        self.assertEqual(login_resp.status_code, 200)
        self.assertTrue(login_resp.get_json()["requiresOtp"])
        self.assertNotIn("token", login_resp.get_json())
        login_otp = _extract_otp(self.providers["brevo"].calls[-1])

        # Step 2: verify login OTP -> session created
        verify_login = self.client.post(
            "/api/auth/verify-login-otp",
            json={"email": "login@example.com", "otp": login_otp},
        )
        self.assertEqual(verify_login.status_code, 200)
        self.assertIn("HttpOnly", verify_login.headers.get("Set-Cookie", ""))

        # One-time use check: reusing the same OTP fails
        reuse = self.client.post(
            "/api/auth/verify-login-otp",
            json={"email": "login@example.com", "otp": login_otp},
        )
        self.assertEqual(reuse.status_code, 400)
        self.assertEqual(reuse.get_json()["code"], "otp_used")

        # Cookie-authenticated /api/auth/me works
        me = self.client.get("/api/auth/me")
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.get_json()["user"]["email"], "login@example.com")

        # Forgot password -> verify OTP -> reset password -> old session invalidated
        fp = self.client.post("/api/auth/forgot-password", json={"email": "login@example.com"})
        self.assertEqual(fp.status_code, 200)
        reset_otp = _extract_otp(self.providers["brevo"].calls[-1])

        vp = self.client.post("/api/auth/verify-reset-otp", json={"email": "login@example.com", "otp": reset_otp})
        self.assertEqual(vp.status_code, 200)
        reset_token = vp.get_json()["resetToken"]

        rp = self.client.post(
            "/api/auth/reset-password",
            json={"resetToken": reset_token, "password": "NewPassword456!"},
        )
        self.assertEqual(rp.status_code, 200)

        # Previous Bearer token is invalidated by tokenVersion bump
        old_me = self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {reg_token}"})
        self.assertEqual(old_me.status_code, 401)

    # Extra security test: Permanent recipient error does NOT fail over to backups
    def test_permanent_recipient_error_stops_failover(self) -> None:
        self.providers["brevo"]._outcome = ProviderSendResult(
            ok=False,
            provider="brevo",
            status_code=400,
            error_category="permanent_recipient",
            error_message="Invalid recipient email address",
            permanent_recipient=True,
        )
        res = self.email_service.send_otp_email(
            to_email="bounce@example.com", user_name="Test", otp_code="222333", purpose="register"
        )
        self.assertFalse(res.ok)
        self.assertTrue(res.permanent_recipient)
        self.assertEqual(len(self.providers["brevo"].calls), 1)
        for backup in ("sendpulse", "mailjet", "resend", "mailtrap", "mailgun"):
            self.assertEqual(len(self.providers[backup].calls), 0)

    # Extra security test: Admin dashboard RBAC, reorder, toggle, test email, no secret leak
    def test_admin_email_dashboard_and_rbac(self) -> None:
        _, user_token = self._register_and_verify("normal@example.com")
        denied = self.client.get(
            "/api/admin/email/providers",
            headers={"Authorization": f"Bearer {user_token}"},
        )
        self.assertEqual(denied.status_code, 403)

        _, admin_token = self._register_and_verify("admin@studygenie.test")
        admin_headers = {"Authorization": f"Bearer {admin_token}"}

        providers_resp = self.client.get("/api/admin/email/providers", headers=admin_headers)
        self.assertEqual(providers_resp.status_code, 200)
        raw_text = providers_resp.get_data(as_text=True)
        # Never leak API keys/secrets
        self.assertNotIn("brevo-secret-test-value-999", raw_text)
        self.assertNotIn("re_secret_test_value_999", raw_text)
        self.assertEqual(len(providers_resp.get_json()["providers"]), 6)

        # Disable Brevo -> active provider automatically shifts to SendPulse
        toggle = self.client.patch(
            "/api/admin/email/providers/brevo",
            headers=admin_headers,
            json={"enabled": False},
        )
        self.assertEqual(toggle.status_code, 200)
        self.assertEqual(toggle.get_json()["currentProvider"], "sendpulse")

        # Reorder Resend to #1
        reorder = self.client.post(
            "/api/admin/email/providers/reorder",
            headers=admin_headers,
            json={"order": ["resend", "brevo", "sendpulse", "mailjet", "mailtrap", "mailgun"]},
        )
        self.assertEqual(reorder.status_code, 200)
        self.assertEqual(reorder.get_json()["currentProvider"], "resend")

        # Send test email through failover -> uses Resend
        test_mail = self.client.post(
            "/api/admin/email/test",
            headers=admin_headers,
            json={"toEmail": "admin@studygenie.test"},
        )
        self.assertEqual(test_mail.status_code, 200)
        self.assertEqual(test_mail.get_json()["providerUsed"], "resend")

        # Delivery logs and daily usage endpoints work
        logs = self.client.get("/api/admin/email/logs", headers=admin_headers)
        self.assertEqual(logs.status_code, 200)
        self.assertGreaterEqual(len(logs.get_json()["logs"]), 1)

        usage = self.client.get("/api/admin/email/usage?days=7", headers=admin_headers)
        self.assertEqual(usage.status_code, 200)
        self.assertEqual(len(usage.get_json()["rows"]), 7)

    # Extra contract test: All 6 real provider adapters verify documented payloads via mocked https_request
    def test_all_six_real_provider_adapters_contract(self) -> None:
        payload = EmailPayload(
            to_email="recipient@example.com",
            to_name="Student",
            subject="Verify",
            html_body="<p>123456</p>",
            text_body="123456",
            from_email="no-reply@studygenie.test",
            from_name="StudyGenie AI",
            tags=("otp-register",),
        )

        # Brevo
        with patch("services.email_providers.brevo.https_request", return_value=(201, '{"messageId":"b1"}', "", False)) as mock_req:
            res = BrevoProvider().send(payload, timeout=5)
            self.assertTrue(res.ok)
            self.assertEqual(mock_req.call_args.kwargs["url"], "https://api.brevo.com/v3/smtp/email")

        # SendPulse (OAuth token + SMTP send)
        with patch(
            "services.email_providers.sendpulse.https_request",
            side_effect=[
                (200, '{"access_token":"sp-tok-123","expires_in":3600}', "", False),
                (200, '{"result":true,"id":"sp1"}', "", False),
            ],
        ) as mock_req:
            res = SendPulseProvider().send(payload, timeout=5)
            self.assertTrue(res.ok)
            self.assertEqual(mock_req.call_count, 2)

        # Mailjet
        with patch(
            "services.email_providers.mailjet.https_request",
            return_value=(200, '{"Messages":[{"Status":"success","To":[{"MessageID":42}]}]}', "", False),
        ) as mock_req:
            res = MailjetProvider().send(payload, timeout=5)
            self.assertTrue(res.ok)
            self.assertEqual(res.message_id, "42")

        # Resend
        with patch("services.email_providers.resend.https_request", return_value=(200, '{"id":"re1"}', "", False)):
            res = ResendProvider().send(payload, timeout=5)
            self.assertTrue(res.ok)
            self.assertEqual(res.message_id, "re1")

        # Mailtrap
        with patch("services.email_providers.mailtrap.https_request", return_value=(200, '{"success":true,"message_ids":["mt1"]}', "", False)):
            res = MailtrapProvider().send(payload, timeout=5)
            self.assertTrue(res.ok)
            self.assertEqual(res.message_id, "mt1")

        # Mailgun
        with patch("services.email_providers.mailgun.https_request", return_value=(200, '{"id":"<mg1>"}', "", False)) as mock_req:
            res = MailgunProvider().send(payload, timeout=5)
            self.assertTrue(res.ok)
            self.assertIn("mg.studygenie.test/messages", mock_req.call_args.kwargs["url"])

        # Secret redaction helper check
        self.assertNotIn("brevo-secret-test-value-999", redact_secret("Error with brevo-secret-test-value-999 inside"))


if __name__ == "__main__":
    unittest.main()
