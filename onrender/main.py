"""
Stateless FastAPI Outbound AI Sales Agent Worker (/onrender).
All persistent state lives in Hostinger's SQLite via api.php.
"""

from __future__ import annotations

import asyncio
import email as email_lib
import imaplib
import logging
import os
import smtplib
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Any, AsyncIterator

import httpx
import psutil
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

# import groq_client  # Disabled: running in fast Groq-free rule-based mode
from scraper import (
    autonomous_ai_scrape,
    fetch_website_text,
    generate_probabilistic_query,
    get_last_search_error,
    scrape_target_leads,
)

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("onrender_worker")

_bot_logs: deque[str] = deque(maxlen=40)


class _MemoryLogHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            _bot_logs.append(self.format(record))
        except Exception:
            pass


_mem_handler = _MemoryLogHandler()
_mem_handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S"))
logging.getLogger().addHandler(_mem_handler)

_cycle_lock = asyncio.Lock()
_auto_task: asyncio.Task[None] | None = None
_sent_emails_session: set[str] = set()
_agent_state: dict[str, Any] = {
    "status": "Starting...",
    "last_query": "",
    "total_scraped": 0,
    "total_qualified": 0,
    "total_sent": 0,
    "total_replies": 0,
    "last_error": "",
    "sent_logs": [],
}


OFFER_HTML_TEMPLATE = """<!DOCTYPE html>
<html><body style="margin:0;padding:24px 10px;background:#f3f4f6;font-family:Arial,sans-serif;color:#111827;">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tr><td align="center">
<table role="presentation" width="620" cellspacing="0" cellpadding="0" style="max-width:620px;width:100%;">
  <tr><td style="padding-bottom:12px;">
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#ffffff;border-radius:18px;border:1px solid #e5e7eb;">
      <tr><td style="padding:26px;">
        <span style="display:inline-block;background:#fef2f2;color:#dc2626;font-size:11px;font-weight:bold;padding:5px 12px;border-radius:999px;border:1px solid #fecaca;">ALLWAYS CREATIVE &bull; INDIAN MANUFACTURER</span>
        <h1 style="margin:14px 0 8px;font-size:26px;line-height:1.2;color:#111827;">Heavy-Duty Scissor-Lift<br/>Height Adjustable Table</h1>
        <p style="margin:0 0 18px;font-size:14px;line-height:1.6;color:#4b5563;">Factory-direct ergonomic &amp; multipurpose height adjustable table. <strong>&#8377;1,599/unit + 18% GST (MOQ 5 pcs)</strong>.</p>
        <a href="https://fonestand.com/hostinger/products/height-adjustable-table.php" style="display:inline-block;background:#dc2626;color:#fff;text-decoration:none;font-weight:bold;font-size:13px;padding:11px 22px;border-radius:10px;margin-right:8px;">View Product &rarr;</a>
        <a href="mailto:merichair.com@gmail.com?subject=Quotation%20Request%20-%20Height%20Adjustable%20Table" style="display:inline-block;background:#111827;color:#fff;text-decoration:none;font-weight:bold;font-size:13px;padding:11px 20px;border-radius:10px;">Get Factory Quote</a>
      </td></tr>
    </table>
  </td></tr>
  <tr><td style="padding-bottom:12px;">
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tr>
      <td width="58%" valign="top" style="padding-right:6px;">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#fff;border-radius:18px;border:1px solid #e5e7eb;overflow:hidden;">
          <tr><td><img src="https://fonestand.com/hostinger/products/images/table-1.jpg" alt="Height Adjustable Table" width="350" style="display:block;width:100%;height:245px;object-fit:cover;" /></td></tr>
        </table>
      </td>
      <td width="42%" valign="top" style="padding-left:6px;">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#111827;border-radius:18px;color:#fff;margin-bottom:12px;">
          <tr><td style="padding:18px;"><div style="font-size:11px;color:#fca5a5;font-weight:bold;">B2B READY</div><div style="font-size:20px;font-weight:bold;margin:6px 0;">18% GST</div><div style="font-size:12px;color:#d1d5db;">Proper GST invoice + MOQ 5 pcs.</div></td></tr>
        </table>
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#fef2f2;border-radius:18px;border:1px solid #fecaca;">
          <tr><td style="padding:18px;"><div style="font-size:11px;color:#dc2626;font-weight:bold;">LOGISTICS</div><div style="font-size:18px;font-weight:bold;color:#111827;margin:6px 0;">Pan-India</div><div style="font-size:12px;color:#4b5563;">Safe flat-pack dispatch.</div></td></tr>
        </table>
      </td>
    </tr></table>
  </td></tr>
  <tr><td style="padding-bottom:12px;">
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tr>
      <td width="50%" valign="top" style="padding-right:6px;">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#fff;border-radius:18px;border:1px solid #e5e7eb;overflow:hidden;">
          <tr><td><img src="https://fonestand.com/hostinger/products/images/table-2.jpg" alt="Side View" width="300" style="display:block;width:100%;height:175px;object-fit:cover;" /></td></tr>
          <tr><td style="padding:14px 16px;"><div style="font-size:13px;font-weight:bold;">Compact &amp; Portable</div><div style="font-size:12px;color:#6b7280;margin-top:3px;">Ideal for homes, clinics &amp; offices.</div></td></tr>
        </table>
      </td>
      <td width="50%" valign="top" style="padding-left:6px;">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#fff;border-radius:18px;border:1px solid #e5e7eb;overflow:hidden;">
          <tr><td><img src="https://fonestand.com/hostinger/products/images/table-3.jpg" alt="Frame Detail" width="300" style="display:block;width:100%;height:175px;object-fit:cover;" /></td></tr>
          <tr><td style="padding:14px 16px;"><div style="font-size:13px;font-weight:bold;">Reinforced Steel Frame</div><div style="font-size:12px;color:#6b7280;margin-top:3px;">Precision-riveted scissor mechanism.</div></td></tr>
        </table>
      </td>
    </tr></table>
  </td></tr>
</table></td></tr></table></body></html>"""

