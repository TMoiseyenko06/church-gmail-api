#!/usr/bin/env python3
"""
generate_token.py — One-time OAuth token generator.

Run this on a LOCAL machine that has a browser (NOT inside the container).
It will open a browser window for Google OAuth consent and save token.json
in the same directory as credentials.json (or the path you specify).

Usage:
    pip install google-auth-oauthlib google-auth-httplib2 google-api-python-client
    python auth/generate_token.py --credentials ./credentials.json
    python auth/generate_token.py --credentials ./credentials.json --token ./token.json

Then copy both files to your server's config directory:
    scp credentials.json token.json user@server:/srv/gmail-archiver/config/
"""

import argparse
import os
import sys
from pathlib import Path

# ── Dependency check ──────────────────────────────────────────────────────────
try:
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
except ImportError:
    print(
        "ERROR: Required packages are not installed.\n"
        "Run: pip install google-auth-oauthlib google-auth-httplib2 google-api-python-client",
        file=sys.stderr,
    )
    sys.exit(1)

# Gmail modify scope (needed to mark emails as read)
SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]


def main():
    parser = argparse.ArgumentParser(
        description="Generate a Gmail OAuth token for the archiver."
    )
    parser.add_argument(
        "--credentials",
        default="credentials.json",
        help="Path to the credentials.json file downloaded from Google Cloud Console.",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="Output path for token.json (default: same directory as credentials.json).",
    )
    args = parser.parse_args()

    creds_path = Path(args.credentials).resolve()
    if not creds_path.exists():
        print(f"ERROR: credentials.json not found at {creds_path}", file=sys.stderr)
        print(
            "\nHow to get credentials.json:\n"
            "  1. Go to https://console.cloud.google.com/\n"
            "  2. Create a project (or select an existing one)\n"
            "  3. Enable the Gmail API\n"
            "  4. Go to APIs & Services → Credentials\n"
            "  5. Create OAuth 2.0 Client ID → Desktop App\n"
            "  6. Download the JSON file and name it credentials.json",
            file=sys.stderr,
        )
        sys.exit(1)

    token_path = Path(args.token).resolve() if args.token else creds_path.parent / "token.json"

    # If a valid token already exists, just report and exit
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
        if creds.valid:
            print(f"Token at {token_path} is already valid. Nothing to do.")
            return
        if creds.expired and creds.refresh_token:
            print("Existing token is expired — refreshing…")
            creds.refresh(Request())
            token_path.write_text(creds.to_json())
            print(f"Token refreshed and saved to {token_path}")
            return

    # Run the OAuth flow (opens a browser window)
    print(f"Opening browser for OAuth consent…\n  credentials: {creds_path}")
    flow = InstalledAppFlow.from_client_secrets_file(str(creds_path), SCOPES)
    creds = flow.run_local_server(port=0)

    token_path.write_text(creds.to_json())
    print(f"\nToken saved to: {token_path}")
    print("\nNext steps:")
    print(f"  scp {token_path} user@server:/srv/gmail-archiver/config/")
    print(f"  scp {creds_path} user@server:/srv/gmail-archiver/config/")
    print("  docker compose up -d --build")


if __name__ == "__main__":
    main()
