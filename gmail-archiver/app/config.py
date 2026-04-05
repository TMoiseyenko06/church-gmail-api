"""
config.py — Centralised configuration loaded from environment variables.

All values are read once at import time so the rest of the application can
do a plain `from config import cfg` without worrying about dotenv loading
order.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

from dotenv import load_dotenv

# Load .env from the project root (or from the container's CWD).
load_dotenv()


def _require(name: str) -> str:
    """Return env var or raise a clear startup error."""
    value = os.getenv(name, "").strip()
    if not value:
        raise EnvironmentError(
            f"Required environment variable '{name}' is not set. "
            "Check your .env file."
        )
    return value


def _bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes")


def _int(name: str, default: int = 0) -> int:
    try:
        return int(os.getenv(name, str(default)).strip())
    except ValueError:
        return default


@dataclass
class Config:
    # ── Auth ──────────────────────────────────────────────────────────────────
    credentials_path: Path = field(
        default_factory=lambda: Path(
            os.getenv("GOOGLE_CREDENTIALS_PATH", "/config/credentials.json")
        )
    )
    token_path: Path = field(
        default_factory=lambda: Path(
            os.getenv("TOKEN_PATH", "/config/token.json")
        )
    )

    # ── Paths ─────────────────────────────────────────────────────────────────
    output_dir: Path = field(
        default_factory=lambda: Path(os.getenv("OUTPUT_DIR", "/archive"))
    )
    log_path: Path = field(
        default_factory=lambda: Path(os.getenv("LOG_PATH", "/logs/archiver.log"))
    )
    db_path: Path = field(
        default_factory=lambda: Path(os.getenv("DB_PATH", "/logs/activity.db"))
    )

    # ── Dashboard ─────────────────────────────────────────────────────────────
    dashboard_port: int = field(
        default_factory=lambda: _int("DASHBOARD_PORT", 8080)
    )
    timezone: str = field(
        default_factory=lambda: os.getenv("TIMEZONE", "America/New_York")
    )

    # ── Schedule ──────────────────────────────────────────────────────────────
    schedule_days: List[str] = field(default_factory=list)
    schedule_time: str = "08:00"

    # ── Gmail filters ─────────────────────────────────────────────────────────
    filter_label: str = "INBOX"
    filter_sender: str = ""
    filter_subject_contains: str = ""
    only_unread: bool = True
    mark_as_read: bool = True

    def __post_init__(self) -> None:
        # Schedule days
        raw_days = os.getenv("SCHEDULE_DAYS", "monday,wednesday,friday")
        if raw_days.lower() == "daily":
            self.schedule_days = [
                "monday", "tuesday", "wednesday",
                "thursday", "friday", "saturday", "sunday",
            ]
        else:
            self.schedule_days = [
                d.strip().lower() for d in raw_days.split(",") if d.strip()
            ]

        self.schedule_time = os.getenv("SCHEDULE_TIME", "08:00").strip()

        # Gmail filters
        self.filter_label = os.getenv("FILTER_LABEL", "INBOX").strip()
        self.filter_sender = os.getenv("FILTER_SENDER", "").strip()
        self.filter_subject_contains = os.getenv(
            "FILTER_SUBJECT_CONTAINS", ""
        ).strip()
        self.only_unread = _bool("ONLY_UNREAD", True)
        self.mark_as_read = _bool("MARK_AS_READ", True)

    def validate(self) -> None:
        """
        Raise EnvironmentError or FileNotFoundError early so the container
        fails fast with a useful message rather than crashing mid-run.
        """
        if not self.credentials_path.exists():
            raise FileNotFoundError(
                f"Google credentials not found at {self.credentials_path}. "
                "Mount the config directory and copy credentials.json there."
            )
        if not self.token_path.exists():
            raise FileNotFoundError(
                f"OAuth token not found at {self.token_path}. "
                "Run auth/generate_token.py on a machine with a browser, "
                "then copy token.json to the config directory."
            )

        # Ensure writable output dirs exist (create them if they don't).
        for directory in (self.output_dir, self.log_path.parent, self.db_path.parent):
            directory.mkdir(parents=True, exist_ok=True)

        if not self.schedule_days:
            raise EnvironmentError(
                "SCHEDULE_DAYS is empty. "
                "Set it to comma-separated day names or 'daily'."
            )

        # Validate time format
        parts = self.schedule_time.split(":")
        if len(parts) != 2 or not all(p.isdigit() for p in parts):
            raise EnvironmentError(
                f"SCHEDULE_TIME '{self.schedule_time}' is invalid. "
                "Use HH:MM format, e.g. 08:00."
            )


# Singleton — import this everywhere.
cfg = Config()
