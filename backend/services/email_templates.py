"""Branded, detailed, responsive HTML and plain-text email templates for StudyGenie AI."""

from __future__ import annotations

import html
import os
from datetime import datetime, timedelta, timezone
from typing import Tuple

_DEFAULT_APP_URL = "https://studygenie-ai-orpin.vercel.app"


def _get_app_url() -> str:
    raw = os.getenv("FRONTEND_URL", "").split(",")[0].strip().rstrip("/")
    if raw.startswith(("http://", "https://")) and "localhost" not in raw:
        return raw
    return raw or _DEFAULT_APP_URL


def _get_support_email() -> str:
    return (
        os.getenv("EMAIL_SUPPORT_ADDRESS", "")
        or os.getenv("EMAIL_FROM_ADDRESS", "")
        or os.getenv("SMTP_FROM", "")
    ).strip()


_PURPOSE_COPY = {
    "register": {
        "subject": "Verify your StudyGenie AI account — 6-digit code inside",
        "eyebrow": "Account Verification",
        "heading": "Welcome to StudyGenie AI",
        "purpose_label": "Activate your new StudyGenie AI account",
        "intro": (
            "Thanks for creating your StudyGenie AI account! Before we activate your private "
            "study workspace, please confirm that this email address belongs to you by entering "
            "the 6-digit verification code below."
        ),
        "next_title": "What you unlock right after verifying",
        "next_items": [
            ("Upload PDFs & Study Material", "Keep your textbooks, lecture slides, and notes indexed in your own private workspace."),
            ("Ask Your Grounded AI Tutor", "Get accurate answers backed directly by your uploaded documents—with clear mode disclosure."),
            ("Generate Notes, Quizzes & Flashcards", "Turn any chapter into structured notes, PDF exports, active-recall flashcards, and practice quizzes."),
        ],
        "cta_label": "Open StudyGenie AI",
        "cta_path": "/register",
        "security_extra": (
            "If you did not sign up for StudyGenie AI, no account has been activated and you can "
            "safely ignore this email."
        ),
    },
    "login": {
        "subject": "Your StudyGenie AI sign-in verification code",
        "eyebrow": "Two-Step Sign-In",
        "heading": "Confirm your sign-in attempt",
        "purpose_label": "Two-step login verification",
        "intro": (
            "Someone just entered the correct email and password for your StudyGenie AI account. "
            "To keep your study workspace protected, enter the one-time 6-digit code below to "
            "complete signing in."
        ),
        "next_title": "Security checklist for this sign-in",
        "next_items": [
            ("Only you should have this code", "Enter it directly inside the StudyGenie AI verification screen in your browser."),
            ("Didn't recognize this attempt?", "Someone may know your password—ignore this code and reset your password immediately."),
            ("Code works only once", "Once used or expired, this code is permanently invalidated."),
        ],
        "cta_label": "Go to Sign In",
        "cta_path": "/login",
        "security_extra": (
            "If you did not try to sign in, your account is still protected—no one can sign in "
            "without this code—but we recommend updating your password right away."
        ),
    },
    "reset_password": {
        "subject": "Reset your StudyGenie AI password — 6-digit code inside",
        "eyebrow": "Password Reset",
        "heading": "Verify your password reset request",
        "purpose_label": "Password reset verification",
        "intro": (
            "We received a request to reset the password for your StudyGenie AI account. "
            "Enter the 6-digit code below to verify your identity and choose a strong new password."
        ),
        "next_title": "Tips for a strong, secure password",
        "next_items": [
            ("Use at least 8–12+ characters", "Combine uppercase, lowercase, numbers, and symbols—avoid reusing old passwords."),
            ("Your current password stays active", "Nothing changes until you verify this code and submit your new password."),
            ("Automatic session protection", "After resetting, all previously signed-in sessions and old reset links are automatically invalidated."),
        ],
        "cta_label": "Continue Password Reset",
        "cta_path": "/forgot-password",
        "security_extra": (
            "If you did not request a password reset, no changes have been made to your account. "
            "You can safely ignore this email."
        ),
    },
}


