"""Authentication routes (/api/auth) with 6-digit multi-provider email OTP."""

from __future__ import annotations

import hashlib
import os
import secrets
from datetime import timedelta
from typing import Any

import bcrypt
from flask import Blueprint, g, jsonify, make_response, request
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token

from core.auth import (
    clear_session_cookie,
    generate_token,
    get_firebase_auth,
    public_user,
    require_auth,
    set_session_cookie,
)
from core.db import get_db, utc_now
from core.errors import APIError
from services.email_service import is_valid_email
from services.otp_service import (
    VALID_OTP_PURPOSES,
    issue_and_send_otp,
    verify_otp_challenge,
)

auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")


def _hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=10)).decode("utf-8")


def _check_password(password: str, hashed: str) -> bool:
    if not hashed:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:
        return False


def _client_ip() -> str:
    forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
    return forwarded or (request.remote_addr or "unknown")


def _idempotency_key(body: dict[str, Any]) -> str:
    return str(request.headers.get("Idempotency-Key") or body.get("idempotencyKey") or "").strip()


def _issue_session_response(user: dict[str, Any], message: str, status_code: int = 200):
    token = generate_token(user["_id"], token_version=int(user.get("tokenVersion") or 0))
    resp = make_response(
        jsonify({"success": True, "message": message, "user": public_user(user), "token": token}),
        status_code,
    )
    set_session_cookie(resp, token)
    return resp


def _handle_delivery_outcome(delivery, *, purpose: str):
    if delivery.ok:
        return
    if delivery.permanent_recipient:
        raise APIError(delivery.error_message, 400, code="permanent_recipient", expose=True)
    if delivery.uncertain:
        raise APIError(delivery.error_message, 504, code="email_delivery_uncertain", expose=True)
    raise APIError(delivery.error_message, 503, code="email_delivery_failed", expose=True)


@auth_bp.post("/register")
def register():
    body = request.get_json(silent=True) or {}
    name = str(body.get("name") or "").strip()
    email = str(body.get("email") or "").strip().lower()
    password = str(body.get("password") or "")

    if len(name) < 2 or not is_valid_email(email) or len(password) < 8:
        raise APIError("Provide a valid name, email address, and a password with at least 8 characters.", 400)

    db = get_db()
    existing = db.users.find_one({"email": email})
    now = utc_now()

    if existing and existing.get("accountStatus") != "pending_verification":
        raise APIError("An account with this email address already exists.", 409)

    if existing:
        # Update unverified pending registration so the user can retry cleanly.
        updates = {
            "name": name,
            "password": _hash_password(password),
            "college": str(body.get("college") or existing.get("college") or "").strip(),
            "course": str(body.get("course") or existing.get("course") or "").strip(),
            "year": str(body.get("year") or existing.get("year") or "").strip(),
            "updatedAt": now,
        }
        db.users.update_one({"_id": existing["_id"]}, {"$set": updates})
        user_id = existing["_id"]
        status_code = 200
    else:
        user_doc = {
            "name": name,
            "email": email,
            "password": _hash_password(password),
            "authProvider": "local",
            "accountStatus": "pending_verification",
            "emailVerified": False,
            "tokenVersion": 0,
            "avatar": "",
            "role": "user",
            "college": str(body.get("college") or "").strip(),
            "course": str(body.get("course") or "").strip(),
            "year": str(body.get("year") or "").strip(),
            "learningPreferences": {
                "level": "Intermediate",
                "explanationStyle": "Like a Teacher",
                "outputLanguage": "English",
                "aiPersonality": "Friendly Teacher",
            },
            "createdAt": now,
            "updatedAt": now,
        }
        res = db.users.insert_one(user_doc)
        user_id = res.inserted_id
        status_code = 201

    otp_result = issue_and_send_otp(
        email=email,
        user_id=str(user_id),
        user_name=name,
        purpose="register",
        request_ip=_client_ip(),
        idempotency_key=_idempotency_key(body),
    )
    _handle_delivery_outcome(otp_result.delivery, purpose="register")

    return (
        jsonify(
            {
                "success": True,
                "requiresOtp": True,
                "purpose": "register",
                "email": email,
                "expiresInSeconds": otp_result.expires_in_seconds,
                "resendCooldownSeconds": otp_result.resend_cooldown_seconds,
                "duplicateRequest": otp_result.duplicate,
                "message": "Verification code sent to your email. Enter the 6-digit code to activate your account.",
            }
        ),
        status_code,
    )


