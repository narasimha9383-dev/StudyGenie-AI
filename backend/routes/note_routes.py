"""Notes and generated study-material PDF routes (/api/notes)."""

from __future__ import annotations

import base64
import io
import logging
import re
import threading
from pathlib import Path

from flask import Blueprint, g, jsonify, request, send_file

from core.auth import require_auth
from core.blob_storage import download_bytes, is_blob_enabled
from core.config import IS_VERCEL
from core.db import get_db, serialize_doc, to_object_id, utc_now
from core.errors import APIError
from services import materials_service

logger = logging.getLogger("StudyGenie.NotesRoutes")

note_bp = Blueprint("notes", __name__, url_prefix="/api/notes")


@note_bp.post("/generate")
@require_auth
def generate_notes():
    body = request.get_json(silent=True) or {}
    pdf_id = body.get("pdfId")
    if not pdf_id:
        return jsonify({"success": False, "message": "PDF ID is required"}), 400
    note = materials_service.generate_notes_record(pdf_id, g.user_oid)
    try:
        from services.notification_service import notify_material_prepared

        notify_material_prepared(
            g.user_oid,
            kind="notes",
            item_title=note.get("title") or "Study Notes",
            route="/notes",
            metadata={"noteId": str(note.get("_id") or "")},
        )
    except Exception:
        pass
    return jsonify({"success": True, "notes": serialize_doc(note)}), 200


@note_bp.post("/generate-pdf")
@require_auth
def generate_pdf():
    if request.content_type and "multipart/form-data" in request.content_type:
        form = request.form
        raw_pdf_id = form.get("rawPdfId")
        question_pdf_id = form.get("questionPdfId") or None
        question_text = form.get("questionText", "")
        generation_type = form.get("generationType", "qa")
        count_raw = form.get("count")
        image_files = request.files.getlist("questionImages")[:10]
    else:
        body = request.get_json(silent=True) or {}
        raw_pdf_id = body.get("rawPdfId")
        question_pdf_id = body.get("questionPdfId") or None
        question_text = body.get("questionText", "")
        generation_type = body.get("generationType", "qa")
        count_raw = body.get("count")
        image_files = []

    if generation_type not in {"notes", "qa", "quiz", "10_mark"}:
        return jsonify({"success": False, "message": "Invalid generation type."}), 400
    if not raw_pdf_id:
        return jsonify({"success": False, "message": "A Raw Context PDF is required."}), 400
    if not isinstance(question_text, str) or len(question_text) > 20000:
        return jsonify({"success": False, "message": "Question text is too long."}), 400
    if generation_type == "10_mark" and not question_text.strip():
        return jsonify({"success": False, "message": "A question is required for a 10-mark answer."}), 400

    requested_count = None
    if count_raw is not None and str(count_raw).strip():
        try:
            parsed = int(count_raw)
            if parsed > 0:
                requested_count = parsed
        except (TypeError, ValueError):
            pass

    question_images: list[str] = []
    question_inputs: list[dict[str, str]] = []
    if question_text.strip():
        question_inputs.append({"type": "text", "value": question_text.strip()})
    for img in image_files:
        if not img or not img.filename:
            continue
        mime = img.mimetype or "image/png"
        if mime not in {"image/png", "image/jpeg", "image/webp"}:
            raise APIError("Question image must be PNG, JPG, JPEG, or WEBP.", 400)
        raw_bytes = img.read()
        if len(raw_bytes) > 10 * 1024 * 1024:
            raise APIError("Question image exceeds 10 MB limit.", 400)
        question_inputs.append({"type": "image", "file": img.filename})
        question_images.append(f"data:{mime};base64,{base64.b64encode(raw_bytes).decode('ascii')}")

    title_map = {
        "quiz": "StudyGenie AI Quiz",
        "notes": "StudyGenie AI Study Notes",
        "10_mark": "StudyGenie AI Exam Answer (10 Marks)",
        "qa": "StudyGenie AI Questions & Answers",
    }
    raw_oid = to_object_id(raw_pdf_id, "rawPdfId")
    q_oid = to_object_id(question_pdf_id, "questionPdfId") if question_pdf_id else None
    now = utc_now()

    db = get_db()
    note_doc = {
        "user": g.user_oid,
        "pdf": raw_oid,
        "rawPdf": raw_oid,
        "generationType": generation_type,
        "questionInputs": question_inputs,
        "title": title_map[generation_type],
        "content": "Generation is in progress.",
        "status": "processing",
        "createdAt": now,
        "updatedAt": now,
    }
    if q_oid is not None:
        note_doc["questionPdf"] = q_oid

    res = db.notes.insert_one(note_doc)
    note_oid = res.inserted_id
    download_url = f"/api/notes/{note_oid}/download"
    db.notes.update_one({"_id": note_oid}, {"$set": {"downloadUrl": download_url}})

    user_oid = g.user_oid

    def _run_job() -> None:
        try:
            if generation_type == "10_mark":
                generated = materials_service.generate_exam_answer_pdf(
                    raw_pdf_id=raw_pdf_id,
                    question_text=question_text,
                    user_oid=user_oid,
                )
            else:
                generated = materials_service.generate_question_answer_pdf(
                    raw_pdf_id=raw_pdf_id,
                    question_pdf_id=question_pdf_id,
                    question_text=question_text,
                    question_images=question_images,
                    user_oid=user_oid,
                    generation_type=generation_type,
                    count=requested_count,
                    note_oid=note_oid,
                )
            update_fields = {
                "content": generated["content"],
                "pdfPath": generated["filePath"],
                "status": "completed",
                "generatedNotes": generated.get("notes") or {},
                "questions": generated.get("questions") or [],
                "sourcePages": generated.get("sourcePages") or [],
                "processing": generated.get("processing") or {},
                "updatedAt": utc_now(),
            }
            if generated.get("blobUrl"):
                update_fields["blobUrl"] = generated["blobUrl"]
            if generated.get("blobPathname"):
                update_fields["blobPathname"] = generated["blobPathname"]
            db.notes.update_one(
                {"_id": note_oid, "user": user_oid},
                {
                    "$set": update_fields,
                    "$unset": {"error": ""},
                },
            )
            try:
                from services.notification_service import notify_material_prepared

                kind_key = "quiz_pdf" if generation_type == "quiz" else generation_type
                notify_material_prepared(
                    user_oid,
                    kind=kind_key,
                    item_title=title_map.get(generation_type, "Study Material"),
                    route="/notes",
                    metadata={"noteId": str(note_oid)},
                )
            except Exception as notif_exc:
                logger.warning("Material ready notification skipped: %s", notif_exc)
        except Exception as exc:
            logger.exception("Notes generation failed for %s", note_oid)
            err_code = getattr(exc, "code", None) or "GENERATION_FAILED"
            err_status = int(getattr(exc, "status_code", 502) or 502)
            db.notes.update_one(
                {"_id": note_oid, "user": user_oid},
                {
                    "$set": {
                        "status": "failed",
                        "error": {"code": err_code, "status": err_status, "message": str(exc)[:500]},
                        "updatedAt": utc_now(),
                    }
                },
            )

    if IS_VERCEL:
        _run_job()
        saved = db.notes.find_one({"_id": note_oid, "user": user_oid}) or {}
        final_status = str(saved.get("status") or "failed")
        saved_err = saved.get("error") or {}
        http_status = 200 if final_status == "completed" else int(saved_err.get("status") or 502)
        err_msg = str(saved_err.get("message") or "Study material generation failed. Please try again.")
        return jsonify(
            {
                "success": final_status != "failed",
                "status": final_status,
                "noteId": str(note_oid),
                "downloadUrl": download_url if final_status == "completed" else None,
                "message": "" if final_status == "completed" else err_msg,
                "error": serialize_doc(saved_err) if final_status == "failed" else None,
                "createdAt": serialize_doc({"d": now})["d"],
            }
        ), http_status

    threading.Thread(target=_run_job, daemon=True).start()
    return jsonify(
        {
            "success": True,
            "status": "processing",
            "noteId": str(note_oid),
            "downloadUrl": download_url,
            "createdAt": serialize_doc({"d": now})["d"],
        }
    ), 202


