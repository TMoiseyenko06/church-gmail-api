"""
classifier.py — Classify an email as human-written or automated/marketing.

Usage:
    from classifier import EmailClassifier
    result = EmailClassifier.classify(email_dict)
    # result = {"is_human": bool, "confidence": "high"|"medium", "reason": str}
"""

import logging
import re
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Known marketing/transactional sending infrastructure domains
# ---------------------------------------------------------------------------
_KNOWN_INFRA_DOMAINS_EXACT = {
    "mailchimp.com",
    "sendgrid.net",
    "amazonses.com",
    "mailgun.org",
    "sparkpostmail.com",
    "sendpulse.com",
    "constantcontact.com",
    "campaignmonitor.com",
    "klaviyo.com",
    "marketo.com",
    "hubspot.com",
    "salesforce.com",
    "exacttarget.com",
    "responsys.net",
    "eloqua.com",
    "pardot.com",
}

# Subdomain prefixes that indicate bulk-mail infrastructure
_INFRA_SUBDOMAIN_PREFIXES = (
    "bounce.",
    "em.",
    "email.",
    "mail.",
    "send.",
    "news.",
    "newsletters.",
    "marketing.",
    "mailer.",
    "bulk.",
    "smtp.",
    "relay.",
)

# Sender local-part patterns that indicate automated senders
_NOREPLY_PATTERNS = re.compile(
    r"^(noreply|no-reply|donotreply|do-not-reply|notifications?|alerts?|"
    r"mailer|newsletter|marketing|info|support|hello|team|updates?|news|"
    r"postmaster|bounce|automailer|auto-reply|autoreply)@",
    re.IGNORECASE,
)

# X-Mailer values that indicate bulk-sending platforms
_BULK_MAILER_RE = re.compile(
    r"mailchimp|sendgrid|marketo|hubspot|klaviyo|constantcontact|"
    r"campaignmonitor|salesforce|pardot|eloqua|responsys|exacttarget",
    re.IGNORECASE,
)

# Subject patterns: invoice / transactional
_INVOICE_SUBJECT_RE = re.compile(
    r"invoice\s*#|inv[-\s]|your\s+receipt|order\s+confirmation|order\s*#|"
    r"payment\s+confirmation|your\s+statement|billing\s+statement|"
    r"your\s+subscription|renewal\s+notice|your\s+plan|account\s+statement|"
    r"transaction\s+receipt",
    re.IGNORECASE,
)

# Subject patterns: marketing
_MARKETING_SUBJECT_RE = re.compile(
    r"\d+\s*%\s+off|sale\s+ends|limited\s+time|don'?t\s+miss\s+out|"
    r"last\s+chance|exclusive\s+offer|special\s+offer|you'?ve?\s+been\s+selected|"
    r"free\s+shipping|free\s+trial|claim\s+your|unlock\s+your|you\s+won|"
    r"congratulations[,\s]+you|weekly\s+digest|monthly\s+newsletter|"
    r"daily\s+digest|your\s+weekly|your\s+monthly",
    re.IGNORECASE,
)

# Subject phrases that indicate bulk/automated mail
_BULK_SUBJECT_PHRASES = [
    "unsubscribe",
    "this email was sent to",
    "view in browser",
    "view this email",
    "manage preferences",
    "email preferences",
    "privacy policy",
    "terms of service",
    "you're receiving this",
    "you are receiving this",
]


# ---------------------------------------------------------------------------
# Tiny HTML helper
# ---------------------------------------------------------------------------

