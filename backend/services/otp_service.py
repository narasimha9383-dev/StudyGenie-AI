"""Cryptographically secure 6-digit OTP generation, hashing, rate limiting, and verification."""

from __future__ import annotations

import hashlib
import hmac
import math
import os
import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Dict, Optional

from core.config import get_otp_hash_secret
from core.db import get_db, utc_now
from core.errors import APIError
from services.email_service import EmailDeliveryResult, get_email_service

VALID_OTP_PURPOSES = {"register", "login", "reset_password"}


def _int_env(name: str, default: int, minimum: int = 1) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def get_otp_expiry_seconds() -> int:
    return _int_env("OTP_EXPIRY_SECONDS", 300, minimum=60)


def get_otp_max_attempts() -> int:
    return _int_env("OTP_MAX_ATTEMPTS", 5, minimum=1)


def get_otp_resend_cooldown_seconds() -> int:
    return _int_env("OTP_RESEND_COOLDOWN_SECONDS", 60, minimum=10)


def _ip_request_limit() -> int:
    return _int_env("OTP_IP_LIMIT_PER_WINDOW", 15, minimum=1)


def _email_request_limit() -> int:
    return _int_env("OTP_EMAIL_LIMIT_PER_WINDOW", 6, minimum=1)


def _verify_ip_limit() -> int:
    return _int_env("OTP_VERIFY_IP_LIMIT_PER_WINDOW", 25, minimum=1)


def _rate_window_seconds() -> int:
    return _int_env("OTP_RATE_WINDOW_SECONDS", 900, minimum=60)


def generate_otp_code() -> str:
    """Generate a cryptographically secure 6-digit OTP string."""
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_otp_code(otp_code: str, salt: str) -> str:
    """Hash an OTP code using HMAC-SHA256 with a per-challenge salt and server secret."""
    secret = get_otp_hash_secret()
    if not secret:
        raise APIError("SESSION_SECRET or JWT_SECRET must be configured before issuing OTPs.", 500)
    message = f"{salt}:{otp_code.strip()}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def verify_otp_hash(otp_code: str, salt: str, expected_hash: str) -> bool:
    if not otp_code or not salt or not expected_hash:
        return False
    computed = hash_otp_code(otp_code, salt)
    return hmac.compare_digest(computed, expected_hash)


def _normalize_dt(value: Any):
    if value is None:
        return None
    if getattr(value, "tzinfo", None) is None:
        from datetime import timezone

        return value.replace(tzinfo=timezone.utc)
    return value


def _check_and_increment_rate_limit(key: str, *, limit: int, window_seconds: int) -> None:
    db = get_db()
    now = utc_now()
    existing = db.emailratelimits.find_one({"key": key})

    if existing:
        expires_at = _normalize_dt(existing.get("expiresAt"))
        if expires_at and expires_at > now:
            count = int(existing.get("count", 0))
            if count >= limit:
                retry_after = max(1, math.ceil((expires_at - now).total_seconds()))
                err = APIError(
                    f"Too many requests. Please try again in {retry_after} seconds.",
                    429,
                    code="rate_limited",
                )
                setattr(err, "retry_after_seconds", retry_after)
                raise err
            db.emailratelimits.update_one(
                {"_id": existing["_id"]},
                {"$set": {"count": count + 1, "lastRequestAt": now}},
            )
            return

        db.emailratelimits.update_one(
            {"_id": existing["_id"]},
            {
                "$set": {
                    "count": 1,
                    "windowStart": now,
                    "expiresAt": now + timedelta(seconds=window_seconds),
                    "lastRequestAt": now,
                }
            },
        )
        return

    db.emailratelimits.insert_one(
        {
            "key": key,
            "count": 1,
            "windowStart": now,
            "expiresAt": now + timedelta(seconds=window_seconds),
            "lastRequestAt": now,
        }
    )


def _check_resend_cooldown(email: str, purpose: str) -> None:
    cooldown = get_otp_resend_cooldown_seconds()
    now = utc_now()
    cursor = get_db().otpchallenges.find({"email": email, "purpose": purpose}).sort("createdAt", -1).limit(1)
    latest = next(iter(cursor), None)
    if not latest:
        return
    created_at = _normalize_dt(latest.get("createdAt"))
    if not created_at:
        return
    elapsed = (now - created_at).total_seconds()
    if elapsed < cooldown:
        retry_after = max(1, math.ceil(cooldown - elapsed))
        raise APIError(
            f"Please wait {retry_after} seconds before requesting a new verification code.",
            429,
            code="resend_cooldown",
        )


