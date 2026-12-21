"""Private Vercel Blob storage helper with local-filesystem fallback.

Enabled automatically when ``BLOB_READ_WRITE_TOKEN`` is present (and
``BLOB_STORAGE_ENABLED`` is not explicitly set to ``false``). Uses the
synchronous ``vercel.blob.sync`` API targeting the project's private Blob store.
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger("StudyGenie.BlobStorage")


class BlobStorageError(RuntimeError):
    """Raised when Vercel Blob upload or download fails."""


def is_blob_enabled() -> bool:
    flag = os.getenv("BLOB_STORAGE_ENABLED", "").strip().lower()
    if flag in {"0", "false", "no", "off"}:
        return False
    return bool(os.getenv("BLOB_READ_WRITE_TOKEN", "").strip())


def _get_blob_client():
    try:
        from vercel.blob import sync as blob
    except ImportError as exc:
        raise BlobStorageError("vercel-blob package is required for Vercel Blob storage.") from exc
    return blob


def upload_bytes(
    pathname: str,
    data: bytes,
    *,
    content_type: str = "application/pdf",
) -> dict[str, str]:
    """Upload raw bytes to the private Vercel Blob store."""
    if not pathname or not pathname.strip():
        raise BlobStorageError("Blob pathname cannot be empty.")
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise BlobStorageError("Blob upload data must be bytes.")

    blob = _get_blob_client()
    clean_path = pathname.strip().lstrip("/")
    payload = bytes(data)
    try:
        result = blob.put_blob(
            clean_path,
            payload,
            access="private",
            content_length=len(payload),
            content_type=content_type,
            add_random_suffix=False,
            allow_overwrite=True,
        )
    except Exception as exc:
        raise BlobStorageError(f"Failed to upload file to Vercel Blob: {exc}") from exc

    return {
        "url": str(result.url),
        "pathname": str(result.pathname),
        "contentType": str(getattr(result, "content_type", content_type) or content_type),
    }


def download_bytes(url_or_pathname: str) -> bytes:
    """Download raw bytes from the private Vercel Blob store."""
    if not url_or_pathname or not str(url_or_pathname).strip():
        raise BlobStorageError("Blob URL or pathname is required.")

    blob = _get_blob_client()
    try:
        result = blob.get_blob(str(url_or_pathname).strip(), access="private")
    except Exception as exc:
        raise BlobStorageError(f"Failed to download file from Vercel Blob: {exc}") from exc

    body = getattr(result, "body", None)
    if body is None:
        raise BlobStorageError("Vercel Blob returned an empty response body.")
    return bytes(body)


def delete_blob(url_or_pathname: str | None) -> None:
    """Best-effort deletion of a blob by URL or pathname."""
    if not url_or_pathname or not str(url_or_pathname).strip() or not is_blob_enabled():
        return
    try:
        blob = _get_blob_client()
        blob.delete_blob(str(url_or_pathname).strip())
    except Exception as exc:
        logger.warning("Vercel Blob cleanup skipped for %s: %s", url_or_pathname, exc)
