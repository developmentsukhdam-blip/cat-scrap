"""
Stateless FastAPI Outbound AI Sales Agent Worker (/onrender).
All persistent state lives in Hostinger's SQLite via api.php.
"""

from __future__ import annotations

import asyncio
import logging
import os
import smtplib
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any

import httpx
import psutil
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

import groq_client
from scraper import fetch_website_text, scrape_target_leads

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("onrender_worker")

app = FastAPI(title="Outbound AI Sales Agent Worker", version="1.0.0")
_cycle_lock = asyncio.Lock()


def _hostinger_headers() -> dict[str, str]:
    return {
        "X-API-KEY": os.getenv("HOSTINGER_API_KEY", "").strip(),
        "Content-Type": "application/json",
    }


def _hostinger_url(action: str, extra: str = "") -> str:
    base = os.getenv("HOSTINGER_API_URL", "").strip()
    if not base:
        raise RuntimeError("HOSTINGER_API_URL is not configured")
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}action={action}{extra}"


async def _hostinger_get(client: httpx.AsyncClient, action: str, extra: str = "") -> dict[str, Any]:
    resp = await client.get(_hostinger_url(action, extra), headers=_hostinger_headers(), timeout=12.0)
    resp.raise_for_status()
    return resp.json()


async def _hostinger_post(client: httpx.AsyncClient, action: str, payload: Any) -> dict[str, Any]:
    resp = await client.post(
        _hostinger_url(action),
        headers=_hostinger_headers(),
        json=payload,
        timeout=15.0,
    )
    resp.raise_for_status()
    return resp.json()