OFFER_TEXT_TEMPLATE = (
    "Allways Creative — Heavy-Duty Scissor-Lift Height Adjustable Table\n"
    "Factory Price: Rs. 1,599/unit + 18% GST (MOQ 5 pcs) | Pan-India Dispatch\n"
    "View Product & Request Quote: https://fonestand.com/hostinger/products/height-adjustable-table.php\n"
    "Email: merichair.com@gmail.com"
)


def _qualify_lead_rules(lead: dict[str, Any]) -> dict[str, Any]:
    """Fast, zero-cost rule-based B2B qualification (no Groq API needed)."""
    text = f"{lead.get('company_name', '')} {lead.get('raw_scrape_text', '')}".lower()
    good_kw = (
        "furniture", "office", "desk", "table", "chair", "ergonomic",
        "workstation", "interior", "dealer", "showroom", "store", "supplier",
        "wholesaler", "distributor", "modular", "coworking",
    )
    bad_kw = ("wikipedia", "britannica", "nhs.uk", "medlineplus", "youtube.com")
    if any(b in text for b in bad_kw):
        return {"ai_score": 1, "buyer_type": "irrelevant", "custom_hook": "Excluded non-store"}
    hits = sum(1 for k in good_kw if k in text)
    if hits >= 1 and (lead.get("email") or lead.get("phone")):
        btype = "dealer" if any(k in text for k in ("dealer", "distributor", "wholesaler")) else "retailer"
        return {
            "ai_score": min(10, 6 + hits),
            "buyer_type": btype,
            "custom_hook": f"Matched furniture/B2B keywords ({lead.get('city', 'India')})",
        }
    return {"ai_score": 3, "buyer_type": "irrelevant", "custom_hook": "No furniture keywords"}


