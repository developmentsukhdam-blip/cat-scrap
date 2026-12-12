"""
Lightweight stateless scraper using httpx + BeautifulSoup4 (no browser/Playwright).
Designed to keep Render worker RAM well under 300 MB.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from bs4 import BeautifulSoup

logger = logging.getLogger("onrender_scraper")

MAX_HTML_BYTES = 512 * 1024
EMAIL_REGEX = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,24}")
PHONE_REGEX = re.compile(r"(?:\+91[\-\s]?)?[6-9][0-9]{9}\b")
IGNORED_EMAILS = (
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js",
    "sentry", "wixpress", "example.com", "domain.com", "w3.org", "schema.org",
)


def _clean_text(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _extract_email(html: str, soup: BeautifulSoup) -> str:
    candidates: list[str] = []
    for a_tag in soup.select("a[href^='mailto:']"):
        addr = a_tag.get("href", "").replace("mailto:", "").split("?")[0].strip()
        if addr:
            candidates.append(addr)
    candidates.extend(EMAIL_REGEX.findall(html))

    for raw in candidates:
        email = raw.strip().strip(".,;:()[]<>\"'").lower()
        if not email or len(email) > 100:
            continue
        if any(bad in email for bad in IGNORED_EMAILS):
            continue
        return email
    return ""


def _extract_phone(text: str, soup: BeautifulSoup) -> str:
    for a_tag in soup.select("a[href^='tel:']"):
        num = a_tag.get("href", "").replace("tel:", "").strip()
        if num:
            return num
    match = PHONE_REGEX.search(text)
    return match.group(0) if match else ""


async def _fetch_limited_html(client: httpx.AsyncClient, url: str) -> str:
    try:
        async with client.stream("GET", url) as resp:
            if resp.status_code >= 400:
                return ""
            ctype = resp.headers.get("content-type", "").lower()
            if ctype and "html" not in ctype and "text" not in ctype:
                return ""
            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.aiter_bytes(chunk_size=16384):
                chunks.append(chunk)
                total += len(chunk)
                if total >= MAX_HTML_BYTES:
                    break
            return b"".join(chunks).decode("utf-8", errors="ignore")
    except Exception:
        return ""


async def fetch_website_text(client: httpx.AsyncClient, url: str) -> dict[str, str]:
    """Fetch homepage text, email, and phone for a lead's website."""
    if not url:
        return {"raw_scrape_text": "", "email": "", "phone": ""}
    if not url.startswith(("http://", "https://")):
        url = f"https://{url}"

    html = await _fetch_limited_html(client, url)
    if not html:
        return {"raw_scrape_text": "", "email": "", "phone": ""}

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = _clean_text(soup.get_text(" ", strip=True))
    return {
        "raw_scrape_text": text[:3000],
        "email": _extract_email(html, soup),
        "phone": _extract_phone(text, soup),
    }


def _decode_ddg_url(href: str) -> str:
    if "uddg=" in href:
        parsed = urlparse(href)
        qs = parse_qs(parsed.query)
        if "uddg" in qs and qs["uddg"]:
            return unquote(qs["uddg"][0])
    return href


async def scrape_target_leads(
    city: str,
    state: str,
    keyword: str,
    max_results: int = 10,
) -> list[dict[str, Any]]:
    """
    Lightweight search + page extraction for up to max_results Indian B2B leads.
    """
    query = f"{keyword} {city} {state} India".strip()
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )
    }

    leads: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True, headers=headers) as client:
        try:
            resp = await client.post(
                "https://html.duckduckgo.com/html/",
                data={"q": query},
            )
            if resp.status_code >= 400:
                return []
        except Exception as exc:
            logger.warning("Search request failed: %s", exc)
            return []

        soup = BeautifulSoup(resp.text, "html.parser")
        seen_urls: set[str] = set()

        for result in soup.select(".result"):
            if len(leads) >= max_results:
                break
            link = result.select_one("a.result__a")
            if not link:
                continue
            raw_href = link.get("href", "")
            target_url = _decode_ddg_url(raw_href)
            if not target_url.startswith("http") or target_url in seen_urls:
                continue
            seen_urls.add(target_url)

            title = _clean_text(link.get_text(" ", strip=True))
            snippet_el = result.select_one(".result__snippet")
            snippet = _clean_text(snippet_el.get_text(" ", strip=True)) if snippet_el else ""

            page_info = await fetch_website_text(client, target_url)
            raw_text = page_info["raw_scrape_text"] or snippet

            leads.append(
                {
                    "company_name": title[:120] or urlparse(target_url).netloc,
                    "contact_name": "",
                    "phone": page_info["phone"],
                    "email": page_info["email"],
                    "website": target_url,
                    "city": city,
                    "state": state,
                    "raw_scrape_text": raw_text[:3000],
                }
            )

    return leads
