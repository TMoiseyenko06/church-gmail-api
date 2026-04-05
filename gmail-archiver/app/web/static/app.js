/**
 * app.js — Gmail Archiver dashboard logic.
 *
 * No frameworks. Vanilla JS only.
 * Auto-refreshes every 30 seconds.
 * All data fetched from the FastAPI JSON endpoints.
 */

"use strict";

// ── State ─────────────────────────────────────────────────────────────────────
const state = {
  lastUpdated: null,
  runNowInProgress: false,
  emailPage: 1,
  emailPerPage: 25,
  emailStatus: "",
  emailDateFrom: "",
  emailDateTo: "",
  emailSearch: "",
  searchDebounceTimer: null,
  logOpen: false,
  totalEmailPages: 1,
};

// ── Utility ───────────────────────────────────────────────────────────────────

function el(id) { return document.getElementById(id); }

function fmt(n) { return n == null ? "—" : Number(n).toLocaleString(); }

function fmtDuration(started, completed) {
  if (!started || !completed) return "—";
  const s = Math.round((new Date(completed + "Z") - new Date(started + "Z")) / 1000);
  if (s < 60) return s + "s";
  return Math.floor(s / 60) + "m " + (s % 60) + "s";
}

function fmtDate(iso) {
  if (!iso) return "—";
  const d = new Date(iso + (iso.endsWith("Z") ? "" : "Z"));
  if (isNaN(d)) return iso;
  return d.toLocaleString(undefined, {
    month: "short", day: "numeric",
    hour: "2-digit", minute: "2-digit",
  });
}

function statusBadge(status) {
  const map = {
    success:  "badge-success",
    running:  "badge-running",
    error:    "badge-error",
    archived: "badge-archived",
    filtered: "badge-filtered",
    skipped:  "badge-skipped",
  };
  const cls = map[status] || "badge-gray";
  return `<span class="badge ${cls}">${status ?? "—"}</span>`;
}