@auth_bp.post("/verify-registration-otp")
def verify_registration_otp():
    body = request.get_json(silent=True) or {}
    email = str(body.get("email") or "").strip().lower()
    otp_code = str(body.get("otp") or "").strip()

    verified = verify_otp_challenge(
        email=email,
        otp_code=otp_code,
        purpose="register",
        request_ip=_client_ip(),
    )

    db = get_db()
    user = db.users.find_one({"email": verified["email"]})
    if not user:
        raise APIError("Account not found. Please register again.", 404)

    now = utc_now()
    updates = {
        "accountStatus": "active",
        "emailVerified": True,
        "lastLogin": now,
        "updatedAt": now,
    }
    db.users.update_one({"_id": user["_id"]}, {"$set": updates})
    user.update(updates)
    return _issue_session_response(user, "Email verified. Welcome to StudyGenie AI!", 200)


@auth_bp.post("/login")
def login():
    body = request.get_json(silent=True) or {}
    email = str(body.get("email") or "").strip().lower()
    password = str(body.get("password") or "")
    if not is_valid_email(email) or not password:
        raise APIError("Valid email and password are required.", 400)

    db = get_db()
    user = db.users.find_one({"email": email})
    if not user or not _check_password(password, user.get("password", "")):
        raise APIError("Invalid email or password", 401)
    if user.get("accountStatus") == "suspended":
        raise APIError("This account has been suspended.", 403)
    if user.get("accountStatus") == "pending_verification" or user.get("emailVerified") is False:
        raise APIError(
            "Please verify your email address before signing in. You can resend your verification code.",
            403,
            code="email_not_verified",
        )

    otp_result = issue_and_send_otp(
        email=email,
        user_id=str(user["_id"]),
        user_name=str(user.get("name") or ""),
        purpose="login",
        request_ip=_client_ip(),
        idempotency_key=_idempotency_key(body),
    )
    _handle_delivery_outcome(otp_result.delivery, purpose="login")

    return (
        jsonify(
            {
                "success": True,
                "requiresOtp": True,
                "purpose": "login",
                "email": email,
                "expiresInSeconds": otp_result.expires_in_seconds,
                "resendCooldownSeconds": otp_result.resend_cooldown_seconds,
                "duplicateRequest": otp_result.duplicate,
                "message": "A 6-digit sign-in code has been sent to your registered email.",
            }
        ),
        200,
    )


@auth_bp.post("/verify-login-otp")
def verify_login_otp():
    body = request.get_json(silent=True) or {}
    email = str(body.get("email") or "").strip().lower()
    otp_code = str(body.get("otp") or "").strip()

    verified = verify_otp_challenge(
        email=email,
        otp_code=otp_code,
        purpose="login",
        request_ip=_client_ip(),
    )

    db = get_db()
    user = db.users.find_one({"email": verified["email"]})
    if not user:
        raise APIError("Invalid email or account not found.", 401)
    if user.get("accountStatus") == "suspended":
        raise APIError("This account has been suspended.", 403)

    now = utc_now()
    db.users.update_one({"_id": user["_id"]}, {"$set": {"lastLogin": now, "updatedAt": now}})
    user["lastLogin"] = now
    return _issue_session_response(user, "Login successful", 200)


