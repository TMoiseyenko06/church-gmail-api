# Gmail Archiver

A headless Docker service that monitors Gmail on a schedule, filters out
automated/marketing emails, archives real human emails with attachments to a
mounted host directory, and serves a local web dashboard for monitoring.

---

## Architecture

```
gmail-archiver/
├── app/
│   ├── main.py           Entry point (daemon / run-now / dry-run)
│   ├── config.py         Configuration (env vars)
│   ├── gmail_client.py   Gmail API wrapper with token refresh
│   ├── archiver.py       Email download, classify, write-to-disk
│   ├── classifier.py     Human vs automated email classifier
│   ├── scheduler.py      schedule-library wrapper
│   ├── database.py       SQLite activity log
│   └── web/
│       ├── server.py     FastAPI dashboard
│       ├── templates/    Jinja2 HTML
│       └── static/       CSS + vanilla JS
├── auth/
│   └── generate_token.py OAuth flow helper (run locally)
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── .env.example
```

---

## Quick Start

### 1. Google Cloud Console

1. Go to <https://console.cloud.google.com/>
2. Create a project (or select an existing one)
3. Enable the **Gmail API**
4. Go to **APIs & Services → Credentials**
5. Click **Create Credentials → OAuth 2.0 Client ID → Desktop App**
6. Download the JSON file and rename it `credentials.json`

### 2. Generate OAuth Token (LOCAL machine with a browser)

```bash
pip install google-auth-oauthlib google-auth-httplib2 google-api-python-client
python auth/generate_token.py --credentials ./credentials.json
```

This opens a browser for Google OAuth consent and saves `token.json` next to
`credentials.json`.

### 3. Copy credentials to the server

```bash
scp credentials.json token.json user@server:/srv/gmail-archiver/config/
```

### 4. Server setup

```bash
# Create required directories
mkdir -p /srv/gmail-archiver/{config,archive,logs}

# Copy and edit the .env file
cp .env.example .env
nano .env   # adjust SCHEDULE_DAYS, SCHEDULE_TIME, TIMEZONE, etc.
```

### 5. Build and run

```bash
docker compose up -d --build
docker logs -f gmail-archiver
```

### 6. Open the dashboard

```
http://SERVER_IP:8080
```

> The dashboard auto-refreshes every 30 seconds.  Use the **Run Now** button
> to trigger an immediate pass without waiting for the next scheduled run.

### 7. Manual run (without restarting the container)

```bash
# Inside the running container:
docker compose exec gmail-archiver python main.py --run-now

# Or a dry-run to preview what would be archived:
docker compose exec gmail-archiver python main.py --dry-run
```

---

## Configuration (.env)

| Variable | Default | Description |
|---|---|---|
| `CONFIG_DIR` | `/srv/gmail-archiver/config` | Host path to credentials/token dir |
| `ARCHIVE_DIR` | `/srv/gmail-archiver/archive` | Host path where emails are written |
| `LOG_DIR` | `/srv/gmail-archiver/logs` | Host path for logs and SQLite DB |
| `TIMEZONE` | `America/New_York` | Server timezone for display |
| `DASHBOARD_PORT` | `8080` | Host port for the web dashboard |
| `GOOGLE_CREDENTIALS_PATH` | `/config/credentials.json` | Container path (keep default) |
| `TOKEN_PATH` | `/config/token.json` | Container path (keep default) |
| `OUTPUT_DIR` | `/archive` | Container path (keep default) |
| `LOG_PATH` | `/logs/archiver.log` | Container path (keep default) |
| `DB_PATH` | `/logs/activity.db` | Container path (keep default) |
| `SCHEDULE_DAYS` | `monday,wednesday,friday` | Days to run. Use `daily` for every day |
| `SCHEDULE_TIME` | `08:00` | Local time to run (24-hour HH:MM) |
| `FILTER_LABEL` | `INBOX` | Gmail label to monitor |
| `FILTER_SENDER` | _(empty)_ | Restrict to emails from this sender |
| `FILTER_SUBJECT_CONTAINS` | _(empty)_ | Restrict to emails with this subject text |
| `ONLY_UNREAD` | `true` | Only process unread emails |
| `MARK_AS_READ` | `true` | Mark archived emails as read |

---

## Archive Folder Structure

```
/archive/
  └── 2024-03-15/
        ├── Meeting notes from Alice/
        │     ├── body.txt
        │     └── notes.pdf
        └── Budget proposal/
              ├── body.txt
              └── budget_2024.xlsx
```

- Date is derived from the email's **received** timestamp
- Subject line is sanitised (strips `/ \ : * ? " < > |`) and truncated to 80 chars
- Duplicate subjects on the same day get `_2`, `_3` suffixes
- `body.txt` starts with a header block (From / To / Date / Subject) then the body
- HTML-only emails are converted to plain text via `html2text`
- Already-archived emails (folder + `body.txt` exist) are skipped and logged

---

## Email Classification

Every email is scored before archiving.  Automated/marketing emails are
filtered and **never deleted from Gmail** — they are only logged.

**Hard rejection** (any one match = skip):
- `List-Unsubscribe` header present
- `Precedence: bulk|list|junk`
- `X-Mailer` contains a known bulk-sender platform name
- Sender address matches noreply/newsletter/etc. patterns
- Sender domain is known bulk infrastructure (mailchimp.com, sendgrid.net, …)
- Subject matches invoice, receipt, marketing, or unsubscribe phrases
- Multipart/mixed with HTML+plain+tracking pixel

**Soft scoring** (skip if score ≥ 3):
- HTML-only body: +1
- Body contains "unsubscribe" link: +2
- "View in browser" link: +1
- From is a noreply variant: +2
- Subject is ALL CAPS or has `!!!`/`???`: +1
- More than 3 inline images: +1
- HTML-only with more than 5 links: +1
- Long body (>5 000 chars) with no quoted reply: +1

---

## Token Re-authentication

If logs show:
```
CRITICAL: Token refresh failed: …
```

1. Re-run `generate_token.py` on a local machine with a browser
2. Copy the new `token.json` to the server config directory
3. Restart the container: `docker compose restart gmail-archiver`

---

## Error Handling

| Situation | Behaviour |
|---|---|
| Single email fails | Log error, continue with next email |
| Gmail API rate limit | Exponential backoff (3 retries: 1s, 2s, 4s) |
| Disk full (< 50 MB free) | Log CRITICAL, stop run gracefully |
| Auth failure | Log CRITICAL with re-auth instructions, abort run |
| Web server crash | Log error, scheduler keeps running |

---

## Development / Testing

```bash
# Install dependencies locally
pip install -r requirements.txt

# Run with a dry-run to test classification without writing anything
GOOGLE_CREDENTIALS_PATH=./config/credentials.json \
TOKEN_PATH=./config/token.json \
OUTPUT_DIR=./test-archive \
LOG_PATH=./test.log \
DB_PATH=./test.db \
python app/main.py --dry-run
```
