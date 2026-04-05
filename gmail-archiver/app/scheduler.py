"""
scheduler.py — Runs the archiver on a configurable weekly schedule.

Uses the `schedule` library.  Runs in the main thread so signals (SIGTERM,
KeyboardInterrupt) shut it down cleanly.
"""

import logging
import threading
from datetime import datetime
from typing import Callable, Optional

import schedule

from config import cfg

logger = logging.getLogger(__name__)

# Maps schedule library's day-of-week methods
_DAY_MAP = {
    "monday":    schedule.every().monday,
    "tuesday":   schedule.every().tuesday,
    "wednesday": schedule.every().wednesday,
    "thursday":  schedule.every().thursday,
    "friday":    schedule.every().friday,
    "saturday":  schedule.every().saturday,
    "sunday":    schedule.every().sunday,
}


class Scheduler:
    """
    Wraps the `schedule` library to run `job_fn` at the configured
    days/time.

    Also exposes `trigger_now()` so the web dashboard's "Run Now"
    button can kick off an immediate run without waiting for the next
    scheduled slot.
    """

    def __init__(self, job_fn: Callable) -> None:
        self.job_fn = job_fn
        self._running_lock = threading.Lock()
        self._is_running = False
        self._last_run: Optional[datetime] = None
        self._register_jobs()

    # ── Setup ─────────────────────────────────────────────────────────────────

    def _register_jobs(self) -> None:
        schedule.clear()
        for day in cfg.schedule_days:
            day_job = _DAY_MAP.get(day)
            if day_job is None:
                logger.warning("Unknown schedule day '%s' — skipped.", day)
                continue
            day_job.at(cfg.schedule_time).do(self._safe_run)
            logger.info("Scheduled archiver on %s at %s", day, cfg.schedule_time)

    # ── Run helpers ───────────────────────────────────────────────────────────

    def _safe_run(self) -> None:
        """Execute the job function, protecting against concurrent runs."""
        if not self._running_lock.acquire(blocking=False):
            logger.warning(
                "A run is already in progress — skipping scheduled trigger."
            )
            return
        try:
            self._is_running = True
            self._last_run = datetime.utcnow()
            logger.info("Scheduler: starting archiver run.")
            self.job_fn()
        except Exception as exc:
            logger.error("Unhandled error in archiver run: %s", exc, exc_info=True)
        finally:
            self._is_running = False
            self._running_lock.release()

    def trigger_now(self) -> bool:
        """
        Request an immediate run in a background thread.

        Returns True if the run was started, False if one is already running.
        """
        if self._is_running:
            logger.info("trigger_now: a run is already in progress.")
            return False

        thread = threading.Thread(target=self._safe_run, daemon=True, name="archiver-run-now")
        thread.start()
        return True

    # ── Main loop ─────────────────────────────────────────────────────────────

    def run_blocking(self) -> None:
        """
        Block the calling thread, running pending jobs every second.
        Exits cleanly on KeyboardInterrupt.
        """
        import time
        logger.info("Scheduler loop started. Press Ctrl+C to stop.")
        try:
            while True:
                schedule.run_pending()
                time.sleep(1)
        except KeyboardInterrupt:
            logger.info("Scheduler stopped by user.")
