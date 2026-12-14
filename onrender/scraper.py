"""
Lightweight stateless scraper using httpx + BeautifulSoup4 (no browser/Playwright).
Designed to keep Render worker RAM well under 300 MB.
"""

from __future__ import annotations

import gc
import json
import logging
import os
import random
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

PRODUCT_KEYWORDS: tuple[str, ...] = (
    "height adjustable table",
    "height adjustable desk",
    "sit stand desk",
    "standing desk",
    "electric standing desk",
    "motorized adjustable desk",
    "manual crank adjustable table",
    "ergonomic table",
    "ergonomic desk",
    "adjustable study table",
    "adjustable laptop table",
    "height adjustable computer table",
    "height adjustable office table",
    "dual motor standing desk",
    "adjustable desk frame",
    "standing desk frame",
    "electric table lift",
    "desk legs",
)

STORE_TYPE_KEYWORDS: tuple[str, ...] = (
    "office furniture dealer",
    "office furniture showroom",
    "ergonomic furniture store",
    "ergonomic office chair and desk shop",
    "computer table dealer",
    "modular furniture showroom",
    "home office furniture store",
    "gaming furniture store",
    "study furniture shop",
    "commercial furniture supplier",
    "workstation furniture dealer",
    "furniture wholesaler",
    "furniture distributor",
)

BUYER_BULK_KEYWORDS: tuple[str, ...] = (
    "office interior contractor",
    "corporate furniture supplier",
    "co-working space furniture supplier",
    "furniture for IT offices",
    "coworking space setup vendors",
)

_PINCODE_LOCATIONS: list[tuple[str, str, str, str]] = []  # (pincode, city/district, state, area)


def load_pincode_locations() -> list[tuple[str, str, str, str]]:
    """Load india_pincodes.json once into a compact list of tuples to save RAM."""
    global _PINCODE_LOCATIONS
    if _PINCODE_LOCATIONS:
        return _PINCODE_LOCATIONS

    json_path = os.path.join(os.path.dirname(__file__), "india_pincodes.json")
    if not os.path.exists(json_path):
        logger.warning("india_pincodes.json not found; using fallback cities")
        _PINCODE_LOCATIONS = [
            ("400001", "Mumbai", "Maharashtra", "Fort"),
            ("110001", "New Delhi", "Delhi", "Connaught Place"),
            ("560001", "Bengaluru", "Karnataka", "MG Road"),
            ("411001", "Pune", "Maharashtra", "Camp"),
            ("380001", "Ahmedabad", "Gujarat", "Lal Darwaja"),
        ]
        return _PINCODE_LOCATIONS

    with open(json_path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    compact: list[tuple[str, str, str, str]] = []
    for pin, info in raw.items():
        if not isinstance(info, dict):
            continue
        district = str(info.get("district") or "").title().strip()
        state = str(info.get("state") or "").title().strip()
        areas = info.get("areas") or []
        area_name = ""
        if areas and isinstance(areas[0], dict):
            area_name = re.sub(r"\b(SO|BO|HO)\b", "", str(areas[0].get("name") or "")).strip()
        if district:
            compact.append((str(pin), district, state, area_name or district))

    del raw
    gc.collect()
    _PINCODE_LOCATIONS = compact
    logger.info("Loaded %d Indian pincode locations", len(_PINCODE_LOCATIONS))
    return _PINCODE_LOCATIONS


def generate_probabilistic_query() -> dict[str, str]:
    """Pick a random Indian pincode/city/area and combine with weighted search patterns."""
    locations = load_pincode_locations()
    pin, city, state, area = random.choice(locations)

    roll = random.random()
    if roll < 0.45:
        # Store type + city or pincode
        kw = random.choice(STORE_TYPE_KEYWORDS)
        query = random.choice([
            f"{kw} in {city}",
            f"{kw} near {pin}",
            f"{kw} {area} {city}",
        ])
    elif roll < 0.80:
        # Product keyword + city/area/pincode
        kw = random.choice(PRODUCT_KEYWORDS)
        query = random.choice([
            f"{kw} dealer in {city}",
            f"{kw} supplier {city}",
            f"{kw} near {pin}",
            f"{kw} {area}",
        ])
    else:
        # Bulk / corporate / coworking buyers
        kw = random.choice(BUYER_BULK_KEYWORDS)
        query = f"{kw} in {city}"

    return {"city": city, "state": state, "pincode": pin, "keyword": query}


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
    """Fetch homepage (and /contact or /contact-us if needed) for text, email, and phone."""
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
    email = _extract_email(html, soup)
    phone = _extract_phone(text, soup)

    # If no email on homepage, check /contact and /contact-us
    if not email:
        parsed = urlparse(url)
        base_origin = f"{parsed.scheme}://{parsed.netloc}"
        for suffix in ("/contact", "/contact-us"):
            c_url = f"{base_origin}{suffix}"
            if c_url.rstrip("/") == url.rstrip("/"):
                continue
            c_html = await _fetch_limited_html(client, c_url)
            if not c_html:
                continue
            c_soup = BeautifulSoup(c_html, "html.parser")
            email = _extract_email(c_html, c_soup)
            if not phone:
                c_text = _clean_text(c_soup.get_text(" ", strip=True))
                phone = _extract_phone(c_text, c_soup)
            if email:
                break

    return {
        "raw_scrape_text": text[:3000],
        "email": email,
        "phone": phone,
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
    Uses Bing Search (with DuckDuckGo Lite fallback) since DuckDuckGo HTML often
    blocks cloud datacenter IPs.
    """
    query = f"{keyword} {city} {state} India".strip()
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-IN,en;q=0.9",
    }

    candidates: list[tuple[str, str, str]] = []  # (url, title, snippet)

    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True, headers=headers) as client:
        # 1. Try Bing Search
        try:
            resp = await client.get(
                "https://www.bing.com/search",
                params={"q": query, "count": str(max_results)},
            )
            if resp.status_code < 400:
                soup = BeautifulSoup(resp.text, "html.parser")
                for li in soup.select("li.b_algo"):
                    a_tag = li.select_one("h2 a")
                    if not a_tag:
                        continue
                    href = a_tag.get("href", "")
                    if not href.startswith("http"):
                        continue
                    title = _clean_text(a_tag.get_text(" ", strip=True))
                    snip_el = li.select_one(".b_caption p")
                    snippet = _clean_text(snip_el.get_text(" ", strip=True)) if snip_el else ""
                    candidates.append((href, title, snippet))
        except Exception as exc:
            logger.warning("Bing search failed: %s", exc)

        # 2. Fallback to DuckDuckGo Lite if Bing returned nothing
        if not candidates:
            try:
                resp = await client.post(
                    "https://lite.duckduckgo.com/lite/",
                    data={"q": query},
                )
                if resp.status_code < 400:
                    soup = BeautifulSoup(resp.text, "html.parser")
                    for a_tag in soup.select("a.result-link"):
                        href = _decode_ddg_url(a_tag.get("href", ""))
                        if not href.startswith("http"):
                            continue
                        title = _clean_text(a_tag.get_text(" ", strip=True))
                        candidates.append((href, title, ""))
            except Exception as exc:
                logger.warning("DDG Lite search failed: %s", exc)

        leads: list[dict[str, Any]] = []
        seen_urls: set[str] = set()

        for target_url, title, snippet in candidates:
            if len(leads) >= max_results:
                break
            if target_url in seen_urls:
                continue
            seen_urls.add(target_url)

            page_info = await fetch_website_text(client, target_url)
            # Only keep leads that have at least an email or phone number
            if not page_info["email"] and not page_info["phone"]:
                continue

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