class _HtmlParser(HTMLParser):
    """Extract text, count links and images from an HTML body."""

    def __init__(self) -> None:
        super().__init__()
        self.text_parts: List[str] = []
        self.link_count: int = 0
        self.inline_image_count: int = 0
        self.has_tracking_pixel: bool = False
        self._skip_tags = {"script", "style"}
        self._current_skip: Optional[str] = None

    def handle_starttag(self, tag: str, attrs: List) -> None:
        attr_dict = dict(attrs)
        if tag in self._skip_tags:
            self._current_skip = tag
        elif tag == "a":
            self.link_count += 1
        elif tag == "img":
            src = attr_dict.get("src", "")
            width = attr_dict.get("width", "")
            height = attr_dict.get("height", "")
            # Inline images (not tracking pixels)
            if src:
                self.inline_image_count += 1
            # Tracking pixel: 1×1 image
            try:
                if int(width) == 1 or int(height) == 1:
                    self.has_tracking_pixel = True
            except (ValueError, TypeError):
                pass

    def handle_endtag(self, tag: str) -> None:
        if tag == self._current_skip:
            self._current_skip = None

    def handle_data(self, data: str) -> None:
        if self._current_skip is None:
            self.text_parts.append(data)

    @property
    def text(self) -> str:
        return " ".join(self.text_parts)


def _parse_html(html: str) -> _HtmlParser:
    p = _HtmlParser()
    try:
        p.feed(html or "")
    except Exception:
        pass
    return p


# ---------------------------------------------------------------------------
# EmailClassifier
# ---------------------------------------------------------------------------

