"""
FastAPI Control Panel for the Render 512MB Google Maps Scraper.

- Loads .env via python-dotenv.
- Optional HTTP Basic Auth via DASHBOARD_PASSWORD (never blocks /health).
- Single uvicorn worker (--workers 1) with an asyncio background task + global lock.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
from contextlib import asynccontextmanager
from typing import AsyncIterator

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

from scraper import (
    DEFAULT_CITIES,
    DEFAULT_QUERIES,
    flush_retry_queue,
    get_ram_mb,
    run_scrape_job,
    scrape_status,
)

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

security = HTTPBasic(auto_error=False)


def verify_dashboard_auth(
    credentials: HTTPBasicCredentials | None = Depends(security),
) -> None:
    """Enforce optional HTTP Basic Auth when DASHBOARD_PASSWORD is set."""
    expected_pw = os.getenv("DASHBOARD_PASSWORD", "").strip()
    if not expected_pw:
        return

    if not credentials or not secrets.compare_digest(credentials.password, expected_pw):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid dashboard credentials",
            headers={"WWW-Authenticate": 'Basic realm="Render Scraper"'},
        )


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    yield
    if scrape_status.active_task and not scrape_status.active_task.done():
        scrape_status.stop_event.set()
        try:
            await asyncio.wait_for(scrape_status.active_task, timeout=10.0)
        except Exception:
            scrape_status.active_task.cancel()


app = FastAPI(
    title="Render B2B Scraper Control Panel",
    version="2.0.0",
    lifespan=lifespan,
)


class StartScrapeRequest(BaseModel):
    cities: list[str] = Field(default_factory=lambda: list(DEFAULT_CITIES))
    queries: list[str] = Field(default_factory=lambda: list(DEFAULT_QUERIES))
    max_results_per_query: int = Field(default=40, ge=1, le=120)
    only_push_matches: bool = False


@app.get("/health")
async def health() -> JSONResponse:
    """Lightweight keep-alive endpoint for Render & 10-minute external cron pings."""
    return JSONResponse({"status": "ok", "ram_mb": get_ram_mb()})


@app.get("/api/status", dependencies=[Depends(verify_dashboard_auth)])
async def api_status() -> JSONResponse:
    """Return live scraper state, RAM usage, and Hostinger push logs."""
    return JSONResponse(scrape_status.to_dict())


@app.post("/api/start", dependencies=[Depends(verify_dashboard_auth)])
async def api_start(payload: StartScrapeRequest) -> JSONResponse:
    """Start a sequential background scrape job if none is currently running."""
    if scrape_status.running or scrape_status.lock.locked():
        raise HTTPException(
            status_code=409,
            detail="A scrape job is already running. Stop it first.",
        )

    cities = [c.strip() for c in payload.cities if c.strip()]
    queries = [q.strip() for q in payload.queries if q.strip()]
    if not cities or not queries:
        raise HTTPException(
            status_code=400,
            detail="Provide at least one city and one search keyword.",
        )

    scrape_status.running = True
    scrape_status.stop_requested = False
    scrape_status.last_message = "Queued background scrape job..."
    scrape_status.active_task = asyncio.create_task(
        run_scrape_job(
            cities=cities,
            queries=queries,
            max_results_per_query=payload.max_results_per_query,
            only_push_matches=payload.only_push_matches,
        )
    )
    return JSONResponse({"started": True, "status": scrape_status.to_dict()})


@app.post("/api/stop", dependencies=[Depends(verify_dashboard_auth)])
async def api_stop() -> JSONResponse:
    """Gracefully stop the running scrape loop."""
    if not scrape_status.running:
        return JSONResponse({"stopping": False, "message": "No active scrape job."})

    scrape_status.stop_requested = True
    scrape_status.stop_event.set()
    scrape_status.last_message = "Stopping gracefully..."
    return JSONResponse({"stopping": True, "status": scrape_status.to_dict()})


@app.post("/api/retry-push", dependencies=[Depends(verify_dashboard_auth)])
async def api_retry_push() -> JSONResponse:
    """Flush any failed leads buffered in the in-memory retry queue."""
    result = await flush_retry_queue()
    return JSONResponse(result)


CONTROL_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Render Scraper Control Panel</title>
  <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-slate-950 text-slate-100 min-h-screen antialiased">
  <div class="max-w-5xl mx-auto px-4 py-6 space-y-6">
    <header class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 border-b border-slate-800 pb-4">
      <div>
        <h1 class="text-xl sm:text-2xl font-bold text-white">Render B2B Scraper Control</h1>
        <p class="text-xs sm:text-sm text-slate-400">
          Stateless 512MB Worker &rarr; Real-time HTTP POST to Hostinger SQLite
        </p>
      </div>
      <div class="flex items-center gap-2">
        <span id="hostingerBadge" class="px-2.5 py-1 rounded-full text-xs font-medium bg-slate-800 text-slate-300">
          Hostinger: Checking...
        </span>
        <button id="retryPushBtn" type="button"
          class="px-3 py-1.5 text-xs font-medium rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white transition">
          Retry Failed Pushes (<span id="retryCount">0</span>)
        </button>
      </div>
    </header>

    <!-- Telemetry -->
    <section class="grid grid-cols-1 sm:grid-cols-3 gap-4">
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-4">
        <div class="flex items-center justify-between text-xs text-slate-400">
          <span>Live RAM Usage</span>
          <span id="ramText" class="font-mono text-slate-200">-- / 512 MB</span>
        </div>
        <div class="w-full h-2.5 bg-slate-800 rounded-full overflow-hidden mt-2">
          <div id="ramBar" class="h-full bg-emerald-500 transition-all duration-300" style="width: 0%"></div>
        </div>
        <p class="text-[11px] text-slate-500 mt-2">Target peak &lt; 380 MB</p>
      </div>

      <div class="bg-slate-900 border border-slate-800 rounded-xl p-4">
        <div class="flex items-center justify-between text-xs text-slate-400">
          <span>Job Status</span>
          <span id="jobBadge" class="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-slate-800 text-slate-300">Idle</span>
        </div>
        <p id="jobDetail" class="text-sm font-medium text-white mt-2 truncate">Waiting to start</p>
        <p id="jobProgress" class="text-xs text-slate-400 mt-1">Tasks: 0 / 0</p>
      </div>

      <div class="bg-slate-900 border border-slate-800 rounded-xl p-4">
        <span class="text-xs text-slate-400">Hostinger Push Stats</span>
        <p class="text-xl font-bold text-emerald-400 mt-1">
          <span id="pushedOk">0</span> <span class="text-xs font-normal text-slate-400">pushed</span>
        </p>
        <p class="text-xs text-slate-400 mt-1">
          Qualified: <span id="qualifiedSession">0</span> &bull; Failed: <span id="pushedFailed" class="text-rose-400">0</span>
        </p>
      </div>
    </section>

    <!-- Controls -->
    <section class="bg-slate-900 border border-slate-800 rounded-xl p-4 sm:p-5">
      <div class="flex items-center justify-between mb-4">
        <h2 class="text-base font-semibold text-white">Scrape Configuration</h2>
        <span id="toastMsg" class="text-xs text-amber-300"></span>
      </div>
      <form id="scrapeForm" class="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div>
          <label class="block text-xs font-medium text-slate-300 mb-1">Cities (comma-separated)</label>
          <textarea id="citiesInput" rows="3"
            class="w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-sm text-slate-100 focus:outline-none focus:border-sky-500">__DEFAULT_CITIES__</textarea>
        </div>
        <div>
          <label class="block text-xs font-medium text-slate-300 mb-1">Search Keywords (one per line)</label>
          <textarea id="queriesInput" rows="3"
            class="w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-sm text-slate-100 focus:outline-none focus:border-sky-500">__DEFAULT_QUERIES__</textarea>
        </div>
        <div class="flex flex-wrap items-center gap-4 md:col-span-2">
          <div>
            <label class="block text-xs font-medium text-slate-300 mb-1">Max Results / Query</label>
            <input id="maxResultsInput" type="number" min="1" max="120" value="40"
              class="w-28 rounded-lg bg-slate-950 border border-slate-700 px-3 py-1.5 text-sm text-slate-100 focus:outline-none focus:border-sky-500" />
          </div>
          <label class="flex items-center gap-2 text-sm text-slate-200 mt-4 cursor-pointer select-none">
            <input id="onlyPushMatches" type="checkbox" class="rounded bg-slate-950 border-slate-700 text-sky-500" />
            Only push B2B distributor matches
          </label>
          <div class="flex items-center gap-2 ml-auto mt-4">
            <button id="startBtn" type="submit"
              class="px-4 py-2 text-sm font-semibold rounded-lg bg-sky-600 hover:bg-sky-500 text-white transition">
              Start Scrape
            </button>
            <button id="stopBtn" type="button"
              class="px-4 py-2 text-sm font-semibold rounded-lg bg-rose-600 hover:bg-rose-500 text-white transition disabled:opacity-40"
              disabled>
              Stop Job
            </button>
          </div>
        </div>
      </form>
    </section>

    <!-- Push Status Logs -->
    <section class="bg-slate-900 border border-slate-800 rounded-xl p-4 sm:p-5">
      <h2 class="text-base font-semibold text-white mb-3">Hostinger Push Logs</h2>
      <div id="pushLogs" class="space-y-1.5 max-h-64 overflow-y-auto font-mono text-xs text-slate-300">
        <div class="text-slate-500">No push events yet.</div>
      </div>
    </section>
  </div>

  <script>
    const els = {
      hostingerBadge: document.getElementById('hostingerBadge'),
      retryPushBtn: document.getElementById('retryPushBtn'),
      retryCount: document.getElementById('retryCount'),
      ramText: document.getElementById('ramText'),
      ramBar: document.getElementById('ramBar'),
      jobBadge: document.getElementById('jobBadge'),
      jobDetail: document.getElementById('jobDetail'),
      jobProgress: document.getElementById('jobProgress'),
      pushedOk: document.getElementById('pushedOk'),
      qualifiedSession: document.getElementById('qualifiedSession'),
      pushedFailed: document.getElementById('pushedFailed'),
      toastMsg: document.getElementById('toastMsg'),
      startBtn: document.getElementById('startBtn'),
      stopBtn: document.getElementById('stopBtn'),
      scrapeForm: document.getElementById('scrapeForm'),
      citiesInput: document.getElementById('citiesInput'),
      queriesInput: document.getElementById('queriesInput'),
      maxResultsInput: document.getElementById('maxResultsInput'),
      onlyPushMatches: document.getElementById('onlyPushMatches'),
      pushLogs: document.getElementById('pushLogs'),
    };

    function showToast(msg) {
      els.toastMsg.textContent = msg;
      setTimeout(() => {
        if (els.toastMsg.textContent === msg) els.toastMsg.textContent = '';
      }, 5000);
    }

    function escapeHtml(str) {
      return String(str ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;');
    }

    async function refreshStatus() {
      try {
        const res = await fetch('/api/status');
        const data = await res.json();

        els.hostingerBadge.textContent = data.hostinger_configured
          ? 'Hostinger: Configured'
          : 'Hostinger: Missing URL';
        els.hostingerBadge.className = 'px-2.5 py-1 rounded-full text-xs font-medium ' + (
          data.hostinger_configured
            ? 'bg-emerald-500/20 text-emerald-300'
            : 'bg-amber-500/20 text-amber-300'
        );

        const ram = Number(data.ram_mb || 0);
        const pct = Math.min(100, Math.round((ram / 512) * 100));
        els.ramText.textContent = `${ram.toFixed(1)} / 512 MB`;
        els.ramBar.style.width = `${pct}%`;
        els.ramBar.className = 'h-full transition-all duration-300 ' + (
          ram > 380 ? 'bg-rose-500' : ram > 300 ? 'bg-amber-500' : 'bg-emerald-500'
        );

        if (data.running) {
          els.jobBadge.textContent = data.stop_requested ? 'Stopping...' : 'Running';
          els.jobBadge.className = 'px-2 py-0.5 rounded-full text-[11px] font-semibold bg-sky-500/20 text-sky-300';
          els.startBtn.disabled = true;
          els.stopBtn.disabled = data.stop_requested;
        } else {
          els.jobBadge.textContent = 'Idle';
          els.jobBadge.className = 'px-2 py-0.5 rounded-full text-[11px] font-semibold bg-slate-800 text-slate-300';
          els.startBtn.disabled = false;
          els.stopBtn.disabled = true;
        }

        els.jobDetail.textContent = data.current_city
          ? `${data.current_city} — ${data.current_query}`
          : (data.last_message || 'Idle');
        els.jobProgress.textContent = `Tasks: ${data.completed_tasks} / ${data.total_tasks} • Scraped: ${data.leads_scraped_session}`;

        els.pushedOk.textContent = data.pushed_ok ?? 0;
        els.qualifiedSession.textContent = data.qualified_session ?? 0;
        els.pushedFailed.textContent = data.pushed_failed ?? 0;
        els.retryCount.textContent = data.retry_queue_size ?? 0;

        const logs = data.push_logs || [];
        if (logs.length) {
          els.pushLogs.innerHTML = logs.map(l => {
            const color = l.ok ? 'text-emerald-400' : 'text-rose-400';
            return `<div><span class="text-slate-500">[${escapeHtml(l.time)}]</span> <span class="${color}">${escapeHtml(l.detail)}</span></div>`;
          }).join('');
        }
      } catch (err) {
        console.error(err);
      }
    }

    els.scrapeForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      const cities = els.citiesInput.value.split(',').map(s => s.trim()).filter(Boolean);
      const queries = els.queriesInput.value.split('\\n').map(s => s.trim()).filter(Boolean);
      const res = await fetch('/api/start', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          cities,
          queries,
          max_results_per_query: Number(els.maxResultsInput.value) || 40,
          only_push_matches: els.onlyPushMatches.checked,
        }),
      });
      const body = await res.json();
      if (!res.ok) {
        showToast(body.detail || 'Failed to start job');
      } else {
        showToast('Scrape job started');
        await refreshStatus();
      }
    });

    els.stopBtn.addEventListener('click', async () => {
      await fetch('/api/stop', { method: 'POST' });
      showToast('Stop signal sent');
      await refreshStatus();
    });

    els.retryPushBtn.addEventListener('click', async () => {
      const res = await fetch('/api/retry-push', { method: 'POST' });
      const data = await res.json();
      showToast(`Retried: ${data.sent}/${data.attempted} sent (${data.remaining} remaining)`);
      await refreshStatus();
    });

    refreshStatus();
    setInterval(refreshStatus, 4000);
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse, dependencies=[Depends(verify_dashboard_auth)])
async def dashboard() -> HTMLResponse:
    """Serve the Render scraper control panel."""
    html = (
        CONTROL_HTML.replace("__DEFAULT_CITIES__", ", ".join(DEFAULT_CITIES))
        .replace("__DEFAULT_QUERIES__", "\n".join(DEFAULT_QUERIES))
    )
    return HTMLResponse(content=html)
