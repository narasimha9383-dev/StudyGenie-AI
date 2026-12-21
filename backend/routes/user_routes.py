"""User profile, analytics, and leaderboard routes (/api/user)."""

from __future__ import annotations

from flask import Blueprint, g, jsonify, request
from pymongo import ReturnDocument

from core.auth import require_auth, sanitize_user
from core.db import get_db, utc_now
from core.errors import APIError
from services.leaderboard_service import get_leaderboard
from services.pdf_service import delete_pdf

user_bp = Blueprint("user", __name__, url_prefix="/api/user")


@user_bp.get("/profile")
@require_auth
def get_profile():
    return jsonify({"success": True, "user": sanitize_user(g.user)}), 200


@user_bp.put("/profile")
@require_auth
def update_profile():
    body = request.get_json(silent=True) or {}
    updates: dict[str, object] = {"updatedAt": utc_now()}
    for field in ("name", "avatar", "college", "course", "year"):
        if field in body and body[field] is not None:
            updates[field] = str(body[field]).strip()
    if isinstance(body.get("learningPreferences"), dict):
        prefs = body["learningPreferences"]
        updates["learningPreferences"] = {
            "level": str(prefs.get("level") or (g.user.get("learningPreferences") or {}).get("level") or "Intermediate"),
            "explanationStyle": str(prefs.get("explanationStyle") or (g.user.get("learningPreferences") or {}).get("explanationStyle") or "Like a Teacher"),
            "outputLanguage": str(prefs.get("outputLanguage") or (g.user.get("learningPreferences") or {}).get("outputLanguage") or "English"),
            "aiPersonality": str(prefs.get("aiPersonality") or (g.user.get("learningPreferences") or {}).get("aiPersonality") or "Friendly Teacher"),
        }

    updated = get_db().users.find_one_and_update(
        {"_id": g.user_oid},
        {"$set": updates},
        projection={"password": 0, "passwordResetToken": 0, "passwordResetExpires": 0},
        return_document=ReturnDocument.AFTER,
    )
    if not updated:
        raise APIError("User not found", 404)
    return jsonify({"success": True, "message": "Profile updated successfully", "user": sanitize_user(updated)}), 200


@user_bp.delete("/profile")
@require_auth
def delete_profile():
    db = get_db()
    for pdf in list(db.pdfs.find({"user": g.user_oid}, {"_id": 1})):
        delete_pdf(str(pdf["_id"]), g.user_oid)
    db.chats.delete_many({"user": g.user_oid})
    db.plannertasks.delete_many({"user": g.user_oid})
    db.users.delete_one({"_id": g.user_oid})
    return jsonify({"success": True, "message": "Account deleted successfully"}), 200


@user_bp.get("/leaderboard")
@require_auth
def leaderboard():
    result = get_leaderboard(
        user_id=g.user_id,
        period=request.args.get("period", "weekly"),
        subject=request.args.get("subject", "all"),
    )
    return jsonify({"success": True, **result}), 200


@user_bp.get("/analytics")
@require_auth
def analytics():
    db = get_db()
    pdfs = db.pdfs.count_documents({"user": g.user_oid})
    notes = db.notes.count_documents({"user": g.user_oid})
    quizzes = db.quizzes.count_documents({"user": g.user_oid})
    flashcards = db.flashcards.count_documents({"user": g.user_oid})
    learned_cards = db.flashcards.count_documents({"user": g.user_oid, "isLearned": True})
    chats = db.chats.count_documents({"user": g.user_oid})
    progress = round((learned_cards / flashcards) * 100) if flashcards else 0
    return jsonify(
        {
            "success": True,
            "analytics": {
                "pdfs": pdfs,
                "notes": notes,
                "quizzes": quizzes,
                "flashcards": flashcards,
                "learnedCards": learned_cards,
                "chats": chats,
                "flashcardProgress": progress,
            },
        }
    ), 200
