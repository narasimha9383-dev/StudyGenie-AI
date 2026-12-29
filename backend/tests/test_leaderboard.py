"""Unit tests for Community leaderboard scoring, periods, privacy, and summary stats."""

from __future__ import annotations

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
from services import leaderboard_service  # noqa: E402
from tests.test_flask_backend import FakeDB  # noqa: E402


class LeaderboardTest(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.db_patch = patch.object(core_db, "_db", self.db)
        self.svc_patch = patch.object(leaderboard_service, "get_db", return_value=self.db)
        self.db_patch.start()
        self.svc_patch.start()

        self.app = create_app()
        self.client = self.app.test_client()

        self.alice = ObjectId()
        self.bob = ObjectId()
        self.newbie = ObjectId()
        now = utc_now()
        self.db.users.insert_one({"_id": self.alice, "name": "Alice", "email": "alice@secret.test", "course": "CSE", "createdAt": now})
        self.db.users.insert_one({"_id": self.bob, "name": "Bob", "email": "bob@secret.test", "createdAt": now})
        self.db.users.insert_one({"_id": self.newbie, "name": "Charlie", "email": "charlie@secret.test", "createdAt": now})

        # Alice: 1 PDF (8) + 1 Note (6) + 1 Quiz attempt (10) + 1 completed 60m task (5) + 1 chat (3) = 32 pts
        self.db.pdfs.insert_one({"user": self.alice, "status": "completed", "createdAt": now})
        self.db.notes.insert_one({"user": self.alice, "status": "completed", "createdAt": now})
        self.db.quizzes.insert_one(
            {
                "user": self.alice,
                "createdAt": now - timedelta(days=20),
                "attempts": [{"score": 8, "total": 10, "accuracy": 80, "submittedAt": now}],
            }
        )
        self.db.plannertasks.insert_one({"user": self.alice, "status": "completed", "duration": 60, "completedAt": now})
        self.db.chats.insert_one({"user": self.alice, "createdAt": now})

        # Bob: 1 learned flashcard (5) + 1 older PDF outside 7-day window (8) = 13 overall, 5 weekly
        self.db.flashcards.insert_one({"user": self.bob, "isLearned": True, "updatedAt": now})
        self.db.pdfs.insert_one({"user": self.bob, "status": "completed", "createdAt": now - timedelta(days=15)})

        self.headers = {"Authorization": f"Bearer {generate_token(self.alice)}"}

    def tearDown(self):
        self.svc_patch.stop()
        self.db_patch.stop()

    def test_overall_includes_all_activities_and_hides_emails(self):
        resp = self.client.get("/api/user/leaderboard?period=overall", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        self.assertTrue(body["success"])
        self.assertEqual(body["summary"]["totalMembers"], 3)
        self.assertEqual(body["summary"]["activeLearners"], 2)
        self.assertEqual(body["summary"]["totalPdfs"], 2)
        self.assertEqual(body["summary"]["totalQuizzes"], 1)
        self.assertEqual(body["summary"]["totalStudyHours"], 1.0)

        names = [r["name"] for r in body["rankings"]]
        self.assertEqual(names, ["Alice", "Bob", "Charlie"])
        alice_row, bob_row, charlie_row = body["rankings"]
        self.assertEqual(alice_row["points"], 32)
        self.assertEqual(alice_row["rank"], 1)
        self.assertEqual(alice_row["accuracy"], 80)
        self.assertEqual(alice_row["studyHours"], 1.0)
        self.assertNotIn("email", alice_row)
        self.assertEqual(bob_row["points"], 13)
        self.assertEqual(charlie_row["points"], 0)
        self.assertIsNone(charlie_row["rank"])

    def test_weekly_filters_by_attempt_date_and_excludes_inactive(self):
        resp = self.client.get("/api/user/leaderboard?period=weekly", headers=self.headers)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_json()
        # Alice's quiz was created 20 days ago, but attempted today -> still counts in weekly!
        self.assertEqual(body["rankings"][0]["name"], "Alice")
        self.assertEqual(body["rankings"][0]["points"], 32)
        # Bob's older PDF (15 days ago) excluded from weekly -> only 5 pts from card
        self.assertEqual(body["rankings"][1]["name"], "Bob")
        self.assertEqual(body["rankings"][1]["points"], 5)
        self.assertEqual(len(body["rankings"]), 2)


if __name__ == "__main__":
    unittest.main()
