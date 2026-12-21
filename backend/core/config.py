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
    return os.getenv("MONGO_URI", "mongodb://127.0.0.1:27017/studygenie-ai").strip()


def get_database_url() -> str:
    return os.getenv("DATABASE_URL", "").strip()


def is_postgres_enabled() -> bool:
    url = get_database_url().lower()
    return url.startswith("postgresql://") or url.startswith("postgres://")


def get_jwt_secret() -> str:
    return os.getenv("JWT_SECRET", "").strip()


def get_jwt_expires_days() -> int:
    raw = os.getenv("JWT_EXPIRES_IN", "30d").strip().lower()
    if raw.endswith("d") and raw[:-1].isdigit():
        return max(1, int(raw[:-1]))
    if raw.isdigit():
        return max(1, int(raw))
    return 30