@auth_bp.post("/resend-otp")
def resend_otp():
    body = request.get_json(silent=True) or {}
    email = str(body.get("email") or "").strip().lower()
    purpose = str(body.get("purpose") or "").strip().lower()

    if not is_valid_email(email):
        raise APIError("Provide a valid email address.", 400)
    if purpose not in VALID_OTP_PURPOSES:
        raise APIError("Provide a valid OTP purpose (register, login, or reset_password).", 400)

    db = get_db()
    user = db.users.find_one({"email": email})

    if purpose == "reset_password":
        # Anti-enumeration: always return the same generic success message if account missing.
        if not user:
            return (
                jsonify(
                    {
                        "success": True,
                        "purpose": purpose,
                        "expiresInSeconds": 300,
                        "resendCooldownSeconds": 60,
                        "message": "If an account exists for this email, a new verification code has been sent.",
                    }
                ),
                200,
            )
    elif purpose == "register":
        if not user or user.get("accountStatus") != "pending_verification":
            raise APIError("No pending registration found for this email address.", 400)
    else:  # login
        if not user or user.get("accountStatus") != "active":
            raise APIError("Please sign in with your email and password first.", 400)

    otp_result = issue_and_send_otp(
        email=email,
        user_id=str(user["_id"]),
        user_name=str(user.get("name") or ""),
        purpose=purpose,
        request_ip=_client_ip(),
        idempotency_key=_idempotency_key(body),
    )
    _handle_delivery_outcome(otp_result.delivery, purpose=purpose)

    return (
        jsonify(
            {
                "success": True,
                "purpose": purpose,
                "email": email,
                "expiresInSeconds": otp_result.expires_in_seconds,
                "resendCooldownSeconds": otp_result.resend_cooldown_seconds,
                "duplicateRequest": otp_result.duplicate,
                "message": "A new 6-digit verification code has been sent to your email.",
            }
        ),
        200,
    )


@auth_bp.get("/me")
@require_auth
def me():
    return jsonify({"success": True, "user": public_user(g.user)}), 200


@auth_bp.post("/logout")
def logout():
    resp = make_response(jsonify({"success": True, "message": "Logout successful"}), 200)
    clear_session_cookie(resp)
    return resp


@auth_bp.post("/forgot-password")
def forgot_password():
    body = request.get_json(silent=True) or {}
    email = str(body.get("email") or "").strip().lower()
    if not is_valid_email(email):
        raise APIError("Enter a valid email address.", 400)

    db = get_db()
    user = db.users.find_one({"email": email})
    expires_in = 300
    cooldown = 60

    if user and user.get("accountStatus") != "suspended":
        # Invalidate any previously issued password reset tokens/proofs immediately.
        db.users.update_one(
            {"_id": user["_id"]},
            {
                "$unset": {
                    "passwordResetToken": "",
                    "passwordResetExpires": "",
                    "passwordResetProofHash": "",
                    "passwordResetProofExpires": "",
                },
                "$set": {"updatedAt": utc_now()},
            },
        )
        otp_result = issue_and_send_otp(
            email=email,
            user_id=str(user["_id"]),
            user_name=str(user.get("name") or ""),
            purpose="reset_password",
            request_ip=_client_ip(),
            idempotency_key=_idempotency_key(body),
        )
        _handle_delivery_outcome(otp_result.delivery, purpose="reset_password")
        expires_in = otp_result.expires_in_seconds
        cooldown = otp_result.resend_cooldown_seconds

    return (
        jsonify(
            {
                "success": True,
                "requiresOtp": True,
                "purpose": "reset_password",
                "email": email,
                "expiresInSeconds": expires_in,
                "resendCooldownSeconds": cooldown,
                "message": "If an account exists for this email, a 6-digit password reset code has been sent.",
            }
        ),
        200,
    )


