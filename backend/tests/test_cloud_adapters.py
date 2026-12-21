"""Unit tests for cloud adapters: Vercel Blob, AI Gateway, and Neon pgvector."""

from __future__ import annotations

import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from flask import Flask

from core import ai_gateway, blob_storage
from core.pgvector_store import PgVectorRetrievalService, _format_vector


class FakePgDB:
    def __init__(self) -> None:
        self.executed: list[tuple[str, list]] = []
        self.executemany_calls: list[tuple[str, list]] = []
        self.rows: list[tuple] = []

    def _execute(self, sql: str, params: list) -> None:
        self.executed.append((sql, list(params)))

    def _executemany(self, sql: str, rows: list) -> None:
        self.executemany_calls.append((sql, list(rows)))

    def _fetchall(self, sql: str, params: list) -> list[tuple]:
        self.executed.append((sql, list(params)))
        return list(self.rows)


class TestBlobStorage(unittest.TestCase):
    def test_is_blob_enabled_tracks_token_and_override(self) -> None:
        with patch.dict(os.environ, {"BLOB_READ_WRITE_TOKEN": "", "BLOB_STORAGE_ENABLED": ""}, clear=False):
            self.assertFalse(blob_storage.is_blob_enabled())
        with patch.dict(os.environ, {"BLOB_READ_WRITE_TOKEN": "vercel_blob_rw_test", "BLOB_STORAGE_ENABLED": ""}, clear=False):
            self.assertTrue(blob_storage.is_blob_enabled())
        with patch.dict(os.environ, {"BLOB_READ_WRITE_TOKEN": "vercel_blob_rw_test", "BLOB_STORAGE_ENABLED": "false"}, clear=False):
            self.assertFalse(blob_storage.is_blob_enabled())

    def test_upload_download_delete_private_blob(self) -> None:
        fake_client = MagicMock()
        fake_put = MagicMock(url="https://store.private.blob.vercel-storage.com/pdfs/a.pdf", pathname="pdfs/a.pdf", content_type="application/pdf")
        fake_get = MagicMock(body=b"%PDF-1.4\nhello")
        fake_client.put_blob.return_value = fake_put
        fake_client.get_blob.return_value = fake_get

        with patch.dict(os.environ, {"BLOB_READ_WRITE_TOKEN": "vercel_blob_rw_test"}, clear=False), \
             patch.object(blob_storage, "_get_blob_client", return_value=fake_client):
            res = blob_storage.upload_bytes("pdfs/a.pdf", b"%PDF-1.4\nhello")
            self.assertEqual(res["pathname"], "pdfs/a.pdf")
            fake_client.put_blob.assert_called_once()
            _, kwargs = fake_client.put_blob.call_args
            self.assertEqual(kwargs["access"], "private")
            self.assertTrue(kwargs["allow_overwrite"])

            data = blob_storage.download_bytes(res["url"])
            self.assertEqual(data, b"%PDF-1.4\nhello")
            fake_client.get_blob.assert_called_once_with(res["url"], access="private")

            blob_storage.delete_blob(res["url"])
            fake_client.delete_blob.assert_called_once_with(res["url"])


