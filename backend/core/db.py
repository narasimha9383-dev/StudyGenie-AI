"""Database connection, indexes, and JSON serialization helpers.

Supports Neon / PostgreSQL via ``DATABASE_URL`` (using the JSONB document-store
adapter in ``core.postgres_db``) and falls back to MongoDB via ``MONGO_URI`` when
``DATABASE_URL`` is unset.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.database import Database

from core.config import get_database_url, get_mongo_uri, is_postgres_enabled
from core.errors import APIError
from core.postgres_db import PostgresDatabase

_client: MongoClient | None = None
_db: Database | PostgresDatabase | None = None
_pg_db: PostgresDatabase | None = None


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def get_db_backend_name() -> str:
    return "postgresql" if is_postgres_enabled() else "mongodb"


def get_client() -> MongoClient:
    global _client
    if _client is None:
        _client = MongoClient(get_mongo_uri(), serverSelectionTimeoutMS=5000)
    return _client


def get_db() -> Database | PostgresDatabase:
    global _db, _pg_db
    if _db is not None:
        return _db
    if is_postgres_enabled():
        if _pg_db is None:
            _pg_db = PostgresDatabase(get_database_url())
        return _pg_db
    client = get_client()
    db = client.get_default_database()
    if db is None:
        db = client["studygenie-ai"]
    _db = db
    return _db


def init_db() -> Database | PostgresDatabase:
    """Verify database reachability and ensure collection/table indexes exist."""
    if is_postgres_enabled():
        db = get_db()
        assert isinstance(db, PostgresDatabase)
        db.ping()
        db.ensure_schema()
    else:
        client = get_client()
        client.admin.command("ping")
        db = get_db()

    db.users.create_index([("email", ASCENDING)], unique=True)
    db.users.create_index([("firebaseUid", ASCENDING)], unique=True, sparse=True)

    db.pdfs.create_index([("user", ASCENDING), ("createdAt", DESCENDING)])
    db.pdfs.create_index([("user", ASCENDING), ("checksum", ASCENDING)], unique=True)

    db.documentchunks.create_index([("user", ASCENDING), ("pdf", ASCENDING), ("index", ASCENDING)], unique=True)
    db.documentchunks.create_index([("user", ASCENDING), ("chunkId", ASCENDING)], unique=True)

    db.plannertasks.create_index([("user", ASCENDING), ("date", ASCENDING), ("startTime", ASCENDING)])

    db.otpchallenges.create_index([("email", ASCENDING), ("purpose", ASCENDING), ("createdAt", DESCENDING)])
    db.otpchallenges.create_index([("expiresAt", ASCENDING)])

    db.emailproviders.create_index([("key", ASCENDING)], unique=True)
    db.emailproviders.create_index([("priority", ASCENDING)])

    db.emaillogs.create_index([("createdAt", DESCENDING)])
    db.emaillogs.create_index([("providerUsed", ASCENDING), ("createdAt", DESCENDING)])

    db.emailratelimits.create_index([("key", ASCENDING)], unique=True)
    db.emailratelimits.create_index([("expiresAt", ASCENDING)])
    return db


def close_db() -> None:
    global _client, _db, _pg_db
    if _pg_db is not None:
        _pg_db.close()
        _pg_db = None
    if _client is not None:
        _client.close()
        _client = None
        _db = None


def to_object_id(value: Any, label: str = "resource id") -> ObjectId:
    if isinstance(value, ObjectId):
        return value
    try:
        return ObjectId(str(value).strip())
    except Exception as exc:
        raise APIError(f"Invalid {label}.", 400) from exc


def serialize_value(value: Any) -> Any:
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, list):
        return [serialize_value(item) for item in value]
    if isinstance(value, dict):
        return {str(k): serialize_value(v) for k, v in value.items()}
    return value


def serialize_doc(doc: dict[str, Any] | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    return serialize_value(doc)