def _invalidate_previous_otps(email: str, purpose: str) -> None:
    now = utc_now()
    get_db().otpchallenges.update_many(
        {"email": email, "purpose": purpose, "consumed": False, "invalidated": False},
        {"$set": {"invalidated": True, "updatedAt": now}},
    )


@dataclass
class IssueOtpResult:
    challenge_id: str
    expires_in_seconds: int
    resend_cooldown_seconds: int
    delivery: EmailDeliveryResult
    duplicate: bool = False


def issue_and_send_otp(
    *,
    email: str,
    user_id: str,
    user_name: str,
    purpose: str,
    request_ip: str = "",
    idempotency_key: str = "",
    enforce_cooldown: bool = True,
) -> IssueOtpResult:
    """Create a hashed OTP challenge, invalidate prior OTPs, and deliver via EmailService.

    Never returns or logs the plaintext OTP value.
    """
    if purpose not in VALID_OTP_PURPOSES:
        raise APIError("Invalid OTP purpose.", 400)
    clean_email = (email or "").strip().lower()
    if not clean_email:
        raise APIError("A valid email address is required.", 400)

    db = get_db()
    expiry_seconds = get_otp_expiry_seconds()
    cooldown_seconds = get_otp_resend_cooldown_seconds()
    window_seconds = _rate_window_seconds()

    # Guard against duplicate client retries using an explicit idempotency key.
    clean_idem = (idempotency_key or "").strip()[:128]
    if clean_idem:
        existing_idem = db.otpchallenges.find_one(
            {
                "email": clean_email,
                "purpose": purpose,
                "idempotencyKey": clean_idem,
            }
        )
        if existing_idem:
            return IssueOtpResult(
                challenge_id=str(existing_idem["_id"]),
                expires_in_seconds=expiry_seconds,
                resend_cooldown_seconds=cooldown_seconds,
                delivery=EmailDeliveryResult(
                    ok=True,
                    status="sent",
                    provider_used=existing_idem.get("deliveryProvider"),
                    request_id=existing_idem.get("deliveryRequestId", ""),
                ),
                duplicate=True,
            )

    if enforce_cooldown:
        _check_resend_cooldown(clean_email, purpose)

    safe_ip = (request_ip or "unknown").strip()[:64]
    _check_and_increment_rate_limit(
        f"otp:ip:{safe_ip}",
        limit=_ip_request_limit(),
        window_seconds=window_seconds,
    )
    _check_and_increment_rate_limit(
        f"otp:email:{purpose}:{clean_email}",
        limit=_email_request_limit(),
        window_seconds=window_seconds,
    )

    _invalidate_previous_otps(clean_email, purpose)

    otp_code = generate_otp_code()
    salt = secrets.token_hex(16)
    otp_hash = hash_otp_code(otp_code, salt)
    now = utc_now()

    challenge = {
        "email": clean_email,
        "userId": str(user_id),
        "purpose": purpose,
        "otpHash": otp_hash,
        "salt": salt,
        "expiresAt": now + timedelta(seconds=expiry_seconds),
        "attempts": 0,
        "maxAttempts": get_otp_max_attempts(),
        "consumed": False,
        "invalidated": False,
        "locked": False,
        "requestIp": safe_ip,
        "idempotencyKey": clean_idem,
        "deliveryStatus": "pending",
        "deliveryProvider": None,
        "deliveryRequestId": "",
        "createdAt": now,
        "updatedAt": now,
        "consumedAt": None,
    }
    inserted = db.otpchallenges.insert_one(challenge)
    challenge_id = inserted.inserted_id

    delivery = get_email_service().send_otp_email(
        to_email=clean_email,
        user_name=user_name,
        otp_code=otp_code,
        purpose=purpose,
        expiry_minutes=max(1, expiry_seconds // 60),
    )

    if delivery.ok:
        db.otpchallenges.update_one(
            {"_id": challenge_id},
            {
                "$set": {
                    "deliveryStatus": "sent",
                    "deliveryProvider": delivery.provider_used,
                    "deliveryRequestId": delivery.request_id,
                    "updatedAt": utc_now(),
                }
            },
        )
    elif delivery.uncertain:
        # Keep the challenge active so if the delayed email arrives, the user can still verify it.
        db.otpchallenges.update_one(
            {"_id": challenge_id},
            {
                "$set": {
                    "deliveryStatus": "uncertain_timeout",
                    "deliveryProvider": delivery.provider_used,
                    "deliveryRequestId": delivery.request_id,
                    "updatedAt": utc_now(),
                }
            },
        )
    else:
        # Definite failure — invalidate the undelivered OTP challenge.
        db.otpchallenges.update_one(
            {"_id": challenge_id},
            {
                "$set": {
                    "invalidated": True,
                    "deliveryStatus": delivery.status,
                    "deliveryRequestId": delivery.request_id,
                    "updatedAt": utc_now(),
                }
            },
        )

    return IssueOtpResult(
        challenge_id=str(challenge_id),
        expires_in_seconds=expiry_seconds,
        resend_cooldown_seconds=cooldown_seconds,
        delivery=delivery,
    )


def verify_otp_challenge(
    *,
    email: str,
    otp_code: str,
    purpose: str,
    request_ip: str = "",
) -> Dict[str, Any]:
    """Validate and consume a 6-digit OTP challenge (one-time use)."""
    if purpose not in VALID_OTP_PURPOSES:
        raise APIError("Invalid OTP purpose.", 400)

    clean_email = (email or "").strip().lower()
    clean_code = str(otp_code or "").strip()
    if not clean_email or not clean_code.isdigit() or len(clean_code) != 6:
        raise APIError("Enter the 6-digit verification code sent to your email.", 400, code="invalid_otp_format")

    safe_ip = (request_ip or "unknown").strip()[:64]
    _check_and_increment_rate_limit(
        f"otp:verify:{safe_ip}",
        limit=_verify_ip_limit(),
        window_seconds=_rate_window_seconds(),
    )

    db = get_db()
    cursor = (
        db.otpchallenges.find({"email": clean_email, "purpose": purpose})
        .sort("createdAt", -1)
        .limit(1)
    )
    challenge = next(iter(cursor), None)
    if not challenge:
        raise APIError("No active verification code found. Please request a new code.", 400, code="otp_not_found")

    if challenge.get("consumed"):
        raise APIError("This verification code has already been used. Please request a new code.", 400, code="otp_used")

    if challenge.get("invalidated"):
        raise APIError("This verification code is no longer valid. Please request a new code.", 400, code="otp_invalidated")

    if challenge.get("locked") or int(challenge.get("attempts", 0)) >= int(challenge.get("maxAttempts", get_otp_max_attempts())):
        raise APIError(
            "Too many incorrect attempts. This code is locked—please request a new verification code.",
            429,
            code="otp_locked",
        )

    now = utc_now()
    expires_at = _normalize_dt(challenge.get("expiresAt"))
    if not expires_at or expires_at <= now:
        db.otpchallenges.update_one(
            {"_id": challenge["_id"]},
            {"$set": {"invalidated": True, "updatedAt": now}},
        )
        raise APIError("This verification code has expired. Please request a new code.", 400, code="otp_expired")

    if not verify_otp_hash(clean_code, str(challenge.get("salt", "")), str(challenge.get("otpHash", ""))):
        new_attempts = int(challenge.get("attempts", 0)) + 1
        max_attempts = int(challenge.get("maxAttempts", get_otp_max_attempts()))
        locked = new_attempts >= max_attempts
        db.otpchallenges.update_one(
            {"_id": challenge["_id"]},
            {
                "$set": {
                    "attempts": new_attempts,
                    "locked": locked,
                    "invalidated": locked,
                    "updatedAt": now,
                }
            },
        )
        remaining = max(0, max_attempts - new_attempts)
        if locked:
            raise APIError(
                "Too many incorrect attempts. This code is locked—please request a new verification code.",
                429,
                code="otp_locked",
            )
        raise APIError(
            f"Incorrect verification code. {remaining} attempt{'s' if remaining != 1 else ''} remaining.",
            400,
            code="otp_mismatch",
        )

    # Consume atomically (matches only if still unconsumed and un-invalidated).
    consume_res = db.otpchallenges.update_one(
        {"_id": challenge["_id"], "consumed": False, "invalidated": False},
        {"$set": {"consumed": True, "consumedAt": now, "updatedAt": now}},
    )
    if getattr(consume_res, "matched_count", 0) == 0:
        raise APIError("This verification code has already been used. Please request a new code.", 400, code="otp_used")

    return {
        "challengeId": str(challenge["_id"]),
        "email": clean_email,
        "userId": challenge.get("userId"),
        "purpose": purpose,
    }
