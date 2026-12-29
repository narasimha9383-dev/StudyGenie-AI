"""Unit tests for AI-first flashcards & quizzes, metadata filtering, and Generate More append."""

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
import routes.quiz_routes as quiz_routes  # noqa: E402
import services.pdf_service as pdf_service  # noqa: E402
from app import create_app  # noqa: E402
from core.auth import generate_token  # noqa: E402
from core.db import utc_now  # noqa: E402
from services.source_fact_extractor import build_grounded_flashcards, is_metadata_noise  # noqa: E402
from tests.test_flask_backend import FakeDB  # noqa: E402


class FlashcardsAndQuizAITest(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.db_patch = patch.object(core_db, "_db", self.db)
        self.fc_db_patch = patch.object(flashcard_routes, "get_db", return_value=self.db)
        self.qz_db_patch = patch.object(quiz_routes, "get_db", return_value=self.db)
        self.pdf_db_patch = patch.object(pdf_service, "get_db", return_value=self.db)
        for p in (self.db_patch, self.fc_db_patch, self.qz_db_patch, self.pdf_db_patch):
            p.start()

        self.app = create_app()
        self.client = self.app.test_client()
        self.user_id = ObjectId()
        self.db.users.insert_one({"_id": self.user_id, "name": "Ravi", "email": "ravi@example.com", "createdAt": utc_now()})
        self.headers = {"Authorization": f"Bearer {generate_token(self.user_id)}"}

    def tearDown(self):
        for p in (self.pdf_db_patch, self.qz_db_patch, self.fc_db_patch, self.db_patch):
            p.stop()

    def test_metadata_like_faculty_name_is_never_extracted(self):
        sample = """
        Faculty Name: Dr. Ramesh Sharma
        Course Code: CS302
        Department: Computer Science Engineering
        College: ABC Institute of Technology
        Semester: V
        - **Deadlock**: A situation where processes wait forever for resources held by each other.
        1. Paging — A memory management scheme that eliminates contiguous allocation.
        Q1: What is thrashing in operating systems?
        A1: Excessive paging activity where the system spends more time swapping than executing.
        """
        self.assertTrue(is_metadata_noise("What is faculty name?"))
        cards = build_grounded_flashcards(sample, 10)
        joined = " ".join(c["question"] + " " + c["answer"] for c in cards).lower()
        for bad in ("faculty", "course code", "department", "college", "semester", "sharma"):
            self.assertNotIn(bad, joined)
        self.assertIn("deadlock", joined)
        self.assertIn("paging", joined)
        self.assertIn("thrashing", joined)

    def test_flashcards_ai_first_and_generate_more_appends_without_duplicates(self):
        pdf_id = ObjectId()
        self.db.pdfs.insert_one(
            {
                "_id": pdf_id,
                "user": self.user_id,
                "title": "DBMS Notes",
                "fileName": "dbms.pdf",
                "status": "completed",
                "text": "Faculty Name: Dr. Rao\nACID properties ensure reliable transactions. Normalization removes redundancy.",
                "createdAt": utc_now(),
            }
        )
        batch_1 = json.dumps(
            {
                "flashcards": [
                    {"question": "What is faculty name?", "answer": "Dr. Rao", "difficulty": "Easy"},  # must be stripped!
                    {"question": "What are the ACID properties in DBMS?", "answer": "Atomicity, Consistency, Isolation, Durability.", "difficulty": "Easy"},
                    {"question": "Why is database normalization used?", "answer": "It minimizes data redundancy and update anomalies.", "difficulty": "Medium"},
                ]
            }
        )
        batch_2 = json.dumps(
            {
                "flashcards": [
                    {"question": "What are the ACID properties in DBMS?", "answer": "Duplicate check", "difficulty": "Easy"},
                    {"question": "How does BCNF differ from 3NF?", "answer": "In BCNF every determinant must be a candidate key.", "difficulty": "Hard"},
                ]
            }
        )
        with (
            patch.object(flashcard_routes, "is_ai_gateway_enabled", return_value=True),
            patch.object(flashcard_routes, "chat_completion", side_effect=[batch_1, batch_2]) as mock_llm,
        ):
            r1 = self.client.post("/api/flashcards/generate", headers=self.headers, json={"pdfId": str(pdf_id), "count": 5, "regenerate": True})
            self.assertEqual(r1.status_code, 200)
            data1 = r1.get_json()
            self.assertEqual(data1["generator"], "ai")
            self.assertEqual(len(data1["flashcards"]), 2)  # faculty question filtered out!

            # Mark first card learned, then tap Generate More (append=True)
            first_id = data1["flashcards"][0]["_id"]
            self.client.put(f"/api/flashcards/{first_id}", headers=self.headers, json={"isLearned": True})

            r2 = self.client.post("/api/flashcards/generate", headers=self.headers, json={"pdfId": str(pdf_id), "count": 5, "append": True})
            self.assertEqual(r2.status_code, 200)
            data2 = r2.get_json()
            self.assertEqual(data2["addedCount"], 1)
            self.assertEqual(len(data2["flashcards"]), 3)  # 2 existing + 1 new!
            self.assertTrue(data2["flashcards"][0]["isLearned"])  # mastered state preserved!
            # Second LLM call received existing questions in exclude block
            sent_prompt = mock_llm.call_args_list[1].args[0][1]["content"]
            self.assertIn("What are the ACID properties in DBMS?", sent_prompt)

    def test_quiz_ai_first_with_difficulty_explanation_and_append(self):
        pdf_id = ObjectId()
        self.db.pdfs.insert_one(
            {
                "_id": pdf_id,
                "user": self.user_id,
                "title": "OS Unit 2",
                "fileName": "os.pdf",
                "status": "completed",
                "text": "Deadlocks happen with mutual exclusion, hold and wait, no preemption, and circular wait.",
                "createdAt": utc_now(),
            }
        )
        q1_json = json.dumps(
            {
                "questions": [
                    {
                        "question": "Which condition is NOT one of Coffman's four deadlock conditions?",
                        "options": ["Mutual exclusion", "Circular wait", "Preemptive scheduling", "Hold and wait"],
                        "answer": "Preemptive scheduling",
                        "explanation": "Deadlock requires NO preemption, not preemptive scheduling.",
                        "difficulty": "Medium",
                    },
                    {
                        "question": "What is faculty name of OS course?",
                        "options": ["Dr. A", "Dr. B", "Dr. C", "Dr. D"],
                        "answer": "Dr. A",
                        "explanation": "Metadata noise",
                        "difficulty": "Easy",
                    },
                ]
            }
        )
        q2_json = json.dumps(
            {
                "questions": [
                    {
                        "question": "Which algorithm is used to avoid deadlocks by checking safe states?",
                        "options": ["Banker's Algorithm", "Bubble Sort", "Round Robin", "FIFO Paging"],
                        "answer": "Banker's Algorithm",
                        "explanation": "Banker's Algorithm checks if granting resources keeps the system in a safe state.",
                        "difficulty": "Hard",
                    }
                ]
            }
        )
        with (
            patch.object(quiz_routes, "is_ai_gateway_enabled", return_value=True),
            patch.object(quiz_routes, "chat_completion", side_effect=[q1_json, q2_json]),
        ):
            r1 = self.client.post(
                "/api/quiz/generate",
                headers=self.headers,
                json={"pdfId": str(pdf_id), "numberOfQuestions": 5, "difficulty": "Hard", "regenerate": True},
            )
            self.assertEqual(r1.status_code, 200)
            quiz1 = r1.get_json()["quiz"]
            self.assertEqual(len(quiz1["questions"]), 1)  # metadata question filtered!
            self.assertIn("explanation", quiz1["questions"][0])
            self.assertEqual(r1.get_json()["generator"], "ai")

            r2 = self.client.post(
                "/api/quiz/generate",
                headers=self.headers,
                json={"pdfId": str(pdf_id), "numberOfQuestions": 5, "difficulty": "Hard", "append": True},
            )
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.get_json()["addedCount"], 1)
            self.assertEqual(len(r2.get_json()["quiz"]["questions"]), 2)

            latest = self.client.get(f"/api/quiz/pdf/{pdf_id}", headers=self.headers)
            self.assertEqual(latest.status_code, 200)
            self.assertEqual(len(latest.get_json()["quiz"]["questions"]), 2)

    def test_returns_422_when_both_ai_and_fallback_produce_nothing(self):
        pdf_id = ObjectId()
        self.db.pdfs.insert_one(
            {
                "_id": pdf_id,
                "user": self.user_id,
                "title": "Cover only",
                "status": "completed",
                "text": "Faculty Name: Dr. Rao\nCourse Code: CS101\nSemester: II",
                "createdAt": utc_now(),
            }
        )
        with patch.object(flashcard_routes, "is_ai_gateway_enabled", return_value=False):
            resp = self.client.post(
                "/api/flashcards/generate",
                headers=self.headers,
                json={"pdfId": str(pdf_id), "count": 5},
            )
        self.assertEqual(resp.status_code, 422)


if __name__ == "__main__":
    unittest.main()