def render_otp_email(
    *,
    purpose: str,
    user_name: str,
    otp_code: str,
    expiry_minutes: int = 5,
    recipient_email: str = "",
) -> Tuple[str, str, str]:
    """Return (subject, html_body, text_body) for a detailed branded OTP verification email."""
    copy = _PURPOSE_COPY.get(purpose, _PURPOSE_COPY["login"])
    plain_name = (user_name or "there").strip() or "there"
    safe_name = html.escape(plain_name)
    safe_otp = html.escape(str(otp_code).strip())
    spaced_otp = " ".join(list(str(otp_code).strip()))
    safe_email = html.escape(recipient_email.strip().lower()) if recipient_email else ""

    now_utc = datetime.now(timezone.utc)
    expires_utc = now_utc + timedelta(minutes=max(1, int(expiry_minutes)))
    requested_str = now_utc.strftime("%b %d, %Y · %H:%M UTC")
    expires_str = expires_utc.strftime("%H:%M UTC")
    year = now_utc.year

    app_url = _get_app_url()
    cta_url = f"{app_url}{copy['cta_path']}"
    support_email = _get_support_email()
    logo_url = f"{app_url}/email-logo.png"

    subject = copy["subject"]

    # --- Plain-text fallback ---
    detail_lines = []
    if recipient_email:
        detail_lines.append(f"Account:        {recipient_email.strip().lower()}")
    detail_lines.extend(
        [
            f"Purpose:        {copy['purpose_label']}",
            f"Requested at:   {requested_str}",
            f"Valid until:    {expires_str} ({expiry_minutes} minutes)",
        ]
    )
    next_text_lines = "\n".join(
        f"  {idx}. {title}: {desc}"
        for idx, (title, desc) in enumerate(copy["next_items"], start=1)
    )
    support_text = f"Need help? Contact us at {support_email}\n" if support_email else ""

    text_body = (
        f"StudyGenie AI — {copy['eyebrow']}\n"
        f"{'=' * 48}\n\n"
        f"Hi {plain_name},\n\n"
        f"{copy['intro']}\n\n"
        f"Your verification code: {otp_code}\n"
        f"(Expires in {expiry_minutes} minutes · Single use only)\n\n"
        f"Verification Details\n"
        f"--------------------\n"
        + "\n".join(detail_lines)
        + f"\n\n{copy['next_title']}\n"
        f"{'-' * len(copy['next_title'])}\n"
        f"{next_text_lines}\n\n"
        f"Security Notice\n"
        f"---------------\n"
        f"Never share this verification code with anyone. StudyGenie AI will never ask for your\n"
        f"code over chat, phone, social media, or email. Always verify that the website URL is:\n"
        f"{app_url}\n\n"
        f"{copy['security_extra']}\n\n"
        f"Open StudyGenie AI: {cta_url}\n\n"
        f"{support_text}"
        f"This is an automated security email from StudyGenie AI.\n"
        f"© {year} StudyGenie AI · Your RAG-first AI Study Companion"
    )

    # --- HTML body rows ---
    account_row_html = (
        f"""<tr>
              <td style="padding:7px 0;font-size:13px;color:#71717a;width:120px;vertical-align:top;">Account</td>
              <td style="padding:7px 0;font-size:13px;color:#e4e4e7;font-weight:500;">{safe_email}</td>
            </tr>"""
        if safe_email
        else ""
    )

    next_items_html = "".join(
        f"""<tr>
              <td style="padding:10px 0;vertical-align:top;width:30px;">
                <span style="display:inline-block;width:22px;height:22px;line-height:22px;text-align:center;border-radius:6px;background-color:#132016;border:1px solid #2b4c30;color:#65ff45;font-size:11px;font-weight:700;">{idx}</span>
              </td>
              <td style="padding:8px 0 10px 8px;vertical-align:top;">
                <div style="font-size:13px;font-weight:600;color:#ffffff;margin-bottom:2px;">{html.escape(title)}</div>
                <div style="font-size:12.5px;line-height:1.5;color:#a1a1aa;">{html.escape(desc)}</div>
              </td>
            </tr>"""
        for idx, (title, desc) in enumerate(copy["next_items"], start=1)
    )

    support_html = (
        f'Need help? <a href="mailto:{html.escape(support_email)}" style="color:#65ff45;text-decoration:none;">{html.escape(support_email)}</a> &nbsp;·&nbsp; '
        if support_email
        else ""
    )

    html_body = f"""<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>{html.escape(subject)}</title>
  </head>
  <body style="margin:0;padding:0;background-color:#080a0b;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#e4e4e7;-webkit-font-smoothing:antialiased;">
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#080a0b;padding:32px 12px;">
      <tr>
        <td align="center">
          <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:600px;background-color:#0d1010;border:1px solid #1f2b22;border-radius:20px;overflow:hidden;">
            <!-- Header -->
            <tr>
              <td style="padding:26px 32px 22px;background-color:#0a0e0c;border-bottom:1px solid #1c2820;">
                <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0">
                  <tr>
                    <td style="vertical-align:middle;width:46px;">
                      <img src="{html.escape(logo_url)}" alt="StudyGenie AI" width="42" height="42" style="display:block;border:0;border-radius:50%;outline:none;text-decoration:none;" />
                    </td>
                    <td style="vertical-align:middle;padding-left:10px;">
                      <div style="font-size:20px;font-weight:700;letter-spacing:-0.02em;color:#ffffff;line-height:1.1;">StudyGenie <span style="color:#65ff45;">AI</span></div>
                      <div style="font-size:11.5px;color:#71717a;margin-top:2px;">Your RAG-first AI Study Companion</div>
                    </td>
                    <td align="right" style="vertical-align:middle;">
                      <span style="display:inline-block;padding:5px 10px;border-radius:999px;background-color:#112014;border:1px solid #2b5431;font-size:10px;font-weight:700;letter-spacing:0.14em;text-transform:uppercase;color:#65ff45;">{html.escape(copy['eyebrow'])}</span>
                    </td>
                  </tr>
                </table>
              </td>
            </tr>

            <!-- Main Content -->
            <tr>
              <td style="padding:32px;">
                <h1 style="margin:0 0 12px;font-size:24px;line-height:1.25;font-weight:700;color:#ffffff;">{html.escape(copy['heading'])}</h1>
                <p style="margin:0 0 12px;font-size:15px;line-height:1.6;color:#e4e4e7;">Hi <strong>{safe_name}</strong>,</p>
                <p style="margin:0 0 26px;font-size:14.5px;line-height:1.65;color:#a1a1aa;">{html.escape(copy['intro'])}</p>

                <!-- OTP Box -->
                <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin:0 0 24px;">
                  <tr>
                    <td align="center" style="background-color:#101913;border:1.5px solid #39ff14;border-radius:16px;padding:24px 16px;">
                      <div style="font-size:11px;font-weight:700;letter-spacing:0.18em;text-transform:uppercase;color:#65ff45;margin-bottom:10px;">One-Time Verification Code</div>
                      <div style="font-family:'SFMono-Regular',Consolas,'Liberation Mono',Menlo,monospace;font-size:38px;line-height:1.15;font-weight:800;letter-spacing:0.2em;color:#ffffff;" aria-label="Verification code {safe_otp}">{html.escape(spaced_otp)}</div>
                      <div style="margin-top:12px;font-size:12px;color:#a1a1aa;">
                        Expires in <strong style="color:#65ff45;">{expiry_minutes} minutes</strong> &nbsp;·&nbsp; Single use only &nbsp;·&nbsp; Max 5 attempts
                      </div>
                    </td>
                  </tr>
                </table>

                <!-- Request Details Card -->
                <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin:0 0 24px;background-color:#121616;border:1px solid #222926;border-radius:12px;">
                  <tr>
                    <td style="padding:14px 18px;">
                      <div style="font-size:11px;font-weight:700;letter-spacing:0.12em;text-transform:uppercase;color:#71717a;margin-bottom:6px;">Verification Details</div>
                      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0">
                        {account_row_html}
                        <tr>
                          <td style="padding:7px 0;font-size:13px;color:#71717a;width:120px;vertical-align:top;">Purpose</td>
                          <td style="padding:7px 0;font-size:13px;color:#e4e4e7;">{html.escape(copy['purpose_label'])}</td>
                        </tr>
                        <tr>
                          <td style="padding:7px 0;font-size:13px;color:#71717a;vertical-align:top;">Requested at</td>
                          <td style="padding:7px 0;font-size:13px;color:#e4e4e7;">{html.escape(requested_str)}</td>
                        </tr>
                        <tr>
                          <td style="padding:7px 0 2px;font-size:13px;color:#71717a;vertical-align:top;">Valid until</td>
                          <td style="padding:7px 0 2px;font-size:13px;color:#65ff45;font-weight:600;">{html.escape(expires_str)} ({expiry_minutes} min)</td>
                        </tr>
                      </table>
                    </td>
                  </tr>
                </table>

                <!-- Next Steps / Feature Highlights -->
                <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin:0 0 24px;background-color:#0b100d;border:1px solid #1e2820;border-radius:12px;">
                  <tr>
                    <td style="padding:16px 18px 10px;">
                      <div style="font-size:12px;font-weight:700;letter-spacing:0.08em;text-transform:uppercase;color:#65ff45;margin-bottom:8px;">{html.escape(copy['next_title'])}</div>
                      <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0">
                        {next_items_html}
                      </table>
                    </td>
                  </tr>
                </table>

                <!-- CTA Button -->
                <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin:0 0 24px;">
                  <tr>
                    <td align="center">
                      <a href="{html.escape(cta_url)}" style="display:inline-block;padding:13px 28px;border-radius:12px;background-color:#39ff14;color:#071006;font-size:14px;font-weight:700;text-decoration:none;">{html.escape(copy['cta_label'])} &rarr;</a>
                    </td>
                  </tr>
                </table>

                <!-- Security Warning -->
                <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin:0 0 16px;">
                  <tr>
                    <td style="background-color:#1c1213;border:1px solid #4c2326;border-radius:12px;padding:14px 16px;">
                      <div style="font-size:12px;font-weight:700;color:#fca5a5;margin-bottom:4px;">&#9888;&#65039; Security Warning</div>
                      <p style="margin:0;font-size:12.5px;line-height:1.55;color:#fecaca;">
                        Never share this code with anyone. StudyGenie AI will <strong>never</strong> ask for your OTP by chat, phone, WhatsApp, or support message. Before entering this code, confirm your browser address bar shows <strong style="color:#ffffff;">{html.escape(app_url)}</strong>.
                      </p>
                    </td>
                  </tr>
                </table>

                <p style="margin:0;font-size:12.5px;line-height:1.6;color:#71717a;">{html.escape(copy['security_extra'])}</p>
              </td>
            </tr>

            <!-- Footer -->
            <tr>
              <td style="padding:20px 32px 24px;background-color:#090b0c;border-top:1px solid #1b221e;text-align:center;">
                <p style="margin:0 0 6px;font-size:12px;color:#a1a1aa;">
                  {support_html}<a href="{html.escape(app_url)}" style="color:#65ff45;text-decoration:none;">Visit StudyGenie AI</a>
                </p>
                <p style="margin:0 0 4px;font-size:11px;color:#71717a;">This is an automated security email sent to protect your StudyGenie AI account.</p>
                <p style="margin:0;font-size:11px;color:#52525b;">&copy; {year} StudyGenie AI &middot; Built for students &middot; Learn smarter</p>
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>"""

    return subject, html_body, text_body


