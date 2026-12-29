"""PostgreSQL (Neon) JSONB document-store adapter compatible with PyMongo calls.

Maps each StudyGenie-AI collection to a PostgreSQL table ``(id TEXT PRIMARY KEY,
doc JSONB NOT NULL)`` with B-tree and unique indexes. Used automatically whenever
``DATABASE_URL`` is set to a ``postgres://`` or ``postgresql://`` URI, while
leaving local MongoDB (``MONGO_URI``) completely intact when unset.
"""

from __future__ import annotations

import copy
import json
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable

from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

try:
    import psycopg
    from psycopg import errors as pg_errors
    from psycopg.types.json import Jsonb
except ImportError:  # pragma: no cover - exercised only when psycopg is missing
    psycopg = None  # type: ignore[assignment]
    pg_errors = None  # type: ignore[assignment]
    Jsonb = None  # type: ignore[assignment]

_IDENT_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_FIELD_IDENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_OID_KEYS = {"_id", "user", "pdf"}
_DT_TAG = "__sg_dt__"
_INDEXED_STR_KEYS = (
    "user",
    "pdf",
    "email",
    "firebaseUid",
    "checksum",
    "chunkId",
    "passwordResetToken",
    "status",
    "date",
    "key",
    "purpose",
    "requestId",
    "slotKey",
    "token",
    "sloganId",
)
_KNOWN_COLLECTIONS = (
    "users",
    "pdfs",
    "documentchunks",
    "notes",
    "quizzes",
    "flashcards",
    "chats",
    "plannertasks",
    "notifications",
    "pushsubscriptions",
    "pushjobexecutions",
    "sloganhistory",
    "otpchallenges",
    "emailproviders",
    "emaillogs",
    "emailratelimits",
)


def _check_ident(name: str) -> str:
    if not _IDENT_RE.match(name):
        raise ValueError(f"Invalid SQL identifier: {name!r}")
    return name


def _check_field(name: str) -> str:
    if not _FIELD_IDENT_RE.match(name):
        raise ValueError(f"Invalid JSON field identifier: {name!r}")
    return name


def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _encode_value(value: Any) -> Any:
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, datetime):
        return {_DT_TAG: _to_utc(value).isoformat().replace("+00:00", "Z")}
    if isinstance(value, (list, tuple, set)):
        return [_encode_value(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _encode_value(v) for k, v in value.items()}
    return value


def _decode_value(value: Any, *, key: str | None = None, top_level: bool = False) -> Any:
    if isinstance(value, list):
        return [_decode_value(item) for item in value]
    if isinstance(value, dict):
        if len(value) == 1 and _DT_TAG in value and isinstance(value[_DT_TAG], str):
            raw = value[_DT_TAG].replace("Z", "+00:00")
            try:
                return _to_utc(datetime.fromisoformat(raw))
            except ValueError:
                return value[_DT_TAG]
        return {
            k: _decode_value(v, key=k, top_level=False)
            for k, v in value.items()
        }
    if top_level and key in _OID_KEYS and isinstance(value, str) and ObjectId.is_valid(value):
        return ObjectId(value)
    return value


def _decode_doc(row_id: str, payload: Any) -> dict[str, Any]:
    if isinstance(payload, str):
        raw_doc = json.loads(payload)
    else:
        raw_doc = payload if isinstance(payload, dict) else {}
    doc = {
        k: _decode_value(v, key=k, top_level=True)
        for k, v in raw_doc.items()
    }
    if "_id" not in doc:
        doc["_id"] = ObjectId(row_id) if ObjectId.is_valid(row_id) else row_id
    return doc


def _normalize_cmp(value: Any) -> Any:
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, datetime):
        return _to_utc(value)
    return value


def _get_path(doc: dict[str, Any], path: str) -> tuple[bool, Any]:
    current: Any = doc
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return False, None
    return True, current


