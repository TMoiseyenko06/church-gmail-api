"""
gmail_client.py — Authenticated Gmail API wrapper.

Handles token loading, silent refresh, and email fetching with full header
preservation so the classifier can inspect every header field.
"""

import base64
import email as email_lib
import logging
import time
from datetime import datetime, timezone
from email.header import decode_header, make_header
from pathlib import Path
from typing import Any, Dict, List, Optional

from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

logger = logging.getLogger(__name__)

# Gmail API scopes required
SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]


class AuthError(Exception):
    """Raised when OAuth token cannot be refreshed."""


class GmailClient:
    """
    Thin wrapper around the Gmail REST API.

    Loads and silently refreshes the OAuth token on every instantiation.
    If the token cannot be refreshed, raises AuthError with a clear message
    that includes re-authentication instructions.
    """

    def __init__(self, credentials_path: Path, token_path: Path) -> None:
        self.credentials_path = credentials_path
        self.token_path = token_path
        self._service = self._build_service()

    # ── Auth ──────────────────────────────────────────────────────────────────

    def _build_service(self):
        """Load credentials, refresh if needed, return API service object."""
        if not self.token_path.exists():
            raise AuthError(
                f"Token file not found at {self.token_path}. "
                "Run auth/generate_token.py on a local machine with a browser "
                "and copy the resulting token.json to the config directory."
            )

        creds = Credentials.from_authorized_user_file(str(self.token_path), SCOPES)

        if creds.expired and creds.refresh_token:
            logger.info("OAuth token expired — attempting silent refresh…")
            try:
                creds.refresh(Request())
                # Persist the refreshed token
                self.token_path.write_text(creds.to_json())
                logger.info("Token refreshed and saved.")
            except (RefreshError, TransportError) as exc:
                raise AuthError(
                    f"Token refresh failed: {exc}. "
                    "Re-run auth/generate_token.py on a machine with a browser, "
                    "copy the new token.json to the config directory, then "
                    "restart the container."
                ) from exc

        if not creds.valid:
            raise AuthError(
                "OAuth credentials are not valid and could not be refreshed. "
                "Re-run auth/generate_token.py."
            )

        return build("gmail", "v1", credentials=creds)

    # ── Public API ────────────────────────────────────────────────────────────

    def get_emails(
        self,
        label_ids: Optional[List[str]] = None,
        query: str = "",
        only_unread: bool = True,
    ) -> List[Dict[str, Any]]:
        """
        Fetch emails matching the given criteria.

        Returns a list of email dicts with full raw headers preserved.
        Applies exponential backoff (3 retries) on rate-limit errors.
        """
        label_ids = label_ids or ["INBOX"]
        if only_unread:
            query = ("is:unread " + query).strip()

        logger.info(
            "Fetching emails — labels=%s query='%s'", label_ids, query
        )

        message_ids = self._list_messages(label_ids, query)
        logger.info("Found %d message(s) to process.", len(message_ids))

        emails = []
        for msg_id in message_ids:
            raw = self._fetch_message(msg_id)
            if raw:
                parsed = self._parse_message(raw)
                if parsed:
                    emails.append(parsed)

        return emails

    def mark_as_read(self, message_id: str) -> None:
        """Remove the UNREAD label from a message."""
        self._api_call_with_retry(
            self._service.users()
            .messages()
            .modify(
                userId="me",
                id=message_id,
                body={"removeLabelIds": ["UNREAD"]},
            )
        )
        logger.debug("Marked %s as read.", message_id)

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _list_messages(self, label_ids: List[str], query: str) -> List[str]:
        """Return all message IDs matching the filter (handles pagination)."""
        ids = []
        page_token = None

        while True:
            kwargs: Dict[str, Any] = {
                "userId": "me",
                "labelIds": label_ids,
                "maxResults": 500,
            }
            if query:
                kwargs["q"] = query
            if page_token:
                kwargs["pageToken"] = page_token

            response = self._api_call_with_retry(
                self._service.users().messages().list(**kwargs)
            )
            if not response:
                break

            ids.extend(m["id"] for m in response.get("messages", []))
            page_token = response.get("nextPageToken")
            if not page_token:
                break

        return ids

    def _fetch_message(self, message_id: str) -> Optional[Dict]:
        """Fetch the full RFC 2822 message (base64-encoded)."""
        return self._api_call_with_retry(
            self._service.users()
            .messages()
            .get(userId="me", id=message_id, format="raw")
        )

    def _parse_message(self, raw_msg: Dict) -> Optional[Dict[str, Any]]:
        """
        Decode the raw Gmail message into a structured dict including:
          - Parsed fields (subject, sender, date, bodies)
          - Full headers dict
          - Attachments list
        """
        try:
            raw_bytes = base64.urlsafe_b64decode(raw_msg.get("raw", "") + "==")
            msg: email_lib.message.Message = email_lib.message_from_bytes(raw_bytes)
        except Exception as exc:
            logger.warning("Failed to parse message %s: %s", raw_msg.get("id"), exc)
            return None

        # ── Headers ───────────────────────────────────────────────────────────
        headers: Dict[str, str] = {}
        for key, value in msg.items():
            try:
                decoded = str(make_header(decode_header(value)))
            except Exception:
                decoded = value or ""
            headers[key] = decoded

        def _hdr(name: str) -> str:
            return headers.get(name, "")

        # ── Date ──────────────────────────────────────────────────────────────
        date_received = self._parse_date(_hdr("Date"))

        # ── Bodies + Attachments ──────────────────────────────────────────────
        body_text = ""
        body_html = ""
        attachments: List[Dict[str, Any]] = []

        for part in msg.walk():
            content_type = part.get_content_type()
            disposition = part.get_content_disposition() or ""
            filename = part.get_filename()

            if disposition == "attachment" or filename:
                payload = part.get_payload(decode=True)
                if payload is not None:
                    attachments.append(
                        {
                            "filename": filename or "attachment",
                            "content_type": content_type,
                            "data": payload,
                        }
                    )
            elif content_type == "text/plain" and not body_text:
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or "utf-8"
                    body_text = payload.decode(charset, errors="replace")
            elif content_type == "text/html" and not body_html:
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or "utf-8"
                    body_html = payload.decode(charset, errors="replace")

        return {
            "id": raw_msg.get("id", ""),
            "subject": _hdr("Subject"),
            "sender": _hdr("From"),
            "to": _hdr("To"),
            "date_received": date_received,
            "body_text": body_text,
            "body_html": body_html,
            "headers": headers,
            "attachments": attachments,
        }

    @staticmethod
    def _parse_date(date_str: str) -> datetime:
        """Parse an RFC 2822 date string; fall back to now on failure."""
        from email.utils import parsedate_to_datetime
        try:
            return parsedate_to_datetime(date_str).astimezone(timezone.utc).replace(tzinfo=None)
        except Exception:
            return datetime.utcnow()

    def _api_call_with_retry(self, request, max_retries: int = 3):
        """Execute a Gmail API request with exponential backoff on 429/500."""
        delay = 1
        for attempt in range(max_retries + 1):
            try:
                return request.execute()
            except HttpError as exc:
                if exc.resp.status in (429, 500, 503) and attempt < max_retries:
                    logger.warning(
                        "Gmail API error %s — retry %d/%d in %ds",
                        exc.resp.status,
                        attempt + 1,
                        max_retries,
                        delay,
                    )
                    time.sleep(delay)
                    delay *= 2
                else:
                    raise
            except TransportError as exc:
                if attempt < max_retries:
                    logger.warning(
                        "Transport error — retry %d/%d in %ds: %s",
                        attempt + 1, max_retries, delay, exc,
                    )
                    time.sleep(delay)
                    delay *= 2
                else:
                    raise
        return None
