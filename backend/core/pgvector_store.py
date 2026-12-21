"""Neon PostgreSQL (pgvector) retrieval service matching RetrievalService.

Used on Vercel (or whenever ``VECTOR_STORE_BACKEND=pgvector`` with a PostgreSQL
``DATABASE_URL``). Embeddings come from Vercel AI Gateway so zero local ML
libraries (PyTorch, sentence-transformers, ChromaDB) are imported in production.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence

from psycopg.types.json import Jsonb

from core import ai_gateway
from core.config import get_pgvector_dimension
from core.db import get_db

logger = logging.getLogger("StudyGenie.PgVector")

_TERM_RE = re.compile(r"[a-z0-9][a-z0-9_-]{2,}")


class PgVectorRetrievalError(RuntimeError):
    """Raised when pgvector indexing or retrieval fails."""

    is_retrieval_error = True


def _format_vector(values: Sequence[float]) -> str:
    return "[" + ",".join(f"{float(v):.8f}" for v in values) + "]"


def _make_doc_id(pdf_id: str, chunk_id: str) -> str:
    raw = f"{pdf_id}:{chunk_id}"
    return raw if len(raw) <= 200 else hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _clamp_unit(value: Any) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    if num != num:
        return 0.0
    return max(0.0, min(1.0, num))


class PgVectorRetrievalService:
    """Drop-in vector storage and cosine retrieval backed by Neon pgvector."""

    SERVICE_NAME = "StudyGenie pgvector Retrieval Service"
    DEFAULT_TOP_K = 10
    DEFAULT_SCORE_THRESHOLD = 0.30

    def __init__(
        self,
        *,
        dimension: Optional[int] = None,
        embed_fn: Optional[Callable[[Sequence[str]], List[List[float]]]] = None,
        db_getter: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.dimension = int(dimension or get_pgvector_dimension())
        self._embed_fn = embed_fn or ai_gateway.embed_texts
        self._db_getter = db_getter or get_db
        self._schema_lock = threading.Lock()
        self._schema_ready = False
        self.top_k = self.DEFAULT_TOP_K
        self.min_relevance_score = self.DEFAULT_SCORE_THRESHOLD

    def _get_pg_db(self) -> Any:
        db = self._db_getter()
        if not (hasattr(db, "_execute") and hasattr(db, "_fetchall") and hasattr(db, "_executemany")):
            raise PgVectorRetrievalError(
                "pgvector requires a PostgreSQL DATABASE_URL connection."
            )
        return db

    def ensure_schema(self) -> None:
        if self._schema_ready:
            return
        with self._schema_lock:
            if self._schema_ready:
                return
            db = self._get_pg_db()
            try:
                db._execute("CREATE EXTENSION IF NOT EXISTS vector", [])
                db._execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS vector_chunks (
                        doc_id TEXT PRIMARY KEY,
                        pdf_id TEXT NOT NULL,
                        user_id TEXT NOT NULL,
                        chunk_id TEXT NOT NULL,
                        content TEXT NOT NULL,
                        metadata JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                        embedding vector({self.dimension}) NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                    """,
                    [],
                )
                db._execute(
                    "CREATE INDEX IF NOT EXISTS idx_vector_chunks_user_pdf "
                    "ON vector_chunks (user_id, pdf_id)",
                    [],
                )
                db._execute(
                    "CREATE INDEX IF NOT EXISTS idx_vector_chunks_user_chunk "
                    "ON vector_chunks (user_id, pdf_id, chunk_id)",
                    [],
                )
                self._schema_ready = True
            except Exception as exc:
                raise PgVectorRetrievalError(f"Failed to initialize pgvector schema: {exc}") from exc

    def _validate_vector(self, vec: Sequence[float]) -> List[float]:
        if len(vec) != self.dimension:
            raise PgVectorRetrievalError(
                f"Embedding dimension mismatch: expected {self.dimension}, got {len(vec)}. "
                "Verify PGVECTOR_DIMENSION matches AI_GATEWAY_EMBEDDING_MODEL."
            )
        return [float(v) for v in vec]

    def add_chunks(self, chunks: List[Dict[str, Any]]) -> None:
        if not chunks:
            return
        self.ensure_schema()

        prepared: List[Dict[str, Any]] = []
        texts: List[str] = []
        for idx, chunk in enumerate(chunks):
            if not isinstance(chunk, dict):
                continue
            content = str(chunk.get("content") or chunk.get("text") or "").strip()
            if not content:
                continue
            metadata = dict(chunk.get("metadata") or {})
            pdf_id = str(chunk.get("pdf_id") or metadata.get("pdf_id") or "").strip()
            user_id = str(chunk.get("user_id") or metadata.get("user_id") or "").strip()
            chunk_id = str(chunk.get("chunk_id") or metadata.get("chunk_id") or f"chunk_{idx}").strip()
            if not pdf_id or not user_id:
                raise PgVectorRetrievalError("Each chunk must include pdf_id and user_id.")
            metadata.update({"pdf_id": pdf_id, "user_id": user_id, "chunk_id": chunk_id})
            prepared.append(
                {
                    "doc_id": _make_doc_id(pdf_id, chunk_id),
                    "pdf_id": pdf_id,
                    "user_id": user_id,
                    "chunk_id": chunk_id,
                    "content": content,
                    "metadata": metadata,
                }
            )
            texts.append(content)

        if not prepared:
            return

        try:
            vectors = self._embed_fn(texts)
        except Exception as exc:
            raise PgVectorRetrievalError(f"Failed to embed document chunks: {exc}") from exc

        if len(vectors) != len(prepared):
            raise PgVectorRetrievalError(
                f"Embedding count mismatch: expected {len(prepared)}, got {len(vectors)}."
            )

        rows = [
            (
                item["doc_id"],
                item["pdf_id"],
                item["user_id"],
                item["chunk_id"],
                item["content"],
                Jsonb(item["metadata"]),
                _format_vector(self._validate_vector(vec)),
            )
            for item, vec in zip(prepared, vectors)
        ]

        db = self._get_pg_db()
        try:
            db._executemany(
                """
                INSERT INTO vector_chunks (doc_id, pdf_id, user_id, chunk_id, content, metadata, embedding)
                VALUES (%s, %s, %s, %s, %s, %s, %s::vector)
                ON CONFLICT (doc_id) DO UPDATE SET
                    pdf_id = EXCLUDED.pdf_id,
                    user_id = EXCLUDED.user_id,
                    chunk_id = EXCLUDED.chunk_id,
                    content = EXCLUDED.content,
                    metadata = EXCLUDED.metadata,
                    embedding = EXCLUDED.embedding
                """,
                rows,
            )
        except Exception as exc:
            raise PgVectorRetrievalError(f"Failed to upsert vectors into pgvector: {exc}") from exc

    def delete_by_pdf(self, pdf_id: str, user_id: Optional[str] = None) -> int:
        norm_pdf = str(pdf_id or "").strip()
        if not norm_pdf:
            return 0
        self.ensure_schema()
        db = self._get_pg_db()
        if user_id and str(user_id).strip():
            norm_user = str(user_id).strip()
            rows = db._fetchall(
                "DELETE FROM vector_chunks WHERE pdf_id = %s AND user_id = %s RETURNING doc_id",
                [norm_pdf, norm_user],
            )
        else:
            rows = db._fetchall(
                "DELETE FROM vector_chunks WHERE pdf_id = %s RETURNING doc_id",
                [norm_pdf],
            )
        return len(rows)

    def retrieve_top_k(
        self,
        query: str,
        top_k: int = DEFAULT_TOP_K,
        user_id: Optional[str] = None,
        pdf_id: Optional[str] = None,
        timings: Optional[Dict[str, float]] = None,
    ) -> List[Dict[str, Any]]:
        clean_query = str(query or "").strip()
        if not clean_query or top_k <= 0:
            return []
        self.ensure_schema()

        embed_start = time.perf_counter()
        try:
            query_vecs = self._embed_fn([clean_query])
            if not query_vecs:
                raise PgVectorRetrievalError("Embedding service returned no vector for query.")
            q_vec = _format_vector(self._validate_vector(query_vecs[0]))
        except PgVectorRetrievalError:
            raise
        except Exception as exc:
            raise PgVectorRetrievalError(f"Failed to embed query: {exc}") from exc
        if timings is not None:
            timings["embedding_ms"] = round((time.perf_counter() - embed_start) * 1000, 2)

        clauses: List[str] = []
        params: List[Any] = [q_vec]
        if user_id and str(user_id).strip():
            clauses.append("user_id = %s")
            params.append(str(user_id).strip())
        if pdf_id and str(pdf_id).strip():
            clauses.append("pdf_id = %s")
            params.append(str(pdf_id).strip())
        if not clauses:
            return []

        params.extend([q_vec, max(1, int(top_k))])
        where_sql = " AND ".join(clauses)
        sql = f"""
            SELECT doc_id, content, metadata,
                   1.0 - (embedding <=> %s::vector) AS similarity
            FROM vector_chunks
            WHERE {where_sql}
            ORDER BY embedding <=> %s::vector ASC
            LIMIT %s
        """

        db_start = time.perf_counter()
        try:
            rows = self._get_pg_db()._fetchall(sql, params)
        except PgVectorRetrievalError:
            raise
        except Exception as exc:
            raise PgVectorRetrievalError(f"pgvector similarity query failed: {exc}") from exc
        if timings is not None:
            timings["chroma_ms"] = round((time.perf_counter() - db_start) * 1000, 2)

        results: List[Dict[str, Any]] = []
        for doc_id, content, metadata, similarity in rows:
            score = round(_clamp_unit(similarity), 6)
            meta = dict(metadata) if isinstance(metadata, dict) else {}
            text = str(content or "").strip()
            results.append(
                {
                    "id": str(doc_id),
                    "content": text,
                    "document": text,
                    "metadata": meta,
                    "score": score,
                    "distance": round(1.0 - score, 6),
                }
            )
        return results

    def retrieve_keyword_candidates(
        self,
        query: str,
        pdf_id: Optional[str],
        user_id: Optional[str] = None,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        if not query or not str(query).strip() or not pdf_id or not user_id:
            return []
        query_terms = set(_TERM_RE.findall(str(query).lower()))
        if not query_terms:
            return []
        self.ensure_schema()

        try:
            rows = self._get_pg_db()._fetchall(
                "SELECT doc_id, content, metadata FROM vector_chunks WHERE user_id = %s AND pdf_id = %s",
                [str(user_id).strip(), str(pdf_id).strip()],
            )
        except Exception as exc:
            logger.warning("[RAG] pgvector keyword retrieval unavailable: %s", type(exc).__name__)
            return []

        matches: List[Dict[str, Any]] = []
        for doc_id, content, metadata in rows:
            text = str(content or "").strip()
            if not text:
                continue
            doc_terms = set(_TERM_RE.findall(text.lower()))
            overlap = len(query_terms & doc_terms) / len(query_terms)
            if overlap < 0.34:
                continue
            meta = dict(metadata) if isinstance(metadata, dict) else {}
            matches.append(
                {
                    "id": str(doc_id),
                    "content": text,
                    "document": text,
                    "metadata": meta,
                    "score": overlap,
                    "lexical_score": overlap,
                    "retrieval_channel": "keyword",
                }
            )
        matches.sort(key=lambda item: item["score"], reverse=True)
        return matches[:max(1, int(limit))]

    def fetch_by_chunk_ids(
        self,
        pdf_id: str,
        chunk_ids: List[str],
        user_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        norm_pdf = str(pdf_id or "").strip()
        clean_ids = [str(cid).strip() for cid in (chunk_ids or []) if cid is not None and str(cid).strip()]
        if not norm_pdf or not clean_ids:
            return []
        self.ensure_schema()

        if user_id and str(user_id).strip():
            sql = (
                "SELECT doc_id, content, metadata FROM vector_chunks "
                "WHERE pdf_id = %s AND user_id = %s AND chunk_id = ANY(%s)"
            )
            params: List[Any] = [norm_pdf, str(user_id).strip(), clean_ids]
        else:
            sql = (
                "SELECT doc_id, content, metadata FROM vector_chunks "
                "WHERE pdf_id = %s AND chunk_id = ANY(%s)"
            )
            params = [norm_pdf, clean_ids]

        try:
            rows = self._get_pg_db()._fetchall(sql, params)
        except Exception as exc:
            logger.warning("[RAG] pgvector fetch_by_chunk_ids failed: %s", type(exc).__name__)
            return []

        return [
            {
                "id": str(doc_id),
                "content": str(content or "").strip(),
                "document": str(content or "").strip(),
                "metadata": dict(metadata) if isinstance(metadata, dict) else {},
            }
            for doc_id, content, metadata in rows
        ]

    def warmup(self) -> bool:
        try:
            self.ensure_schema()
            return True
        except Exception:
            return False

    def health_check(self) -> bool:
        try:
            self.ensure_schema()
            self._get_pg_db()._fetchall("SELECT 1 FROM vector_chunks LIMIT 1", [])
            return True
        except Exception:
            return False

    def close(self) -> None:
        return None


_PGVECTOR_LOCK = threading.Lock()
_PGVECTOR_INSTANCE: Optional[PgVectorRetrievalService] = None


def get_pgvector_store() -> PgVectorRetrievalService:
    global _PGVECTOR_INSTANCE
    with _PGVECTOR_LOCK:
        if _PGVECTOR_INSTANCE is None:
            _PGVECTOR_INSTANCE = PgVectorRetrievalService()
        return _PGVECTOR_INSTANCE