function escHtml(str) {
  return (str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

// ── Clock ─────────────────────────────────────────────────────────────────────

function updateClock() {
  const now = new Date();
  const s = now.toLocaleTimeString(undefined, { hour12: false });
  const clockEl = el("clock");
  if (clockEl) clockEl.textContent = s;
}
setInterval(updateClock, 1000);
updateClock();

// ── Last-updated indicator ────────────────────────────────────────────────────

function updateLastUpdated() {
  const luEl = el("last-updated");
  if (!luEl || !state.lastUpdated) return;
  const secs = Math.round((Date.now() - state.lastUpdated) / 1000);
  luEl.textContent = `Last updated: ${secs}s ago`;
}
setInterval(updateLastUpdated, 5000);

// ── API helpers ───────────────────────────────────────────────────────────────

async function apiFetch(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`HTTP ${res.status} — ${url}`);
  return res.json();
}

// ── Stats cards ───────────────────────────────────────────────────────────────

async function loadStats() {
  try {
    const data = await apiFetch("/api/stats");

    el("stat-total-archived").textContent  = fmt(data.total_archived);
    el("stat-total-filtered").textContent  = fmt(data.total_filtered);

    const lr = data.last_run;
    if (lr) {
      el("stat-last-archived").textContent = fmt(lr.emails_archived);
      el("stat-last-filtered").textContent = fmt(lr.emails_filtered);

      el("last-run-time").textContent   = fmtDate(lr.started_at);
      el("last-run-badge").innerHTML    = statusBadge(lr.status);
    } else {
      el("stat-last-archived").textContent = "—";
      el("stat-last-filtered").textContent = "—";
      el("last-run-time").textContent      = "Never";
      el("last-run-badge").innerHTML       = "";
    }
  } catch (e) {
    console.error("loadStats:", e);
  }
}

// ── Recent runs table ─────────────────────────────────────────────────────────

async function loadRuns() {
  try {
    const data = await apiFetch("/api/runs?limit=20");
    const tbody = el("runs-tbody");
    if (!tbody) return;

    if (!data.runs || data.runs.length === 0) {
      tbody.innerHTML = `<tr><td colspan="8" style="color:var(--text-muted);text-align:center;padding:20px">No runs yet.</td></tr>`;
      return;
    }

    tbody.innerHTML = data.runs.map(r => `
      <tr>
        <td class="mono">${fmtDate(r.started_at)}</td>
        <td class="mono">${fmtDuration(r.started_at, r.completed_at)}</td>
        <td class="mono">${fmt(r.emails_found)}</td>
        <td class="mono">${fmt(r.emails_archived)}</td>
        <td class="mono">${fmt(r.emails_filtered)}</td>
        <td class="mono">${fmt(r.emails_skipped)}</td>
        <td class="mono">${fmt(r.emails_errored)}</td>
        <td>${statusBadge(r.status)}</td>
      </tr>
    `).join("");
  } catch (e) {
    console.error("loadRuns:", e);
  }
}

// ── Email log table ───────────────────────────────────────────────────────────

async function loadEmails() {
  try {
    const params = new URLSearchParams({ page: state.emailPage, per_page: state.emailPerPage });
    if (state.emailStatus)   params.set("status",    state.emailStatus);
    if (state.emailDateFrom) params.set("date_from", state.emailDateFrom);
    if (state.emailDateTo)   params.set("date_to",   state.emailDateTo);
    if (state.emailSearch)   params.set("search",    state.emailSearch);

    const data = await apiFetch("/api/emails?" + params.toString());
    state.totalEmailPages = data.pages || 1;

    const tbody = el("emails-tbody");
    if (!tbody) return;

    if (!data.items || data.items.length === 0) {
      tbody.innerHTML = `<tr><td colspan="7" style="color:var(--text-muted);text-align:center;padding:20px">No emails found.</td></tr>`;
    } else {
      tbody.innerHTML = data.items.map(e => {
        const isArchived = e.status === "archived";
        const rowClass   = isArchived ? "clickable" : "";
        const folderCell = isArchived && e.folder_path
          ? `<div class="tooltip-wrap">
               <span>${escHtml(e.folder_path.split("/").pop() ?? "")}</span>
               <div class="tooltip">${escHtml(e.folder_path)}</div>
             </div>`
          : "—";

        // Parse attachment names from JSON string
        let attNames = [];
        try { attNames = JSON.parse(e.attachment_names || "[]"); } catch {}
        const attCell = attNames.length > 0
          ? `<div class="tooltip-wrap">
               <span>${attNames.length}</span>
               <div class="tooltip">${attNames.map(escHtml).join("<br>")}</div>
             </div>`
          : "0";

        return `<tr class="${rowClass}">
          <td class="mono">${fmtDate(e.date_received)}</td>
          <td title="${escHtml(e.sender)}">${escHtml((e.sender || "").substring(0, 40))}</td>
          <td title="${escHtml(e.subject)}">${escHtml((e.subject || "(no subject)").substring(0, 60))}</td>
          <td>${statusBadge(e.status)}</td>
          <td title="${escHtml(e.filter_reason)}" style="color:var(--text-muted)">${escHtml((e.filter_reason || "").substring(0, 50))}</td>
          <td class="mono">${attCell}</td>
          <td>${folderCell}</td>
        </tr>`;
      }).join("");
    }

    // Update pagination
    el("page-info").textContent = `Page ${data.page} of ${data.pages} (${fmt(data.total)} total)`;
    el("btn-prev").disabled = data.page <= 1;
    el("btn-next").disabled = data.page >= data.pages;
  } catch (e) {
    console.error("loadEmails:", e);
  }
}

// ── Live log panel ────────────────────────────────────────────────────────────

async function loadLogs() {
  try {
    const data = await apiFetch("/api/logs?lines=200");
    const output = el("log-output");
    if (!output) return;
    output.textContent = (data.lines || []).join("\n");
    // Auto-scroll to bottom
    output.scrollTop = output.scrollHeight;
  } catch (e) {
    console.error("loadLogs:", e);
  }
}

function toggleLogPanel() {
  state.logOpen = !state.logOpen;
  const body = el("log-body");
  const toggle = el("log-toggle");
  if (body) body.classList.toggle("open", state.logOpen);
  if (toggle) toggle.textContent = state.logOpen ? "▲" : "▼";
  if (state.logOpen) loadLogs();
}

// ── Run Now button ────────────────────────────────────────────────────────────

async function runNow() {
  if (state.runNowInProgress) return;
  state.runNowInProgress = true;

  const btn = el("btn-run-now");
  if (btn) { btn.disabled = true; btn.classList.add("loading"); }

  try {
    const res = await fetch("/api/run-now", { method: "POST" });
    const data = await res.json();
    if (res.status === 409) {
      alert("A run is already in progress.");
    } else if (!res.ok) {
      alert("Error: " + (data.detail || "Unknown error"));
    } else {
      // Poll until the run finishes (up to 5 minutes)
      let attempts = 0;
      const poll = setInterval(async () => {
        attempts++;
        await loadStats();
        await loadRuns();
        const statsData = await apiFetch("/api/stats");
        const lr = statsData.last_run;
        if ((lr && lr.status !== "running") || attempts > 300) {
          clearInterval(poll);
          state.runNowInProgress = false;
          if (btn) { btn.disabled = false; btn.classList.remove("loading"); }
          await refreshAll();
        }
      }, 1000);
    }
  } catch (e) {
    console.error("runNow:", e);
    state.runNowInProgress = false;
    if (btn) { btn.disabled = false; btn.classList.remove("loading"); }
  }
}

// ── Search & filter controls ──────────────────────────────────────────────────

function onSearchInput(e) {
  clearTimeout(state.searchDebounceTimer);
  state.searchDebounceTimer = setTimeout(() => {
    state.emailSearch = e.target.value.trim();
    state.emailPage = 1;
    loadEmails();
  }, 300);
}

function onStatusChange(e) {
  state.emailStatus = e.target.value;
  state.emailPage = 1;
  loadEmails();
}

function onDateFromChange(e) {
  state.emailDateFrom = e.target.value;
  state.emailPage = 1;
  loadEmails();
}

function onDateToChange(e) {
  state.emailDateTo = e.target.value;
  state.emailPage = 1;
  loadEmails();
}

function prevPage() {
  if (state.emailPage > 1) { state.emailPage--; loadEmails(); }
}

function nextPage() {
  if (state.emailPage < state.totalEmailPages) { state.emailPage++; loadEmails(); }
}

// ── Full refresh ──────────────────────────────────────────────────────────────

async function refreshAll() {
  await Promise.all([loadStats(), loadRuns(), loadEmails()]);
  if (state.logOpen) await loadLogs();
  state.lastUpdated = Date.now();
  updateLastUpdated();
}

// ── Auto-refresh (30 seconds) ─────────────────────────────────────────────────
setInterval(refreshAll, 30_000);

// ── Init ──────────────────────────────────────────────────────────────────────
document.addEventListener("DOMContentLoaded", () => {
  // Wire up controls
  const searchInput = el("search-input");
  if (searchInput) searchInput.addEventListener("input", onSearchInput);

  const statusSelect = el("status-filter");
  if (statusSelect) statusSelect.addEventListener("change", onStatusChange);

  const dateFrom = el("date-from");
  if (dateFrom) dateFrom.addEventListener("change", onDateFromChange);

  const dateTo = el("date-to");
  if (dateTo) dateTo.addEventListener("change", onDateToChange);

  const btnRunNow = el("btn-run-now");
  if (btnRunNow) btnRunNow.addEventListener("click", runNow);

  const btnPrev = el("btn-prev");
  if (btnPrev) btnPrev.addEventListener("click", prevPage);

  const btnNext = el("btn-next");
  if (btnNext) btnNext.addEventListener("click", nextPage);

  const logHeader = el("log-header");
  if (logHeader) logHeader.addEventListener("click", toggleLogPanel);

  const btnRefreshLogs = el("btn-refresh-logs");
  if (btnRefreshLogs) btnRefreshLogs.addEventListener("click", (e) => { e.stopPropagation(); loadLogs(); });

  // Initial load
  refreshAll();
});
