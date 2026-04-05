"""
archiver.py — Core email archiving logic.

Downloads each email, classifies it, and writes files to the output
directory.  Every outcome is recorded in the database.
"""

import logging
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import html2text

from classifier import EmailClassifier
from config import cfg
from database import DatabaseManager
from gmail_client import AuthError, GmailClient

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_UNSAFE_CHARS = re.compile(r'[/\\:*?"<>|]')


def _sanitize(name: str, max_len: int = 80) -> str:
    """Strip filesystem-unsafe characters and truncate."""
    name = _UNSAFE_CHARS.sub("_", name).strip(". ")
    # Collapse consecutive underscores/spaces
    name = re.sub(r"[\s_]+", " ", name).strip()
    return name[:max_len] if name else "no-subject"


def _unique_dir(parent: Path, name: str) -> Path:
    """Return parent/name, appending _2, _3 … if it already exists."""
    candidate = parent / name
    if not candidate.exists():
        return candidate
    counter = 2
    while True:
        candidate = parent / f"{name}_{counter}"
        if not candidate.exists():
            return candidate
        counter += 1


def _unique_file(directory: Path, filename: str) -> Path:
    """
    Return directory/filename, appending _2, _3 … before the extension
    if a file with the same name already exists.
    """
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    counter = 2
    while True:
        candidate = directory / f"{stem}_{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def _html_to_text(html: str) -> str:
    converter = html2text.HTML2Text()
    converter.ignore_links = False
    converter.body_width = 0
    return converter.handle(html)


def _check_disk_space(path: Path, min_mb: int = 50) -> bool:
    """Return False if free space drops below min_mb megabytes."""
    try:
        usage = shutil.disk_usage(str(path))
        return (usage.free / 1024 / 1024) >= min_mb
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Archiver
# ---------------------------------------------------------------------------

