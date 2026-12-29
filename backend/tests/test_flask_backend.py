"""Self-contained Flask API & service unit tests (no live MongoDB or external LLM required)."""

from __future__ import annotations

import copy
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bson import ObjectId

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import core.db as core_db  # noqa: E402
from app import create_app  # noqa: E402
from core.db import utc_now  # noqa: E402
from services.pdf_renderer import normalize_pdf_text, render_exam_answer_pdf  # noqa: E402
from services.pdf_service import to_public_pdf  # noqa: E402


class _InsertResult:
    def __init__(self, inserted_id):
        self.inserted_id = inserted_id


class _DeleteResult:
    def __init__(self, deleted_count: int):
        self.deleted_count = deleted_count


class _UpdateResult:
    def __init__(self, matched_count: int):
        self.matched_count = matched_count
        self.modified_count = matched_count


def _get_nested(doc: dict, key: str):
    cur = doc
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _set_nested(doc: dict, key: str, value) -> None:
    parts = key.split(".")
    cur = doc
    for part in parts[:-1]:
        if part not in cur or not isinstance(cur[part], dict):
            cur[part] = {}
        cur = cur[part]
    cur[parts[-1]] = copy.deepcopy(value)


def _matches(doc: dict, query: dict | None) -> bool:
    if not query:
        return True
    for k, expected in query.items():
        if k == "$or":
            if not any(_matches(doc, branch) for branch in expected):
                return False
            continue
        actual = _get_nested(doc, k)
        if isinstance(expected, dict):
            for op, val in expected.items():
                if op == "$ne" and actual == val:
                    return False
                if op == "$in" and actual not in val:
                    return False
                if op == "$nin" and actual in val:
                    return False
                if op == "$gte" and (actual is None or actual < val):
                    return False
                if op == "$gt" and (actual is None or actual <= val):
                    return False
                if op == "$exists":
                    exists = actual is not None
                    if bool(val) != exists:
                        return False
                if op == "$regex":
                    flags = re.I if "i" in str(expected.get("$options", "")) else 0
                    if not re.search(val, str(actual or ""), flags):
                        return False
        elif actual != expected:
            return False
    return True


def _apply_projection(doc: dict, projection: dict | None) -> dict:
    out = copy.deepcopy(doc)
    if not projection:
        return out
    includes = {k for k, v in projection.items() if v}
    excludes = {k for k, v in projection.items() if not v}
    if includes:
        projected = {"_id": out["_id"]}
        for key in includes:
            if key in out:
                projected[key] = out[key]
        return projected
    for key in excludes:
        out.pop(key, None)
    return out


class FakeCursor:
    def __init__(self, rows: list[dict]):
        self._rows = rows

    def sort(self, field, direction: int = 1):
        if isinstance(field, list):
            for key, dir_val in reversed(field):
                self._rows.sort(key=lambda r: str(_get_nested(r, key) or ""), reverse=(dir_val < 0))
        else:
            self._rows.sort(key=lambda r: str(_get_nested(r, field) or ""), reverse=(direction < 0))
        return self

    def limit(self, count: int):
        self._rows = self._rows[:count]
        return self

    def __iter__(self):
        return iter(self._rows)


class FakeCollection:
    def __init__(self):
        self.docs: list[dict] = []

    def create_index(self, *_args, **_kwargs):
        return "ok"

    def find_one(self, query: dict | None = None, projection: dict | None = None):
        for doc in self.docs:
            if _matches(doc, query):
                return _apply_projection(doc, projection)
        return None

    def find(self, query: dict | None = None, projection: dict | None = None):
        matched = [_apply_projection(doc, projection) for doc in self.docs if _matches(doc, query)]
        return FakeCursor(matched)

    def insert_one(self, doc: dict):
        stored = copy.deepcopy(doc)
        stored.setdefault("_id", ObjectId())
        self.docs.append(stored)
        return _InsertResult(stored["_id"])

    def insert_many(self, docs: list[dict]):
        ids = []
        for doc in docs:
            ids.append(self.insert_one(doc).inserted_id)

        class _InsertManyResult:
            def __init__(self, inserted_ids):
                self.inserted_ids = inserted_ids

        return _InsertManyResult(ids)

    def update_one(self, query: dict, update: dict):
        for doc in self.docs:
            if _matches(doc, query):
                for k, v in update.get("$set", {}).items():
                    _set_nested(doc, k, v)
                for k in update.get("$unset", {}):
                    doc.pop(k, None)
                for k, v in update.get("$inc", {}).items():
                    doc[k] = (doc.get(k) or 0) + v
                for k, v in update.get("$push", {}).items():
                    doc.setdefault(k, [])
                    if isinstance(v, dict) and "$each" in v:
                        doc[k].extend(copy.deepcopy(v["$each"]))
                    else:
                        doc[k].append(copy.deepcopy(v))
                return _UpdateResult(1)
        return _UpdateResult(0)

    def update_many(self, query: dict, update: dict):
        matched = 0
        for doc in self.docs:
            if _matches(doc, query):
                for k, v in update.get("$set", {}).items():
                    _set_nested(doc, k, v)
                for k in update.get("$unset", {}):
                    doc.pop(k, None)
                matched += 1
        return _UpdateResult(matched)

    def count_documents(self, query: dict | None = None) -> int:
        return sum(1 for doc in self.docs if _matches(doc, query))

    def delete_one(self, query: dict):
        for idx, doc in enumerate(self.docs):
            if _matches(doc, query):
                self.docs.pop(idx)
                return _DeleteResult(1)
        return _DeleteResult(0)

    def find_one_and_update(self, query: dict, update: dict, projection=None, return_document=None):
        for doc in self.docs:
            if _matches(doc, query):
                for k, v in update.get("$set", {}).items():
                    _set_nested(doc, k, v)
                return _apply_projection(doc, projection)
        return None

    def find_one_and_delete(self, query: dict):
        for idx, doc in enumerate(self.docs):
            if _matches(doc, query):
                return self.docs.pop(idx)
        return None

    def delete_many(self, query: dict):
        before = len(self.docs)
        self.docs = [doc for doc in self.docs if not _matches(doc, query)]
        return _DeleteResult(before - len(self.docs))


