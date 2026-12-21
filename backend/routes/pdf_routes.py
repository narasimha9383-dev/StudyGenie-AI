"""PDF upload, setup, status, download, and deletion routes (/api/pdf)."""

from __future__ import annotations

from flask import Blueprint, g, jsonify, make_response, request, send_file

from core.auth import require_auth
from core.db import serialize_doc
from services import pdf_service

pdf_bp = Blueprint("pdf", __name__, url_prefix="/api/pdf")


@pdf_bp.post("/upload")
@require_auth
def upload():
    pdf = pdf_service.upload_pdf(g.user_oid, request.files.get("pdf"))
    return jsonify(
        {
            "success": True,
            "message": "PDF uploaded successfully",
            "status": "uploaded",
            "pdfId": str(pdf["_id"]),
            "pdf": pdf_service.to_public_pdf(pdf),
        }
    ), 201


@pdf_bp.post("/<pdf_id>/setup")
@require_auth
def setup(pdf_id: str):
    body = request.get_json(silent=True) or {}
    result = pdf_service.setup_pdf(pdf_id, g.user_oid, body)
    return jsonify(
        {
            "success": True,
            "status": "processing",
            "message": "PDF uploaded successfully. AI processing has started.",
            "pdf": pdf_service.to_public_pdf(result["pdf"]),
            "learningPlan": serialize_doc(result["learningPlan"]),
            "generated": result["generated"],
            "pipeline": result["pipeline"],
        }
    ), 202


@pdf_bp.get("/")
@pdf_bp.get("")
@require_auth
def list_pdfs():
    return jsonify(pdf_service.get_all_pdfs(g.user_oid)), 200


@pdf_bp.get("/<pdf_id>/download")
@require_auth
def download(pdf_id: str):
    file_path, download_name = pdf_service.get_pdf_download(pdf_id, g.user_oid)
    response = make_response(send_file(file_path, as_attachment=True, download_name=download_name, mimetype="application/pdf"))
    response.headers["Cache-Control"] = "private, no-store"
    return response


@pdf_bp.get("/<pdf_id>/processing")
@require_auth
def processing_status(pdf_id: str):
    status = pdf_service.get_processing_status(pdf_id, g.user_oid)
    return jsonify({"success": True, **status}), 200


@pdf_bp.get("/<pdf_id>")
@require_auth
def get_pdf(pdf_id: str):
    pdf = pdf_service.get_pdf_by_id(pdf_id, g.user_oid)
    return jsonify(pdf_service.to_public_pdf(pdf)), 200


@pdf_bp.delete("/<pdf_id>")
@require_auth
def delete_pdf(pdf_id: str):
    return jsonify(pdf_service.delete_pdf(pdf_id, g.user_oid)), 200
