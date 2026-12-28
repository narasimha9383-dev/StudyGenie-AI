"""Unit tests for the PostgreSQL JSONB PyMongo-compatible adapter."""

from __future__ import annotations

import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from bson import ObjectId

from core import config
from core.postgres_db import (
    _decode_doc,
    _encode_value,
    _project_doc,
    _sort_docs,
    apply_update,
    matches_filter,
)


class PostgresAdapterUnitTests(unittest.TestCase):
    def test_encode_decode_preserves_object_id_and_datetime(self):
        oid = ObjectId()
        user_id = ObjectId()
        now = datetime(2026, 12, 21, 6, 30, 0, tzinfo=timezone.utc)
        raw = {
            "_id": oid,
            "user": user_id,
            "email": "student@example.com",
            "createdAt": now,
            "nested": {"updatedAt": now, "tags": ["ai", "rag"]},
        }
        encoded = _encode_value(raw)
        self.assertEqual(encoded["_id"], str(oid))
        self.assertEqual(encoded["user"], str(user_id))
        decoded = _decode_doc(str(oid), encoded)
        self.assertIsInstance(decoded["_id"], ObjectId)
        self.assertEqual(decoded["_id"], oid)
        self.assertIsInstance(decoded["user"], ObjectId)
        self.assertEqual(decoded["user"], user_id)
        self.assertIsInstance(decoded["createdAt"], datetime)
        self.assertEqual(decoded["createdAt"], now)
        self.assertIsInstance(decoded["nested"]["updatedAt"], datetime)

    def test_matches_filter_operators(self):
        now = datetime(2026, 12, 21, 6, 30, 0, tzinfo=timezone.utc)
        later = datetime(2026, 12, 21, 7, 30, 0, tzinfo=timezone.utc)
        doc = {
            "_id": ObjectId(),
            "status": "completed",
            "pdfPath": "/tmp/a.pdf",
            "createdAt": now,
            "metadata": {"chromaSync": {"status": "ready"}},
        }
        self.assertTrue(matches_filter(doc, {"status": "completed"}))
        self.assertTrue(matches_filter(doc, {"status": {"$ne": "failed"}}))
        self.assertTrue(matches_filter(doc, {"status": {"$in": ["pending", "completed"]}}))
        self.assertTrue(matches_filter(doc, {"pdfPath": {"$exists": True, "$ne": ""}}))
        self.assertTrue(matches_filter(doc, {"missing": {"$exists": False}}))
        self.assertTrue(matches_filter(doc, {"createdAt": {"$lt": later, "$lte": now}}))
        self.assertTrue(matches_filter(doc, {"metadata.chromaSync.status": "ready"}))
        self.assertTrue(matches_filter(doc, {"$or": [{"status": "failed"}, {"createdAt": {"$gte": now}}]}))
        self.assertFalse(matches_filter(doc, {"$or": [{"status": "failed"}, {"createdAt": {"$gt": now}}]}))

    def test_apply_update_set_unset_push_and_dot_path(self):
        doc = {"_id": ObjectId(), "title": "Quiz", "error": {"code": "X"}, "attempts": [1]}
        updated = apply_update(
            doc,
            {
                "$set": {"metadata.pipelineStatus": "ready", "title": "Updated"},
                "$unset": {"error": ""},
                "$push": {"attempts": 2},
            },
        )
        self.assertEqual(updated["title"], "Updated")
        self.assertEqual(updated["metadata"]["pipelineStatus"], "ready")
        self.assertNotIn("error", updated)
        self.assertEqual(updated["attempts"], [1, 2])
        self.assertIn("error", doc)

    def test_sort_and_projection(self):
        docs = [
            {"_id": ObjectId(), "date": "2026-12-02", "startTime": "10:00", "secret": "x"},
            {"_id": ObjectId(), "date": "2026-12-01", "startTime": "11:00", "secret": "y"},
            {"_id": ObjectId(), "date": "2026-12-01", "startTime": "09:00", "secret": "z"},
        ]
        ordered = _sort_docs(docs, [("date", 1), ("startTime", 1)])
        self.assertEqual([(d["date"], d["startTime"]) for d in ordered], [
            ("2026-12-01", "09:00"),
            ("2026-12-01", "11:00"),
            ("2026-12-02", "10:00"),
        ])
        projected = _project_doc(ordered[0], {"date": 1, "startTime": 1})
        self.assertEqual(set(projected.keys()), {"_id", "date", "startTime"})
        excluded = _project_doc(ordered[0], {"secret": 0})
        self.assertNotIn("secret", excluded)

    def test_is_postgres_enabled(self):
        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://user:pass@host/db"}, clear=False):
            self.assertTrue(config.is_postgres_enabled())
        with patch.dict(os.environ, {"DATABASE_URL": "postgres://user:pass@host/db"}, clear=False):
            self.assertTrue(config.is_postgres_enabled())
        with patch.dict(os.environ, {"DATABASE_URL": ""}, clear=False):
            self.assertFalse(config.is_postgres_enabled())

    def test_update_many_and_inc_set_on_insert(self):
        from core.postgres_db import PostgresCollection

        # $inc and $setOnInsert behavior
        doc = {"_id": ObjectId(), "email": "a@example.com", "count": 2}
        updated = apply_update(
            doc,
            {
                "$inc": {"count": 3, "newCounter": 1},
                "$setOnInsert": {"email": "ignored@example.com", "role": "user"},
            },
        )
        self.assertEqual(updated["count"], 5)
        self.assertEqual(updated["newCounter"], 1)
        self.assertEqual(updated["email"], "a@example.com")
        self.assertEqual(updated["role"], "user")

        # PostgresCollection.update_many transactional update
        oid1, oid2, oid3 = ObjectId(), ObjectId(), ObjectId()
        store = {
            str(oid1): {"_id": str(oid1), "email": "u@example.com", "purpose": "register", "consumed": False, "invalidated": False},
            str(oid2): {"_id": str(oid2), "email": "u@example.com", "purpose": "register", "consumed": False, "invalidated": False},
            str(oid3): {"_id": str(oid3), "email": "other@example.com", "purpose": "register", "consumed": False, "invalidated": False},
        }

        class _FakeCursor:
            def __init__(self):
                self._rows = []

            def execute(self, sql, params):
                if sql.startswith("SELECT"):
                    pairs = [(params[i], params[i + 1]) for i in range(0, len(params), 2)]
                    self._rows = [
                        (k, dict(v))
                        for k, v in store.items()
                        if all(v.get(field) == val for field, val in pairs)
                    ]
                elif sql.startswith("UPDATE"):
                    payload, row_id = params
                    store[row_id] = dict(payload.obj if hasattr(payload, "obj") else payload)

            def fetchall(self):
                return list(self._rows)

        class _FakeDb:
            def _ensure_table(self, _name):
                pass

            def _run_tx(self, fn):
                return fn(_FakeCursor())

        col = PostgresCollection(_FakeDb(), "otpchallenges")
        with patch("core.postgres_db.Jsonb", side_effect=lambda x: x):
            res = col.update_many(
                {"email": "u@example.com", "purpose": "register", "consumed": False, "invalidated": False},
                {"$set": {"invalidated": True}},
            )
        self.assertEqual(res.matched_count, 2)
        self.assertEqual(res.modified_count, 2)
        self.assertTrue(store[str(oid1)]["invalidated"])
        self.assertTrue(store[str(oid2)]["invalidated"])
        self.assertFalse(store[str(oid3)]["invalidated"])


if __name__ == "__main__":
    unittest.main()