class FakeDB:
    def __init__(self):
        self.users = FakeCollection()
        self.pdfs = FakeCollection()
        self.notes = FakeCollection()
        self.quizzes = FakeCollection()
        self.flashcards = FakeCollection()
        self.chats = FakeCollection()
        self.documentchunks = FakeCollection()
        self.notifications = FakeCollection()
        self.pushsubscriptions = FakeCollection()
        self.pushjobexecutions = FakeCollection()
        self.sloganhistory = FakeCollection()
        self.plannertasks = FakeCollection()
        self.otpchallenges = FakeCollection()
        self.emailproviders = FakeCollection()
        self.emaillogs = FakeCollection()
        self.emailratelimits = FakeCollection()


class FlaskBackendTest(unittest.TestCase):
    def setUp(self):
        self.fake_db = FakeDB()
        self.prev_db = core_db._db
        core_db._db = self.fake_db
        self._sent_otps: dict[tuple[str, str], str] = {}
        from services.email_service import EmailDeliveryResult, set_email_service_for_testing

        parent = self

        class _StubEmailService:
            def send_otp_email(self, *, to_email, user_name, otp_code, purpose, expiry_minutes=5):
                parent._sent_otps[(to_email.lower(), purpose)] = otp_code
                return EmailDeliveryResult(ok=True, status="sent", provider_used="brevo", request_id="stub")

        self._set_email_svc = set_email_service_for_testing
        self._set_email_svc(_StubEmailService())
        self.app = create_app(testing=True)
        self.client = self.app.test_client()

    def tearDown(self):
        self._set_email_svc(None)
        core_db._db = self.prev_db

    def _register_and_headers(self, email: str = "student@example.com") -> tuple[str, dict[str, str]]:
        resp = self.client.post(
            "/api/auth/register",
            json={
                "name": "Test Student",
                "email": email,
                "password": "Password123!",
                "college": "MIT",
                "course": "CSE",
                "year": "3",
            },
        )
        self.assertEqual(resp.status_code, 201, resp.get_data(as_text=True))
        self.assertTrue(resp.get_json()["requiresOtp"])
        otp = self._sent_otps[(email.lower(), "register")]
        verify = self.client.post(
            "/api/auth/verify-registration-otp",
            json={"email": email, "otp": otp},
        )
        self.assertEqual(verify.status_code, 200, verify.get_data(as_text=True))
        data = verify.get_json()
        self.assertNotIn("password", data["user"])
        return data["user"]["_id"], {"Authorization": f"Bearer {data['token']}"}

    def test_health_and_root_report_flask_backend(self):
        root = self.client.get("/")
        self.assertEqual(root.status_code, 200)
        self.assertIn("Flask Backend", root.get_data(as_text=True))

        health = self.client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        payload = health.get_json()
        self.assertTrue(payload["success"])
        self.assertEqual(payload["backend"], "flask")
        self.assertIn(payload["llm_provider"], {"qwen", "local"})
        self.assertTrue(payload["llm_model"])

    def test_auth_profile_and_no_password_leak(self):
        _, headers = self._register_and_headers()

        login = self.client.post(
            "/api/auth/login",
            json={"email": "student@example.com", "password": "Password123!"},
        )
        self.assertEqual(login.status_code, 200)
        self.assertTrue(login.get_json()["requiresOtp"])
        login_otp = self._sent_otps[("student@example.com", "login")]
        verified = self.client.post(
            "/api/auth/verify-login-otp",
            json={"email": "student@example.com", "otp": login_otp},
        )
        self.assertEqual(verified.status_code, 200)
        self.assertNotIn("password", verified.get_json()["user"])

        profile = self.client.get("/api/user/profile", headers=headers)
        self.assertEqual(profile.status_code, 200)
        user = profile.get_json()["user"]
        self.assertNotIn("password", user)
        self.assertNotIn("passwordResetToken", user)

        updated = self.client.put(
            "/api/user/profile",
            headers=headers,
            json={"learningPreferences": {"level": "Advanced", "outputLanguage": "English"}},
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.get_json()["user"]["learningPreferences"]["level"], "Advanced")

    def test_chat_greeting_and_mocked_rag_metadata(self):
        _, headers = self._register_and_headers("chat@example.com")

        greeting = self.client.post("/api/chat", headers=headers, json={"question": "hi"})
        self.assertEqual(greeting.status_code, 200)
        g_json = greeting.get_json()
        self.assertEqual(g_json["retrievalMethod"], "greeting")

        mocked_rag = {
            "answer": "Backpropagation computes gradients via the chain rule [1].",
            "sources": [{"page": 2, "excerpt": "chain rule"}],
            "related_concepts": ["Gradient Descent"],
            "confidence": 0.91,
            "retrieval_method": "hybrid",
            "llm_provider": "qwen",
            "llm_model": "Qwen/Qwen3.5-0.8B",
        }
        with patch("routes.chat_routes.answer_question", return_value=mocked_rag):
            res = self.client.post(
                "/api/chat",
                headers=headers,
                json={"question": "Explain backpropagation", "llmProvider": "qwen"},
            )
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(body["llm_provider"], "qwen")
        self.assertEqual(body["llm_model"], "Qwen/Qwen3.5-0.8B")
        self.assertEqual(body["confidence"], 0.91)

    def test_public_pdf_shape_and_delete_cascade(self):
        user_id_str, headers = self._register_and_headers("pdf@example.com")
        user_oid = ObjectId(user_id_str)
        pdf_oid = ObjectId()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            uploaded_file = tmp_path / "sample.pdf"
            uploaded_file.write_bytes(b"%PDF-1.4\n%test\n")
            generated_file = tmp_path / "notes.pdf"
            generated_file.write_bytes(b"%PDF-1.4\n%generated\n")

            self.fake_db.pdfs.insert_one(
                {
                    "_id": pdf_oid,
                    "user": user_oid,
                    "title": "Neural Networks",
                    "fileName": "sample.pdf",
                    "filePath": str(uploaded_file),
                    "fileSize": 4096,
                    "pageCount": 12,
                    "checksum": "abc123",
                    "text": "Sample neural network content.",
                    "status": "completed",
                    "metadata": {"chromaSync": {"status": "ready", "indexed": 10}},
                    "createdAt": utc_now(),
                    "updatedAt": utc_now(),
                }
            )
            self.fake_db.notes.insert_one({"_id": ObjectId(), "user": user_oid, "pdf": pdf_oid, "title": "Note", "pdfPath": str(generated_file)})
            self.fake_db.quizzes.insert_one({"_id": ObjectId(), "user": user_oid, "pdf": pdf_oid, "title": "Quiz", "questions": []})
            self.fake_db.flashcards.insert_one({"_id": ObjectId(), "user": user_oid, "pdf": pdf_oid, "cards": []})
            self.fake_db.documentchunks.insert_one({"_id": ObjectId(), "user": user_oid, "pdf": pdf_oid, "index": 0, "text": "chunk"})

            list_res = self.client.get("/api/pdf", headers=headers)
            self.assertEqual(list_res.status_code, 200)
            listed = list_res.get_json()
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["pages"], 12)
            self.assertEqual(listed[0]["size"], 4096)
            self.assertTrue(listed[0]["indexed"])
            self.assertTrue(listed[0]["ragReady"])

            class _StubRetrieval:
                def __init__(self):
                    self.calls = []

                def delete_by_pdf(self, pdf_id, user_id=None):
                    self.calls.append((pdf_id, user_id))

            stub_retrieval = _StubRetrieval()
            with patch("services.pdf_service._get_retrieval_service", return_value=stub_retrieval):
                del_res = self.client.delete(f"/api/pdf/{pdf_oid}", headers=headers)

            self.assertEqual(del_res.status_code, 200)
            self.assertFalse(uploaded_file.exists())
            self.assertFalse(generated_file.exists())
            self.assertEqual(len(self.fake_db.pdfs.docs), 0)
            self.assertEqual(len(self.fake_db.notes.docs), 0)
            self.assertEqual(len(self.fake_db.quizzes.docs), 0)
            self.assertEqual(len(self.fake_db.flashcards.docs), 0)
            self.assertEqual(len(self.fake_db.documentchunks.docs), 0)
            self.assertEqual(stub_retrieval.calls, [(str(pdf_oid), user_id_str)])

    def test_planner_crud_and_pdf_renderer_text_normalization(self):
        _, headers = self._register_and_headers("planner@example.com")
        created = self.client.post(
            "/api/planner/tasks",
            headers=headers,
            json={"title": "Revise CNNs", "subject": "Deep Learning", "date": "2026-12-01", "duration": 45},
        )
        self.assertEqual(created.status_code, 201)
        task_id = created.get_json()["task"]["_id"]

        listed = self.client.get("/api/planner", headers=headers)
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.get_json()["tasks"]), 1)

        completed = self.client.put(f"/api/planner/tasks/{task_id}", headers=headers, json={"status": "completed"})
        self.assertEqual(completed.status_code, 200)
        self.assertEqual(completed.get_json()["task"]["status"], "completed")

        analytics = self.client.get("/api/planner/analytics", headers=headers)
        self.assertEqual(analytics.status_code, 200)
        self.assertEqual(analytics.get_json()["analytics"]["completedTasks"], 1)

        self.assertEqual(normalize_pdf_text("Hello  world"), "Hello world")
        with tempfile.TemporaryDirectory() as tmp:
            out_pdf = Path(tmp) / "exam.pdf"
            render_exam_answer_pdf(
                file_path=out_pdf,
                question="Explain CNN layers.",
                answer="Convolutional layers extract spatial features.\n\nPooling layers reduce spatial dimensions.",
                title="CNN Exam Notes",
            )
            self.assertTrue(out_pdf.read_bytes().startswith(b"%PDF"))

        # Verify to_public_pdf defaults gracefully when metadata is minimal.
        minimal = to_public_pdf({"_id": ObjectId(), "fileName": "a.pdf", "status": "processing", "createdAt": utc_now()})
        self.assertEqual(minimal["pages"], 0)
        self.assertFalse(minimal["indexed"])
        self.assertFalse(minimal["ragReady"])

        # Completed legacy PDFs without chromaSync metadata must not claim ragReady.
        legacy = to_public_pdf({"_id": ObjectId(), "fileName": "legacy.pdf", "status": "completed", "createdAt": utc_now()})
        self.assertFalse(legacy["indexed"])
        self.assertFalse(legacy["ragReady"])

    def test_generate_question_answer_pdf_without_question_pdf_id(self):
        user_id_str, _headers = self._register_and_headers("notes@example.com")
        user_oid = ObjectId(user_id_str)
        pdf_oid = ObjectId()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            raw_pdf = tmp_path / "notes_src.pdf"
            render_exam_answer_pdf(
                file_path=raw_pdf,
                question="What is TCP?",
                answer="TCP is a connection-oriented transport protocol.",
                title="TCP Notes",
            )
            self.fake_db.pdfs.insert_one(
                {
                    "_id": pdf_oid,
                    "user": user_oid,
                    "title": "Networking Notes",
                    "fileName": "notes_src.pdf",
                    "filePath": str(raw_pdf),
                    "totalPages": 1,
                    "text": "TCP is a connection-oriented transport protocol providing reliable byte streams.",
                    "status": "completed",
                    "metadata": {"figures": []},
                    "createdAt": utc_now(),
                    "updatedAt": utc_now(),
                }
            )
            self.fake_db.documentchunks.insert_one(
                {
                    "_id": ObjectId(),
                    "user": user_oid,
                    "pdf": pdf_oid,
                    "index": 0,
                    "text": "TCP is a connection-oriented transport protocol providing reliable byte streams.",
                    "metadata": {"page": 1, "page_number": 1},
                }
            )

            import services.materials_service as materials_service
            import ai.main as ai_main

            with (
                patch("ai.generation.notes_generator.NotesGenerator.generate", return_value={"success": True, "data": {"summary": "TCP summary.", "key_concepts": ["TCP"], "important_points": ["Reliable"], "revision_tips": ["Review"]}}),
                patch.object(materials_service, "GENERATED_UPLOAD_DIR", tmp_path),
                patch.object(ai_main, "_generate_qa_items", return_value=([{"question": "What is TCP?", "answer": "Connection-oriented protocol."}], {})),
            ):
                result = materials_service.generate_question_answer_pdf(
                    raw_pdf_id=str(pdf_oid),
                    question_pdf_id=None,
                    question_text="",
                    question_images=[],
                    user_oid=user_oid,
                    generation_type="notes",
                )
            self.assertTrue(Path(result["filePath"]).exists())
            self.assertIn("TCP summary.", result["content"])


if __name__ == "__main__":
    unittest.main()