class EmailClassifier:
    """
    Classify an email dict as human-written or automated.

    Call the class-method:
        result = EmailClassifier.classify(email_dict)
    """

    @classmethod
    def classify(cls, email: Dict[str, Any]) -> Dict[str, Any]:
        """
        Returns:
            {
                "is_human": bool,
                "confidence": "high" | "medium",
                "reason": str
            }
        """
        # ── Extract fields ────────────────────────────────────────────────────
        headers: Dict[str, str] = {
            k.lower(): v for k, v in (email.get("headers") or {}).items()
        }
        subject: str = (email.get("subject") or "").strip()
        sender: str = (email.get("sender") or "").strip()
        body_text: str = (email.get("body_text") or "")
        body_html: str = (email.get("body_html") or "")

        # ── Hard rejection checks ─────────────────────────────────────────────
        reject_reason = cls._hard_reject(headers, subject, sender, body_text, body_html)
        if reject_reason:
            cls._log_rejection(subject, sender, reject_reason)
            return {"is_human": False, "confidence": "high", "reason": reject_reason}

        # ── Soft scoring ──────────────────────────────────────────────────────
        score, score_reason = cls._soft_score(headers, subject, sender, body_text, body_html)
        if score >= 3:
            reason = f"Soft-score {score}/3+ — {score_reason}"
            cls._log_rejection(subject, sender, reason)
            return {"is_human": False, "confidence": "medium", "reason": reason}

        return {
            "is_human": True,
            "confidence": "high" if score == 0 else "medium",
            "reason": "Passed all filters" if score == 0 else f"Low soft-score ({score})",
        }

    # ── Hard rejection ────────────────────────────────────────────────────────

    @classmethod
    def _hard_reject(
        cls,
        headers: Dict[str, str],
        subject: str,
        sender: str,
        body_text: str,
        body_html: str,
    ) -> Optional[str]:
        # List-Unsubscribe header
        if "list-unsubscribe" in headers:
            return "List-Unsubscribe header present"

        # Precedence header
        precedence = headers.get("precedence", "").lower()
        if precedence in ("bulk", "list", "junk"):
            return f"Precedence header is '{precedence}'"

        # X-Mailer bulk platform
        x_mailer = headers.get("x-mailer", "")
        if _BULK_MAILER_RE.search(x_mailer):
            return f"X-Mailer indicates bulk platform: {x_mailer}"

        # Return-Path checks
        return_path = headers.get("return-path", "").strip().lower()
        if return_path == "<>" or return_path == "":
            if return_path == "<>":
                return "Return-Path is <> (bounce address)"
        if return_path and return_path != "<>":
            # Strip angle brackets
            rp_addr = return_path.strip("<>")
            if _NOREPLY_PATTERNS.match(rp_addr):
                return f"Return-Path matches automated sender pattern: {rp_addr}"

        # Sender noreply check
        if _NOREPLY_PATTERNS.match(sender.lower()):
            return f"Sender matches automated address pattern: {sender}"

        # Tracking pixel in multipart/mixed with both HTML and plain
        content_type = headers.get("content-type", "").lower()
        if "multipart/mixed" in content_type and body_html and body_text:
            parsed = _parse_html(body_html)
            if parsed.has_tracking_pixel:
                return "multipart/mixed with HTML+plain and tracking pixel"

        # Subject: bulk phrases
        subject_lower = subject.lower()
        for phrase in _BULK_SUBJECT_PHRASES:
            if phrase in subject_lower:
                return f"Subject contains bulk phrase: '{phrase}'"

        # Subject: invoice patterns
        if _INVOICE_SUBJECT_RE.search(subject):
            return f"Subject matches invoice/transactional pattern: '{subject}'"

        # Subject: marketing patterns
        if _MARKETING_SUBJECT_RE.search(subject):
            return f"Subject matches marketing pattern: '{subject}'"

        # Sender domain infrastructure check
        domain = cls._sender_domain(sender)
        if domain:
            domain_reason = cls._check_infra_domain(domain)
            if domain_reason:
                return domain_reason

        return None

    # ── Soft scoring ──────────────────────────────────────────────────────────

    @classmethod
    def _soft_score(
        cls,
        headers: Dict[str, str],
        subject: str,
        sender: str,
        body_text: str,
        body_html: str,
    ) -> tuple:
        score = 0
        reasons: List[str] = []

        # HTML only, no plain text body: +1
        if body_html and not body_text.strip():
            score += 1
            reasons.append("HTML-only body")

        # Body contains "unsubscribe" link: +2
        combined = (body_text + body_html).lower()
        if "unsubscribe" in combined:
            score += 2
            reasons.append("body contains 'unsubscribe'")

        # "view in browser" link: +1
        if "view in browser" in combined or "view this email" in combined:
            score += 1
            reasons.append("'view in browser' link")

        # From address is noreply variant (softer match not caught above): +2
        from_addr = headers.get("from", sender).lower()
        if re.search(r"no.?reply|donotreply", from_addr):
            score += 2
            reasons.append("From address is noreply variant")

        # Subject all caps or excessive punctuation: +1
        if subject == subject.upper() and len(subject) > 4:
            score += 1
            reasons.append("subject is ALL CAPS")
        elif re.search(r"[!?]{3,}", subject):
            score += 1
            reasons.append("subject has excessive punctuation")

        # More than 3 inline images: +1
        if body_html:
            parsed = _parse_html(body_html)
            if parsed.inline_image_count > 3:
                score += 1
                reasons.append(f"{parsed.inline_image_count} inline images")

            # No plain-text body AND HTML has more than 5 links: +1
            if not body_text.strip() and parsed.link_count > 5:
                score += 1
                reasons.append(f"HTML-only with {parsed.link_count} links")

        # Long body with no quoted reply (no "> "): +1
        if len(body_text) > 5000 and "> " not in body_text:
            score += 1
            reasons.append("long body with no quoted reply")

        return score, "; ".join(reasons) if reasons else "none"

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _sender_domain(sender: str) -> Optional[str]:
        """Extract domain from a sender string like 'Name <user@domain.com>'."""
        match = re.search(r"@([\w.\-]+)", sender)
        if match:
            return match.group(1).lower()
        return None

    @staticmethod
    def _check_infra_domain(domain: str) -> Optional[str]:
        """Return rejection reason if the domain is known bulk infrastructure."""
        if domain in _KNOWN_INFRA_DOMAINS_EXACT:
            return f"Sender domain is known bulk infrastructure: {domain}"
        for prefix in _INFRA_SUBDOMAIN_PREFIXES:
            if domain.startswith(prefix):
                return f"Sender domain matches bulk subdomain pattern '{prefix}*': {domain}"
        # Check if ANY parent domain is in the exact list
        parts = domain.split(".")
        if len(parts) >= 2:
            parent = ".".join(parts[-2:])
            if parent in _KNOWN_INFRA_DOMAINS_EXACT:
                return f"Sender domain is subdomain of known bulk platform: {domain}"
        return None

    @staticmethod
    def _log_rejection(subject: str, sender: str, reason: str) -> None:
        logger.info('[FILTERED] "%s" from %s — reason: %s', subject, sender, reason)
