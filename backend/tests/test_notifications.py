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
import json  # noqa: E402
from services import notification_service, push_service, push_templates, slogan_engine  # noqa: E402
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

    def WebpushNotificationAction(self, **kwargs):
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
        self.tpl_db_patch = patch.object(push_templates, "get_db", return_value=self.db)
        self.slogan_db_patch = patch.object(slogan_engine, "get_db", return_value=self.db)
        for p in (self.db_patch, self.notif_db_patch, self.push_db_patch, self.tpl_db_patch, self.slogan_db_patch):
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
        for p in (self.slogan_db_patch, self.tpl_db_patch, self.push_db_patch, self.notif_db_patch, self.db_patch):
            p.stop()

    def test_slogan_bank_has_at_least_30_unique_per_slot_and_avoids_repeats(self):
        self.assertGreaterEqual(slogan_engine.total_slogan_count(), 120)
        for slot in ("morning", "afternoon", "evening", "night"):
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

            # 22:10 IST -> all 4 strict slots (06, 12, 18, 22) are created;
            # 22:00 is within the 2h push grace window -> real FCM push sent!
            ist_2210 = datetime(2026, 12, 29, 22, 10, tzinfo=IST)
            summary1 = notification_service.dispatch_due_study_reminders_all_users(now=ist_2210, source="test")
            self.assertEqual(summary1["remindersCreated"], 8)  # 4 slots * 2 users
            self.assertEqual(summary1["pushSent"], 1)  # Ravi's 10 PM slot pushed with high urgency + 4h TTL
            self.assertEqual(fake_fcm.sent_messages[0]["webpush"]["headers"]["TTL"], "14400")
            self.assertEqual(fake_fcm.sent_messages[0]["webpush"]["headers"]["Urgency"], "high")
            self.assertFalse(fake_fcm.sent_messages[0]["webpush"]["notification"]["renotify"])

            # Simulated backend restart / second cron tick -> ZERO duplicates!
            summary2 = notification_service.dispatch_due_study_reminders_all_users(now=ist_2210, source="restart")
            self.assertEqual(summary2["remindersCreated"], 0)
            self.assertEqual(summary2["pushSent"], 0)
            self.assertEqual(self.db.pushjobexecutions.count_documents({}), 2)

    def test_individual_slot_toggle_and_timezone_preference_respected(self):
        # Disable 10 PM (22) slot and switch timezone to UTC
        pref = self.client.put(
            "/api/notifications/preferences",
            headers=self.headers,
            json={"timezone": "UTC", "slots": {"22": False}},
        )
        self.assertEqual(pref.status_code, 200)
        self.assertEqual(pref.get_json()["preferences"]["timezone"], "UTC")
        self.assertFalse(pref.get_json()["preferences"]["slots"]["22"])

        utc_23 = datetime(2026, 12, 29, 23, 0, tzinfo=timezone.utc)
        res = notification_service.ensure_due_study_reminders(self.user_id, now=utc_23, send_push=False)
        self.assertEqual(res["created"], 3)  # 06, 12, 18 only (22 disabled!)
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
            # Material-ready alerts use 24h TTL + high urgency for instant reconnect delivery
            self.assertEqual(fake_fcm.sent_messages[0]["webpush"]["headers"]["TTL"], "86400")
            self.assertEqual(fake_fcm.sent_messages[0]["webpush"]["headers"]["Urgency"], "high")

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

    def test_rich_template_banners_exist_and_personalize_with_live_stats(self):
        public_dir = BACKEND_ROOT.parent / "frontend" / "public"
        catalog = push_templates.get_template_catalog()
        self.assertEqual(len(catalog), 5)
        for tpl in catalog:
            banner_path = public_dir / tpl["banner"].lstrip("/")
            self.assertTrue(banner_path.is_file(), f"Missing banner: {banner_path}")
            self.assertGreater(banner_path.stat().st_size, 10_000, f"Banner too small: {banner_path}")
            self.assertEqual(len(tpl["actions"]), 2)

        now = datetime.now(timezone.utc)
        for days_ago in (0, 1, 2):
            self.db.plannertasks.insert_one({
                "user": self.user_id,
                "status": "completed",
                "completedAt": now - timedelta(days=days_ago),
            })
        self.db.flashcards.insert_one({"user": self.user_id, "isLearned": False})
        self.db.flashcards.insert_one({"user": self.user_id, "isLearned": False})
        self.db.quizzes.insert_one({
            "user": self.user_id,
            "attempts": [{"score": 2, "total": 5, "submittedAt": now}],
        })

        morning = push_templates.decorate_notification(
            self.user_id,
            category="morning",
            title="Hey buddy! Wake up!",
            message="Time to learn.",
            route="/planner",
        )
        self.assertIn("Ravi", morning["title"])
        self.assertIn("3-day streak", morning["message"])
        self.assertEqual(morning["image"], "/push-banner-morning.png")

        night = push_templates.decorate_notification(
            self.user_id,
            category="night",
            title="Night recap!",
            message="Rest well.",
            route="/flashcards",
        )
        self.assertIn("2 flashcards", night["message"])

        evening = push_templates.decorate_notification(
            self.user_id,
            category="evening",
            title="Revision time!",
            message="One last push.",
            route="/quiz",
        )
        self.assertIn("1 weak quiz", evening["message"])

    def test_next_reminder_countdown_and_category_test_push(self):
        prefs = {
            "dailyReminders": True,
            "materialReady": True,
            "timezone": "Asia/Kolkata",
            "slots": {"06": True, "12": False, "18": True, "22": True},
        }
        # 10:30 IST -> 12:00 disabled, so next is 18:00 IST (450 mins)
        now_ist = datetime(2026, 12, 29, 10, 30, tzinfo=IST)
        nxt = notification_service.compute_next_reminder(prefs, now=now_ist)
        self.assertIsNotNone(nxt)
        self.assertEqual(nxt["code"], "18")
        self.assertEqual(nxt["inMinutes"], 450)
        self.assertFalse(nxt["isTomorrow"])

        # 20:00 IST -> next today is 22:00 IST (120 mins)
        eve_ist = datetime(2026, 12, 29, 20, 0, tzinfo=IST)
        nxt_night = notification_service.compute_next_reminder(prefs, now=eve_ist)
        self.assertEqual(nxt_night["code"], "22")
        self.assertEqual(nxt_night["inMinutes"], 120)
        self.assertFalse(nxt_night["isTomorrow"])

        # 22:30 IST -> rolls over to tomorrow 06:00 IST
        late_ist = datetime(2026, 12, 29, 22, 30, tzinfo=IST)
        nxt_tom = notification_service.compute_next_reminder(prefs, now=late_ist)
        self.assertEqual(nxt_tom["code"], "06")
        self.assertTrue(nxt_tom["isTomorrow"])

        # Disabled master toggle -> None
        self.assertIsNone(notification_service.compute_next_reminder({**prefs, "dailyReminders": False}, now=now_ist))

        # Test push supports category selection across all 5 templates
        fake_fcm = _FakeMessaging()
        with patch.object(push_service, "get_firebase_messaging", return_value=fake_fcm):
            self.client.post(
                "/api/notifications/devices/register",
                headers=self.headers,
                json={"token": "rich_push_test_device_token_1234567890"},
            )
            # Default pushStyle="clean": OS shade gets calm native-app text (no banner/buttons),
            # while the in-app notification doc keeps the rich banner + 2 quick actions!
            for cat, expected_banner in (
                ("morning", "/push-banner-morning.png"),
                ("afternoon", "/push-banner-afternoon.png"),
                ("evening", "/push-banner-evening.png"),
                ("night", "/push-banner-night.png"),
                ("material_ready", "/push-banner-material.png"),
            ):
                resp = self.client.post("/api/notifications/test-push", headers=self.headers, json={"category": cat})
                self.assertEqual(resp.status_code, 201)
                notif = resp.get_json()["notification"]
                self.assertEqual(notif["image"], expected_banner)
                self.assertEqual(len(notif["actions"]), 2)
                self.assertEqual(notif["pushStyle"], "clean")
                last_msg = fake_fcm.sent_messages[-1]
                wp_notif = last_msg["webpush"]["notification"]
                self.assertEqual(wp_notif["title"], "StudyGenie AI")
                self.assertNotIn("image", wp_notif)
                self.assertNotIn("actions", wp_notif)
                self.assertEqual(wp_notif["tag"], f"sg-{notif['_id']}")

            # Switch user preference to "rich" -> OS shade now carries banner + 2 actions
            self.client.put("/api/notifications/preferences", headers=self.headers, json={"pushStyle": "rich"})
            resp_rich = self.client.post("/api/notifications/test-push", headers=self.headers, json={"category": "morning"})
            self.assertEqual(resp_rich.status_code, 201)
            self.assertEqual(resp_rich.get_json()["notification"]["pushStyle"], "rich")
            rich_msg = fake_fcm.sent_messages[-1]
            self.assertTrue(rich_msg["webpush"]["notification"]["image"].endswith("/push-banner-morning.png"))
            self.assertEqual(len(rich_msg["webpush"]["notification"]["actions"]), 2)

    def test_firebase_admin_message_encoder_serializes_image_and_actions(self):
        from firebase_admin import messaging as real_messaging
        from firebase_admin._messaging_encoder import MessageEncoder

        captured = []

        class _CapturingMessaging:
            Message = real_messaging.Message
            WebpushConfig = real_messaging.WebpushConfig
            WebpushNotification = real_messaging.WebpushNotification
            WebpushNotificationAction = real_messaging.WebpushNotificationAction
            WebpushFCMOptions = real_messaging.WebpushFCMOptions
            UnregisteredError = real_messaging.UnregisteredError
            SenderIdMismatchError = real_messaging.SenderIdMismatchError

            def send(self, msg):
                captured.append(json.loads(json.dumps(msg, cls=MessageEncoder)))
                return "projects/studygenie-ai-d11b0/messages/mock-1"

        self.db.pushsubscriptions.insert_one({
            "user": self.user_id,
            "token": "encoder_test_token_1234567890abcdef",
            "active": True,
        })
        with patch.object(push_service, "get_firebase_messaging", return_value=_CapturingMessaging()):
            res = push_service.send_push_to_user(
                self.user_id,
                title="StudyGenie AI",
                body="6:00 AM morning study plan: open your workspace when you are ready.",
                route="/planner",
                category="morning",
                image="/push-banner-morning.png",
                actions=[
                    {"action": "study", "title": "Start Studying", "route": "/planner"},
                    {"action": "plan", "title": "View Plan", "route": "/planner"},
                ],
                vibrate=[120, 60, 120],
                push_style="rich",
            )
        self.assertEqual(res["status"], "sent")
        encoded = captured[0]
        wp_notif = encoded["webpush"]["notification"]
        self.assertEqual(wp_notif["image"], "https://studygenie-ai-orpin.vercel.app/push-banner-morning.png")
        self.assertEqual(
            wp_notif["actions"],
            [
                {"action": "study", "title": "Start Studying"},
                {"action": "plan", "title": "View Plan"},
            ],
        )
        self.assertEqual(wp_notif["vibrate"], [120, 60, 120])
        self.assertEqual(json.loads(encoded["data"]["actionRoutes"])["study"], "/planner")

        # Clean mode serializes with zero image/actions/vibrate in OS shade
        with patch.object(push_service, "get_firebase_messaging", return_value=_CapturingMessaging()):
            res_clean = push_service.send_push_to_user(
                self.user_id,
                title="StudyGenie AI",
                body="Your study notes are ready to view.",
                route="/notes",
                category="notes",
                image="/push-banner-material.png",
                actions=[{"action": "open", "title": "Open Now", "route": "/notes"}],
                push_style="clean",
            )
        self.assertEqual(res_clean["status"], "sent")
        clean_wp = captured[1]["webpush"]["notification"]
        self.assertNotIn("image", clean_wp)
        self.assertNotIn("actions", clean_wp)
        self.assertNotIn("vibrate", clean_wp)


if __name__ == "__main__":
    unittest.main()
