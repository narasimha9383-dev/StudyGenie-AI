"""Centralized multi-provider email service with sequential failover and monitoring."""

from __future__ import annotations

import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from core.config import get_email_from, get_email_timeout_seconds
from core.db import get_db, serialize_value, utc_now
from core.errors import APIError
from services.email_providers import (
    EmailPayload,
    EmailProviderAdapter,
    ProviderSendResult,
    build_provider_map,
)
from services.email_providers.base import redact_secret
from services.email_templates import render_otp_email, render_test_email

logger = logging.getLogger("StudyGenie.EmailService")

_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")


def is_valid_email(email: str) -> bool:
    candidate = (email or "").strip()
    if not candidate or len(candidate) > 254:
        return False
    return bool(_EMAIL_RE.match(candidate))


def mask_email(email: str) -> str:
    """Mask email address for delivery logs so logs stay privacy-friendly."""
    clean = (email or "").strip().lower()
    if "@" not in clean:
        return "***"
    local, domain = clean.split("@", 1)
    if len(local) <= 2:
        masked_local = f"{local[:1]}***"
    else:
        masked_local = f"{local[0]}***{local[-1]}"
    return f"{masked_local}@{domain}"


def _today_key(now: Optional[datetime] = None) -> str:
    dt = now or utc_now()
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d")


@dataclass
class EmailDeliveryResult:
    ok: bool
    status: str  # "sent" | "failed" | "uncertain_timeout" | "permanent_recipient"
    provider_used: Optional[str] = None
    message_id: str = ""
    attempts: List[Dict[str, Any]] = field(default_factory=list)
    error_message: str = ""
    uncertain: bool = False
    permanent_recipient: bool = False
    request_id: str = ""
    duration_ms: int = 0


