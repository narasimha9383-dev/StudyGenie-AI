"""Unit tests for enhanced flashcard extraction and AI Gateway fallback."""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from bson import ObjectId

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-1234567890-abcdef")

import core.db as core_db  # noqa: E402
import routes.flashcard_routes as flashcard_routes  # noqa: E402
import services.pdf_service as pdf_service  # noqa: E402
from app import create_app  # noqa: E402
from core.auth import generate_token  # noqa: E402
from core.db import utc_now  # noqa: E402
from services.source_fact_extractor import build_grounded_flashcards  # noqa: E402
from tests.test_flask_backend import FakeDB  # noqa: E402


class FlashcardsGenerationTest(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.db_patch = patch.object(core_db, "_db", self.db)
        self.route_db_patch = patch.object(flashcard_routes, "get_db", return_value=self.db)
        self.pdf_db_patch = patch.object(pdf_service, "get_db", return_value=self.db)
        for p in (self.db_patch, self.route_db_patch, self.pdf_db_patch):
            p.start()

        self.app = create_app()
        self.client = self.app.test_client()
        self.user_id = ObjectId()
        self.db.users.insert_one({"_id": self.user_id, "name": "Ravi", "email": "ravi@example.com", "createdAt": utc_now()})
        self.headers = {"Authorization": f"Bearer {generate_token(self.user_id)}"}

    def tearDown(self):
        for p in (self.pdf_db_patch, self.route_db_patch, self.db_patch):
            p.stop()

    def test_extracts_bullets_colons_qa_and_valid_words(self):
        sample = """
        # Operating Systems Unit 1
        - **Deadlock**: A situation where processes wait forever for resources held by each other.
        1. Paging — A memory management scheme that eliminates contiguous allocation.
        Q1: What is thrashing in operating systems?
        A1: Excessive paging activity where the system spends more time swapping than executing.
        Dynamic programming is a hard question-solving method used to optimize overlapping subproblems.
        """
        cards = build_grounded_flashcards(sample, 10)
        self.assertGreaterEqual(len(cards), 3)
        joined = " ".join(c["question"] + " " + c["answer"] for c in cards).lower()
        self.assertIn("deadlock", joined)
        self.assertIn("paging", joined)
        self.assertIn("thrashing", joined)

    def test_ai_fallback_handles_question_only_pdf(self):
        pdf_id = ObjectId()
        self.db.pdfs.insert_one(
            {
                "_id": pdf_id,
                "user": self.user_id,
                "title": "DBMS Question Bank",
                "fileName": "dbms_qb.pdf",
                "status": "completed",
                "text": (
                    "1. Explain ACID properties in DBMS?\n"
                    "2. Compare BCNF and 3NF with examples?\n"
                    "3. How does two-phase locking prevent conflicts?\n"
                    "4. Define serializability in database transactions?\n"
                ),
                "createdAt": utc_now(),
            }
        )
        fake_ai_json = json.dumps(
            {
                "flashcards": [
                    {"question": "What are the ACID properties?", "answer": "Atomicity, Consistency, Isolation, Durability.", "difficulty": "Easy"},
                    {"question": "How does BCNF differ from 3NF?", "answer": "BCNF requires every determinant to be a candidate key.", "difficulty": "Medium"},
                    {"question": "What is two-phase locking?", "answer": "A protocol with growing and shrinking lock phases for serializability.", "difficulty": "Hard"},
                ]
            }
        )
        with (
            patch.object(flashcard_routes, "is_ai_gateway_enabled", return_value=True),
            patch.object(flashcard_routes, "chat_completion", return_value=fake_ai_json),
        ):
            resp = self.client.post(
                "/api/flashcards/generate",
                headers=self.headers,
                json={"pdfId": str(pdf_id), "count": 10},
            )
        self.assertEqual(resp.status_code, 200)
        cards = resp.get_json()["flashcards"]
        self.assertEqual(len(cards), 3)
        self.assertEqual(cards[0]["difficulty"], "Easy")

    def test_returns_422_when_both_extractor_and_ai_produce_nothing(self):
        pdf_id = ObjectId()
        self.db.pdfs.insert_one(
            {
                "_id": pdf_id,
                "user": self.user_id,
                "title": "Blank",
                "status": "completed",
                "text": "123 456 ???",
                "createdAt": utc_now(),
            }
        )
        with patch.object(flashcard_routes, "is_ai_gateway_enabled", return_value=False):
            resp = self.client.post(
                "/api/flashcards/generate",
                headers=self.headers,
                json={"pdfId": str(pdf_id), "count": 10},
            )
        self.assertEqual(resp.status_code, 422)
        self.assertIn("flashcards", resp.get_json()["message"])


if __name__ == "__main__":
    unittest.main()
