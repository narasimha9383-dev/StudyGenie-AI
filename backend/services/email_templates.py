"""Branded responsive HTML and plain-text email templates for StudyGenie AI."""

from __future__ import annotations

import html
from datetime import datetime, timezone
from typing import Tuple

_PURPOSE_COPY = {
    "register": {
        "subject": "Verify your StudyGenie AI account",
        "eyebrow": "Account Verification",
        "heading": "Welcome to StudyGenie AI",
        "intro": "Enter this one-time verification code to confirm your email address and activate your workspace.",
        "action_note": "If you did not create a StudyGenie AI account, you can safely ignore this email.",
    },
    "login": {
        "subject": "Your StudyGenie AI sign-in code",
        "eyebrow": "Two-Step Sign-In",
        "heading": "Confirm your sign-in",
        "intro": "Use this one-time verification code to finish signing in to your StudyGenie AI account.",
        "action_note": "If you did not try to sign in, change your password immediately to keep your account safe.",
    },
    "reset_password": {
        "subject": "Reset your StudyGenie AI password",
        "eyebrow": "Password Reset",
        "heading": "Reset your password",
        "intro": "Use this one-time verification code to verify your identity and choose a new password.",
        "action_note": "If you did not request a password reset, no changes have been made and you can safely ignore this email.",
    },
}


def render_otp_email(
    *,
    purpose: str,
    user_name: str,
    otp_code: str,
    expiry_minutes: int = 5,
) -> Tuple[str, str, str]:
    """Return (subject, html_body, text_body) for a branded OTP verification email."""
    copy = _PURPOSE_COPY.get(purpose, _PURPOSE_COPY["login"])
    safe_name = html.escape((user_name or "there").strip() or "there")
    plain_name = (user_name or "there").strip() or "there"
    safe_otp = html.escape(str(otp_code).strip())
    year = datetime.now(timezone.utc).year

    subject = copy["subject"]
    text_body = (
        f"StudyGenie AI — {copy['eyebrow']}\n\n"
        f"Hi {plain_name},\n\n"
        f"{copy['intro']}\n\n"
        f"Your verification code: {otp_code}\n\n"
        f"This code expires in {expiry_minutes} minutes and can only be used once.\n\n"
        f"Security notice: Never share this code with anyone. StudyGenie AI will never ask for your verification code by chat, phone, or email.\n\n"
        f"{copy['action_note']}\n\n"
        f"— StudyGenie AI Team"
    )

    html_body = f"""<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <title>{html.escape(subject)}</title>
  </head>
  <body style="margin:0;padding:0;background-color:#080a0b;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#e4e4e7;">
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="background-color:#080a0b;padding:32px 12px;">
      <tr>
        <td align="center">
          <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:560px;background-color:#0d1010;border:1px solid #1f2922;border-radius:20px;overflow:hidden;">
            <tr>
              <td style="padding:28px 32px 20px;border-bottom:1px solid #1b221e;">
                <span style="font-size:20px;font-weight:700;letter-spacing:-0.02em;color:#ffffff;">StudyGenie <span style="color:#65ff45;">AI</span></span>
                <div style="margin-top:8px;font-size:11px;font-weight:600;letter-spacing:0.18em;text-transform:uppercase;color:#65ff45;">{html.escape(copy['eyebrow'])}</div>
              </td>
            </tr>
            <tr>
              <td style="padding:32px;">
                <h1 style="margin:0 0 12px;font-size:24px;line-height:1.3;font-weight:700;color:#ffffff;">{html.escape(copy['heading'])}</h1>
                <p style="margin:0 0 16px;font-size:15px;line-height:1.6;color:#d4d4d8;">Hi {safe_name},</p>
                <p style="margin:0 0 24px;font-size:15px;line-height:1.6;color:#a1a1aa;">{html.escape(copy['intro'])}</p>

                <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin:0 0 24px;">
                  <tr>
                    <td align="center" style="background-color:#111714;border:1px solid #39ff14;border-radius:14px;padding:22px 16px;">
                      <div style="font-size:11px;letter-spacing:0.16em;text-transform:uppercase;color:#65ff45;margin-bottom:8px;">One-Time Verification Code</div>
                      <div style="font-family:'SFMono-Regular',Consolas,'Liberation Mono',Menlo,monospace;font-size:36px;line-height:1.1;font-weight:700;letter-spacing:0.32em;color:#ffffff;">{safe_otp}</div>
                    </td>
                  </tr>
                </table>

                <p style="margin:0 0 18px;font-size:14px;line-height:1.6;color:#e4e4e7;">
                  This code expires in <strong style="color:#65ff45;">{expiry_minutes} minutes</strong> and can only be used once.
                </p>

                <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="margin:0 0 20px;">
                  <tr>
                    <td style="background-color:#1c1414;border:1px solid #4c2323;border-radius:12px;padding:14px 16px;">
                      <p style="margin:0;font-size:13px;line-height:1.5;color:#fecaca;">
                        <strong>Security warning:</strong> Never share this code with anyone. StudyGenie AI will never ask you for this code by chat, phone, or support message.
                      </p>
                    </td>
                  </tr>
                </table>

                <p style="margin:0;font-size:13px;line-height:1.6;color:#71717a;">{html.escape(copy['action_note'])}</p>
              </td>
            </tr>
            <tr>
              <td style="padding:18px 32px;background-color:#090b0c;border-top:1px solid #1b221e;text-align:center;">
                <p style="margin:0;font-size:12px;color:#71717a;">© {year} StudyGenie AI · Your RAG-first AI Study Companion</p>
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
    html_body = f"""<!DOCTYPE html>
<html lang="en">
  <head><meta charset="UTF-8" /><title>{html.escape(subject)}</title></head>
  <body style="margin:0;padding:24px;background-color:#080a0b;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#e4e4e7;">
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" style="max-width:520px;margin:0 auto;background-color:#0d1010;border:1px solid #1f2922;border-radius:16px;padding:28px;">
      <tr><td>
        <div style="font-size:18px;font-weight:700;color:#ffffff;">StudyGenie <span style="color:#65ff45;">AI</span></div>
        <h2 style="margin:16px 0 10px;font-size:20px;color:#ffffff;">Email Delivery Test Successful</h2>
        <p style="margin:0 0 8px;font-size:14px;color:#a1a1aa;">Requested by: <strong style="color:#e4e4e7;">{safe_requester}</strong></p>
        <p style="margin:0 0 8px;font-size:14px;color:#a1a1aa;">Mode / Provider: <strong style="color:#65ff45;">{safe_provider}</strong></p>
        <p style="margin:0;font-size:13px;color:#71717a;">Sent at {timestamp}</p>
      </td></tr>
    </table>
  </body>
</html>"""
    return subject, html_body, text_body