def _set_path(doc: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    target = doc
    for part in parts[:-1]:
        nxt = target.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            target[part] = nxt
        target = nxt
    target[parts[-1]] = copy.deepcopy(value)


def _unset_path(doc: dict[str, Any], path: str) -> None:
    parts = path.split(".")
    target: Any = doc
    for part in parts[:-1]:
        if not isinstance(target, dict) or part not in target:
            return
        target = target[part]
    if isinstance(target, dict):
        target.pop(parts[-1], None)


def _compare_values(left: Any, right: Any, op: str) -> bool:
    lv = _normalize_cmp(left)
    rv = _normalize_cmp(right)
    if op == "$eq":
        return lv == rv
    if op == "$ne":
        return lv != rv
    if lv is None or rv is None:
        return False
    try:
        if op == "$gt":
            return lv > rv
        if op == "$gte":
            return lv >= rv
        if op == "$lt":
            return lv < rv
        if op == "$lte":
            return lv <= rv
    except TypeError:
        return False
    return False


def matches_filter(doc: dict[str, Any], flt: dict[str, Any] | None) -> bool:
    if not flt:
        return True
    for key, expected in flt.items():
        if key == "$or":
            if not any(matches_filter(doc, sub) for sub in (expected or [])):
                return False
            continue
        if key == "$and":
            if not all(matches_filter(doc, sub) for sub in (expected or [])):
                return False
            continue
        exists, actual = _get_path(doc, key)
        if isinstance(expected, dict) and expected and all(str(k).startswith("$") for k in expected):
            for op, operand in expected.items():
                if op == "$exists":
                    if exists != bool(operand):
                        return False
                elif op == "$in":
                    norm_actual = _normalize_cmp(actual)
                    norm_items = [_normalize_cmp(item) for item in (operand or [])]
                    if not exists or norm_actual not in norm_items:
                        return False
                elif op == "$nin":
                    norm_actual = _normalize_cmp(actual)
                    norm_items = [_normalize_cmp(item) for item in (operand or [])]
                    if exists and norm_actual in norm_items:
                        return False
                elif op in {"$eq", "$ne", "$gt", "$gte", "$lt", "$lte"}:
                    if not _compare_values(actual if exists else None, operand, op):
                        return False
                else:
                    raise NotImplementedError(f"Unsupported filter operator: {op}")
        else:
            if not exists and expected is not None:
                return False
            if _normalize_cmp(actual) != _normalize_cmp(expected):
                return False
    return True


def apply_update(doc: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
    updated = copy.deepcopy(doc)
    for op, fields in (update or {}).items():
        if op == "$set":
            for path, value in (fields or {}).items():
                _set_path(updated, path, value)
        elif op == "$unset":
            for path in (fields or {}):
                _unset_path(updated, path)
        elif op == "$inc":
            for path, value in (fields or {}).items():
                exists, current = _get_path(updated, path)
                base = current if exists and isinstance(current, (int, float)) else 0
                _set_path(updated, path, base + value)
        elif op == "$setOnInsert":
            for path, value in (fields or {}).items():
                exists, _current = _get_path(updated, path)
                if not exists:
                    _set_path(updated, path, value)
        elif op == "$push":
            for path, value in (fields or {}).items():
                exists, current = _get_path(updated, path)
                if not exists or not isinstance(current, list):
                    current = []
                else:
                    current = list(current)
                current.append(copy.deepcopy(value))
                _set_path(updated, path, current)
        else:
            raise NotImplementedError(f"Unsupported update operator: {op}")
    return updated


def _project_doc(doc: dict[str, Any], projection: dict[str, Any] | None) -> dict[str, Any]:
    if not projection:
        return doc
    include_keys = [k for k, v in projection.items() if v and k != "_id"]
    exclude_keys = [k for k, v in projection.items() if not v]
    if include_keys or (projection.get("_id") is not None and not exclude_keys):
        result: dict[str, Any] = {}
        if projection.get("_id", 1):
            if "_id" in doc:
                result["_id"] = doc["_id"]
        for key in include_keys:
            exists, value = _get_path(doc, key)
            if exists:
                _set_path(result, key, value)
        return result
    result = copy.deepcopy(doc)
    for key in exclude_keys:
        _unset_path(result, key)
    return result


def _normalize_sort(key_or_list: Any, direction: int | None = None) -> list[tuple[str, int]]:
    if isinstance(key_or_list, str):
        return [(key_or_list, -1 if direction == -1 else 1)]
    spec: list[tuple[str, int]] = []
    for item in key_or_list or []:
        field, order = item[0], item[1]
        spec.append((str(field), -1 if order == -1 else 1))
    return spec


def _sort_key_value(doc: dict[str, Any], field: str) -> Any:
    exists, value = _get_path(doc, field)
    if not exists or value is None:
        return (1, "")
    norm = _normalize_cmp(value)
    if isinstance(norm, datetime):
        return (0, norm.timestamp())
    return (0, norm)


def _sort_docs(docs: list[dict[str, Any]], sort_spec: list[tuple[str, int]]) -> list[dict[str, Any]]:
    ordered = list(docs)
    for field, direction in reversed(sort_spec):
        ordered.sort(
            key=lambda d: _sort_key_value(d, field),
            reverse=(direction == -1),
        )
    return ordered


def _build_where_sql(flt: dict[str, Any] | None) -> tuple[str, list[Any]]:
    if not flt:
        return "", []
    clauses: list[str] = []
    params: list[Any] = []
    for key, value in flt.items():
        if key.startswith("$") or isinstance(value, dict):
            continue
        if key == "_id" and value is not None:
            clauses.append("id = %s")
            params.append(str(value))
        elif key in _INDEXED_STR_KEYS and isinstance(value, (str, ObjectId)):
            clauses.append("doc->>%s = %s")
            params.append(key)
            params.append(str(value))
    if not clauses:
        return "", []
    return "WHERE " + " AND ".join(clauses), params


@dataclass
class InsertOneResult:
    inserted_id: Any


@dataclass
class InsertManyResult:
    inserted_ids: list[Any]


@dataclass
class UpdateResult:
    matched_count: int
    modified_count: int


@dataclass
class DeleteResult:
    deleted_count: int


class PostgresCursor:
    def __init__(
        self,
        collection: PostgresCollection,
        flt: dict[str, Any] | None,
        projection: dict[str, Any] | None = None,
    ) -> None:
        self._collection = collection
        self._flt = flt or {}
        self._projection = projection
        self._sort_spec: list[tuple[str, int]] = []
        self._limit_val: int | None = None
        self._skip_val: int = 0

    def sort(self, key_or_list: Any, direction: int | None = None) -> "PostgresCursor":
        self._sort_spec = _normalize_sort(key_or_list, direction)
        return self

    def limit(self, count: int) -> "PostgresCursor":
        self._limit_val = max(0, int(count)) if count else None
        return self

    def skip(self, count: int) -> "PostgresCursor":
        self._skip_val = max(0, int(count))
        return self

    def _materialize(self) -> list[dict[str, Any]]:
        docs = self._collection._fetch_matching(self._flt)
        if self._sort_spec:
            docs = _sort_docs(docs, self._sort_spec)
        if self._skip_val:
            docs = docs[self._skip_val:]
        if self._limit_val is not None:
            docs = docs[:self._limit_val]
        if self._projection:
            docs = [_project_doc(doc, self._projection) for doc in docs]
        return docs

    def __iter__(self):
        return iter(self._materialize())


class PostgresCollection:
    def __init__(self, db: "PostgresDatabase", name: str) -> None:
        self._db = db
        self.name = _check_ident(name)

    def _ensure_table(self) -> None:
        self._db._ensure_table(self.name)

    def _fetch_matching(self, flt: dict[str, Any] | None) -> list[dict[str, Any]]:
        self._ensure_table()
        where_sql, params = _build_where_sql(flt)
        sql = f'SELECT id, doc FROM "{self.name}" {where_sql}'
        rows = self._db._fetchall(sql, params)
        docs = [_decode_doc(row_id, payload) for row_id, payload in rows]
        return [doc for doc in docs if matches_filter(doc, flt)]

    def create_index(self, keys: list[tuple[str, int]], *, unique: bool = False, sparse: bool = False, **_kwargs) -> str:
        self._ensure_table()
        exprs: list[str] = []
        parts: list[str] = []
        for field, direction in keys:
            safe_field = _check_field(str(field))
            order = "DESC" if direction == -1 else "ASC"
            if safe_field == "createdAt":
                exprs.append(f"((doc->'createdAt'->>'{_DT_TAG}')) {order}")
            elif safe_field == "index":
                exprs.append(f"((doc->>'index')::int) {order}")
            else:
                exprs.append(f"((doc->>'{safe_field}')) {order}")
            parts.append(safe_field.lower())
        idx_name = f"idx_{self.name}_{'_'.join(parts)}"[:60]
        unique_sql = "UNIQUE " if unique else ""
        where_sql = ""
        if sparse and len(keys) == 1:
            sparse_field = _check_field(str(keys[0][0]))
            where_sql = f" WHERE doc->>'{sparse_field}' IS NOT NULL AND doc->>'{sparse_field}' <> ''"
        sql = f'CREATE {unique_sql}INDEX IF NOT EXISTS "{idx_name}" ON "{self.name}" ({", ".join(exprs)}){where_sql}'
        self._db._execute(sql, [])
        return idx_name

    def insert_one(self, document: dict[str, Any]) -> InsertOneResult:
        self._ensure_table()
        doc = copy.deepcopy(document)
        oid = doc.get("_id")
        if oid is None:
            oid = ObjectId()
            doc["_id"] = oid
        row_id = str(oid)
        encoded = _encode_value(doc)
        try:
            self._db._execute(
                f'INSERT INTO "{self.name}" (id, doc) VALUES (%s, %s)',
                [row_id, Jsonb(encoded)],
            )
        except Exception as exc:
            if pg_errors is not None and isinstance(exc, pg_errors.UniqueViolation):
                raise DuplicateKeyError(str(exc)) from exc
            raise
        return InsertOneResult(inserted_id=oid)

    def insert_many(self, documents: Iterable[dict[str, Any]]) -> InsertManyResult:
        self._ensure_table()
        ids: list[Any] = []
        rows: list[tuple[str, Any]] = []
        for raw_doc in documents:
            doc = copy.deepcopy(raw_doc)
            oid = doc.get("_id")
            if oid is None:
                oid = ObjectId()
                doc["_id"] = oid
            ids.append(oid)
            rows.append((str(oid), Jsonb(_encode_value(doc))))
        if not rows:
            return InsertManyResult(inserted_ids=[])
        try:
            self._db._executemany(
                f'INSERT INTO "{self.name}" (id, doc) VALUES (%s, %s)',
                rows,
            )
        except Exception as exc:
            if pg_errors is not None and isinstance(exc, pg_errors.UniqueViolation):
                raise DuplicateKeyError(str(exc)) from exc
            raise
        return InsertManyResult(inserted_ids=ids)

    def find(self, flt: dict[str, Any] | None = None, projection: dict[str, Any] | None = None) -> PostgresCursor:
        return PostgresCursor(self, flt, projection)

    def find_one(
        self,
        flt: dict[str, Any] | None = None,
        projection: dict[str, Any] | None = None,
        sort: list[tuple[str, int]] | None = None,
    ) -> dict[str, Any] | None:
        docs = self._fetch_matching(flt)
        if not docs:
            return None
        if sort:
            docs = _sort_docs(docs, _normalize_sort(sort))
        return _project_doc(docs[0], projection)

    def update_one(self, flt: dict[str, Any], update: dict[str, Any]) -> UpdateResult:
        self._ensure_table()
        where_sql, params = _build_where_sql(flt)

        def _tx(cur) -> UpdateResult:
            cur.execute(f'SELECT id, doc FROM "{self.name}" {where_sql} FOR UPDATE', params)
            for row_id, payload in cur.fetchall():
                doc = _decode_doc(row_id, payload)
                if matches_filter(doc, flt):
                    updated = apply_update(doc, update)
                    updated["_id"] = doc.get("_id")
                    cur.execute(
                        f'UPDATE "{self.name}" SET doc = %s WHERE id = %s',
                        [Jsonb(_encode_value(updated)), row_id],
                    )
                    return UpdateResult(matched_count=1, modified_count=1)
            return UpdateResult(matched_count=0, modified_count=0)

        try:
            return self._db._run_tx(_tx)
        except Exception as exc:
            if pg_errors is not None and isinstance(exc, pg_errors.UniqueViolation):
                raise DuplicateKeyError(str(exc)) from exc
            raise

    def update_many(self, flt: dict[str, Any], update: dict[str, Any]) -> UpdateResult:
        self._ensure_table()
        where_sql, params = _build_where_sql(flt)

        def _tx(cur) -> UpdateResult:
            cur.execute(f'SELECT id, doc FROM "{self.name}" {where_sql} FOR UPDATE', params)
            matched = 0
            for row_id, payload in cur.fetchall():
                doc = _decode_doc(row_id, payload)
                if matches_filter(doc, flt):
                    updated = apply_update(doc, update)
                    updated["_id"] = doc.get("_id")
                    cur.execute(
                        f'UPDATE "{self.name}" SET doc = %s WHERE id = %s',
                        [Jsonb(_encode_value(updated)), row_id],
                    )
                    matched += 1
            return UpdateResult(matched_count=matched, modified_count=matched)

        try:
            return self._db._run_tx(_tx)
        except Exception as exc:
            if pg_errors is not None and isinstance(exc, pg_errors.UniqueViolation):
                raise DuplicateKeyError(str(exc)) from exc
            raise

    def find_one_and_update(
        self,
        flt: dict[str, Any],
        update: dict[str, Any],
        projection: dict[str, Any] | None = None,
        *,
        return_document: Any = ReturnDocument.BEFORE,
    ) -> dict[str, Any] | None:
        self._ensure_table()
        where_sql, params = _build_where_sql(flt)

        def _tx(cur) -> dict[str, Any] | None:
            cur.execute(f'SELECT id, doc FROM "{self.name}" {where_sql} FOR UPDATE', params)
            for row_id, payload in cur.fetchall():
                doc = _decode_doc(row_id, payload)
                if matches_filter(doc, flt):
                    updated = apply_update(doc, update)
                    updated["_id"] = doc.get("_id")
                    cur.execute(
                        f'UPDATE "{self.name}" SET doc = %s WHERE id = %s',
                        [Jsonb(_encode_value(updated)), row_id],
                    )
                    chosen = updated if return_document == ReturnDocument.AFTER else doc
                    return _project_doc(chosen, projection)
            return None

        try:
            return self._db._run_tx(_tx)
        except Exception as exc:
            if pg_errors is not None and isinstance(exc, pg_errors.UniqueViolation):
                raise DuplicateKeyError(str(exc)) from exc
            raise

    def find_one_and_delete(
        self,
        flt: dict[str, Any],
        projection: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        self._ensure_table()
        where_sql, params = _build_where_sql(flt)

        def _tx(cur) -> dict[str, Any] | None:
            cur.execute(f'SELECT id, doc FROM "{self.name}" {where_sql} FOR UPDATE', params)
            for row_id, payload in cur.fetchall():
                doc = _decode_doc(row_id, payload)
                if matches_filter(doc, flt):
                    cur.execute(f'DELETE FROM "{self.name}" WHERE id = %s', [row_id])
                    return _project_doc(doc, projection)
            return None

        return self._db._run_tx(_tx)

    def delete_one(self, flt: dict[str, Any]) -> DeleteResult:
        deleted = self.find_one_and_delete(flt)
        return DeleteResult(deleted_count=1 if deleted is not None else 0)

    def delete_many(self, flt: dict[str, Any] | None = None) -> DeleteResult:
        self._ensure_table()
        docs = self._fetch_matching(flt)
        if not docs:
            return DeleteResult(deleted_count=0)
        ids = [str(doc["_id"]) for doc in docs if "_id" in doc]
        if not ids:
            return DeleteResult(deleted_count=0)
        self._db._execute(f'DELETE FROM "{self.name}" WHERE id = ANY(%s)', [ids])
        return DeleteResult(deleted_count=len(ids))

    def count_documents(self, flt: dict[str, Any] | None = None) -> int:
        return len(self._fetch_matching(flt))

    def aggregate(self, pipeline: list[dict[str, Any]]) -> list[dict[str, Any]]:
        docs = self._fetch_matching(None)
        for stage in pipeline or []:
            if "$match" in stage:
                docs = [doc for doc in docs if matches_filter(doc, stage["$match"])]
            elif "$group" in stage:
                spec = stage["$group"]
                group_expr = spec.get("_id")
                groups: dict[Any, dict[str, Any]] = {}
                for doc in docs:
                    if isinstance(group_expr, str) and group_expr.startswith("$"):
                        _, key_val = _get_path(doc, group_expr[1:])
                    else:
                        key_val = group_expr
                    map_key = _normalize_cmp(key_val)
                    bucket = groups.get(map_key)
                    if bucket is None:
                        bucket = {"_id": key_val}
                        for out_field in spec:
                            if out_field != "_id":
                                bucket[out_field] = 0
                        groups[map_key] = bucket
                    for out_field, agg_expr in spec.items():
                        if out_field == "_id":
                            continue
                        if isinstance(agg_expr, dict) and "$sum" in agg_expr:
                            val = agg_expr["$sum"]
                            if isinstance(val, (int, float)):
                                bucket[out_field] += val
                            elif isinstance(val, str) and val.startswith("$"):
                                _, fld_val = _get_path(doc, val[1:])
                                if isinstance(fld_val, (int, float)):
                                    bucket[out_field] += fld_val
                        else:
                            raise NotImplementedError(f"Unsupported $group accumulator: {agg_expr}")
                docs = list(groups.values())
            else:
                raise NotImplementedError(f"Unsupported aggregate stage: {list(stage.keys())}")
        return docs


class PostgresDatabase:
    def __init__(self, dsn: str) -> None:
        if psycopg is None:
            raise RuntimeError("psycopg[binary] is required when DATABASE_URL is a PostgreSQL URI.")
        self._dsn = dsn
        self._lock = threading.RLock()
        self._conn = None
        self._ensured_tables: set[str] = set()
        self._collections: dict[str, PostgresCollection] = {}

    def _connect(self):
        # prepare_threshold=None disables server-side prepared statements,
        # which is required for PgBouncer transaction poolers (e.g., Neon -pooler).
        return psycopg.connect(
            self._dsn,
            autocommit=True,
            connect_timeout=10,
            prepare_threshold=None,
        )

    def _get_conn(self):
        if self._conn is None or self._conn.closed:
            self._conn = self._connect()
        return self._conn

    def _reset_conn(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def _execute(self, sql: str, params: list[Any]) -> None:
        with self._lock:
            for attempt in range(2):
                try:
                    conn = self._get_conn()
                    with conn.cursor() as cur:
                        cur.execute(sql, params)
                    return
                except (psycopg.OperationalError, psycopg.InterfaceError):
                    self._reset_conn()
                    if attempt == 1:
                        raise

    def _executemany(self, sql: str, rows: list[tuple[Any, ...]]) -> None:
        with self._lock:
            for attempt in range(2):
                try:
                    conn = self._get_conn()
                    with conn.transaction():
                        with conn.cursor() as cur:
                            cur.executemany(sql, rows)
                    return
                except (psycopg.OperationalError, psycopg.InterfaceError):
                    self._reset_conn()
                    if attempt == 1:
                        raise

    def _fetchall(self, sql: str, params: list[Any]) -> list[tuple[Any, ...]]:
        with self._lock:
            for attempt in range(2):
                try:
                    conn = self._get_conn()
                    with conn.cursor() as cur:
                        cur.execute(sql, params)
                        return cur.fetchall()
                except (psycopg.OperationalError, psycopg.InterfaceError):
                    self._reset_conn()
                    if attempt == 1:
                        raise
        return []

    def _run_tx(self, fn):
        with self._lock:
            for attempt in range(2):
                try:
                    conn = self._get_conn()
                    with conn.transaction():
                        with conn.cursor() as cur:
                            return fn(cur)
                except (psycopg.OperationalError, psycopg.InterfaceError):
                    self._reset_conn()
                    if attempt == 1:
                        raise

    def _ensure_table(self, name: str) -> None:
        safe = _check_ident(name)
        if safe in self._ensured_tables:
            return
        self._execute(
            f'CREATE TABLE IF NOT EXISTS "{safe}" (id TEXT PRIMARY KEY, doc JSONB NOT NULL)',
            [],
        )
        self._ensured_tables.add(safe)

    def ping(self) -> None:
        self._fetchall("SELECT 1", [])

    def ensure_schema(self) -> None:
        for table in _KNOWN_COLLECTIONS:
            self._ensure_table(table)

    def close(self) -> None:
        with self._lock:
            self._reset_conn()

    def collection(self, name: str) -> PostgresCollection:
        safe = _check_ident(name)
        col = self._collections.get(safe)
        if col is None:
            col = PostgresCollection(self, safe)
            self._collections[safe] = col
        return col

    def __getattr__(self, name: str) -> PostgresCollection:
        if name.startswith("_"):
            raise AttributeError(name)
        return self.collection(name)