@auth_bp.post("/verify-reset-otp")
def verify_reset_otp():
    body = request.get_json(silent=True) or {}
    email = str(body.get("email") or "").strip().lower()
    otp_code = str(body.get("otp") or "").strip()

    verified = verify_otp_challenge(
        email=email,
        otp_code=otp_code,
        purpose="reset_password",
        request_ip=_client_ip(),
    )

    db = get_db()
    user = db.users.find_one({"email": verified["email"]})
    if not user:
        raise APIError("Account not found.", 404)

    raw_proof = secrets.token_hex(32)
    proof_hash = hashlib.sha256(raw_proof.encode("utf-8")).hexdigest()
    now = utc_now()
    db.users.update_one(
        {"_id": user["_id"]},
        {
            "$set": {
                "passwordResetProofHash": proof_hash,
                "passwordResetProofExpires": now + timedelta(minutes=10),
                "updatedAt": now,
            },
            "$unset": {"passwordResetToken": "", "passwordResetExpires": ""},
        },
    )

    return (
        jsonify(
            {
                "success": True,
                "verified": True,
                "resetToken": raw_proof,
                "expiresInSeconds": 600,
                "message": "Code verified. You can now create a new password.",
            }
        ),
        200,
    )


@auth_bp.post("/reset-password")
def reset_password():
    body = request.get_json(silent=True) or {}
    password = str(body.get("password") or "")
    if len(password) < 8:
        raise APIError("Choose a password with at least 8 characters.", 400)

    db = get_db()
    now = utc_now()
    user = None

    reset_token = str(body.get("resetToken") or body.get("token") or "").strip()
    if reset_token:
        token_hash = hashlib.sha256(reset_token.encode("utf-8")).hexdigest()
        user = db.users.find_one(
            {
                "$or": [
                    {"passwordResetProofHash": token_hash, "passwordResetProofExpires": {"$gt": now}},
                    {"passwordResetToken": token_hash, "passwordResetExpires": {"$gt": now}},
                ]
            }
        )
        if not user:
            raise APIError("This reset session is invalid or has expired. Please request a new code.", 400)
    else:
        email = str(body.get("email") or "").strip().lower()
        otp_code = str(body.get("otp") or "").strip()
        if not email or not otp_code:
            raise APIError("Provide a verified reset token or your email and 6-digit reset code.", 400)
        verified = verify_otp_challenge(
            email=email,
            otp_code=otp_code,
            purpose="reset_password",
            request_ip=_client_ip(),
        )
        user = db.users.find_one({"email": verified["email"]})
        if not user:
            raise APIError("Account not found.", 404)

    new_token_version = int(user.get("tokenVersion") or 0) + 1
    db.users.update_one(
        {"_id": user["_id"]},
        {
            "$set": {
                "password": _hash_password(password),
                "tokenVersion": new_token_version,
                "updatedAt": now,
            },
            "$unset": {
                "passwordResetToken": "",
                "passwordResetExpires": "",
                "passwordResetProofHash": "",
                "passwordResetProofExpires": "",
            },
        },
    )
    # Invalidate any lingering password-reset OTPs for this account.
    db.otpchallenges.update_many(
        {"email": user["email"], "purpose": "reset_password", "consumed": False, "invalidated": False},
        {"$set": {"invalidated": True, "updatedAt": now}},
    )

    resp = make_response(
        jsonify({"success": True, "message": "Password updated successfully. Please sign in with your new password."}),
        200,
    )
    clear_session_cookie(resp)
    return resp