def render_test_email(*, provider_label: str, requested_by: str) -> Tuple[str, str, str]:
    """Return (subject, html_body, text_body) for an admin delivery test email."""
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    safe_provider = html.escape(provider_label)
    safe_requester = html.escape(requested_by or "Administrator")
    subject = f"StudyGenie AI — Email Delivery Test ({provider_label})"
    text_body = (
        f"StudyGenie AI Email Delivery Test\n\n"
        f"Requested by: {requested_by or 'Administrator'}\n"
        f"Mode / Provider: {provider_label}\n"
        f"Timestamp: {timestamp}\n\n"
        f"If you received this message, outbound email delivery is working."
    )
    app_url = _get_app_url()
    logo_url = f"{app_url}/email-logo.png"
    html_body = f"""<!DOCTYPE html>
<html lang="en">
  <head><meta charset="UTF-8" /><title>{html.escape(subject)}</title></head>
  <body style="margin:0;padding:24px;background-color:#080a0b;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#e4e4e7;">
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:520px;margin:0 auto;background-color:#0d1010;border:1px solid #1f2922;border-radius:16px;padding:28px;">
      <tr><td>
        <table role="presentation" cellspacing="0" cellpadding="0" border="0">
          <tr>
            <td style="vertical-align:middle;padding-right:10px;">
              <img src="{html.escape(logo_url)}" alt="StudyGenie AI" width="36" height="36" style="display:block;border:0;border-radius:50%;outline:none;text-decoration:none;" />
            </td>
            <td style="vertical-align:middle;font-size:18px;font-weight:700;color:#ffffff;">StudyGenie <span style="color:#65ff45;">AI</span></td>
          </tr>
        </table>
        <h2 style="margin:16px 0 10px;font-size:20px;color:#ffffff;">Email Delivery Test Successful</h2>
        <p style="margin:0 0 8px;font-size:14px;color:#a1a1aa;">Requested by: <strong style="color:#e4e4e7;">{safe_requester}</strong></p>
        <p style="margin:0 0 8px;font-size:14px;color:#a1a1aa;">Mode / Provider: <strong style="color:#65ff45;">{safe_provider}</strong></p>
        <p style="margin:0;font-size:13px;color:#71717a;">Sent at {timestamp}</p>
      </td></tr>
    </table>
  </body>
</html>"""
    return subject, html_body, text_body