async def _run_one_iteration() -> dict[str, Any]:
    """Execute one scrape -> qualify -> 1-email-per-minute outreach + IMAP reply check."""
    summary: dict[str, Any] = {"scraped": 0, "qualified": 0, "sent": 0, "replies": 0, "errors": []}

    async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
        # -1. Pre-flight check: verify Render <-> Hostinger API connection
        try:
            ping_res = await _hostinger_get(client, "")
            if not ping_res.get("ok"):
                msg = f"Hostinger API ping failed: {ping_res}"
                logger.warning(msg)
                summary["errors"].append(msg)
                return summary
            logger.info("Hostinger API connection OK")
        except Exception as exc:
            msg = f"Hostinger connection check failed: {exc}"
            logger.warning(msg)
            summary["errors"].append(msg)
            return summary

        # 0. Check IMAP inbox for buyer replies
        try:
            unread = await asyncio.to_thread(_fetch_unread_imap_replies, 5)
            for item in unread:
                try:
                    inbound_res = await _hostinger_post(
                        client,
                        "log_inbound",
                        {"email": item["email"], "channel": "email", "content": item["content"]},
                    )
                    lead = inbound_res.get("lead")
                    if lead:
                        summary["replies"] += 1
                        _agent_state["total_replies"] += 1
                except Exception:
                    continue
        except Exception as exc:
            logger.warning("IMAP check error: %s", exc)
            summary["errors"].append(f"imap: {exc}")

        # 1. Probabilistic search using india_pincodes.json
        try:
            target = generate_probabilistic_query()
            _agent_state["last_query"] = target["keyword"]
            scraped = await scrape_target_leads(
                city=target["city"],
                state=target["state"],
                keyword=target["keyword"],
                max_results=100,
                hostinger_url=_hostinger_base_url(),
            )
            logger.info("Scrape query=%r -> found=%d", target["keyword"], len(scraped))
            if scraped:
                push_res = await _hostinger_post(client, "push_leads", {"leads": scraped})
                ins = int(push_res.get("inserted", 0))
                skipped = int(push_res.get("skipped", 0))
                logger.info("push_leads inserted=%d skipped=%d", ins, skipped)
                summary["scraped"] = ins
                _agent_state["total_scraped"] += ins
            else:
                search_err = get_last_search_error()
                if search_err:
                    summary["errors"].append(f"search: {search_err}")
        except Exception as exc:
            logger.warning("Target scrape step error: %s", exc)
            summary["errors"].append(f"scrape: {exc}")

        # 2. Qualify up to 5 'new' leads via Groq
        try:
            pending = (await _hostinger_get(client, "get_pending_leads", "&mode=qualify")).get("leads", [])
            for lead in pending:
                try:
                    if len((lead.get("raw_scrape_text") or "")) < 100 and lead.get("website"):
                        info = await fetch_website_text(client, lead["website"])
                        lead["raw_scrape_text"] = info["raw_scrape_text"]

                    q = _qualify_lead_rules(lead)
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
                    _agent_state["total_qualified"] += 1
                except Exception as lead_exc:
                    logger.warning("Lead %s qualification failed: %s", lead.get("id"), lead_exc)
        except Exception as exc:
            logger.warning("Qualification step error: %s", exc)
            summary["errors"].append(f"qualify: {exc}")

        # 3. Send outreach 1 email per minute
        try:
            outreach_leads = (await _hostinger_get(client, "get_pending_leads", "&mode=outreach")).get("leads", [])
            for lead in outreach_leads:
                lead_email = (lead.get("email") or "").strip().lower()
                if not lead_email or lead_email in _sent_emails_session:
                    continue
                step = int(lead.get("followup_step") or 0)
                company_name = (lead.get("company_name") or "Partner").strip()
                subject = f"Allways Creative — Height Adjustable Table Offer for {company_name} (₹1,599 + GST)"
                sent_ok = False
                try:
                    sent_ok = await asyncio.to_thread(
                        _send_smtp_email, lead_email, subject, OFFER_TEXT_TEMPLATE, OFFER_HTML_TEMPLATE
                    )
                except Exception as exc:
                    logger.warning("SMTP send failed: %s", exc)

                if sent_ok:
                    _sent_emails_session.add(lead_email)
                    await _hostinger_post(
                        client,
                        "update_lead",
                        {
                            "id": lead["id"],
                            "status": "contacted",
                            "followup_step": step + 1,
                            "next_followup_at": None,
                            "message": {
                                "channel": "email",
                                "direction": "outbound",
                                "content": f"Subject: {subject}\n\n{OFFER_TEXT_TEMPLATE}",
                            },
                        },
                    )
                    summary["sent"] += 1
                    _agent_state["total_sent"] += 1
                    ist_time = (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d %I:%M:%S %p IST")
                    _agent_state["sent_logs"].insert(0, {"time": ist_time, "email": lead_email, "company": company_name})
                    _agent_state["sent_logs"] = _agent_state["sent_logs"][:20]
                    await asyncio.sleep(0.5)
        except Exception as exc:
            logger.warning("Outreach step error: %s", exc)
            summary["errors"].append(f"outreach: {exc}")

        # 4. Sync persistent totals from Hostinger SQLite
        try:
            stats = await _hostinger_get(client, "get_stats")
            if stats.get("ok"):
                _agent_state["total_scraped"] = int(stats.get("total", _agent_state["total_scraped"]))
                _agent_state["total_qualified"] = int(stats.get("qualified", _agent_state["total_qualified"]))
                _agent_state["total_sent"] = int(stats.get("sent", _agent_state["total_sent"]))
                _agent_state["total_replies"] = int(stats.get("replied", _agent_state["total_replies"]))
        except Exception:
            pass

    return summary


async def auto_sales_loop() -> None:
    """Autonomous background loop; restarts automatically after 5 minutes on any error."""
    await asyncio.sleep(5)
    while True:
        try:
            _agent_state["status"] = "Running"
            _agent_state["last_error"] = ""
            if not _cycle_lock.locked():
                async with _cycle_lock:
                    res = await _run_one_iteration()
                    if res["errors"]:
                        _agent_state["last_error"] = " | ".join(res["errors"])
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.exception("Auto-agent crashed; restarting in 5 minutes")
            _agent_state["status"] = "Recovering (restarting in 5 min)"
            _agent_state["last_error"] = str(exc)
            await asyncio.sleep(300)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    global _auto_task
    _auto_task = asyncio.create_task(auto_sales_loop())
    yield
    if _auto_task and not _auto_task.done():
        _auto_task.cancel()


app = FastAPI(title="Outbound AI Sales Agent Worker", version="2.0.0", lifespan=lifespan)


DEFAULT_HOSTINGER_API_URL = "https://fonestand.com/public/hostinger/api.php"


def _hostinger_base_url() -> str:
    return os.getenv("HOSTINGER_API_URL", "").strip() or DEFAULT_HOSTINGER_API_URL


def _hostinger_headers() -> dict[str, str]:
    return {"Content-Type": "application/json"}


def _hostinger_url(action: str, extra: str = "") -> str:
    base = _hostinger_base_url()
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


def _send_smtp_email(to_email: str, subject: str, body: str, html_body: str = "") -> bool:
    """Delegate all SMTP sending to Hostinger api.php to save memory on Render."""
    if not to_email:
        return False
    resp = httpx.post(
        _hostinger_url("send_email"),
        headers={"Content-Type": "application/json"},
        json={"to": to_email, "subject": subject, "body": body, "html_body": html_body},
        timeout=15.0,
    )
    resp.raise_for_status()
    return bool(resp.json().get("ok"))


def _fetch_unread_imap_replies(limit: int = 5) -> list[dict[str, str]]:
    """Fetch up to `limit` UNSEEN emails from Hostinger IMAP inbox."""
    host = os.getenv("IMAP_HOST", "").strip()
    user = os.getenv("IMAP_USER", "").strip()
    password = os.getenv("IMAP_PASS", "").strip()
    port = int(os.getenv("IMAP_PORT", "993") or 993)

    if not (host and user and password):
        return []

    replies: list[dict[str, str]] = []
    mail = imaplib.IMAP4_SSL(host, port, timeout=10)
    try:
        mail.login(user, password)
        mail.select("INBOX")
        status, data = mail.search(None, "UNSEEN")
        if status != "OK" or not data or not data[0]:
            return []

        msg_ids = data[0].split()[:limit]
        for msg_id in msg_ids:
            res, msg_data = mail.fetch(msg_id, "(RFC822)")
            if res != "OK" or not msg_data or not msg_data[0]:
                continue
            raw_bytes = msg_data[0][1]
            if not isinstance(raw_bytes, bytes):
                continue
            parsed = email_lib.message_from_bytes(raw_bytes)
            _, sender_email = parseaddr(parsed.get("From", ""))
            if not sender_email:
                continue

            body_text = ""
            if parsed.is_multipart():
                for part in parsed.walk():
                    if part.get_content_type() == "text/plain" and "attachment" not in str(part.get("Content-Disposition", "")):
                        payload = part.get_payload(decode=True)
                        if payload:
                            body_text = payload.decode("utf-8", errors="ignore").strip()
                            break
            else:
                payload = parsed.get_payload(decode=True)
                if payload:
                    body_text = payload.decode("utf-8", errors="ignore").strip()

            if body_text:
                replies.append({"email": sender_email.lower(), "content": body_text[:2000]})
    finally:
        try:
            mail.logout()
        except Exception:
            pass
    return replies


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

    <!-- Auto-Agent Status -->
    <section class="bg-slate-900 border border-slate-800 rounded-xl p-5 space-y-2">
      <div class="flex items-center justify-between">
        <h2 class="text-base font-semibold text-white">Autonomous Agent</h2>
        <span id="agentStatus" class="px-2.5 py-0.5 rounded-full text-xs font-semibold bg-emerald-500/20 text-emerald-300">Running</span>
      </div>
      <p id="statusMsg" class="text-xs text-slate-400">Auto-started on deploy. Sending 1 email/minute across India pincodes.</p>
      <p id="lastQuery" class="text-xs font-mono text-sky-300 truncate"></p>
    </section>

    <!-- Live Totals -->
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
        <span class="text-xs text-slate-400">Auto-Replies</span>
        <p id="resReplies" class="text-2xl font-bold text-amber-300 mt-1">0</p>
      </div>
    </section>

    <!-- Test Email -->
    <section class="bg-slate-900 border border-slate-800 rounded-xl p-5 space-y-3">
      <h2 class="text-base font-semibold text-white">Send Test Newsletter</h2>
      <div class="flex flex-col sm:flex-row gap-3">
        <input id="testEmailInput" type="email" value="amarvcode@gmail.com" placeholder="Recipient email"
          class="flex-1 rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-sm text-white focus:outline-none focus:border-sky-500" />
        <button id="testEmailBtn" type="button"
          class="px-5 py-2 rounded-lg bg-sky-600 hover:bg-sky-500 text-sm font-semibold text-white transition disabled:opacity-50">
          Send Test Email
        </button>
      </div>
      <p id="testEmailMsg" class="text-xs text-slate-400"></p>
    </section>

    <!-- Email Sent Timing Log -->
    <section class="bg-slate-900 border border-slate-800 rounded-xl p-5 space-y-3">
      <h2 class="text-base font-semibold text-white">Email Sent Log (IST)</h2>
      <div id="sentLogs" class="space-y-1.5 max-h-52 overflow-y-auto font-mono text-xs text-slate-300">
        <div class="text-slate-500">No emails sent yet in this session.</div>
      </div>
    </section>

    <section id="errorsBox" class="hidden bg-rose-950/40 border border-rose-800/60 rounded-xl p-4 space-y-1">
      <h3 class="text-xs font-semibold text-rose-300 uppercase">Last Error</h3>
      <p id="errorsText" class="text-xs text-rose-200"></p>
    </section>

    <section class="bg-slate-950 border border-slate-800 rounded-xl p-4 space-y-2">
      <div class="flex items-center justify-between">
        <h3 class="text-xs font-semibold text-slate-300 uppercase">Live Bot Terminal</h3>
        <span class="text-[11px] text-slate-500">Auto-refreshes every 5s</span>
      </div>
      <pre id="botTerminal" class="font-mono text-[11px] leading-relaxed text-emerald-300 max-h-48 overflow-y-auto whitespace-pre-wrap break-words">Loading logs...</pre>
    </section>
  </div>

  <script>
    document.getElementById('testEmailBtn').addEventListener('click', async () => {
      const btn = document.getElementById('testEmailBtn');
      const msg = document.getElementById('testEmailMsg');
      const to = document.getElementById('testEmailInput').value.trim();
      btn.disabled = true;
      msg.textContent = 'Sending...';
      try {
        const res = await fetch(`/send-test-newsletter?to=${encodeURIComponent(to)}`);
        const data = await res.json();
        msg.textContent = data.ok ? `Sent to ${data.sent_to}` : `Error: ${data.error || 'Failed'}`;
      } catch (err) {
        msg.textContent = 'Network error: ' + err.message;
      } finally {
        btn.disabled = false;
      }
    });

    async function refreshHealth() {
      try {
        const res = await fetch('/health');
        const data = await res.json();
        document.getElementById('ramBadge').textContent = `RAM: ${data.ram_mb} / 512 MB`;
        const ag = data.agent || {};
        document.getElementById('agentStatus').textContent = ag.status || 'Running';
        document.getElementById('lastQuery').textContent = ag.last_query ? `Query: ${ag.last_query}` : '';
        document.getElementById('resScraped').textContent = ag.total_scraped ?? 0;
        document.getElementById('resQualified').textContent = ag.total_qualified ?? 0;
        document.getElementById('resSent').textContent = ag.total_sent ?? 0;
        document.getElementById('resReplies').textContent = ag.total_replies ?? 0;
        const logs = ag.sent_logs || [];
        if (logs.length) {
          document.getElementById('sentLogs').innerHTML = logs.map(l =>
            `<div><span class="text-slate-500">[${l.time}]</span> <span class="text-emerald-400">${l.email}</span> <span class="text-slate-400">(${l.company})</span></div>`
          ).join('');
        }
        const errBox = document.getElementById('errorsBox');
        if (ag.last_error) {
          errBox.classList.remove('hidden');
          document.getElementById('errorsText').textContent = ag.last_error;
        } else {
          errBox.classList.add('hidden');
        }
        const term = document.getElementById('botTerminal');
        if (term && Array.isArray(data.logs)) {
          term.textContent = data.logs.length ? data.logs.join('\\n') : 'Waiting for bot activity...';
          term.scrollTop = term.scrollHeight;
        }
      } catch {}
    }

    refreshHealth();
    setInterval(refreshHealth, 5000);
  </script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
async def root() -> HTMLResponse:
    """User-friendly Render worker control UI."""
    has_hostinger = bool(_hostinger_base_url())
    has_groq = bool(os.getenv("GROQ_API_KEY", "").strip())
    has_smtp = bool((os.getenv("SMTP_USER", "").strip() and os.getenv("SMTP_PASS", "").strip()) or has_hostinger)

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
    """Fast 200 OK health check for Render + live auto-agent state."""
    ram_mb = round(psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024), 1)
    return JSONResponse({"status": "ok", "ram_mb": ram_mb, "agent": _agent_state, "logs": list(_bot_logs)})