class EmailService:
    """Coordinates six email providers with strict sequential failover.

    Provider priority (default):
      1. Brevo (primary)
      2. SendPulse (backup 1)
      3. Mailjet (backup 2)
      4. Resend (backup 3)
      5. Mailtrap (backup 4)
      6. Mailgun (backup 5)

    Guarantees:
    - Never sends the same email through multiple providers simultaneously.
    - Stops immediately on permanent recipient errors (invalid/suppressed address).
    - Stops on post-send read timeouts (`uncertain=True`) to avoid duplicate OTP delivery.
    - Skips disabled, unconfigured, or daily-quota-exhausted providers.
    - Never logs API keys, secrets, or OTP values.
    """

    def __init__(self, providers: Optional[Dict[str, EmailProviderAdapter]] = None) -> None:
        self._providers: Dict[str, EmailProviderAdapter] = (
            dict(providers) if providers is not None else build_provider_map()
        )

    def _ensure_provider_docs(self) -> List[Dict[str, Any]]:
        db = get_db()
        now = utc_now()
        docs: List[Dict[str, Any]] = []
        for key, adapter in self._providers.items():
            doc = db.emailproviders.find_one({"key": key})
            if not doc:
                doc = {
                    "key": key,
                    "name": adapter.name,
                    "priority": adapter.default_priority,
                    "enabled": True,
                    "dailyLimit": adapter.default_daily_limit,
                    "attempted": 0,
                    "succeeded": 0,
                    "failed": 0,
                    "rateLimitErrors": 0,
                    "timeoutErrors": 0,
                    "lastStatus": "idle" if adapter.is_configured() else "unconfigured",
                    "lastError": "",
                    "lastErrorAt": None,
                    "lastSuccessAt": None,
                    "lastUsedAt": None,
                    "dailyUsage": {},
                    "updatedAt": now,
                }
                res = db.emailproviders.insert_one(doc)
                doc["_id"] = res.inserted_id
            docs.append(doc)
        docs.sort(key=lambda d: (int(d.get("priority", 99)), str(d.get("key", ""))))
        return docs

    def _record_provider_outcome(
        self,
        *,
        provider_key: str,
        result: ProviderSendResult,
        now: datetime,
    ) -> None:
        db = get_db()
        day = _today_key(now)
        doc = db.emailproviders.find_one({"key": provider_key})
        if not doc:
            return

        daily_usage = dict(doc.get("dailyUsage") or {})
        day_stats = dict(daily_usage.get(day) or {"attempted": 0, "succeeded": 0, "failed": 0})
        day_stats["attempted"] = int(day_stats.get("attempted", 0)) + 1

        updates: Dict[str, Any] = {
            "attempted": int(doc.get("attempted", 0)) + 1,
            "lastUsedAt": now,
            "updatedAt": now,
        }

        if result.ok:
            day_stats["succeeded"] = int(day_stats.get("succeeded", 0)) + 1
            updates["succeeded"] = int(doc.get("succeeded", 0)) + 1
            updates["lastStatus"] = "healthy"
            updates["lastSuccessAt"] = now
        else:
            day_stats["failed"] = int(day_stats.get("failed", 0)) + 1
            updates["failed"] = int(doc.get("failed", 0)) + 1
            updates["lastError"] = redact_secret(result.error_message)
            updates["lastErrorAt"] = now
            if result.error_category == "rate_limit":
                updates["rateLimitErrors"] = int(doc.get("rateLimitErrors", 0)) + 1
                updates["lastStatus"] = "rate_limited"
            elif result.error_category == "timeout_uncertain":
                updates["timeoutErrors"] = int(doc.get("timeoutErrors", 0)) + 1
                updates["lastStatus"] = "timeout"
            elif result.error_category == "auth_error":
                updates["lastStatus"] = "auth_error"
            elif result.error_category == "unconfigured":
                updates["lastStatus"] = "unconfigured"
            else:
                updates["lastStatus"] = "degraded"

        # Retain up to 31 days of per-provider daily stats.
        daily_usage[day] = day_stats
        cutoff = (now - timedelta(days=31)).strftime("%Y-%m-%d")
        daily_usage = {d: v for d, v in daily_usage.items() if d >= cutoff}
        updates["dailyUsage"] = daily_usage

        db.emailproviders.update_one({"_id": doc["_id"]}, {"$set": updates})

    def _write_log(
        self,
        *,
        request_id: str,
        to_email: str,
        purpose: str,
        subject: str,
        status: str,
        provider_used: Optional[str],
        attempts: List[Dict[str, Any]],
        error_message: str,
        duration_ms: int,
        now: datetime,
    ) -> None:
        get_db().emaillogs.insert_one(
            {
                "requestId": request_id,
                "toEmailMasked": mask_email(to_email),
                "purpose": purpose,
                "subject": subject,
                "status": status,
                "providerUsed": provider_used,
                "attempts": attempts,
                "errorMessage": redact_secret(error_message),
                "durationMs": duration_ms,
                "createdAt": now,
            }
        )

    def send_email(
        self,
        *,
        to_email: str,
        subject: str,
        html_body: str,
        text_body: str,
        purpose: str,
        to_name: str = "",
        target_provider: Optional[str] = None,
        timeout: Optional[float] = None,
        tags: tuple[str, ...] = (),
    ) -> EmailDeliveryResult:
        """Send an email using sequential priority failover across configured providers."""
        start = time.monotonic()
        request_id = uuid.uuid4().hex[:16]
        now = utc_now()
        clean_to = (to_email or "").strip().lower()

        if not is_valid_email(clean_to):
            duration_ms = int((time.monotonic() - start) * 1000)
            msg = "Invalid recipient email address."
            self._write_log(
                request_id=request_id,
                to_email=clean_to,
                purpose=purpose,
                subject=subject,
                status="permanent_recipient",
                provider_used=None,
                attempts=[],
                error_message=msg,
                duration_ms=duration_ms,
                now=now,
            )
            return EmailDeliveryResult(
                ok=False,
                status="permanent_recipient",
                error_message=msg,
                permanent_recipient=True,
                request_id=request_id,
                duration_ms=duration_ms,
            )

        from_email, from_name = get_email_from()
        effective_timeout = timeout if timeout is not None else get_email_timeout_seconds()
        payload = EmailPayload(
            to_email=clean_to,
            to_name=to_name,
            subject=subject,
            html_body=html_body,
            text_body=text_body,
            from_email=from_email,
            from_name=from_name,
            tags=tags or (purpose,),
        )

        provider_docs = self._ensure_provider_docs()
        if target_provider:
            target_key = target_provider.strip().lower()
            provider_docs = [doc for doc in provider_docs if doc.get("key") == target_key]
            if not provider_docs:
                raise APIError(f"Unknown email provider '{target_provider}'.", 404)

        day = _today_key(now)
        attempts: List[Dict[str, Any]] = []
        last_error = "No email providers are currently configured and available."

        for doc in provider_docs:
            key = str(doc.get("key"))
            adapter = self._providers.get(key)
            if adapter is None:
                continue

            if not doc.get("enabled", True) and not target_provider:
                attempts.append(
                    {
                        "provider": key,
                        "outcome": "skipped_disabled",
                        "statusCode": None,
                        "errorCategory": "disabled",
                        "errorMessage": "Provider is disabled by administrator.",
                        "durationMs": 0,
                        "uncertain": False,
                    }
                )
                continue

            if not adapter.is_configured():
                attempts.append(
                    {
                        "provider": key,
                        "outcome": "skipped_unconfigured",
                        "statusCode": None,
                        "errorCategory": "unconfigured",
                        "errorMessage": f"Missing env vars: {', '.join(adapter.missing_env_vars())}",
                        "durationMs": 0,
                        "uncertain": False,
                    }
                )
                continue

            daily_limit = int(doc.get("dailyLimit", adapter.default_daily_limit) or 0)
            today_usage = (doc.get("dailyUsage") or {}).get(day) or {}
            if daily_limit > 0 and int(today_usage.get("succeeded", 0)) >= daily_limit and not target_provider:
                attempts.append(
                    {
                        "provider": key,
                        "outcome": "skipped_daily_limit",
                        "statusCode": 429,
                        "errorCategory": "daily_limit",
                        "errorMessage": f"Daily quota reached ({daily_limit}/day).",
                        "durationMs": 0,
                        "uncertain": False,
                    }
                )
                last_error = f"{adapter.name} reached its configured daily limit."
                continue

            try:
                res = adapter.send(payload, timeout=effective_timeout)
            except Exception as exc:
                res = ProviderSendResult(
                    ok=False,
                    provider=key,
                    error_category="provider_error",
                    error_message=redact_secret(f"Unexpected adapter error: {exc}"),
                    uncertain=False,
                )

            self._record_provider_outcome(provider_key=key, result=res, now=utc_now())

            attempts.append(
                {
                    "provider": key,
                    "outcome": "sent" if res.ok else ("uncertain_timeout" if res.uncertain else "failed"),
                    "statusCode": res.status_code,
                    "errorCategory": res.error_category,
                    "errorMessage": redact_secret(res.error_message),
                    "durationMs": res.duration_ms,
                    "uncertain": res.uncertain,
                }
            )

            if res.ok:
                duration_ms = int((time.monotonic() - start) * 1000)
                logger.info(
                    "Email delivered request_id=%s purpose=%s provider=%s recipient=%s duration_ms=%d",
                    request_id,
                    purpose,
                    key,
                    mask_email(clean_to),
                    duration_ms,
                )
                self._write_log(
                    request_id=request_id,
                    to_email=clean_to,
                    purpose=purpose,
                    subject=subject,
                    status="sent",
                    provider_used=key,
                    attempts=attempts,
                    error_message="",
                    duration_ms=duration_ms,
                    now=utc_now(),
                )
                return EmailDeliveryResult(
                    ok=True,
                    status="sent",
                    provider_used=key,
                    message_id=res.message_id,
                    attempts=attempts,
                    request_id=request_id,
                    duration_ms=duration_ms,
                )

            last_error = redact_secret(res.error_message) or f"{adapter.name} failed to send email."
            logger.warning(
                "Email attempt failed request_id=%s purpose=%s provider=%s category=%s status=%s uncertain=%s reason=%s",
                request_id,
                purpose,
                key,
                res.error_category,
                res.status_code,
                res.uncertain,
                last_error,
            )

            # Never retry permanent recipient errors through backup providers.
            if res.permanent_recipient:
                duration_ms = int((time.monotonic() - start) * 1000)
                safe_msg = "The recipient email address could not accept this message. Please verify the address and try again."
                self._write_log(
                    request_id=request_id,
                    to_email=clean_to,
                    purpose=purpose,
                    subject=subject,
                    status="permanent_recipient",
                    provider_used=key,
                    attempts=attempts,
                    error_message=last_error,
                    duration_ms=duration_ms,
                    now=utc_now(),
                )
                return EmailDeliveryResult(
                    ok=False,
                    status="permanent_recipient",
                    provider_used=key,
                    attempts=attempts,
                    error_message=safe_msg,
                    permanent_recipient=True,
                    request_id=request_id,
                    duration_ms=duration_ms,
                )

            # Never blindly fail over on uncertain post-send timeout to prevent duplicate OTP emails.
            if res.uncertain:
                duration_ms = int((time.monotonic() - start) * 1000)
                safe_msg = (
                    "Email delivery status is uncertain due to a provider timeout. "
                    "Please check your inbox and spam folder before requesting a new code."
                )
                self._write_log(
                    request_id=request_id,
                    to_email=clean_to,
                    purpose=purpose,
                    subject=subject,
                    status="uncertain_timeout",
                    provider_used=key,
                    attempts=attempts,
                    error_message=last_error,
                    duration_ms=duration_ms,
                    now=utc_now(),
                )
                return EmailDeliveryResult(
                    ok=False,
                    status="uncertain_timeout",
                    provider_used=key,
                    attempts=attempts,
                    error_message=safe_msg,
                    uncertain=True,
                    request_id=request_id,
                    duration_ms=duration_ms,
                )

        duration_ms = int((time.monotonic() - start) * 1000)
        attempted_real = any(a.get("outcome") not in {"skipped_unconfigured", "skipped_disabled"} for a in attempts)
        if not attempted_real:
            safe_final = "Email verification is temporarily unavailable because no email provider is configured yet."
        else:
            safe_final = "We could not deliver your verification email right now. Please try again shortly."
        self._write_log(
            request_id=request_id,
            to_email=clean_to,
            purpose=purpose,
            subject=subject,
            status="failed",
            provider_used=None,
            attempts=attempts,
            error_message=last_error,
            duration_ms=duration_ms,
            now=utc_now(),
        )
        return EmailDeliveryResult(
            ok=False,
            status="failed",
            attempts=attempts,
            error_message=safe_final,
            request_id=request_id,
            duration_ms=duration_ms,
        )

    def send_otp_email(
        self,
        *,
        to_email: str,
        user_name: str,
        otp_code: str,
        purpose: str,
        expiry_minutes: int = 5,
    ) -> EmailDeliveryResult:
        """Render and send a branded StudyGenie AI OTP email (never logs OTP)."""
        subject, html_body, text_body = render_otp_email(
            purpose=purpose,
            user_name=user_name,
            otp_code=otp_code,
            expiry_minutes=expiry_minutes,
            recipient_email=to_email,
        )
        return self.send_email(
            to_email=to_email,
            to_name=user_name,
            subject=subject,
            html_body=html_body,
            text_body=text_body,
            purpose=purpose,
            tags=(f"otp-{purpose}",),
        )

    def send_test_email(
        self,
        *,
        to_email: str,
        requested_by: str,
        target_provider: Optional[str] = None,
    ) -> EmailDeliveryResult:
        """Send an admin test email via automatic failover or a single selected provider."""
        provider_label = target_provider.capitalize() if target_provider else "Automatic Failover"
        subject, html_body, text_body = render_test_email(
            provider_label=provider_label,
            requested_by=requested_by,
        )
        return self.send_email(
            to_email=to_email,
            subject=subject,
            html_body=html_body,
            text_body=text_body,
            purpose="admin_test",
            target_provider=target_provider,
            tags=("admin-test",),
        )

    # --- Admin Monitoring & Configuration ---

    def _current_active_provider(self, provider_docs: List[Dict[str, Any]]) -> Optional[str]:
        day = _today_key()
        for doc in provider_docs:
            key = str(doc.get("key"))
            adapter = self._providers.get(key)
            if not adapter or not doc.get("enabled", True) or not adapter.is_configured():
                continue
            daily_limit = int(doc.get("dailyLimit", adapter.default_daily_limit) or 0)
            today_sent = int(((doc.get("dailyUsage") or {}).get(day) or {}).get("succeeded", 0))
            if daily_limit > 0 and today_sent >= daily_limit:
                continue
            return key
        return None

    def list_providers(self) -> Dict[str, Any]:
        """Return safe provider health, stats, and priority configuration (no secrets)."""
        docs = self._ensure_provider_docs()
        day = _today_key()
        active_key = self._current_active_provider(docs)

        items: List[Dict[str, Any]] = []
        totals = {
            "attempted": 0,
            "succeeded": 0,
            "failed": 0,
            "rateLimitErrors": 0,
            "timeoutErrors": 0,
            "todaySent": 0,
            "configuredCount": 0,
            "enabledCount": 0,
        }

        for doc in docs:
            key = str(doc.get("key"))
            adapter = self._providers.get(key)
            if not adapter:
                continue
            configured = adapter.is_configured()
            missing = adapter.missing_env_vars()
            today = (doc.get("dailyUsage") or {}).get(day) or {"attempted": 0, "succeeded": 0, "failed": 0}
            enabled = bool(doc.get("enabled", True))
            daily_limit = int(doc.get("dailyLimit", adapter.default_daily_limit) or 0)

            attempted = int(doc.get("attempted", 0))
            succeeded = int(doc.get("succeeded", 0))
            failed = int(doc.get("failed", 0))
            rate_limits = int(doc.get("rateLimitErrors", 0))
            timeouts = int(doc.get("timeoutErrors", 0))
            today_sent = int(today.get("succeeded", 0))

            totals["attempted"] += attempted
            totals["succeeded"] += succeeded
            totals["failed"] += failed
            totals["rateLimitErrors"] += rate_limits
            totals["timeoutErrors"] += timeouts
            totals["todaySent"] += today_sent
            if configured:
                totals["configuredCount"] += 1
            if enabled:
                totals["enabledCount"] += 1

            status = doc.get("lastStatus") or ("idle" if configured else "unconfigured")
            if not configured:
                connectivity = "unconfigured"
            elif status == "healthy":
                connectivity = "connected"
            elif status == "auth_error":
                connectivity = "auth_error"
            elif status == "rate_limited":
                connectivity = "rate_limited"
            elif status == "timeout":
                connectivity = "timeout"
            elif status == "degraded":
                connectivity = "degraded"
            else:
                connectivity = "configured"

            items.append(
                {
                    "key": key,
                    "name": adapter.name,
                    "priority": int(doc.get("priority", adapter.default_priority)),
                    "enabled": enabled,
                    "configured": configured,
                    "missingEnvVars": missing,
                    "envVarNames": adapter.env_var_names(),
                    "connectivityStatus": connectivity,
                    "isCurrentActive": key == active_key,
                    "attempted": attempted,
                    "succeeded": succeeded,
                    "failed": failed,
                    "rateLimitErrors": rate_limits,
                    "timeoutErrors": timeouts,
                    "dailyLimit": daily_limit,
                    "todayUsage": {
                        "attempted": int(today.get("attempted", 0)),
                        "succeeded": today_sent,
                        "failed": int(today.get("failed", 0)),
                    },
                    "lastError": doc.get("lastError") or "",
                    "lastErrorAt": serialize_value(doc.get("lastErrorAt")),
                    "lastSuccessAt": serialize_value(doc.get("lastSuccessAt")),
                    "lastUsedAt": serialize_value(doc.get("lastUsedAt")),
                    "setupNotes": adapter.setup_notes,
                }
            )

        return {
            "providers": items,
            "currentProvider": active_key,
            "totals": totals,
            "sender": {
                "fromEmail": get_email_from()[0],
                "fromName": get_email_from()[1],
            },
            "timeoutSeconds": get_email_timeout_seconds(),
        }

    def update_provider(
        self,
        key: str,
        *,
        enabled: Optional[bool] = None,
        priority: Optional[int] = None,
        daily_limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        clean_key = (key or "").strip().lower()
        if clean_key not in self._providers:
            raise APIError(f"Unknown email provider '{key}'.", 404)
        self._ensure_provider_docs()
        updates: Dict[str, Any] = {"updatedAt": utc_now()}
        if enabled is not None:
            updates["enabled"] = bool(enabled)
        if priority is not None:
            updates["priority"] = max(1, min(100, int(priority)))
        if daily_limit is not None:
            updates["dailyLimit"] = max(0, min(1_000_000, int(daily_limit)))
        get_db().emailproviders.update_one({"key": clean_key}, {"$set": updates})
        return self.list_providers()

    def reorder_providers(self, ordered_keys: List[str]) -> Dict[str, Any]:
        self._ensure_provider_docs()
        seen: List[str] = []
        for raw_key in ordered_keys:
            key = str(raw_key or "").strip().lower()
            if key in self._providers and key not in seen:
                seen.append(key)
        for key in self._providers:
            if key not in seen:
                seen.append(key)
        now = utc_now()
        db = get_db()
        for idx, key in enumerate(seen, start=1):
            db.emailproviders.update_one({"key": key}, {"$set": {"priority": idx, "updatedAt": now}})
        return self.list_providers()

    def list_logs(self, *, limit: int = 50, status: str = "", provider: str = "") -> List[Dict[str, Any]]:
        safe_limit = max(1, min(200, int(limit or 50)))
        query: Dict[str, Any] = {}
        if status.strip():
            query["status"] = status.strip()
        if provider.strip():
            query["providerUsed"] = provider.strip().lower()
        cursor = get_db().emaillogs.find(query).sort("createdAt", -1).limit(safe_limit)
        return [serialize_value(doc) for doc in cursor]

    def get_daily_usage(self, *, days: int = 7) -> Dict[str, Any]:
        safe_days = max(1, min(31, int(days or 7)))
        docs = self._ensure_provider_docs()
        now = utc_now()
        date_keys = [(now - timedelta(days=offset)).strftime("%Y-%m-%d") for offset in range(safe_days - 1, -1, -1)]
        rows = []
        for day in date_keys:
            per_provider = {}
            total_sent = 0
            total_failed = 0
            for doc in docs:
                key = str(doc.get("key"))
                stats = (doc.get("dailyUsage") or {}).get(day) or {"attempted": 0, "succeeded": 0, "failed": 0}
                per_provider[key] = {
                    "attempted": int(stats.get("attempted", 0)),
                    "succeeded": int(stats.get("succeeded", 0)),
                    "failed": int(stats.get("failed", 0)),
                }
                total_sent += per_provider[key]["succeeded"]
                total_failed += per_provider[key]["failed"]
            rows.append(
                {
                    "date": day,
                    "totalSent": total_sent,
                    "totalFailed": total_failed,
                    "providers": per_provider,
                }
            )
        return {"days": safe_days, "rows": rows}


_email_service_singleton: Optional[EmailService] = None


def get_email_service() -> EmailService:
    global _email_service_singleton
    if _email_service_singleton is None:
        _email_service_singleton = EmailService()
    return _email_service_singleton


def set_email_service_for_testing(service: Optional[EmailService]) -> None:
    global _email_service_singleton
    _email_service_singleton = service
