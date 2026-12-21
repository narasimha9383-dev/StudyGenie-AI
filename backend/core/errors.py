"""Structured API error handling for the Flask backend."""

from __future__ import annotations

import logging
from flask import Flask, jsonify
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

logger = logging.getLogger("StudyGenie.Flask")


class APIError(Exception):
    """Application error mapped directly to a JSON HTTP response."""

    def __init__(
        self,
        message: str,
        status_code: int = 400,
        code: str | None = None,
        expose: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.expose = expose if expose is not None else status_code < 500


def register_error_handlers(app: Flask) -> None:
    """Register JSON error handlers preserving frontend error contracts."""

    @app.errorhandler(APIError)
    def handle_api_error(error: APIError):
        payload = {
            "success": False,
            "message": error.message if (error.status_code < 500 or error.expose) else "Something went wrong. Please try again.",
        }
        if error.code:
            payload["code"] = error.code
        return jsonify(payload), error.status_code

    @app.errorhandler(RequestEntityTooLarge)
    def handle_too_large(_error):
        return jsonify({"success": False, "message": "Request body or uploaded file is too large."}), 413

    @app.errorhandler(HTTPException)
    def handle_http_exception(error: HTTPException):
        status = error.code or 500
        message = error.description if status < 500 else "Something went wrong. Please try again."
        if status == 404:
            message = "Route not found."
        return jsonify({"success": False, "message": message}), status

    @app.errorhandler(Exception)
    def handle_unexpected_error(error: Exception):
        logger.exception("Unhandled Flask error: %s", error)
        return jsonify({"success": False, "message": "Something went wrong. Please try again."}), 500
