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
from fastapi.responses import JSONResponse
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


@app.get("/")
async def root() -> JSONResponse:
    """Root status endpoint."""
    return JSONResponse(
        {
            "status": "ok",
            "service": "Outbound AI Sales Agent Worker",
            "endpoints": ["/health", "/run-cycle?token=replace-with-cron-secret", "/webhook/reply"],
        }
    )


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
    summary: dict[str, Any] = {"scraped": 0, "qualified": 0, "sent": 0}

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
