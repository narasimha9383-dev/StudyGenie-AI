"""Unit tests for detailed Study Notes & Quiz PDF generation (Vercel-safe)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bson import ObjectId

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-1234567890-abcdef")

import core.db as core_db  # noqa: E402
from ai.generation.prompt_service import PromptService  # noqa: E402
from ai.generation.response_formatter import ResponseFormatter  # noqa: E402
from app import create_app  # noqa: E402
from core.auth import generate_token  # noqa: E402
from core.db import utc_now  # noqa: E402
from core.errors import APIError  # noqa: E402
from routes import note_routes  # noqa: E402
from services import materials_service  # noqa: E402
from services.pdf_renderer import render_study_material_pdf  # noqa: E402
from tests.test_flask_backend import FakeDB  # noqa: E402


class NotesAndQuizGenerationTest(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.db_patch = patch.object(core_db, "_db", self.db)
        self.mat_db_patch = patch.object(materials_service, "get_db", return_value=self.db)
        self.route_db_patch = patch.object(note_routes, "get_db", return_value=self.db)
        self.db_patch.start()
        self.mat_db_patch.start()
        self.route_db_patch.start()

        self.user_id = ObjectId()
        self.db.users.insert_one({"_id": self.user_id, "name": "Priya", "email": "priya@example.com", "createdAt": utc_now()})
        self.pdf_id = ObjectId()
        self.db.pdfs.insert_one(
            {
                "_id": self.pdf_id,
                "user": self.user_id,
                "title": "DBMS Normalization",
                "fileName": "dbms.pdf",
                "status": "completed",
                "totalPages": 4,
                "text": "Normalization eliminates redundancy using 1NF, 2NF, 3NF, and BCNF functional dependencies.",
                "createdAt": utc_now(),
            }
        )
        self.db.documentchunks.insert_one(
            {
                "user": self.user_id,
                "pdf": self.pdf_id,
                "index": 0,
                "text": "Third Normal Form (3NF) removes transitive dependencies. BCNF requires every determinant to be a candidate key.",
                "metadata": {"page": 2},
            }
        )
        self.app = create_app()
        self.client = self.app.test_client()
        self.headers = {"Authorization": f"Bearer {generate_token(self.user_id)}"}

    def tearDown(self):
        self.route_db_patch.stop()
        self.mat_db_patch.stop()
        self.db_patch.stop()

    def test_quiz_prompt_requests_json_object_and_mixed_difficulty(self):
        prompt = PromptService.build_quiz_prompt("Sample content", count=12, difficulty="Mixed")
        self.assertIn('"questions":', prompt)
        self.assertIn("balanced mix of Easy, Medium, and Hard", prompt)
        self.assertIn("2-3 sentence", prompt)

    def test_notes_formatter_handles_sections_and_dict_concepts(self):
        raw = json.dumps(
            {
                "title": "Normalization Guide",
                "sections": [
                    {
                        "heading": "Third Normal Form",
                        "explanation": "3NF eliminates transitive dependencies between non-prime attributes.",
                        "key_points": ["Requires 2NF", "No transitive functional dependency"],
                    }
                ],
                "key_concepts": [{"term": "BCNF", "definition": "Every determinant is a candidate key."}],
            }
        )
        parsed = ResponseFormatter.parse_notes(raw)
        self.assertEqual(parsed["title"], "Normalization Guide")
        self.assertTrue(parsed["summary"])
        self.assertEqual(len(parsed["sections"]), 1)
        self.assertEqual(parsed["key_concepts"], ["BCNF: Every determinant is a candidate key."])
        self.assertEqual(parsed["important_points"], [])
        self.assertEqual(parsed["revision_tips"], [])

    def test_quiz_formatter_unwraps_questions_object(self):
        raw = json.dumps(
            {
                "questions": [
                    {
                        "question": "What does BCNF require?",
                        "options": [
                            "Every determinant is a candidate key",
                            "Only prime keys exist",
                            "No foreign keys",
                            "Duplicate rows",
                        ],
                        "answer": "A",
                        "difficulty": "Hard",
                        "explanation": "BCNF strengthens 3NF by requiring every determinant to be a candidate key.",
                    }
                ]
            }
        )
        items = ResponseFormatter.parse_quiz(raw)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["answer"], "Every determinant is a candidate key")
        self.assertEqual(items[0]["difficulty"], "Hard")

    def test_detailed_notes_and_quiz_pdf_render_without_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            notes_pdf = Path(tmp) / "notes.pdf"
            render_study_material_pdf(
                file_path=notes_pdf,
                title="DBMS Normalization",
                notes={
                    "title": "DBMS Normalization",
                    "summary": "Comprehensive guide to removing anomalies.",
                    "sections": [
                        {
                            "heading": "3NF and BCNF",
                            "explanation": "3NF removes transitive dependencies; BCNF requires determinants to be candidate keys.",
                            "key_points": ["Lossless join", "Dependency preservation"],
                        }
                    ],
                    "key_concepts": ["BCNF: Stricter form of 3NF"],
                    "important_points": ["Check functional dependencies before decomposing."],
                    "revision_tips": ["Practice finding candidate keys."],
                },
                generation_type="notes",
            )
            self.assertTrue(notes_pdf.read_bytes().startswith(b"%PDF"))

            quiz_pdf = Path(tmp) / "quiz.pdf"
            render_study_material_pdf(
                file_path=quiz_pdf,
                title="DBMS Normalization",
                questions=[
                    {
                        "question": "What does BCNF require?",
                        "options": ["Candidate key determinant", "No keys", "Null values", "Cycles"],
                        "answer": "Candidate key determinant",
                        "difficulty": "hard",
                        "explanation": "Every non-trivial determinant must be a candidate key.",
                        "source_pages": [2],
                    }
                ],
                generation_type="quiz",
            )
            self.assertTrue(quiz_pdf.read_bytes().startswith(b"%PDF"))

    def test_vercel_quiz_uses_single_mixed_call_and_preserves_paraphrased_questions(self):
        calls = []

        def fake_chat_completion(messages, **_kwargs):
            calls.append(messages)
            return json.dumps(
                {
                    "questions": [
                        {
                            "question": "How does BCNF strengthen third normal form?",
                            "options": [
                                "It enforces that every determinant acts as a superkey/candidate key",
                                "It merges unrelated tables together",
                                "It deletes primary indexes",
                                "It permits repeating groups",
                            ],
                            "answer": "It enforces that every determinant acts as a superkey/candidate key",
                            "difficulty": "Hard",
                            "explanation": "BCNF requires every determinant to be a candidate key, tightening 3NF.",
                        }
                    ]
                }
            )

        with tempfile.TemporaryDirectory() as tmp, patch.object(
            materials_service, "GENERATED_UPLOAD_DIR", Path(tmp)
        ), patch.object(materials_service, "IS_VERCEL", True), patch.object(
            materials_service, "is_blob_enabled", return_value=False
        ), patch(
            "core.ai_gateway.chat_completion", side_effect=fake_chat_completion
        ), patch(
            "ai.generation.llm_service.LLMService.__init__",
            lambda self, *a, **kw: setattr(self, "provider", _FakeProvider(fake_chat_completion)) or setattr(self, "notes_timeout", 45.0),
        ):
            result = materials_service.generate_question_answer_pdf(
                raw_pdf_id=str(self.pdf_id),
                question_pdf_id=None,
                question_text="",
                question_images=[],
                user_oid=self.user_id,
                generation_type="quiz",
            )
            self.assertTrue(Path(result["filePath"]).read_bytes().startswith(b"%PDF"))

        self.assertEqual(len(calls), 1)
        self.assertEqual(len(result["questions"]), 1)
        self.assertEqual(result["questions"][0]["difficulty"], "hard")
        self.assertIn("candidate key", result["questions"][0]["explanation"].lower())

    def test_vercel_notes_route_preserves_status_and_message_on_error(self):
        with patch.object(note_routes, "IS_VERCEL", True), patch.object(
            materials_service,
            "generate_question_answer_pdf",
            side_effect=APIError("AI rate limit exceeded. Please try again shortly.", 429, "RATE_LIMITED"),
        ):
            resp = self.client.post(
                "/api/notes/generate-pdf",
                headers=self.headers,
                json={"rawPdfId": str(self.pdf_id), "generationType": "notes"},
            )
        self.assertEqual(resp.status_code, 429)
        body = resp.get_json()
        self.assertFalse(body["success"])
        self.assertIn("rate limit", body["message"].lower())
        self.assertEqual(body["error"]["code"], "RATE_LIMITED")


class _FakeProvider:
    def __init__(self, fn):
        self._fn = fn

    def generate(self, prompt, **_kwargs):
        return self._fn([{"role": "user", "content": prompt}])


if __name__ == "__main__":
    unittest.main()