class TestAIGateway(unittest.TestCase):
    def test_token_prefers_flask_oidc_header_over_env(self) -> None:
        app = Flask(__name__)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "AI_GATEWAY_BASE_URL": "", "AI_GATEWAY_API_KEY": "env-key", "VERCEL_OIDC_TOKEN": "env-oidc"}, clear=False):
            with app.test_request_context("/", headers={"x-vercel-oidc-token": "req-oidc"}):
                self.assertEqual(ai_gateway.resolve_ai_gateway_token(), "req-oidc")
            self.assertEqual(ai_gateway.resolve_ai_gateway_token(), "env-key")

    def test_gemini_mode_uses_free_endpoint_and_dimensions(self) -> None:
        captured: dict = {}

        def fake_post(endpoint: str, body: dict, *, timeout: float) -> dict:
            captured["endpoint"] = endpoint
            captured["body"] = body
            return {"data": [{"index": 0, "embedding": [3.0, 4.0]}]}

        with patch.dict(
            os.environ,
            {
                "GEMINI_API_KEY": "test-gemini-key",
                "AI_GATEWAY_BASE_URL": "",
                "PGVECTOR_DIMENSION": "1536",
            },
            clear=False,
        ), patch.object(ai_gateway, "_post_json", side_effect=fake_post):
            self.assertEqual(ai_gateway.get_base_url(), ai_gateway.GEMINI_OPENAI_BASE_URL)
            self.assertEqual(ai_gateway.resolve_ai_gateway_token(), "test-gemini-key")
            vecs = ai_gateway.embed_texts(["hello"], model="gemini-embedding-001")
        self.assertEqual(captured["endpoint"], "/embeddings")
        self.assertEqual(captured["body"]["dimensions"], 1536)
        self.assertAlmostEqual(vecs[0][0], 0.6, places=6)

    def test_embed_texts_normalizes_and_orders(self) -> None:
        payload = {
            "data": [
                {"index": 1, "embedding": [0.0, 3.0, 4.0]},
                {"index": 0, "embedding": [3.0, 4.0, 0.0]},
            ]
        }
        with patch.object(ai_gateway, "_post_json", return_value=payload):
            vecs = ai_gateway.embed_texts(["first", "second"], model="openai/text-embedding-3-small")
        self.assertEqual(len(vecs), 2)
        self.assertAlmostEqual(vecs[0][0], 0.6, places=6)
        self.assertAlmostEqual(vecs[0][1], 0.8, places=6)
        self.assertAlmostEqual(vecs[1][1], 0.6, places=6)
        self.assertAlmostEqual(vecs[1][2], 0.8, places=6)

    def test_http_402_returns_actionable_credit_message_without_leaking_token(self) -> None:
        secret = "super-secret-oidc-token"
        err = HTTPError(
            "https://ai-gateway.vercel.sh/v1/chat/completions",
            402,
            "Payment Required",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(json.dumps({"error": {"message": f"insufficient funds for {secret}"}}).encode("utf-8")),
        )
        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "AI_GATEWAY_BASE_URL": "", "AI_GATEWAY_API_KEY": secret}, clear=False), \
             patch.object(ai_gateway, "urlopen", side_effect=err):
            with self.assertRaises(ai_gateway.AIGatewayError) as ctx:
                ai_gateway.chat_completion([{"role": "user", "content": "hi"}])
        self.assertEqual(ctx.exception.status_code, 402)
        self.assertTrue(ctx.exception.no_retry)
        self.assertIn("402", str(ctx.exception))
        self.assertNotIn(secret, str(ctx.exception))

    def test_retries_transient_503_then_succeeds(self) -> None:
        err_503 = HTTPError(
            "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
            503,
            "Service Unavailable",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(json.dumps({"error": {"message": "Service Unavailable"}}).encode("utf-8")),
        )
        ok_resp = MagicMock()
        ok_resp.__enter__.return_value = ok_resp
        ok_resp.__exit__.return_value = False
        ok_resp.read.return_value = json.dumps(
            {"choices": [{"message": {"content": "Recovered!"}}]}
        ).encode("utf-8")

        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "AI_GATEWAY_BASE_URL": ""}, clear=False), \
             patch.object(ai_gateway, "urlopen", side_effect=[err_503, ok_resp]) as mock_open, \
             patch.object(ai_gateway.time, "sleep") as mock_sleep:
            text = ai_gateway.chat_completion([{"role": "user", "content": "hi"}])
        self.assertEqual(text, "Recovered!")
        self.assertEqual(mock_open.call_count, 2)
        mock_sleep.assert_called_once()


