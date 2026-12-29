"""Unit tests for the zero-manual AI adaptive study planner."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from bson import ObjectId

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-1234567890-abcdef")

import core.db as core_db  # noqa: E402
from app import create_app  # noqa: E402
from core.auth import generate_token  # noqa: E402
from core.db import utc_now  # noqa: E402
from services import planner_service  # noqa: E402
from tests.test_flask_backend import FakeDB  # noqa: E402


class PlannerAITest(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.db_patch = patch.object(core_db, "_db", self.db)
        self.get_db_patch = patch.object(planner_service, "get_db", return_value=self.db)
        self.db_patch.start()
        self.get_db_patch.start()

        self.app = create_app()
        self.client = self.app.test_client()

        self.user_id = ObjectId()
        self.db.users.insert_one(
            {
                "_id": self.user_id,
                "name": "Aarav",
                "email": "aarav@example.com",
                "course": "Computer Science",
                "year": "3rd",
                "learningPreferences": {"level": "Intermediate", "explanationStyle": "Like a Teacher"},
                "createdAt": utc_now(),
            }
        )
        self.token = generate_token(self.user_id)
        self.headers = {"Authorization": f"Bearer {self.token}"}

        self.weak_pdf_id = ObjectId()
        self.strong_pdf_id = ObjectId()
        self.db.pdfs.insert_one(
            {
                "_id": self.weak_pdf_id,
                "user": self.user_id,
                "title": "DBMS Normalization",
                "fileName": "dbms-unit2.pdf",
                "status": "completed",
                "totalPages": 18,
                "createdAt": utc_now(),
            }
        )
        self.db.pdfs.insert_one(
            {
                "_id": self.strong_pdf_id,
                "user": self.user_id,
                "fileName": "operating-systems.pdf",
                "status": "completed",
                "totalPages": 24,
                "metadata": {"analysis": {"concepts": [{"term": "Process Scheduling"}, {"term": "Deadlocks"}]}},
                "createdAt": utc_now(),
            }
        )
        # Notes follow real StudyGenie schema: generatedNotes.key_concepts
        self.db.notes.insert_one(
            {
                "user": self.user_id,
                "pdf": self.weak_pdf_id,
                "title": "DBMS Normalization Notes",
                "generatedNotes": {"key_concepts": ["BCNF", "3NF Decomposition", "Functional Dependencies"]},
            }
        )
        # Weak quiz score (<70%) on DBMS, strong score (>=85%) on OS
        self.db.quizzes.insert_one(
            {
                "user": self.user_id,
                "pdf": self.weak_pdf_id,
                "attempts": [{"accuracy": 45, "score": 9, "total": 20, "submittedAt": utc_now()}],
            }
        )
        self.db.quizzes.insert_one(
            {
                "user": self.user_id,
                "pdf": self.strong_pdf_id,
                "attempts": [{"accuracy": 90, "score": 18, "total": 20, "submittedAt": utc_now()}],
            }
        )
        # Unlearned & hard flashcards on DBMS
        for idx in range(3):
            self.db.flashcards.insert_one(
                {
                    "user": self.user_id,
                    "pdf": self.weak_pdf_id,
                    "question": f"Q{idx}",
                    "answer": f"A{idx}",
                    "difficulty": "Hard" if idx == 0 else "Medium",
                    "isLearned": False,
                }
            )

    def tearDown(self):
        self.get_db_patch.stop()
        self.db_patch.stop()

    def test_context_auto_detects_pdfs_notes_weak_quizzes_and_flashcards(self):
        resp = self.client.get("/api/planner/context", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["success"])
        self.assertEqual(data["summary"]["totalPdfs"], 2)
        self.assertEqual(data["summary"]["weakCount"], 1)
        self.assertEqual(data["summary"]["averageQuizAccuracy"], 68)
        self.assertEqual(data["summary"]["unlearnedFlashcards"], 3)

        # Weak material must be ranked first with real topics extracted from generatedNotes.key_concepts
        first = data["materials"][0]
        self.assertEqual(first["title"], "DBMS Normalization")
        self.assertEqual(first["priority"], "high")
        self.assertEqual(first["topics"], ["BCNF", "3NF Decomposition", "Functional Dependencies"])
        self.assertIn("45%", first["reason"])

        # Legacy PDF without title falls back to fileName + totalPages + metadata.analysis.concepts
        second = data["materials"][1]
        self.assertEqual(second["title"], "operating-systems.pdf")
        self.assertEqual(second["pageCount"], 24)
        self.assertEqual(second["topics"], ["Process Scheduling", "Deadlocks"])
        self.assertEqual(second["priority"], "low")

    def test_generate_with_ai_gateway_and_preserve_completed_tasks(self):
        completed_doc = {
            "_id": ObjectId(),
            "user": self.user_id,
            "title": "Completed revision",
            "date": utc_now(),
            "startTime": "08:00",
            "duration": 30,
            "status": "completed",
            "aiGenerated": True,
            "completedAt": utc_now(),
        }
        stale_ai_doc = {
            "_id": ObjectId(),
            "user": self.user_id,
            "title": "Old pending AI task",
            "date": utc_now(),
            "startTime": "10:00",
            "duration": 45,
            "status": "not_started",
            "aiGenerated": True,
        }
        self.db.plannertasks.insert_one(completed_doc)
        self.db.plannertasks.insert_one(stale_ai_doc)

        mocked_ai_payload = {
            "strategySummary": "Starts with BCNF and 3NF to raise your 45% DBMS quiz score before light OS review.",
            "tasks": [
                {
                    "dayOffset": 0,
                    "startTime": "18:00",
                    "duration": 45,
                    "title": "Master BCNF vs 3NF rules",
                    "subject": "DBMS Normalization",
                    "topic": "BCNF",
                    "type": "notes",
                    "priority": "high",
                    "pdfId": str(self.weak_pdf_id),
                    "description": "Rewrite closure examples and summarize lossy vs lossless joins.",
                    "reason": "Quiz accuracy was 45% on DBMS Normalization.",
                },
                {
                    "dayOffset": 1,
                    "startTime": "18:00",
                    "duration": 30,
                    "title": "DBMS Normalization re-test",
                    "subject": "DBMS Normalization",
                    "topic": "3NF Decomposition",
                    "type": "quiz",
                    "priority": "high",
                    "pdfId": str(self.weak_pdf_id),
                    "description": "Attempt a targeted quiz to verify improvement above 75%.",
                    "reason": "Closing your weakest score first.",
                },
            ],
        }

        with patch("core.ai_gateway.is_ai_gateway_enabled", return_value=True), patch(
            "core.ai_gateway.chat_completion", return_value=json.dumps(mocked_ai_payload)
        ):
            resp = self.client.post(
                "/api/planner/generate",
                headers=self.headers,
                json={"goal": "DBMS exam in 5 days, 3 hours evening"},
            )

        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(body["generatedBy"], "ai-gateway")
        self.assertIn("BCNF", body["strategySummary"])
        self.assertEqual(len(body["tasks"]), 2)
        self.assertEqual(body["tasks"][0]["resources"][0]["route"], "/notes")
        self.assertEqual(body["tasks"][1]["resources"][0]["route"], "/quiz")
        self.assertTrue(body["tasks"][0]["_id"])

        # Completed task preserved, stale incomplete AI task deleted
        remaining_titles = [t["title"] for t in self.db.plannertasks.find({"user": self.user_id})]
        self.assertIn("Completed revision", remaining_titles)
        self.assertNotIn("Old pending AI task", remaining_titles)
        self.assertIn("Master BCNF vs 3NF rules", remaining_titles)

    def test_generate_falls_back_adaptively_when_ai_gateway_fails(self):
        with patch("core.ai_gateway.is_ai_gateway_enabled", return_value=True), patch(
            "core.ai_gateway.chat_completion", side_effect=RuntimeError("Gateway timeout")
        ):
            resp = self.client.post("/api/planner/generate", headers=self.headers, json={})

        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertEqual(body["generatedBy"], "adaptive-fallback")
        self.assertGreater(len(body["tasks"]), 0)
        self.assertIn("weak topic", body["strategySummary"].lower())
        # First scheduled task should target the weakest PDF/topic
        self.assertEqual(body["tasks"][0]["subject"], "DBMS Normalization")
        self.assertEqual(body["tasks"][0]["priority"], "high")
        self.assertTrue(body["tasks"][0]["reason"])
        self.assertTrue(body["tasks"][0]["resources"][0]["route"].startswith("/"))

    def test_prompt_param_inference(self):
        self.assertEqual(
            planner_service._infer_params_from_prompt("DBMS exam in 5 days, 3 hours evening"),
            {"availableDays": 5, "dailyStudyTime": 3.0, "preferredTime": "evening"},
        )
        self.assertEqual(
            planner_service._infer_params_from_prompt("Weekend cram 90 mins morning for weak topics"),
            {"availableDays": 2, "dailyStudyTime": 1.5, "preferredTime": "morning", "priority": "weak"},
        )

    def test_analytics_computes_streak_and_learning_metrics(self):
        now = utc_now()
        self.db.plannertasks.insert_one(
            {"user": self.user_id, "duration": 45, "actualDuration": 50, "status": "completed", "completedAt": now, "date": now}
        )
        self.db.plannertasks.insert_one(
            {
                "user": self.user_id,
                "duration": 30,
                "actualDuration": 30,
                "status": "completed",
                "completedAt": now - timedelta(days=1),
                "date": now - timedelta(days=1),
            }
        )
        resp = self.client.get("/api/planner/analytics", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        analytics = resp.get_json()["analytics"]
        self.assertEqual(analytics["streak"], 2)
        self.assertEqual(analytics["averageQuizAccuracy"], 68)
        self.assertEqual(analytics["weakTopicsCount"], 1)
        self.assertEqual(analytics["unlearnedFlashcards"], 3)
        self.assertEqual(analytics["totalPdfs"], 2)


if __name__ == "__main__":
    unittest.main()