class Archiver:
    def __init__(
        self,
        gmail: GmailClient,
        db: DatabaseManager,
        dry_run: bool = False,
    ) -> None:
        self.gmail = gmail
        self.db = db
        self.dry_run = dry_run
        self.output_dir = cfg.output_dir
        self.classifier = EmailClassifier()

    def run(self) -> Dict[str, int]:
        """
        Execute a single archiving pass.  Returns stats dict.
        Never raises — all per-email errors are caught and logged.
        """
        stats: Dict[str, int] = {
            "found": 0,
            "archived": 0,
            "filtered": 0,
            "skipped": 0,
            "errored": 0,
            "status": "success",
        }

        run_id = self.db.start_run()
        logger.info("=== Archiver run started (run_id=%d) ===", run_id)

        try:
            emails = self._fetch_emails()
        except AuthError as exc:
            logger.critical("CRITICAL: Auth failure — %s", exc)
            stats["status"] = "error"
            self.db.complete_run(run_id, stats)
            return stats
        except Exception as exc:
            logger.error("Failed to fetch emails: %s", exc, exc_info=True)
            stats["status"] = "error"
            self.db.complete_run(run_id, stats)
            return stats

        stats["found"] = len(emails)

        for email in emails:
            if not _check_disk_space(self.output_dir):
                logger.critical(
                    "CRITICAL: Disk space below 50 MB — stopping run gracefully."
                )
                stats["status"] = "error"
                break

            outcome = self._process_email(run_id, email)
            stats[outcome] = stats.get(outcome, 0) + 1

        self.db.complete_run(run_id, stats)
        logger.info(
            "=== Run complete — found=%d archived=%d filtered=%d "
            "skipped=%d errors=%d ===",
            stats["found"],
            stats["archived"],
            stats["filtered"],
            stats["skipped"],
            stats["errored"],
        )
        return stats

    # ── Internals ─────────────────────────────────────────────────────────────

    def _fetch_emails(self):
        label_ids = [cfg.filter_label] if cfg.filter_label else ["INBOX"]
        query_parts: List[str] = []
        if cfg.filter_sender:
            query_parts.append(f"from:{cfg.filter_sender}")
        if cfg.filter_subject_contains:
            query_parts.append(f"subject:{cfg.filter_subject_contains}")

        return self.gmail.get_emails(
            label_ids=label_ids,
            query=" ".join(query_parts),
            only_unread=cfg.only_unread,
        )

    def _process_email(self, run_id: int, email: Dict[str, Any]) -> str:
        """
        Classify, archive (or skip), and record one email.
        Returns one of: "archived" | "filtered" | "skipped" | "errored"
        """
        subject = email.get("subject", "(no subject)")
        sender = email.get("sender", "")
        gmail_id = email.get("id", "")

        try:
            # ── Classify ──────────────────────────────────────────────────────
            classification = EmailClassifier.classify(email)

            if not classification["is_human"]:
                self.db.log_email(
                    run_id,
                    email,
                    {
                        "is_human": False,
                        "filter_reason": classification["reason"],
                        "status": "filtered",
                    },
                )
                return "filtered"

            # ── Determine output folder ───────────────────────────────────────
            date_received: datetime = email.get("date_received") or datetime.utcnow()
            date_str = date_received.strftime("%Y-%m-%d")
            safe_subject = _sanitize(subject)
            day_dir = self.output_dir / date_str
            email_dir = _unique_dir(day_dir, safe_subject)

            # ── Skip check ────────────────────────────────────────────────────
            body_file = email_dir / "body.txt"
            if email_dir.exists() and body_file.exists():
                logger.info("SKIP (already archived): %s", email_dir)
                self.db.log_email(
                    run_id,
                    email,
                    {
                        "is_human": True,
                        "folder_path": str(email_dir),
                        "status": "skipped",
                    },
                )
                return "skipped"

            if self.dry_run:
                logger.info(
                    "[DRY-RUN] Would archive '%s' → %s", subject, email_dir
                )
                self.db.log_email(
                    run_id,
                    email,
                    {
                        "is_human": True,
                        "folder_path": str(email_dir),
                        "status": "skipped",
                        "error_message": "dry-run",
                    },
                )
                return "skipped"

            # ── Write to disk ─────────────────────────────────────────────────
            email_dir.mkdir(parents=True, exist_ok=True)
            attachment_names = self._write_email(email, email_dir)

            # ── Mark as read ──────────────────────────────────────────────────
            if cfg.mark_as_read:
                try:
                    self.gmail.mark_as_read(gmail_id)
                except Exception as exc:
                    logger.warning(
                        "Could not mark %s as read: %s", gmail_id, exc
                    )

            self.db.log_email(
                run_id,
                email,
                {
                    "is_human": True,
                    "folder_path": str(email_dir),
                    "attachment_count": len(attachment_names),
                    "attachment_names": attachment_names,
                    "date_archived": datetime.utcnow(),
                    "status": "archived",
                },
            )
            logger.info("ARCHIVED '%s' → %s", subject, email_dir)
            return "archived"

        except Exception as exc:
            logger.error(
                "ERROR processing '%s' from %s: %s",
                subject,
                sender,
                exc,
                exc_info=True,
            )
            self.db.log_email(
                run_id,
                email,
                {
                    "is_human": True,
                    "status": "error",
                    "error_message": str(exc),
                },
            )
            return "errored"

    def _write_email(
        self, email: Dict[str, Any], email_dir: Path
    ) -> List[str]:
        """Write body.txt and all attachments.  Returns list of attachment filenames."""
        body_text = email.get("body_text", "")
        body_html = email.get("body_html", "")

        # Convert HTML-only emails to plain text
        if not body_text.strip() and body_html:
            body_text = _html_to_text(body_html)

        # Build header block
        date_received = email.get("date_received") or datetime.utcnow()
        date_str = (
            date_received.strftime("%a, %d %b %Y %H:%M:%S UTC")
            if isinstance(date_received, datetime)
            else str(date_received)
        )
        header_block = (
            f"From: {email.get('sender', '')}\n"
            f"To: {email.get('to', '')}\n"
            f"Date: {date_str}\n"
            f"Subject: {email.get('subject', '')}\n"
            "\n"
        )

        body_file = email_dir / "body.txt"
        body_file.write_text(header_block + body_text, encoding="utf-8")

        # Write attachments
        attachment_names: List[str] = []
        for att in email.get("attachments", []):
            raw_name = att.get("filename") or "attachment"
            dest = _unique_file(email_dir, _sanitize(raw_name, max_len=200))
            dest.write_bytes(att["data"])
            attachment_names.append(dest.name)
            logger.debug("  Saved attachment: %s", dest)

        return attachment_names
