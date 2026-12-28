"""Central configuration for the StudyGenie-AI Flask backend."""

from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = BACKEND_ROOT.parent

# Load backend/.env once at startup before reading configuration.
_ENV_FILE = BACKEND_ROOT / ".env"
if _ENV_FILE.exists():
    load_dotenv(_ENV_FILE)
else:
    load_dotenv()


IS_VERCEL = bool(os.getenv("VERCEL"))


def resolve_chroma_directory() -> str:
    """Resolve a single canonical ChromaDB directory regardless of cwd."""
    if IS_VERCEL:
        return "/tmp/studygenie-chroma"
    raw = os.getenv("CHROMA_PERSIST_DIRECTORY", "").strip()
    if raw:
        candidate = Path(raw).expanduser()
        if candidate.is_absolute():
            return str(candidate.resolve())
        # Prefer project-root relative store if it already exists, else backend-relative.
        project_rel = (PROJECT_ROOT / candidate).resolve()
        backend_rel = (BACKEND_ROOT / candidate).resolve()
        if project_rel.exists():
            return str(project_rel)
        if backend_rel.exists():
            return str(backend_rel)
        return str(project_rel)
    return str((PROJECT_ROOT / "vector_db" / "chroma").resolve())


# Ensure downstream AI modules see the resolved absolute Chroma directory.
CHROMA_PERSIST_DIR = resolve_chroma_directory()
os.environ["CHROMA_PERSIST_DIRECTORY"] = CHROMA_PERSIST_DIR

UPLOAD_ROOT = Path("/tmp/studygenie-uploads") if IS_VERCEL else (BACKEND_ROOT / "uploads").resolve()
PDF_UPLOAD_DIR = UPLOAD_ROOT / "pdfs"
GENERATED_UPLOAD_DIR = UPLOAD_ROOT / "generated"
OCR_UPLOAD_DIR = UPLOAD_ROOT / "ocr"
FIGURES_UPLOAD_DIR = UPLOAD_ROOT / "figures"

for _directory in (
    PDF_UPLOAD_DIR,
    GENERATED_UPLOAD_DIR,
    OCR_UPLOAD_DIR,
    FIGURES_UPLOAD_DIR,
):
    _directory.mkdir(parents=True, exist_ok=True)


def get_port() -> int:
    try:
        return int(os.getenv("PORT", "5000"))
    except (TypeError, ValueError):
        return 5000


def get_mongo_uri() -> str:
    return (
        os.getenv("MONGO_URI", "")
        or os.getenv("MONGODB_URI", "")
        or "mongodb://127.0.0.1:27017/studygenie-ai"
    ).strip()


def get_database_url() -> str:
    return os.getenv("DATABASE_URL", "").strip()


def is_postgres_enabled() -> bool:
    url = get_database_url().lower()
    return url.startswith("postgresql://") or url.startswith("postgres://")


def is_pgvector_enabled() -> bool:
    backend = os.getenv("VECTOR_STORE_BACKEND", "").strip().lower()
    if backend == "chroma":
        return False
    if backend == "pgvector":
        return is_postgres_enabled()
    return IS_VERCEL and is_postgres_enabled()


def get_ai_gateway_model() -> str:
    explicit = os.getenv("AI_GATEWAY_MODEL", "").strip()
    if explicit:
        return explicit
    if os.getenv("GEMINI_API_KEY", "").strip() or "generativelanguage.googleapis.com" in os.getenv("AI_GATEWAY_BASE_URL", "").lower():
        return "gemini-3.5-flash-lite"
    return "google/gemini-2.5-flash-lite"


def get_ai_gateway_embedding_model() -> str:
    explicit = os.getenv("AI_GATEWAY_EMBEDDING_MODEL", "").strip()
    if explicit:
        return explicit
    if os.getenv("GEMINI_API_KEY", "").strip() or "generativelanguage.googleapis.com" in os.getenv("AI_GATEWAY_BASE_URL", "").lower():
        return "gemini-embedding-001"
    return "openai/text-embedding-3-small"


def get_pgvector_dimension() -> int:
    try:
        return max(1, int(os.getenv("PGVECTOR_DIMENSION", "1536")))
    except (TypeError, ValueError):
        return 1536


def get_embedding_provider_info() -> tuple[str, int]:
    if is_pgvector_enabled():
        return get_ai_gateway_embedding_model(), get_pgvector_dimension()
    try:
        local_dim = max(1, int(os.getenv("VECTOR_DIMENSION", "384")))
    except (TypeError, ValueError):
        local_dim = 384
    return os.getenv("EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2").strip(), local_dim


def get_jwt_secret() -> str:
    return (os.getenv("JWT_SECRET", "") or os.getenv("SESSION_SECRET", "")).strip()


def get_otp_hash_secret() -> str:
    return (
        os.getenv("OTP_HASH_SECRET", "")
        or os.getenv("SESSION_SECRET", "")
        or os.getenv("JWT_SECRET", "")
    ).strip()


def is_production_env() -> bool:
    return (
        os.getenv("FLASK_ENV", "").strip().lower() == "production"
        or os.getenv("NODE_ENV", "").strip().lower() == "production"
        or IS_VERCEL
    )


def get_session_cookie_name() -> str:
    return os.getenv("SESSION_COOKIE_NAME", "studygenie_session").strip() or "studygenie_session"


def get_session_cookie_secure() -> bool:
    raw = os.getenv("SESSION_COOKIE_SECURE", "").strip().lower()
    if raw in {"true", "1", "yes"}:
        return True
    if raw in {"false", "0", "no"}:
        return False
    return is_production_env()


def get_session_cookie_samesite() -> str:
    raw = os.getenv("SESSION_COOKIE_SAMESITE", "Lax").strip().capitalize()
    return raw if raw in {"Lax", "Strict", "None"} else "Lax"


def get_admin_emails() -> set[str]:
    raw = os.getenv("ADMIN_EMAILS", "")
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def get_email_from() -> tuple[str, str]:
    """Return (email_address, display_name) for outbound emails."""
    addr = (os.getenv("EMAIL_FROM_ADDRESS", "") or os.getenv("SMTP_FROM_ADDRESS", "")).strip()
    name = (os.getenv("EMAIL_FROM_NAME", "") or "StudyGenie AI").strip()
    if not addr:
        raw_from = os.getenv("EMAIL_FROM", os.getenv("SMTP_FROM", "")).strip()
        if "<" in raw_from and ">" in raw_from:
            prefix, rest = raw_from.split("<", 1)
            addr = rest.split(">", 1)[0].strip()
            if prefix.strip():
                name = prefix.strip().strip('"')
        elif "@" in raw_from:
            addr = raw_from
    return addr or "no-reply@studygenie-ai.local", name


def get_email_timeout_seconds() -> float:
    try:
        return max(2.0, min(30.0, float(os.getenv("EMAIL_PROVIDER_TIMEOUT_SECONDS", "10"))))
    except (TypeError, ValueError):
        return 10.0


def get_jwt_expires_days() -> int:
    raw = os.getenv("JWT_EXPIRES_IN", "30d").strip().lower()
    if raw.endswith("d") and raw[:-1].isdigit():
        return max(1, int(raw[:-1]))
    if raw.isdigit():
        return max(1, int(raw))
    return 30