@auth_bp.post("/google")
def google_login():
    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    if not client_id:
        raise APIError("Google sign-in is not configured.", 503)
    body = request.get_json(silent=True) or {}
    token = body.get("idToken")
    if not token:
        raise APIError("A Google identity token is required.", 400)
    try:
        profile = google_id_token.verify_oauth2_token(token, google_requests.Request(), client_id)
    except Exception as exc:
        raise APIError("Google could not verify this sign-in.", 401) from exc

    email = str(profile.get("email") or "").strip().lower()
    if not email or not profile.get("email_verified"):
        raise APIError("Google could not verify this account.", 401)

    db = get_db()
    user = db.users.find_one({"email": email})
    now = utc_now()
    if not user:
        user = {
            "name": profile.get("name") or email.split("@")[0],
            "email": email,
            "password": _hash_password(secrets.token_hex(32)),
            "avatar": profile.get("picture") or "",
            "authProvider": "google",
            "accountStatus": "active",
            "emailVerified": True,
            "tokenVersion": 0,
            "role": "user",
            "createdAt": now,
            "updatedAt": now,
        }
        user["_id"] = db.users.insert_one(user).inserted_id
    elif user.get("accountStatus") == "suspended":
        raise APIError("This account has been suspended.", 403)
    else:
        db.users.update_one(
            {"_id": user["_id"]},
            {
                "$set": {
                    "lastLogin": now,
                    "emailVerified": True,
                    "accountStatus": "active",
                    "authProvider": "google" if user.get("authProvider") == "local" else user.get("authProvider"),
                }
            },
        )
        user["emailVerified"] = True
        user["accountStatus"] = "active"
    return _issue_session_response(user, "Google sign-in successful", 200)


@auth_bp.post("/firebase")
def firebase_login():
    fb_auth = get_firebase_auth()
    if not fb_auth:
        raise APIError("Firebase Authentication is not configured on the server.", 503)
    body = request.get_json(silent=True) or {}
    id_tok = body.get("idToken")
    profile = body.get("profile") if isinstance(body.get("profile"), dict) else {}
    if not id_tok:
        raise APIError("A Firebase ID token is required.", 400)

    try:
        decoded = fb_auth.verify_id_token(id_tok, check_revoked=True)
    except Exception as exc:
        raise APIError("Firebase authentication could not be verified.", 401) from exc

    email = str(decoded.get("email") or profile.get("email") or "").strip().lower()
    if not email or decoded.get("email_verified") is False:
        raise APIError("A verified Firebase email is required.", 401)

    provider = "google" if (decoded.get("firebase") or {}).get("sign_in_provider") == "google.com" else "password"
    db = get_db()
    user = db.users.find_one({"firebaseUid": decoded["uid"]}) or db.users.find_one({"email": email})
    now = utc_now()

    if not user:
        user = {
            "name": profile.get("name") or decoded.get("name") or email.split("@")[0],
            "email": email,
            "password": _hash_password(secrets.token_hex(32)),
            "avatar": profile.get("avatar") or decoded.get("picture") or "",
            "firebaseUid": decoded["uid"],
            "authProvider": provider,
            "accountStatus": "active",
            "emailVerified": True,
            "tokenVersion": 0,
            "role": "user",
            "college": str(profile.get("college") or "").strip(),
            "course": str(profile.get("course") or "").strip(),
            "year": str(profile.get("year") or "").strip(),
            "lastLogin": now,
            "createdAt": now,
            "updatedAt": now,
        }
        user["_id"] = db.users.insert_one(user).inserted_id
    else:
        if user.get("firebaseUid") and user["firebaseUid"] != decoded["uid"]:
            raise APIError("This email is already linked to another sign-in provider.", 409)
        if user.get("accountStatus") == "suspended":
            raise APIError("This account has been suspended.", 403)
        updates: dict[str, object] = {
            "firebaseUid": decoded["uid"],
            "authProvider": provider,
            "emailVerified": True,
            "accountStatus": "active",
            "lastLogin": now,
            "updatedAt": now,
        }
        for key in ("college", "course", "year"):
            if profile.get(key):
                updates[key] = str(profile[key]).strip()
        if not user.get("name") and (profile.get("name") or decoded.get("name")):
            updates["name"] = profile.get("name") or decoded.get("name")
        if not user.get("avatar"):
            updates["avatar"] = profile.get("avatar") or decoded.get("picture") or ""
        db.users.update_one({"_id": user["_id"]}, {"$set": updates})
        user.update(updates)

    return _issue_session_response(user, "Firebase authentication successful", 200)
