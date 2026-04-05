"""
main.py — Entry point for the Gmail Archiver.

Modes (CLI flags):
  --daemon    (default) Start web dashboard + scheduler. Runs indefinitely.
  --run-now   Run the archiver once immediately, then exit. No web server.
  --dry-run   Simulate a run: log what would be archived, write nothing.

Usage inside container:
  python main.py --daemon
  python main.py --run-now
  python main.py --dry-run
"""

import argparse
import logging
import logging.handlers
import sys
import time
from pathlib import Path

# ── Logging must be configured before any local imports that call getLogger ──
def _configure_logging(log_path: Path) -> None:
    """Set up rotating file + stdout logging."""
    log_path.parent.mkdir(parents=True, exist_ok=True)

    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-8s %(name)s — %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root = logging.getLogger()
    root.setLevel(logging.INFO)

    # Stdout handler
    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setFormatter(fmt)
    root.addHandler(stdout_handler)

    # Rotating file handler (5 MB × 3 backups)
    file_handler = logging.handlers.RotatingFileHandler(
        str(log_path), maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)

    # Quiet noisy third-party loggers
    for noisy in ("googleapiclient", "google", "urllib3", "httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


# Bootstrap: load config so we know the log path, then configure logging.
from config import cfg  # noqa: E402  (must come after sys.path is set)

_configure_logging(cfg.log_path)
logger = logging.getLogger(__name__)

# ── Remaining imports (after logging is ready) ────────────────────────────────
from database import DatabaseManager   # noqa: E402
from gmail_client import AuthError, GmailClient  # noqa: E402
from archiver import Archiver  # noqa: E402
from scheduler import Scheduler  # noqa: E402
import web.server as web_server  # noqa: E402


# ── Factory helpers ───────────────────────────────────────────────────────────

def _make_gmail_client() -> GmailClient:
    """Build a GmailClient, raising AuthError with a clear message on failure."""
    return GmailClient(
        credentials_path=cfg.credentials_path,
        token_path=cfg.token_path,
    )


def _make_archiver(dry_run: bool = False) -> Archiver:
    db = DatabaseManager(cfg.db_path)
    gmail = _make_gmail_client()
    return Archiver(gmail=gmail, db=db, dry_run=dry_run)


# ── Run modes ─────────────────────────────────────────────────────────────────

def run_daemon() -> None:
    """Start web server in background thread + scheduler in main thread."""
    logger.info("Gmail Archiver starting in daemon mode.")

    try:
        cfg.validate()
    except (EnvironmentError, FileNotFoundError) as exc:
        logger.critical("Startup validation failed: %s", exc)
        sys.exit(1)

    db = DatabaseManager(cfg.db_path)

    try:
        gmail = _make_gmail_client()
    except AuthError as exc:
        logger.critical("CRITICAL: %s", exc)
        sys.exit(1)

    archiver = Archiver(gmail=gmail, db=db, dry_run=False)
    scheduler = Scheduler(job_fn=archiver.run)

    # Wire up and start the web server (non-blocking, daemon thread)
    web_server.init(db=db, scheduler=scheduler, log_path=cfg.log_path)
    web_server.start_server_thread(port=cfg.dashboard_port)

    # Give the web server a moment to bind
    time.sleep(1)
    logger.info("Dashboard available at http://0.0.0.0:%d", cfg.dashboard_port)

    # Block in scheduler loop
    scheduler.run_blocking()


def run_once(dry_run: bool = False) -> None:
    """Run the archiver once, log results, and exit."""
    mode = "dry-run" if dry_run else "run-now"
    logger.info("Gmail Archiver — %s mode.", mode)

    try:
        cfg.validate()
    except (EnvironmentError, FileNotFoundError) as exc:
        logger.critical("Startup validation failed: %s", exc)
        sys.exit(1)

    try:
        archiver = _make_archiver(dry_run=dry_run)
    except AuthError as exc:
        logger.critical("CRITICAL: %s", exc)
        sys.exit(1)

    stats = archiver.run()
    logger.info(
        "Run finished — found=%d archived=%d filtered=%d skipped=%d errors=%d status=%s",
        stats["found"],
        stats["archived"],
        stats["filtered"],
        stats["skipped"],
        stats["errored"],
        stats["status"],
    )

    exit_code = 0 if stats["status"] == "success" else 1
    sys.exit(exit_code)


# ── CLI ───────────────────────────────────────────────────────────────────────

def _parse_args():
    parser = argparse.ArgumentParser(
        description="Gmail Archiver — archive real emails to disk."
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--daemon",
        action="store_true",
        default=True,
        help="(default) Start scheduler + web dashboard.",
    )
    group.add_argument(
        "--run-now",
        action="store_true",
        help="Archive emails once immediately, then exit.",
    )
    group.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate archiving without writing any files.",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = _parse_args()

    if args.run_now:
        run_once(dry_run=False)
    elif args.dry_run:
        run_once(dry_run=True)
    else:
        # --daemon is the default
        run_daemon()