class TestPgVectorStore(unittest.TestCase):
    def test_add_retrieve_and_tenant_isolation(self) -> None:
        fake_db = FakePgDB()
        store = PgVectorRetrievalService(
            dimension=3,
            embed_fn=lambda texts: [[1.0, 0.0, 0.0] for _ in texts],
            db_getter=lambda: fake_db,
        )
        store.add_chunks(
            [
                {
                    "pdf_id": "pdf1",
                    "chunk_id": "c0",
                    "content": "Neural networks learn representations from training data.",
                    "metadata": {"user_id": "u1", "page_number": 1},
                }
            ]
        )
        self.assertEqual(len(fake_db.executemany_calls), 1)
        upsert_sql, upsert_rows = fake_db.executemany_calls[0]
        self.assertIn("INSERT INTO vector_chunks", upsert_sql)
        self.assertEqual(upsert_rows[0][6], _format_vector([1.0, 0.0, 0.0]))

        fake_db.rows = [("pdf1:c0", "Neural networks learn representations.", {"user_id": "u1", "pdf_id": "pdf1", "chunk_id": "c0"}, 0.87)]
        timings: dict[str, float] = {}
        results = store.retrieve_top_k("neural networks", top_k=5, user_id="u1", pdf_id="pdf1", timings=timings)
        self.assertEqual(len(results), 1)
        self.assertAlmostEqual(results[0]["score"], 0.87, places=6)
        self.assertAlmostEqual(results[0]["distance"], 0.13, places=6)
        self.assertIn("embedding_ms", timings)
        self.assertIn("chroma_ms", timings)

        query_sql, query_params = fake_db.executed[-1]
        self.assertIn("user_id = %s", query_sql)
        self.assertIn("pdf_id = %s", query_sql)
        self.assertIn("1.0 - (embedding <=> %s::vector)", query_sql)
        self.assertEqual(query_params[1:3], ["u1", "pdf1"])

    def test_retrieve_without_scope_returns_empty(self) -> None:
        fake_db = FakePgDB()
        store = PgVectorRetrievalService(
            dimension=3,
            embed_fn=lambda texts: [[1.0, 0.0, 0.0] for _ in texts],
            db_getter=lambda: fake_db,
        )
        self.assertEqual(store.retrieve_top_k("hello", top_k=5, user_id=None, pdf_id=None), [])

    def test_dimension_mismatch_raises_retrieval_error(self) -> None:
        fake_db = FakePgDB()
        store = PgVectorRetrievalService(
            dimension=1536,
            embed_fn=lambda texts: [[1.0, 0.0, 0.0] for _ in texts],
            db_getter=lambda: fake_db,
        )
        with self.assertRaises(RuntimeError) as ctx:
            store.retrieve_top_k("hello", top_k=5, user_id="u1", pdf_id="pdf1")
        self.assertTrue(getattr(ctx.exception, "is_retrieval_error", False))

    def test_keyword_candidates_and_fetch_by_chunk_ids(self) -> None:
        fake_db = FakePgDB()
        fake_db.rows = [
            ("pdf1:c0", "Gradient descent optimizes neural network weights.", {"user_id": "u1", "pdf_id": "pdf1", "chunk_id": "c0"}),
            ("pdf1:c1", "Unrelated cooking recipe for pasta.", {"user_id": "u1", "pdf_id": "pdf1", "chunk_id": "c1"}),
        ]
        store = PgVectorRetrievalService(dimension=3, embed_fn=lambda _t: [[1.0, 0.0, 0.0]], db_getter=lambda: fake_db)
        matches = store.retrieve_keyword_candidates("gradient descent optimization", pdf_id="pdf1", user_id="u1", limit=5)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["metadata"]["chunk_id"], "c0")

        fetched = store.fetch_by_chunk_ids("pdf1", ["c0"], user_id="u1")
        self.assertEqual(len(fetched), 2)
        sql, params = fake_db.executed[-1]
        self.assertIn("chunk_id = ANY(%s)", sql)
        self.assertEqual(params, ["pdf1", "u1", ["c0"]])


class TestRAGServiceCloudCompatibility(unittest.TestCase):
    def test_llm_service_selects_gateway_provider(self) -> None:
        from ai.generation.llm_service import AIGatewayProvider, LLMService

        svc = LLMService(provider_override="gateway")
        self.assertEqual(svc.provider_key, "gateway")
        self.assertIsInstance(svc.provider, AIGatewayProvider)


if __name__ == "__main__":
    unittest.main()
