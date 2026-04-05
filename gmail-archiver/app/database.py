"""
database.py — SQLite activity database for run history and email logs.

Uses aiosqlite for async access from FastAPI and plain sqlite3 for
synchronous access from the archiver/scheduler threads.
"""

import json
import logging
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at      TEXT    NOT NULL,
    completed_at    TEXT,
    emails_found    INTEGER DEFAULT 0,
    emails_archived INTEGER DEFAULT 0,
    emails_filtered INTEGER DEFAULT 0,
    emails_skipped  INTEGER DEFAULT 0,
    emails_errored  INTEGER DEFAULT 0,
    status          TEXT    DEFAULT 'running'
);

CREATE TABLE IF NOT EXISTS emails (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id           INTEGER REFERENCES runs(id),
    gmail_id         TEXT,
    subject          TEXT,
    sender           TEXT,
    date_received    TEXT,
    date_archived    TEXT,
    folder_path      TEXT,
    attachment_count INTEGER DEFAULT 0,
    attachment_names TEXT    DEFAULT '[]',
    is_human         INTEGER DEFAULT 1,
    filter_reason    TEXT,
    status           TEXT    DEFAULT 'archived',
    error_message    TEXT
);

CREATE INDEX IF NOT EXISTS idx_emails_run_id  ON emails(run_id);
CREATE INDEX IF NOT EXISTS idx_emails_status  ON emails(status);
CREATE INDEX IF NOT EXISTS idx_emails_date    ON emails(date_received);
CREATE INDEX IF NOT EXISTS idx_emails_sender  ON emails(sender);
"""


# ---------------------------------------------------------------------------
# DatabaseManager
# ---------------------------------------------------------------------------

class DatabaseManager:
    """
    Thread-safe synchronous SQLite wrapper.

    Each method opens a short-lived connection so the archiver (running in a
    background thread) and the FastAPI server can both use it safely.
    """

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_db(self) -> None:
        """Create tables if they do not exist."""
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
        logger.debug("Database initialised at %s", self.db_path)

    # ── Runs ──────────────────────────────────────────────────────────────────

    def start_run(self) -> int:
        """Insert a new run record and return its id."""
        now = datetime.utcnow().isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO runs (started_at, status) VALUES (?, 'running')",
                (now,),
            )
            conn.commit()
            return cur.lastrowid

    def complete_run(self, run_id: int, stats: Dict[str, Any]) -> None:
        """Update a run record with final stats."""
        now = datetime.utcnow().isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE runs
                SET completed_at    = ?,
                    emails_found    = ?,
                    emails_archived = ?,
                    emails_filtered = ?,
                    emails_skipped  = ?,
                    emails_errored  = ?,
                    status          = ?
                WHERE id = ?
                """,
                (
                    now,
                    stats.get("found", 0),
                    stats.get("archived", 0),
                    stats.get("filtered", 0),
                    stats.get("skipped", 0),
                    stats.get("errored", 0),
                    stats.get("status", "success"),
                    run_id,
                ),
            )
            conn.commit()

    def get_recent_runs(self, limit: int = 20) -> List[Dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    # ── Emails ────────────────────────────────────────────────────────────────

    def log_email(
        self,
        run_id: int,
        email_data: Dict[str, Any],
        result: Dict[str, Any],
    ) -> None:
        """Record an email processing outcome."""
        attachment_names = json.dumps(result.get("attachment_names", []))
        date_received = ""
        if email_data.get("date_received"):
            dr = email_data["date_received"]
            date_received = dr.isoformat() if isinstance(dr, datetime) else str(dr)

        date_archived = ""
        if result.get("date_archived"):
            da = result["date_archived"]
            date_archived = da.isoformat() if isinstance(da, datetime) else str(da)

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO emails (
                    run_id, gmail_id, subject, sender, date_received,
                    date_archived, folder_path, attachment_count,
                    attachment_names, is_human, filter_reason, status,
                    error_message
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    run_id,
                    email_data.get("id", ""),
                    email_data.get("subject", ""),
                    email_data.get("sender", ""),
                    date_received,
                    date_archived,
                    result.get("folder_path", ""),
                    result.get("attachment_count", 0),
                    attachment_names,
                    1 if result.get("is_human", True) else 0,
                    result.get("filter_reason", ""),
                    result.get("status", "archived"),
                    result.get("error_message", ""),
                ),
            )
            conn.commit()

    def get_emails(
        self,
        status: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        search: Optional[str] = None,
        page: int = 1,
        per_page: int = 25,
    ) -> Dict[str, Any]:
        """Return paginated email records with optional filters."""
        conditions: List[str] = []
        params: List[Any] = []

        if status:
            conditions.append("status = ?")
            params.append(status)
        if date_from:
            conditions.append("date_received >= ?")
            params.append(date_from)
        if date_to:
            conditions.append("date_received <= ?")
            params.append(date_to + "T23:59:59")
        if search:
            conditions.append("(subject LIKE ? OR sender LIKE ?)")
            like = f"%{search}%"
            params.extend([like, like])

        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

        offset = (page - 1) * per_page

        with self._connect() as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) as cnt FROM emails {where}", params
            ).fetchone()
            total = total_row["cnt"] if total_row else 0

            rows = conn.execute(
                f"SELECT * FROM emails {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                params + [per_page, offset],
            ).fetchall()

        return {
            "total": total,
            "page": page,
            "per_page": per_page,
            "pages": max(1, (total + per_page - 1) // per_page),
            "items": [dict(r) for r in rows],
        }

    def get_stats(self) -> Dict[str, Any]:
        """Return aggregate stats for the dashboard summary cards."""
        with self._connect() as conn:
            totals = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN status = 'archived'  THEN 1 ELSE 0 END) AS total_archived,
                    SUM(CASE WHEN status = 'filtered'  THEN 1 ELSE 0 END) AS total_filtered,
                    SUM(CASE WHEN status = 'skipped'   THEN 1 ELSE 0 END) AS total_skipped,
                    SUM(CASE WHEN status = 'error'     THEN 1 ELSE 0 END) AS total_errors
                FROM emails
                """
            ).fetchone()

            last_run = conn.execute(
                "SELECT * FROM runs ORDER BY id DESC LIMIT 1"
            ).fetchone()

        stats = {
            "total_archived": totals["total_archived"] or 0,
            "total_filtered": totals["total_filtered"] or 0,
            "total_skipped": totals["total_skipped"] or 0,
            "total_errors": totals["total_errors"] or 0,
            "last_run": dict(last_run) if last_run else None,
        }
        return stats
