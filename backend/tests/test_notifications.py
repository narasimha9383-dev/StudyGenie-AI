"""Comprehensive unit tests for StudyGenie-AI Real-Time Background Push Notification System."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from bson import ObjectId

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-1234567890-abcdef")

import core.db as core_db  # noqa: E402
from app import create_app  # noqa: E402
from core.auth import generate_token  # noqa: E402
from core.db import utc_now  # noqa: E402
from services import notification_service, push_service, slogan_engine  # noqa: E402
from tests.test_flask_backend import FakeDB  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))


class _FakeUnregisteredError(Exception):
    pass


class _FakeMessaging:
    UnregisteredError = _FakeUnregisteredError
    SenderIdMismatchError = type("SenderIdMismatchError", (Exception,), {})
    InvalidArgumentError = type("InvalidArgumentError", (Exception,), {})

    def __init__(self, fail_tokens: set[str] | None = None):
        self.sent_messages = []
        self.fail_tokens = fail_tokens or set()

    def Message(self, **kwargs):
        return kwargs

    def WebpushConfig(self, **kwargs):
        return kwargs

    def WebpushNotification(self, **kwargs):
        return kwargs

    def WebpushFCMOptions(self, **kwargs):
        return kwargs

    def AndroidConfig(self, **kwargs):
        return kwargs

    def AndroidNotification(self, **kwargs):
        return kwargs

    def send(self, msg):
        token = msg["token"]
        if token in self.fail_tokens:
            raise _FakeUnregisteredError("registration-token-not-registered")
        self.sent_messages.append(msg)
        return f"fcm-msg-{len(self.sent_messages)}"


class PushNotificationSystemTest(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        # Attach new collections on FakeDB instance
        from tests.test_flask_backend import FakeCollection
        self.db.pushsubscriptions = FakeCollection()
        self.db.pushjobexecutions = FakeCollection()
        self.db.sloganhistory = FakeCollection()

        self.db_patch = patch.object(core_db, "_db", self.db)
        self.notif_db_patch = patch.object(notification_service, "get_db", return_value=self.db)
        self.push_db_patch = patch.object(push_service, "get_db", return_value=self.db)
        self.slogan_db_patch = patch.object(slogan_engine, "get_db", return_value=self.db)
        for p in (self.db_patch, self.notif_db_patch, self.push_db_patch, self.slogan_db_patch):
            p.start()

        self.app = create_app()
        self.client = self.app.test_client()

        self.user_id = ObjectId()
        self.other_user_id = ObjectId()
        self.db.users.insert_one({"_id": self.user_id, "name": "Ravi", "email": "ravi@example.com", "createdAt": utc_now()})
        self.db.users.insert_one({"_id": self.other_user_id, "name": "Sita", "email": "sita@example.com", "createdAt": utc_now()})
        self.headers = {"Authorization": f"Bearer {generate_token(self.user_id)}"}
        self.other_headers = {"Authorization": f"Bearer {generate_token(self.other_user_id)}"}

    def tearDown(self):
        for p in (self.slogan_db_patch, self.push_db_patch, self.notif_db_patch, self.db_patch):
            p.stop()

    def test_slogan_bank_has_at_least_30_unique_per_slot_and_avoids_repeats(self):
        self.assertGreaterEqual(slogan_engine.total_slogan_count(), 120)
        for slot in ("morning", "afternoon", "productivity", "evening"):
            items = slogan_engine.SLOGAN_BANK[slot]
            self.assertGreaterEqual(len(items), 30, f"{slot} must have >= 30 slogans")
            ids = [i["id"] for i in items]
            self.assertEqual(len(ids), len(set(ids)), f"{slot} has duplicate slogan IDs")

        # Draw 30 consecutive morning slogans -> every single one must be unique!
        seen = []
        for _ in range(30):
            s = slogan_engine.pick_slogan(self.user_id, "morning")
            seen.append(s["id"])
        self.assertEqual(len(seen), len(set(seen)))

    def test_all_four_daily_slots_fire_without_duplicates_on_restart(self):
        fake_fcm = _FakeMessaging()
        # Register a device for Ravi
        with patch.object(push_service, "get_firebase_messaging", return_value=fake_fcm):
            reg = self.client.post(
                "/api/notifications/devices/register",
                headers=self.headers,
                json={"token": "valid_fcm_token_device_01_1234567890", "platform": "android_chrome", "timezone": "Asia/Kolkata"},
            )
            self.assertEqual(reg.status_code, 201)

            # 18:10 IST -> all 4 slots (06, 12, 15, 18) are created;
            # 18:00 is within the 2h push grace window -> real FCM push sent!
            ist_1810 = datetime(2026, 12, 29, 18, 10, tzinfo=IST)
            summary1 = notification_service.dispatch_due_study_reminders_all_users(now=ist_1810, source="test")
            self.assertEqual(summary1["remindersCreated"], 8)  # 4 slots * 2 users
            self.assertEqual(summary1["pushSent"], 1)  # Ravi's 6 PM slot pushed with high urgency + 4h TTL
            self.assertEqual(fake_fcm.sent_messages[0]["webpush"]["headers"]["TTL"], "14400")
            self.assertEqual(fake_fcm.sent_messages[0]["webpush"]["headers"]["Urgency"], "high")

            # Simulated backend restart / second cron tick -> ZERO duplicates!
            summary2 = notification_service.dispatch_due_study_reminders_all_users(now=ist_1810, source="restart")
            self.assertEqual(summary2["remindersCreated"], 0)
            self.assertEqual(summary2["pushSent"], 0)
            self.assertEqual(self.db.pushjobexecutions.count_documents({}), 2)

    def test_individual_slot_toggle_and_timezone_preference_respected(self):
        # Disable 3 PM (15) slot and switch timezone to UTC
        pref = self.client.put(
            "/api/notifications/preferences",
            headers=self.headers,
            json={"timezone": "UTC", "slots": {"15": False}},
        )
        self.assertEqual(pref.status_code, 200)
        self.assertEqual(pref.get_json()["preferences"]["timezone"], "UTC")
        self.assertFalse(pref.get_json()["preferences"]["slots"]["15"])

        utc_19 = datetime(2026, 12, 29, 19, 0, tzinfo=timezone.utc)
        res = notification_service.ensure_due_study_reminders(self.user_id, now=utc_19, send_push=False)
        self.assertEqual(res["created"], 3)  # 06, 12, 18 only (15 disabled!)
        codes = {n["metadata"]["slotCode"] for n in self.db.notifications.find({"user": self.user_id})}
        self.assertEqual(codes, {"06", "12", "18"})

    def test_multi_device_material_push_and_invalid_token_cleanup(self):
        good_token_1 = "good_android_token_abcdefghij123456"
        good_token_2 = "good_desktop_token_abcdefghij123456"
        dead_token = "dead_uninstalled_token_abcdef123456"
        fake_fcm = _FakeMessaging(fail_tokens={dead_token})

        with patch.object(push_service, "get_firebase_messaging", return_value=fake_fcm):
            for tok, label in (
                (good_token_1, "Android Chrome"),
                (good_token_2, "Desktop Chrome"),
                (dead_token, "Old Phone"),
            ):
                self.client.post(
                    "/api/notifications/devices/register",
                    headers=self.headers,
                    json={"token": tok, "deviceLabel": label},
                )

            doc = notification_service.notify_material_prepared(
                self.user_id,
                kind="notes",
                item_title="DBMS Unit 2",
                route="/notes",
            )
            self.assertIsNotNone(doc)
            self.assertEqual(doc["deliveryStatus"], "sent")
            self.assertEqual(doc["pushStats"]["sent"], 2)
            self.assertEqual(doc["pushStats"]["invalidRemoved"], 1)
            # Dead token automatically cleaned up from DB!
            remaining = push_service.list_devices(self.user_id)
            self.assertEqual(len(remaining), 2)
            # Material-ready alerts use 24h TTL for offline reconnect delivery
            self.assertEqual(fake_fcm.sent_messages[0]["webpush"]["headers"]["TTL"], "86400")

    def test_device_token_rebinds_securely_and_isolates_users(self):
        shared_tok = "shared_physical_device_token_1234567890"
        self.client.post("/api/notifications/devices/register", headers=self.headers, json={"token": shared_tok})
        self.assertEqual(len(push_service.list_devices(self.user_id)), 1)

        # Sita signs in on the same device -> token moves strictly to Sita
        self.client.post("/api/notifications/devices/register", headers=self.other_headers, json={"token": shared_tok})
        self.assertEqual(len(push_service.list_devices(self.user_id)), 0)
        self.assertEqual(len(push_service.list_devices(self.other_user_id)), 1)

        # Ravi cannot delete Sita's device
        sita_device_id = push_service.list_devices(self.other_user_id)[0]["id"]
        denied = self.client.delete(f"/api/notifications/devices/{sita_device_id}", headers=self.headers)
        self.assertEqual(denied.status_code, 404)

    def test_cron_endpoint_and_crud_endpoints(self):
        with patch.dict(os.environ, {"CRON_SECRET": "cron-secret-xyz"}):
            self.assertEqual(self.client.post("/api/notifications/cron/study-reminders").status_code, 401)
            ok = self.client.post(
                "/api/notifications/cron/study-reminders",
                headers={"Authorization": "Bearer cron-secret-xyz"},
            )
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.get_json()["usersChecked"], 2)

        t_resp = self.client.post("/api/notifications/test-push", headers=self.headers)
        self.assertEqual(t_resp.status_code, 201)
        nid = t_resp.get_json()["notification"]["_id"]

        st = self.client.get("/api/notifications/status", headers=self.headers)
        self.assertEqual(st.status_code, 200)
        self.assertGreaterEqual(st.get_json()["sloganCount"], 120)

        self.assertEqual(self.client.put(f"/api/notifications/{nid}/read", headers=self.headers).status_code, 200)
        self.assertEqual(self.client.put("/api/notifications/read-all", headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get("/api/notifications/unread-count", headers=self.headers).get_json()["unreadCount"], 0)
        self.assertEqual(self.client.delete(f"/api/notifications/{nid}", headers=self.headers).status_code, 200)


if __name__ == "__main__":
    unittest.main()