def _send_smtp_email(to_email: str, subject: str, body: str) -> bool:
    host = os.getenv("SMTP_HOST", "").strip()
    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASS", "").strip()
    port = int(os.getenv("SMTP_PORT", "587") or 587)
    sender = os.getenv("SMTP_FROM", user).strip() or user

    if not (host and user and password and to_email):
        return False

    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(body)

    with smtplib.SMTP(host, port, timeout=10) as server:
        server.starttls()
        server.login(user, password)
        server.send_message(msg)
    return True


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Allways Creative — AI Sales Worker</title>
  <script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-slate-950 text-slate-100 min-h-screen antialiased">
  <div class="max-w-3xl mx-auto px-4 py-8 space-y-6">
    <header class="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 border-b border-slate-800 pb-4">
      <div>
        <h1 class="text-xl sm:text-2xl font-bold text-white">Outbound AI Sales Worker</h1>
        <p class="text-xs sm:text-sm text-slate-400">Stateless Render Compute &bull; Allways Creative</p>
      </div>
      <span id="ramBadge" class="px-3 py-1 rounded-full text-xs font-mono bg-slate-800 text-emerald-400">
        RAM: -- MB
      </span>
    </header>

    <!-- Config Status -->
    <section class="grid grid-cols-1 sm:grid-cols-3 gap-3 text-xs">
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-3 flex items-center justify-between">
        <span class="text-slate-400">Hostinger API</span>
        <span class="font-semibold __HOSTINGER_CLS__">__HOSTINGER_TXT__</span>
      </div>
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-3 flex items-center justify-between">
        <span class="text-slate-400">Groq AI</span>
        <span class="font-semibold __GROQ_CLS__">__GROQ_TXT__</span>
      </div>
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-3 flex items-center justify-between">
        <span class="text-slate-400">SMTP Mail</span>
        <span class="font-semibold __SMTP_CLS__">__SMTP_TXT__</span>
      </div>
    </section>

    <!-- Run Cycle Control -->
    <section class="bg-slate-900 border border-slate-800 rounded-xl p-5 space-y-4">
      <h2 class="text-base font-semibold text-white">Run Sales Cycle</h2>
      <div class="flex flex-col sm:flex-row gap-3">
        <input id="tokenInput" type="password" placeholder="Enter CRON_SECRET"
          class="flex-1 rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-sm text-white focus:outline-none focus:border-sky-500" />
        <button id="runBtn" type="button"
          class="px-5 py-2 rounded-lg bg-sky-600 hover:bg-sky-500 text-sm font-semibold text-white transition disabled:opacity-50">
          Run Cycle Now
        </button>
      </div>
      <p id="statusMsg" class="text-xs text-slate-400">Ready.</p>
    </section>

    <!-- Last Cycle Results -->
    <section class="grid grid-cols-2 sm:grid-cols-4 gap-3">
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-4">
        <span class="text-xs text-slate-400">Scraped</span>
        <p id="resScraped" class="text-2xl font-bold text-white mt-1">0</p>
      </div>
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-4">
        <span class="text-xs text-slate-400">Qualified</span>
        <p id="resQualified" class="text-2xl font-bold text-emerald-400 mt-1">0</p>
      </div>
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-4">
        <span class="text-xs text-slate-400">Emails Sent</span>
        <p id="resSent" class="text-2xl font-bold text-sky-400 mt-1">0</p>
      </div>
      <div class="bg-slate-900 border border-slate-800 rounded-xl p-4">
        <span class="text-xs text-slate-400">Elapsed</span>
        <p id="resElapsed" class="text-2xl font-bold text-slate-200 mt-1">0s</p>
      </div>
    </section>

    <section id="errorsBox" class="hidden bg-rose-950/40 border border-rose-800/60 rounded-xl p-4 space-y-1">
      <h3 class="text-xs font-semibold text-rose-300 uppercase">Cycle Errors</h3>
      <ul id="errorsList" class="text-xs text-rose-200 list-disc list-inside space-y-1"></ul>
    </section>
  </div>

  <script>
    const tokenInput = document.getElementById('tokenInput');
    const runBtn = document.getElementById('runBtn');
    const statusMsg = document.getElementById('statusMsg');
    const errorsBox = document.getElementById('errorsBox');
    const errorsList = document.getElementById('errorsList');

    tokenInput.value = localStorage.getItem('cron_secret') || '';

    async function refreshHealth() {
      try {
        const res = await fetch('/health');
        const data = await res.json();
        document.getElementById('ramBadge').textContent = `RAM: ${data.ram_mb} / 512 MB`;
      } catch {}
    }

    runBtn.addEventListener('click', async () => {
      const token = tokenInput.value.trim();
      localStorage.setItem('cron_secret', token);
      runBtn.disabled = true;
      runBtn.textContent = 'Running...';
      statusMsg.textContent = 'Scraping, qualifying with Groq, and sending outreach...';
      errorsBox.classList.add('hidden');
      errorsList.innerHTML = '';

      try {
        const res = await fetch(`/run-cycle?token=${encodeURIComponent(token)}`);
        const data = await res.json();
        if (!res.ok) {
          statusMsg.textContent = data.detail || 'Error running cycle';
        } else {
          document.getElementById('resScraped').textContent = data.scraped ?? 0;
          document.getElementById('resQualified').textContent = data.qualified ?? 0;
          document.getElementById('resSent').textContent = data.sent ?? 0;
          document.getElementById('resElapsed').textContent = `${data.elapsed_s ?? 0}s`;
          statusMsg.textContent = data.skipped ? data.skipped : 'Cycle completed.';
          if (data.errors && data.errors.length) {
            errorsBox.classList.remove('hidden');
            errorsList.innerHTML = data.errors.map(e => `<li>${e}</li>`).join('');
          }
        }
      } catch (err) {
        statusMsg.textContent = 'Network error: ' + err.message;
      } finally {
        runBtn.disabled = false;
        runBtn.textContent = 'Run Cycle Now';
        refreshHealth();
      }
    });

    refreshHealth();
    setInterval(refreshHealth, 10000);
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
async def root() -> HTMLResponse:
    """User-friendly Render worker control UI."""
    has_hostinger = bool(os.getenv("HOSTINGER_API_URL", "").strip() and os.getenv("HOSTINGER_API_KEY", "").strip())
    has_groq = bool(os.getenv("GROQ_API_KEY", "").strip())
    has_smtp = bool(os.getenv("SMTP_USER", "").strip() and os.getenv("SMTP_PASS", "").strip())

    html = (
        DASHBOARD_HTML
        .replace("__HOSTINGER_TXT__", "Connected" if has_hostinger else "Missing")
        .replace("__HOSTINGER_CLS__", "text-emerald-400" if has_hostinger else "text-rose-400")
        .replace("__GROQ_TXT__", "Ready" if has_groq else "Missing")
        .replace("__GROQ_CLS__", "text-emerald-400" if has_groq else "text-rose-400")
        .replace("__SMTP_TXT__", "Ready" if has_smtp else "Not Set")
        .replace("__SMTP_CLS__", "text-emerald-400" if has_smtp else "text-amber-400")
    )
    return HTMLResponse(content=html)


@app.get("/health")
async def health() -> JSONResponse:
    """Fast 200 OK health check for Render."""
    ram_mb = round(psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024), 1)
    return JSONResponse({"status": "ok", "ram_mb": ram_mb})


