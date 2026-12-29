"""Independent persistent scheduler worker for StudyGenie-AI push reminders.

Run separately from Vercel frontend/serverless functions:
    python backend/scheduler_worker.py

Checks every 60 seconds and dispatches due 6:00 AM, 12:00 PM, 6:00 PM, and
10:00 PM reminders in each user's local timezone (default Asia/Kolkata / IST).
Database-backed slotKey + pushjobexecutions tracking prevents duplicates even
after restarts or redeployments.
"""

from __future__ import annotations

import logging
import os
import signal
import sys
import time
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from core.db import init_db  # noqa: E402
from services import notification_service  # noqa: E402

logging.basicConfig(
    level=getattr(logging, os.getenv("AI_LOG_LEVEL", "INFO").upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("StudyGenie.SchedulerWorker")

_running = True


def _handle_stop(*_args) -> None:
    global _running
    logger.info("Shutdown signal received; stopping scheduler worker gracefully.")
    _running = False


def main() -> None:
    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    interval = max(30, min(900, int(os.getenv("PUSH_SCHEDULER_INTERVAL_SECONDS", "60"))))
    init_db()
    logger.info("StudyGenie Push Scheduler Worker started (poll interval=%ds).", interval)

    while _running:
        try:
            summary = notification_service.dispatch_due_study_reminders_all_users(source="worker")
            if summary.get("remindersCreated") or summary.get("pushSent"):
                logger.info("Dispatched study reminders: %s", summary)
        except Exception as exc:
            logger.exception("Scheduler tick failed: %s", exc)

        # Sleep in 1s chunks so SIGTERM stops promptly.
        for _ in range(interval):
            if not _running:
                break
            time.sleep(1)

    logger.info("StudyGenie Push Scheduler Worker stopped.")


if __name__ == "__main__":
    main()
