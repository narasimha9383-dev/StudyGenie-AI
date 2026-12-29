"""Unit tests for persistent Notifications: material-ready alerts and 12 AM / 6 AM / 6 PM IST focus reminders."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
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
from services import notification_service  # noqa: E402
from tests.test_flask_backend import FakeDB  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))


class NotificationsTest(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.db_patch = patch.object(core_db, "_db", self.db)
        self.svc_patch = patch.object(notification_service, "get_db", return_value=self.db)
        self.db_patch.start()
        self.svc_patch.start()

        self.app = create_app()
        self.client = self.app.test_client()

        self.user_id = ObjectId()
        self.db.users.insert_one({"_id": self.user_id, "name": "Ravi", "email": "ravi@example.com", "createdAt": utc_now()})
        self.headers = {"Authorization": f"Bearer {generate_token(self.user_id)}"}

    def tearDown(self):
        self.svc_patch.stop()
        self.db_patch.stop()

    def test_daily_ist_focus_reminders_deduplicate_per_slot(self):
        # 19:00 IST on 2026-12-29 -> all 3 slots (12:00 AM, 6:00 AM, 6:00 PM) are due!
        ist_evening = datetime(2026, 12, 29, 19, 0, tzinfo=IST)
        created_first = notification_service.ensure_due_study_reminders(self.user_id, now=ist_evening)
        self.assertEqual(created_first, 3)

        # Running again must NOT create duplicates
        created_second = notification_service.ensure_due_study_reminders(self.user_id, now=ist_evening)
        self.assertEqual(created_second, 0)

        # Before 6 PM (e.g. 07:30 IST next day) -> only 12:00 AM and 6:00 AM are due!
        ist_morning = datetime(2026, 12, 30, 7, 30, tzinfo=IST)
        created_morning = notification_service.ensure_due_study_reminders(self.user_id, now=ist_morning)
        self.assertEqual(created_morning, 2)

        all_notifs = list(self.db.notifications.find({"user": self.user_id}))
        self.assertEqual(len(all_notifs), 5)
        titles = " ".join(n["title"] for n in all_notifs)
        self.assertIn("12:00 AM IST", titles)
        self.assertIn("6:00 AM IST", titles)
        self.assertIn("6:00 PM IST", titles)

    def test_material_prepared_and_preferences_toggle(self):
        n1 = notification_service.notify_material_prepared(
            self.user_id,
            kind="notes",
            item_title="DBMS Unit 2",
            route="/notes",
        )
        self.assertIsNotNone(n1)
        self.assertEqual(n1["type"], "material_ready")
        self.assertIn("DBMS Unit 2", n1["message"])

        # Disable materialReady alerts -> skipped
        pref_resp = self.client.put(
            "/api/notifications/preferences",
            headers=self.headers,
            json={"materialReady": False, "dailyReminders": False},
        )
        self.assertEqual(pref_resp.status_code, 200)
        n2 = notification_service.notify_material_prepared(
            self.user_id,
            kind="quiz",
            item_title="OS Unit 1",
            route="/quiz",
        )
        self.assertIsNone(n2)
        self.assertEqual(notification_service.ensure_due_study_reminders(self.user_id), 0)

    def test_api_list_read_all_delete_and_test_reminder(self):
        t_resp = self.client.post("/api/notifications/test-reminder", headers=self.headers)
        self.assertEqual(t_resp.status_code, 201)
        nid = t_resp.get_json()["notification"]["_id"]

        listed = self.client.get("/api/notifications", headers=self.headers)
        self.assertEqual(listed.status_code, 200)
        body = listed.get_json()
        self.assertTrue(body["success"])
        self.assertGreaterEqual(body["unreadCount"], 1)

        read_one = self.client.put(f"/api/notifications/{nid}/read", headers=self.headers)
        self.assertEqual(read_one.status_code, 200)
        self.assertTrue(read_one.get_json()["notification"]["isRead"])

        read_all = self.client.put("/api/notifications/read-all", headers=self.headers)
        self.assertEqual(read_all.status_code, 200)

        uc = self.client.get("/api/notifications/unread-count", headers=self.headers)
        self.assertEqual(uc.status_code, 200)
        self.assertEqual(uc.get_json()["unreadCount"], 0)

        deleted = self.client.delete(f"/api/notifications/{nid}", headers=self.headers)
        self.assertEqual(deleted.status_code, 200)

    def test_cron_endpoint_requires_secret_when_configured(self):
        with patch.dict(os.environ, {"CRON_SECRET": "super-secret-cron"}):
            denied = self.client.post("/api/notifications/cron/study-reminders")
            self.assertEqual(denied.status_code, 401)
            allowed = self.client.post(
                "/api/notifications/cron/study-reminders",
                headers={"Authorization": "Bearer super-secret-cron"},
            )
            self.assertEqual(allowed.status_code, 200)
            self.assertEqual(allowed.get_json()["usersChecked"], 1)


if __name__ == "__main__":
    unittest.main()