@app.get("/send-test-newsletter")
async def send_test_newsletter(
    to: str = Query(default="amarvcode@gmail.com"),
) -> JSONResponse:
    """Send a sample HTML newsletter for Height Adjustable Tables to test email delivery."""

    try:
        ok = await asyncio.to_thread(
            _send_smtp_email,
            to,
            "Allways Creative — Height Adjustable Tables (Factory-Direct B2B)",
            OFFER_TEXT_TEMPLATE,
            OFFER_HTML_TEMPLATE,
        )
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)

    if not ok:
        return JSONResponse({"ok": False, "error": "SMTP credentials not configured in Render Environment"}, status_code=500)
    return JSONResponse({"ok": True, "sent_to": to})


@app.get("/run-cycle")
async def run_cycle() -> JSONResponse:
    """
    Execute one lightweight batch cycle (< 25s):
    1. Scrape 1 target (city, keyword) -> push_leads
    2. Qualify up to 5 'new' leads via Groq
    3. Send outreach/follow-up for up to 5 'qualified'/due leads
    """
    if _cycle_lock.locked():
        return JSONResponse({"ok": True, "skipped": "Cycle already running"})

    started = time.monotonic()
    summary: dict[str, Any] = {"scraped": 0, "qualified": 0, "sent": 0, "replies": 0, "errors": []}

    async with _cycle_lock:
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
            # 0. Check IMAP inbox for buyer replies
            try:
                unread = await asyncio.to_thread(_fetch_unread_imap_replies, 5)
                for item in unread:
                    try:
                        inbound_res = await _hostinger_post(
                            client,
                            "log_inbound",
                            {"email": item["email"], "channel": "email", "content": item["content"]},
                        )
                        lead = inbound_res.get("lead")
                        if lead:
                            reply = await groq_client.generate_reply(
                                lead, inbound_res.get("history", []), item["content"]
                            )
                            await asyncio.to_thread(
                                _send_smtp_email, lead["email"], reply["subject"], reply["body"]
                            )
                            await _hostinger_post(
                                client,
                                "update_lead",
                                {
                                    "id": lead["id"],
                                    "status": "replied",
                                    "next_followup_at": None,
                                    "message": {
                                        "channel": "email",
                                        "direction": "outbound",
                                        "content": f"Subject: {reply['subject']}\n\n{reply['body']}",
                                    },
                                },
                            )
                            summary["replies"] += 1
                    except Exception:
                        continue
            except Exception as exc:
                logger.warning("IMAP check error: %s", exc)
                summary["errors"].append(f"imap: {exc}")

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
                        hostinger_url=_hostinger_base_url(),
                    )
                    if scraped:
                        push_res = await _hostinger_post(client, "push_leads", {"leads": scraped})
                        summary["scraped"] = push_res.get("inserted", 0)
                    else:
                        search_err = get_last_search_error()
                        if search_err:
                            summary["errors"].append(f"search: {search_err}")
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
                        try:
                            if len((lead.get("raw_scrape_text") or "")) < 100 and lead.get("website"):
                                info = await fetch_website_text(client, lead["website"])
                                lead["raw_scrape_text"] = info["raw_scrape_text"]

                            q = _qualify_lead_rules(lead)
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
                        except Exception as lead_exc:
                            logger.warning("Lead %s qualification failed: %s", lead.get("id"), lead_exc)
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
                        if not lead.get("email"):
                            continue
                        step = int(lead.get("followup_step") or 0)
                        draft = await groq_client.draft_outreach(lead, step)
                        channel = "email"
                        sent_ok = False

                        try:
                            sent_ok = await asyncio.to_thread(
                                _send_smtp_email, lead["email"], draft["subject"], draft["body"]
                            )
                        except Exception as exc:
                            logger.warning("SMTP send failed: %s", exc)

                        if sent_ok:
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


class ScrapeRequest(BaseModel):
    url: str
    instruction: str
    max_pages: int = 3


@app.post("/api/scrape")
async def api_scrape(req: ScrapeRequest) -> JSONResponse:
    """Autonomous AI web scraper using Lightpanda CDP + Playwright + Groq LLM."""
    if not req.url.strip().startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="url must start with http:// or https://")
    if not req.instruction.strip():
        raise HTTPException(status_code=400, detail="instruction is required")
    try:
        result = await autonomous_ai_scrape(
            start_url=req.url.strip(),
            instruction=req.instruction.strip(),
            max_pages=req.max_pages,
        )
        return JSONResponse(result)
    except Exception as exc:
        logger.exception("Autonomous scrape failed for %s", req.url)
        raise HTTPException(status_code=500, detail=str(exc))
