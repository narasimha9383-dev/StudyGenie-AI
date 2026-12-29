"""JWT authentication, Firebase/Google verification, and route guards."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import Any, Callable

import jwt
from flask import g, request

from core.config import (
    get_admin_emails,
    get_jwt_expires_days,
    get_jwt_secret,
    get_session_cookie_name,
    get_session_cookie_samesite,
    get_session_cookie_secure,
)
from core.db import get_db, serialize_doc, to_object_id
from core.errors import APIError

_firebase_app = None

_SENSITIVE_USER_FIELDS = {
    "password",
    "passwordResetToken",
    "passwordResetExpires",
    "passwordResetProofHash",
    "passwordResetProofExpires",
}


def generate_token(user_id: Any, *, token_version: int = 0) -> str:
    secret = get_jwt_secret()
    if not secret:
        raise APIError("JWT_SECRET or SESSION_SECRET must be configured before issuing tokens.", 500)
    now = datetime.now(timezone.utc)
    payload = {
        "id": str(user_id),
        "tv": int(token_version or 0),
        "iat": now,
        "exp": now + timedelta(days=get_jwt_expires_days()),
    }
    return jwt.encode(payload, secret, algorithm="HS256")


def set_session_cookie(response, token: str) -> None:
    """Attach a secure HTTP-only session cookie to a Flask response."""
    max_age = get_jwt_expires_days() * 86400
    response.set_cookie(
        key=get_session_cookie_name(),
        value=token,
        max_age=max_age,
        httponly=True,
        secure=get_session_cookie_secure(),
        samesite=get_session_cookie_samesite(),
        path="/",
    )


def clear_session_cookie(response) -> None:
    """Clear the HTTP-only session cookie."""
    response.delete_cookie(
        key=get_session_cookie_name(),
        httponly=True,
        secure=get_session_cookie_secure(),
        samesite=get_session_cookie_samesite(),
        path="/",
    )


def decode_token(token: str) -> dict[str, Any]:
    secret = get_jwt_secret()
    if not secret:
        raise APIError("Authentication is not configured.", 500)
    try:
        return jwt.decode(token, secret, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise APIError("Invalid or expired token.", 401) from exc


def sanitize_user(user: dict[str, Any]) -> dict[str, Any]:
    """Return user document without password or reset token secrets."""
    cleaned = {
        k: v
        for k, v in user.items()
        if k not in _SENSITIVE_USER_FIELDS
    }
    serialized = serialize_doc(cleaned) or {}
    if "_id" in serialized and "id" not in serialized:
        serialized["id"] = serialized["_id"]
    return serialized


def is_admin_user(user: dict[str, Any]) -> bool:
    if not user:
        return False
    if str(user.get("role", "")).lower() == "admin":
        return True
    email = str(user.get("email", "")).strip().lower()
    return bool(email and email in get_admin_emails())


def public_user(user: dict[str, Any]) -> dict[str, Any]:
    uid = str(user["_id"])
    role = "admin" if is_admin_user(user) else user.get("role", "user")
    return {
        "_id": uid,
        "id": uid,
        "name": user.get("name", ""),
        "email": user.get("email", ""),
        "avatar": user.get("avatar", ""),
        "role": role,
        "authProvider": user.get("authProvider", "local"),
        "emailVerified": bool(user.get("emailVerified", user.get("accountStatus") != "pending_verification")),
        "accountStatus": user.get("accountStatus", "active"),
        "college": user.get("college", ""),
        "course": user.get("course", ""),
        "year": user.get("year", ""),
    }


def _extract_request_token() -> str:
    """Read auth token from HTTP-only session cookie first, then Bearer header."""
    cookie_token = (request.cookies.get(get_session_cookie_name()) or "").strip()
    if cookie_token:
        return cookie_token
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        return auth_header.split(" ", 1)[1].strip()
    return ""


def require_auth(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Authenticate requests via HTTP-only session cookie or Bearer JWT."""

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any):
        token = _extract_request_token()
        if not token:
            raise APIError("Access denied. No token provided.", 401)

        decoded = decode_token(token)
        user_id = decoded.get("id")
        if not user_id:
            raise APIError("Invalid or expired token.", 401)

        try:
            oid = to_object_id(user_id, "user id")
        except APIError as exc:
            raise APIError("Invalid or expired token.", 401) from exc

        user = get_db().users.find_one(
            {"_id": oid},
            {field: 0 for field in _SENSITIVE_USER_FIELDS},
        )
        if not user:
            raise APIError("User not found.", 401)
        if user.get("accountStatus") == "suspended":
            raise APIError("This account has been suspended.", 403)
        if user.get("accountStatus") == "pending_verification":
            raise APIError("Please verify your email address before signing in.", 403)
        if int(decoded.get("tv") or 0) != int(user.get("tokenVersion") or 0):
            raise APIError("Your session is no longer valid. Please sign in again.", 401)

        g.user = user
        g.user_id = str(user["_id"])
        g.user_oid = user["_id"]
        return fn(*args, **kwargs)

    return wrapper


def require_admin(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Require an authenticated administrator (role='admin' or ADMIN_EMAILS)."""

    @wraps(fn)
    @require_auth
    def wrapper(*args: Any, **kwargs: Any):
        if not is_admin_user(g.user):
            raise APIError("Administrator access is required.", 403)
        return fn(*args, **kwargs)

    return wrapper


def get_firebase_app():
    """Initialize and return the shared Firebase Admin app lazily from env vars."""
    global _firebase_app
    try:
        import firebase_admin
        from firebase_admin import credentials
    except Exception:
        return None

    if _firebase_app is not None:
        return _firebase_app

    if firebase_admin._apps:
        _firebase_app = firebase_admin.get_app()
        return _firebase_app

    service_account_json = os.getenv("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()
    project_id = os.getenv("FIREBASE_PROJECT_ID", "").strip()
    client_email = os.getenv("FIREBASE_CLIENT_EMAIL", "").strip()
    private_key = os.getenv("FIREBASE_PRIVATE_KEY", "").replace("\\n", "\n").strip()

    if not service_account_json and not (project_id and client_email and private_key):
        return None

    try:
        if service_account_json:
            cred = credentials.Certificate(json.loads(service_account_json))
        else:
            cred = credentials.Certificate(
                {
                    "type": "service_account",
                    "project_id": project_id,
                    "client_email": client_email,
                    "private_key": private_key,
                    "token_uri": "https://oauth2.googleapis.com/token",
                }
            )
        _firebase_app = firebase_admin.initialize_app(cred)
        return _firebase_app
    except Exception:
        return None


def get_firebase_auth():
    """Initialize Firebase Admin Auth lazily from environment configuration."""
    if get_firebase_app() is None:
        return None
    try:
        from firebase_admin import auth as fb_auth
        return fb_auth
    except Exception:
        return None


def get_firebase_messaging():
    """Initialize Firebase Cloud Messaging lazily from environment configuration."""
    if get_firebase_app() is None:
        return None
    try:
        from firebase_admin import messaging as fb_messaging
        return fb_messaging
    except Exception:
        return None
