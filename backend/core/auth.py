"""JWT authentication, Firebase/Google verification, and route guards."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from functools import wraps
from typing import Any, Callable

import jwt
from flask import g, request

from core.config import get_jwt_expires_days, get_jwt_secret
from core.db import get_db, serialize_doc, to_object_id
from core.errors import APIError

_firebase_app = None


def generate_token(user_id: Any) -> str:
    secret = get_jwt_secret()
    if not secret:
        raise APIError("JWT_SECRET must be configured before issuing tokens.", 500)
    now = datetime.now(timezone.utc)
    payload = {
        "id": str(user_id),
        "iat": now,
        "exp": now + timedelta(days=get_jwt_expires_days()),
    }
    return jwt.encode(payload, secret, algorithm="HS256")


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
        if k not in {"password", "passwordResetToken", "passwordResetExpires"}
    }
    serialized = serialize_doc(cleaned) or {}
    if "_id" in serialized and "id" not in serialized:
        serialized["id"] = serialized["_id"]
    return serialized


def public_user(user: dict[str, Any]) -> dict[str, Any]:
    uid = str(user["_id"])
    return {
        "_id": uid,
        "id": uid,
        "name": user.get("name", ""),
        "email": user.get("email", ""),
        "avatar": user.get("avatar", ""),
        "role": user.get("role", "user"),
        "authProvider": user.get("authProvider", "local"),
        "college": user.get("college", ""),
        "course": user.get("course", ""),
        "year": user.get("year", ""),
    }


def require_auth(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Express-compatible Bearer JWT authentication middleware."""

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any):
        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            raise APIError("Access denied. No token provided.", 401)

        token = auth_header.split(" ", 1)[1].strip()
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
            {"password": 0, "passwordResetToken": 0, "passwordResetExpires": 0},
        )
        if not user:
            raise APIError("User not found.", 401)

        g.user = user
        g.user_id = str(user["_id"])
        g.user_oid = user["_id"]
        return fn(*args, **kwargs)

    return wrapper


def get_firebase_auth():
    """Initialize Firebase Admin Auth lazily from environment configuration."""
    global _firebase_app
    try:
        import firebase_admin
        from firebase_admin import auth as fb_auth, credentials
    except Exception:
        return None

    if _firebase_app is not None:
        return fb_auth

    if firebase_admin._apps:
        _firebase_app = firebase_admin.get_app()
        return fb_auth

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
        return fb_auth
    except Exception:
        return None
