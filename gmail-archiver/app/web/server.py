"""
server.py — FastAPI web dashboard server.

Runs in a background thread so scheduler failures do not crash it and
web server failures do not crash the scheduler.
"""

import asyncio
import logging
import os
import threading
from pathlib import Path
from typing import Any, Dict, Optional

import uvicorn
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.requests import Request

logger = logging.getLogger(__name__)

# Paths are resolved relative to this file so they work inside the container.
_HERE = Path(__file__).parent
_TEMPLATES_DIR = _HERE / "templates"
_STATIC_DIR = _HERE / "static"

app = FastAPI(title="Gmail Archiver", docs_url=None, redoc_url=None)

# Static files (CSS, JS)
app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")
templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))

# These are injected at startup by main.py
_db = None          # DatabaseManager instance
_scheduler = None   # Scheduler instance
_log_path: Optional[Path] = None


def init(db, scheduler, log_path: Path) -> None:
    """Called by main.py before starting the server thread."""
    global _db, _scheduler, _log_path
    _db = db
    _scheduler = scheduler
    _log_path = log_path


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    return templates.TemplateResponse("dashboard.html", {"request": request})


@app.get("/api/stats")
async def api_stats():
    if _db is None:
        raise HTTPException(status_code=503, detail="Database not initialised")
    try:
        return JSONResponse(_db.get_stats())
    except Exception as exc:
        logger.error("api/stats error: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/runs")
async def api_runs(limit: int = Query(default=20, ge=1, le=100)):
    if _db is None:
        raise HTTPException(status_code=503, detail="Database not initialised")
    try:
        return JSONResponse({"runs": _db.get_recent_runs(limit=limit)})
    except Exception as exc:
        logger.error("api/runs error: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/api/emails")
async def api_emails(
    status: Optional[str] = Query(default=None),
    date_from: Optional[str] = Query(default=None),
    date_to: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=25, ge=1, le=100),
):
    if _db is None:
        raise HTTPException(status_code=503, detail="Database not initialised")
    try:
        result = _db.get_emails(
            status=status,
            date_from=date_from,
            date_to=date_to,
            search=search,
            page=page,
            per_page=per_page,
        )
        return JSONResponse(result)
    except Exception as exc:
        logger.error("api/emails error: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/run-now")
async def api_run_now():
    if _scheduler is None:
        raise HTTPException(status_code=503, detail="Scheduler not initialised")
    started = _scheduler.trigger_now()
    if started:
        return JSONResponse({"status": "started"})
    return JSONResponse({"status": "already_running"}, status_code=409)


@app.get("/api/logs")
async def api_logs(lines: int = Query(default=200, ge=1, le=1000)):
    if _log_path is None or not _log_path.exists():
        return JSONResponse({"lines": [], "error": "Log file not found"})
    try:
        with open(_log_path, "r", encoding="utf-8", errors="replace") as f:
            all_lines = f.readlines()
        tail = [l.rstrip("\n") for l in all_lines[-lines:]]
        return JSONResponse({"lines": tail})
    except Exception as exc:
        logger.error("api/logs error: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc))


# ---------------------------------------------------------------------------
# Server thread launcher
# ---------------------------------------------------------------------------

def start_server_thread(port: int) -> threading.Thread:
    """
    Start uvicorn in a daemon thread.  If the server crashes, it logs the
    error but does NOT propagate it to the scheduler thread.
    """

    def _run():
        try:
            uvicorn.run(
                app,
                host="0.0.0.0",
                port=port,
                log_level="warning",
                access_log=False,
            )
        except Exception as exc:
            logger.error("Web server crashed: %s", exc, exc_info=True)

    thread = threading.Thread(target=_run, daemon=True, name="web-server")
    thread.start()
    logger.info("Web dashboard started on port %d", port)
    return thread
