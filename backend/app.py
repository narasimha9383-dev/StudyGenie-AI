"""StudyGenie-AI Flask Backend Application."""

from __future__ import annotations

import atexit
import logging
import os
import re
import signal
import sys
import threading
from pathlib import Path

# Ensure backend/ is importable regardless of the caller's working directory.
BACKEND_ROOT = Path(__file__).resolve().parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from flask import Flask, jsonify
from flask_cors import CORS

from core.blob_storage import is_blob_enabled
from core.config import CHROMA_PERSIST_DIR, get_ai_gateway_model, get_port, is_pgvector_enabled
from core.db import close_db, get_db_backend_name, init_db
from core.errors import register_error_handlers
from routes.admin_email_routes import admin_email_bp
from routes.auth_routes import auth_bp
from routes.chat_routes import chat_bp
from routes.flashcard_routes import flashcard_bp
from routes.note_routes import note_bp
from routes.notification_routes import notification_bp
from routes.pdf_routes import pdf_bp
from routes.planner_routes import planner_bp
from routes.quiz_routes import quiz_bp
from routes.user_routes import user_bp
from services.rag_bridge import get_configured_provider

logging.basicConfig(
    level=getattr(logging, os.getenv("AI_LOG_LEVEL", "INFO").upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("StudyGenie.Flask")


def _allowed_origins():
    configured = [
        o.strip().rstrip("/")
        for o in os.getenv("FRONTEND_URL", "").split(",")
        if o.strip()
    ]
    defaults = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5174",
        "http://localhost:4173",
        "http://127.0.0.1:4173",
    ]
    origins = list(dict.fromkeys(defaults + configured))
    if os.getenv("NODE_ENV", "development") != "production" and os.getenv("FLASK_ENV", "development") != "production":
        origins.append(re.compile(r"^https?://(localhost|127\.0\.0\.1|\[::1\]):\d+$"))
    return origins


def _active_model_name(provider: str | None = None) -> str:
    if (provider or get_configured_provider()) == "gateway":
        return get_ai_gateway_model()
    return os.getenv("LOCAL_LLM_MODEL", "Qwen/Qwen3.5-0.8B").strip() or "Qwen/Qwen3.5-0.8B"


def create_app(*, testing: bool = False) -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 105 * 1024 * 1024
    app.config["TESTING"] = testing

    CORS(app, origins=_allowed_origins(), supports_credentials=True)
    register_error_handlers(app)

    for bp in (auth_bp, admin_email_bp, pdf_bp, user_bp, chat_bp, note_bp, notification_bp, quiz_bp, flashcard_bp, planner_bp):
        app.register_blueprint(bp)

    @app.get("/")
    def index():
        return "StudyGenie AI Flask Backend is Running", 200

    @app.get("/api/health")
    def health():
        provider = get_configured_provider()
        return jsonify(
            {
                "success": True,
                "status": "ok",
                "backend": "flask",
                "db_backend": get_db_backend_name(),
                "llm_provider": provider,
                "llm_model": _active_model_name(provider),
                "vector_store": "pgvector" if is_pgvector_enabled() else "chroma",
                "blob_storage": is_blob_enabled(),
                "chroma_dir": CHROMA_PERSIST_DIR,
            }
        ), 200

    return app


# WSGI entrypoint for Vercel Functions / Gunicorn (`app:app`).
app = create_app()


def main() -> None:
    try:
        init_db()
        logger.info("%s connected.", get_db_backend_name())
    except Exception as exc:
        logger.error("Server startup aborted because database (%s) is unavailable: %s", get_db_backend_name(), exc)
        raise SystemExit(1) from exc

    def _shutdown(*_args) -> None:
        close_db()

    atexit.register(_shutdown)
    signal.signal(signal.SIGINT, lambda *_: (_shutdown(), sys.exit(0)))
    signal.signal(signal.SIGTERM, lambda *_: (_shutdown(), sys.exit(0)))

    app = create_app()
    if os.getenv("STUDYGENIE_WARMUP_ON_START", "true").strip().lower() != "false":
        def _warmup_rag() -> None:
            try:
                from services.rag_bridge import _get_rag_service

                rag = _get_rag_service()
                reranker = getattr(rag, "reranker_service", None)
                if reranker is not None and hasattr(reranker, "_get_model"):
                    reranker._get_model()
                logger.info("RAG warmup completed.")
            except Exception as exc:
                logger.warning("RAG warmup skipped: %s", exc)

        threading.Thread(target=_warmup_rag, name="rag-warmup", daemon=True).start()

    port = get_port()
    logger.info("Flask server running on port %d", port)
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