@note_bp.get("/<note_id>/status")
@require_auth
def status(note_id: str):
    note_oid = to_object_id(note_id, "note id")
    note = get_db().notes.find_one({"_id": note_oid, "user": g.user_oid})
    if not note:
        return jsonify({"success": False, "message": "Generated study material not found."}), 404
    completed = note.get("status") == "completed"
    return jsonify(
        {
            "success": note.get("status") != "failed",
            "noteId": str(note["_id"]),
            "status": note.get("status"),
            "error": serialize_doc(note.get("error")),
            "content": note.get("content") if completed else None,
            "notes": serialize_doc(note.get("generatedNotes")) if completed else None,
            "questions": serialize_doc(note.get("questions") or []) if completed else [],
            "sourcePages": serialize_doc(note.get("sourcePages") or []) if completed else [],
            "processing": serialize_doc(note.get("processing")),
            "downloadUrl": note.get("downloadUrl") if completed else None,
            "createdAt": serialize_doc({"d": note.get("createdAt")})["d"],
        }
    ), 200


@note_bp.get("/")
@note_bp.get("")
@require_auth
def list_notes():
    rows = materials_service.list_generated_notes(g.user_oid)
    return jsonify({"success": True, "notes": serialize_doc(rows)}), 200


@note_bp.get("/<note_id>/download")
@require_auth
def download(note_id: str):
    note_oid = to_object_id(note_id, "note id")
    note = get_db().notes.find_one(
        {"_id": note_oid, "user": g.user_oid},
        {"pdfPath": 1, "blobUrl": 1, "blobPathname": 1, "title": 1},
    )
    if not note:
        return jsonify({"success": False, "message": "Generated PDF not found."}), 404
    safe = re.sub(r"[^a-z0-9_-]+", "-", str(note.get("title") or "studygenie-notes"), flags=re.I)
    pdf_path = note.get("pdfPath")
    if pdf_path and Path(pdf_path).is_file():
        return send_file(pdf_path, as_attachment=True, download_name=f"{safe}.pdf", mimetype="application/pdf")
    blob_ref = note.get("blobUrl") or note.get("blobPathname")
    if blob_ref and is_blob_enabled():
        data = download_bytes(blob_ref)
        return send_file(io.BytesIO(data), as_attachment=True, download_name=f"{safe}.pdf", mimetype="application/pdf")
    return jsonify({"success": False, "message": "Generated PDF not found."}), 404


@note_bp.get("/<pdf_id>")
@require_auth
def get_notes_by_pdf(pdf_id: str):
    notes = materials_service.get_notes(pdf_id, g.user_oid)
    return jsonify({"success": True, "notes": serialize_doc(notes)}), 200


@note_bp.delete("/<note_id>")
@require_auth
def delete_note(note_id: str):
    return jsonify({"success": True, **materials_service.delete_note(note_id, g.user_oid)}), 200
