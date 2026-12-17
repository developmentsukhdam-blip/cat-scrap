"""
Groq Free API Client with rate-limit protection (2.5s spacing, 1,200-word cap,
and exponential backoff on HTTP 429).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any

import httpx

logger = logging.getLogger("groq_client")

GROQ_ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_MODEL = "llama-3.3-70b-versatile"
MAX_WORDS = 1200
MIN_CALL_INTERVAL = 2.5

_last_call_ts = 0.0
_rate_lock = asyncio.Lock()
_cached_model: str | None = None


def _truncate_words(text: str, max_words: int = MAX_WORDS) -> str:
    words = (text or "").split()
    if len(words) <= max_words:
        return text or ""
    return " ".join(words[:max_words])


def _company_profile() -> str:
    return os.getenv(
        "COMPANY_PROFILE",
        "Allways Creative — Indian manufacturer of Heavy-Duty Scissor-Lift Height Adjustable Tables "
        "(₹1,599/unit + 18% GST, MOQ 5 pcs, pan-India dispatch) supplying furniture retail stores, "
        "showrooms, and dealers. Product & quote page: https://fonestand.com/hostinger/products/height-adjustable-table.php",
    ).strip()


async def _discover_groq_model(client: httpx.AsyncClient, headers: dict[str, str]) -> str | None:
    """Query Groq /v1/models to pick an active chat model for this API key."""
    global _cached_model
    try:
        resp = await client.get("https://api.groq.com/openai/v1/models", headers=headers, timeout=10.0)
        if resp.status_code == 200:
            models = [m.get("id", "") for m in resp.json().get("data", []) if m.get("id")]
            # Only pick standard text chat models (llama, qwen, mixtral, gemma, deepseek)
            preferred_prefixes = ("llama", "meta-llama", "qwen", "mixtral", "gemma", "deepseek", "openai/")
            chat_models = [
                m for m in models
                if m.lower().startswith(preferred_prefixes)
                and not any(skip in m.lower() for skip in ("whisper", "guard", "tts", "embed", "orpheus", "canopylabs"))
            ]
            if chat_models:
                # Prefer 70b or 8b/instant llama models first
                chat_models.sort(key=lambda m: (0 if "llama" in m.lower() else 1, m))
                _cached_model = chat_models[0]
                return _cached_model
    except Exception:
        pass
    return None


async def _chat_json(system_prompt: str, user_prompt: str) -> dict[str, Any]:
    """Call Groq Chat Completions with 2.5s rate spacing and 429 exponential backoff."""
    global _last_call_ts, _cached_model

    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not configured")

    model = _cached_model or os.getenv("GROQ_MODEL", DEFAULT_MODEL).strip().strip('"').strip("'") or DEFAULT_MODEL

    async with _rate_lock:
        now = asyncio.get_event_loop().time()
        elapsed = now - _last_call_ts
        if elapsed < MIN_CALL_INTERVAL:
            await asyncio.sleep(MIN_CALL_INTERVAL - elapsed)

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model,
            "temperature": 0.3,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": _truncate_words(user_prompt)},
            ],
        }

        async with httpx.AsyncClient(timeout=20.0) as client:
            for attempt in range(1, 5):
                resp = await client.post(GROQ_ENDPOINT, headers=headers, json=payload)
                _last_call_ts = asyncio.get_event_loop().time()

                if resp.status_code == 429:
                    wait_s = 2 ** attempt
                    logger.warning("Groq 429 rate limit; backing off %ss", wait_s)
                    await asyncio.sleep(wait_s)
                    continue

                if resp.status_code == 404:
                    discovered = await _discover_groq_model(client, headers)
                    if discovered and discovered != payload["model"]:
                        logger.warning("Groq 404 for %s; switching to %s", payload["model"], discovered)
                        payload["model"] = discovered
                        continue

                if resp.status_code >= 400:
                    raise RuntimeError(f"Groq HTTP {resp.status_code}: {resp.text[:200]}")

                content = resp.json()["choices"][0]["message"]["content"].strip()
                if content.startswith("```"):
                    content = content.strip("`")
                    if content.startswith("json"):
                        content = content[4:].lstrip()
                return json.loads(content)

        raise RuntimeError("Groq API rate-limited after retries")


async def qualify_and_hook(lead_data: dict[str, Any]) -> dict[str, Any]:
    """
    Score buyer fit (1-10), classify buyer_type, and write a 1-sentence
    personalized opening hook referencing their Indian city and niche.
    """
    system = (
        f"You are a B2B sales qualification analyst for an Indian manufacturer: {_company_profile()} "
        "Return strict JSON with keys: "
        '"ai_score" (integer 1-10), '
        '"buyer_type" (one of "dealer", "oem", "retailer", "irrelevant"), '
        '"custom_hook" (1 concise sentence referencing their Indian city and business niche).'
    )
    user = (
        f"Company: {lead_data.get('company_name')}\n"
        f"City/State: {lead_data.get('city')}, {lead_data.get('state')}\n"
        f"Website: {lead_data.get('website')}\n"
        f"Scraped Info: {lead_data.get('raw_scrape_text', '')}"
    )
    res = await _chat_json(system, user)
    try:
        raw_score = int(round(float(res.get("ai_score") or 1)))
    except (TypeError, ValueError):
        raw_score = 1
    score = max(1, min(10, raw_score))
    btype = str(res.get("buyer_type", "irrelevant")).lower()
    if btype not in ("dealer", "oem", "retailer", "irrelevant"):
        btype = "irrelevant"
    return {
        "ai_score": score,
        "buyer_type": btype,
        "custom_hook": str(res.get("custom_hook", "")).strip(),
    }


async def draft_outreach(lead_data: dict[str, Any], step: int) -> dict[str, str]:
    """
    Write a concise, non-spammy B2B pitch highlighting factory-direct pricing,
    MOQ, GST billing, and pan-India dispatch.
    """
    system = (
        f"You are an outbound B2B sales rep for an Indian manufacturer: {_company_profile()} "
        "Write a concise, non-spammy B2B message (under 110 words) highlighting factory-direct pricing, "
        "flexible MOQ, proper GST billing, and pan-India dispatch. "
        'Return strict JSON with keys: "subject" and "body".'
    )
    user = (
        f"Follow-up Step: {step} (0 = initial outreach, 1-2 = polite follow-up)\n"
        f"Company: {lead_data.get('company_name')}\n"
        f"City: {lead_data.get('city')}\n"
        f"Buyer Type: {lead_data.get('buyer_type')}\n"
        f"Opening Hook: {lead_data.get('custom_hook')}"
    )
    res = await _chat_json(system, user)
    return {
        "subject": str(res.get("subject", f"Factory-direct supply for {lead_data.get('company_name')}")).strip(),
        "body": str(res.get("body", "")).strip(),
    }


async def generate_reply(
    lead_data: dict[str, Any],
    chat_history: list[dict[str, Any]],
    incoming_msg: str,
) -> dict[str, str]:
    """
    Answer buyer questions about pricing, MOQ, samples, or specifications,
    and ask for their GST/WhatsApp/call availability to close.
    """
    history_text = "\n".join(
        f"[{m.get('direction', '').upper()}] {m.get('content', '')}"
        for m in chat_history[-6:]
    )
    system = (
        f"You are a helpful B2B sales manager for an Indian manufacturer: {_company_profile()} "
        "Answer the buyer's questions about pricing, MOQ, samples, or specifications concisely, "
        "and ask for their GST number, WhatsApp number, or call availability to share the catalog/quote. "
        'Return strict JSON with keys: "subject" and "body".'
    )
    user = (
        f"Company: {lead_data.get('company_name')} ({lead_data.get('city')})\n"
        f"Recent History:\n{history_text}\n\n"
        f"Latest Buyer Message:\n{incoming_msg}"
    )
    res = await _chat_json(system, user)
    return {
        "subject": str(res.get("subject", f"Re: {lead_data.get('company_name')} inquiry")).strip(),
        "body": str(res.get("body", "")).strip(),
    }


async def extract_structured_data(
    cleaned_text: str,
    instruction: str,
    current_url: str,
) -> dict[str, Any]:
    """
    Autonomous AI web extraction: given cleaned page text with [LINK: href] markers
    and a plain-English instruction, return strict JSON with 'items' (list of dicts)
    and 'next_page_url' (string or null).
    """
    system = (
        "You are an autonomous web data extraction engine. "
        "Extract structured data from the provided webpage text according to the user's instruction. "
        "Links are annotated inline as [LINK: url]. "
        "Return strict JSON with exactly two keys:\n"
        '1. "items": a JSON array of objects matching the requested fields (empty array [] if none found).\n'
        '2. "next_page_url": the URL string (from a [LINK: ...] marker) for the "Next" / pagination page if present, or null if there is no next page.'
    )
    user = (
        f"Current URL: {current_url}\n"
        f"Extraction Instruction: {instruction}\n\n"
        f"Webpage Content:\n{cleaned_text}"
    )
    res = await _chat_json(system, user)
    items = res.get("items")
    if not isinstance(items, list):
        items = []
    next_url = res.get("next_page_url")
    if not isinstance(next_url, str) or not next_url.strip() or next_url.strip().lower() == "null":
        next_url = None
    else:
        next_url = next_url.strip()
    return {
        "items": items,
        "next_page_url": next_url,
    }
