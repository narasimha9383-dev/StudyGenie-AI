"""Authentication routes (/api/auth)."""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import smtplib
from datetime import timedelta
from email.message import EmailMessage

import bcrypt
from flask import Blueprint, jsonify, request
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token as google_id_token

from core.auth import generate_token, get_firebase_auth, public_user
from core.db import get_db, utc_now
from core.errors import APIError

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


@auth_bp.post("/register")
def register():
    body = request.get_json(silent=True) or {}
    name = str(body.get("name") or "").strip()
    email = str(body.get("email") or "").strip().lower()
    password = str(body.get("password") or "")

    if len(name) < 2 or not re.match(r"^\S+@\S+\.\S+$", email) or len(password) < 8:
        raise APIError("Provide a name, valid email, and a password with at least 8 characters.", 400)

    db = get_db()
    if db.users.find_one({"email": email}):
        raise APIError("User already exists", 409)

    now = utc_now()
    user_doc = {
        "name": name,
        "email": email,
        "password": _hash_password(password),
        "authProvider": "local",
        "accountStatus": "active",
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
    user_doc["_id"] = res.inserted_id
    return jsonify({"message": "User registered successfully", "user": public_user(user_doc), "token": generate_token(user_doc["_id"])}), 201


@auth_bp.post("/login")
def login():
    body = request.get_json(silent=True) or {}
    email = str(body.get("email") or "").strip().lower()
    password = str(body.get("password") or "")
    if not email or not password:
        raise APIError("Email and password are required.", 400)

    db = get_db()
    user = db.users.find_one({"email": email})
    if not user or not _check_password(password, user.get("password", "")):
        raise APIError("Invalid email or password", 401)
    if user.get("accountStatus") == "suspended":
        raise APIError("This account has been suspended.", 403)

    db.users.update_one({"_id": user["_id"]}, {"$set": {"lastLogin": utc_now()}})
    return jsonify({"message": "Login successful", "user": public_user(user), "token": generate_token(user["_id"])}), 200


@auth_bp.post("/logout")
def logout():
    return jsonify({"message": "Logout successful"}), 200


@auth_bp.post("/forgot-password")
def forgot_password():
    body = request.get_json(silent=True) or {}
    email = str(body.get("email") or "").strip().lower()
    db = get_db()
    user = db.users.find_one({"email": email})
    dev_token = None

    if user:
        raw_token = secrets.token_hex(32)
        token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        db.users.update_one(
            {"_id": user["_id"]},
            {"$set": {"passwordResetToken": token_hash, "passwordResetExpires": utc_now() + timedelta(minutes=15)}},
        )
        smtp_host = os.getenv("SMTP_HOST", "").strip()
        smtp_user = os.getenv("SMTP_USER", "").strip()
        smtp_pass = os.getenv("SMTP_PASS", "").strip()
        frontend_url = os.getenv("FRONTEND_URL", "").strip()
        if smtp_host and smtp_user and smtp_pass and frontend_url and "example.com" not in smtp_host:
            reset_url = f"{frontend_url.rstrip('/')}/reset-password/{raw_token}"
            msg = EmailMessage()
            msg["Subject"] = "Reset your StudyGenie AI password"
            msg["From"] = os.getenv("SMTP_FROM", smtp_user)
            msg["To"] = user["email"]
            msg.set_content(f"Reset your password within 15 minutes: {reset_url}")
            with smtplib.SMTP(smtp_host, int(os.getenv("SMTP_PORT", "587"))) as server:
                server.starttls()
                server.login(smtp_user, smtp_pass)
                server.send_message(msg)
        elif os.getenv("NODE_ENV", "development") != "production" and os.getenv("FLASK_ENV", "development") != "production":
            dev_token = raw_token

    payload = {"message": "If an account exists for this email, a reset link has been sent."}
    if dev_token:
        payload["developmentToken"] = dev_token
    return jsonify(payload), 200


@auth_bp.post("/reset-password")
def reset_password():
    body = request.get_json(silent=True) or {}
    token = str(body.get("token") or "").strip()
    password = str(body.get("password") or "")
    if not token or len(password) < 8:
        raise APIError("Use a valid reset link and a password with at least 8 characters.", 400)

    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    db = get_db()
    user = db.users.find_one({"passwordResetToken": token_hash, "passwordResetExpires": {"$gt": utc_now()}})
    if not user:
        raise APIError("This reset link is invalid or has expired.", 400)

    db.users.update_one(
        {"_id": user["_id"]},
        {
            "$set": {"password": _hash_password(password), "updatedAt": utc_now()},
            "$unset": {"passwordResetToken": "", "passwordResetExpires": ""},
        },
    )
    return jsonify({"message": "Password updated successfully. Please sign in."}), 200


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
            {"$set": {"lastLogin": now, "authProvider": "google" if user.get("authProvider") == "local" else user.get("authProvider")}},
        )
    return jsonify({"message": "Google sign-in successful", "user": public_user(user), "token": generate_token(user["_id"])}), 200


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

    return jsonify({"message": "Firebase authentication successful", "user": public_user(user), "token": generate_token(user["_id"])}), 200