@app.get("/run-cycle")
async def run_cycle(token: str = Query(default="")) -> JSONResponse:
    """
    Execute one lightweight batch cycle (< 25s):
    1. Scrape 1 target (city, keyword) -> push_leads
    2. Qualify up to 5 'new' leads via Groq
    3. Send outreach/follow-up for up to 5 'qualified'/due leads
    """
    expected = os.getenv("CRON_SECRET", "").strip()
    if expected and token != expected:
        raise HTTPException(status_code=401, detail="Invalid CRON_SECRET token")

    if _cycle_lock.locked():
        return JSONResponse({"ok": True, "skipped": "Cycle already running"})

    started = time.monotonic()
    summary: dict[str, Any] = {"scraped": 0, "qualified": 0, "sent": 0, "errors": []}

    async with _cycle_lock:
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
            # 1. Scrape 1 target
            try:
                target_res = await _hostinger_get(client, "get_next_target")
                target = target_res.get("target")
                if target:
                    scraped = await scrape_target_leads(
                        city=target.get("city", ""),
                        state=target.get("state", ""),
                        keyword=target.get("keyword", ""),
                        max_results=10,
                    )
                    if scraped:
                        push_res = await _hostinger_post(client, "push_leads", {"leads": scraped})
                        summary["scraped"] = push_res.get("inserted", 0)
            except Exception as exc:
                logger.warning("Target scrape step error: %s", exc)
                summary["errors"].append(f"scrape: {exc}")

            # 2. Qualify up to 5 'new' leads (respecting 25s budget)
            if time.monotonic() - started < 18.0:
                try:
                    pending = (await _hostinger_get(client, "get_pending_leads", "&mode=qualify")).get("leads", [])
                    for lead in pending:
                        if time.monotonic() - started > 20.0:
                            break
                        if len((lead.get("raw_scrape_text") or "")) < 100 and lead.get("website"):
                            info = await fetch_website_text(client, lead["website"])
                            lead["raw_scrape_text"] = info["raw_scrape_text"]

                        q = await groq_client.qualify_and_hook(lead)
                        new_status = (
                            "qualified"
                            if q["ai_score"] >= 6 and q["buyer_type"] != "irrelevant"
                            else "disqualified"
                        )
                        await _hostinger_post(
                            client,
                            "update_lead",
                            {
                                "id": lead["id"],
                                "ai_score": q["ai_score"],
                                "buyer_type": q["buyer_type"],
                                "custom_hook": q["custom_hook"],
                                "status": new_status,
                                "raw_scrape_text": lead.get("raw_scrape_text", ""),
                            },
                        )
                        summary["qualified"] += 1
                except Exception as exc:
                    logger.warning("Qualification step error: %s", exc)
                    summary["errors"].append(f"qualify: {exc}")

            # 3. Outreach / follow-up for up to 5 leads
            if time.monotonic() - started < 22.0:
                try:
                    outreach_leads = (await _hostinger_get(client, "get_pending_leads", "&mode=outreach")).get("leads", [])
                    for lead in outreach_leads:
                        if time.monotonic() - started > 24.0:
                            break
                        step = int(lead.get("followup_step") or 0)
                        draft = await groq_client.draft_outreach(lead, step)
                        channel = "email"
                        sent_ok = False

                        if lead.get("email"):
                            try:
                                await asyncio.to_thread(
                                    _send_smtp_email, lead["email"], draft["subject"], draft["body"]
                                )
                            except Exception as exc:
                                logger.warning("SMTP send failed: %s", exc)

                        next_step = step + 1
                        next_followup = (
                            (datetime.now(timezone.utc) + timedelta(days=3)).strftime("%Y-%m-%d %H:%M:%S")
                            if next_step < 3
                            else None
                        )
                        await _hostinger_post(
                            client,
                            "update_lead",
                            {
                                "id": lead["id"],
                                "status": "contacted",
                                "followup_step": next_step,
                                "next_followup_at": next_followup,
                                "message": {
                                    "channel": channel,
                                    "direction": "outbound",
                                    "content": f"Subject: {draft['subject']}\n\n{draft['body']}",
                                },
                            },
                        )
                        summary["sent"] += 1
                except Exception as exc:
                    logger.warning("Outreach step error: %s", exc)
                    summary["errors"].append(f"outreach: {exc}")

    summary["elapsed_s"] = round(time.monotonic() - started, 2)
    return JSONResponse({"ok": True, **summary})


class InboundReplyPayload(BaseModel):
    lead_id: int | None = None
    email: str = ""
    phone: str = ""
    channel: str = "email"
    content: str


@app.post("/webhook/reply")
async def webhook_reply(payload: InboundReplyPayload) -> JSONResponse:
    """Log inbound buyer reply, generate contextual Groq response, send, and log."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        inbound_res = await _hostinger_post(
            client,
            "log_inbound",
            payload.model_dump(),
        )
        lead = inbound_res.get("lead")
        history = inbound_res.get("history", [])
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")

        reply = await groq_client.generate_reply(lead, history, payload.content)
        channel = "email"

        if lead.get("email"):
            try:
                await asyncio.to_thread(_send_smtp_email, lead["email"], reply["subject"], reply["body"])
            except Exception as exc:
                logger.warning("Reply SMTP send failed: %s", exc)

        await _hostinger_post(
            client,
            "update_lead",
            {
                "id": lead["id"],
                "status": "replied",
                "next_followup_at": None,
                "message": {
                    "channel": channel,
                    "direction": "outbound",
                    "content": f"Subject: {reply['subject']}\n\n{reply['body']}",
                },
            },
        )
        return JSONResponse({"ok": True, "lead_id": lead["id"], "reply": reply})
