"""
Lightweight stateless scraper using httpx + BeautifulSoup4 (no browser/Playwright).
Designed to keep Render worker RAM well under 300 MB.
"""

from __future__ import annotations

import asyncio
import gc
import html as html_lib
import json
import logging
import os
import random
import re
from typing import Any
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from playwright.async_api import async_playwright

import groq_client

logger = logging.getLogger("onrender_scraper")

LIGHTPANDA_CDP_URL = os.getenv("LIGHTPANDA_CDP_URL", "http://127.0.0.1:9222")
_browser_lock = asyncio.Semaphore(1)

MAX_HTML_BYTES = 512 * 1024
EMAIL_REGEX = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,24}")
PHONE_REGEX = re.compile(
    r"(?<!\d)(?:\+?91[\s\-]?|0)?([6-9]\d{9}|[6-9]\d{4}[\s\-]\d{5}|[6-9]\d{2}[\s\-]\d{3}[\s\-]\d{4}|[6-9]\d{3}[\s\-]\d{6})(?!\d)"
)
IGNORED_EMAILS = (
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js", ".woff",
    "sentry", "wixpress", "example.com", "domain.com", "yourdomain",
    "w3.org", "schema.org", "noreply", "no-reply",
)
SKIP_DOMAINS = (
    "bing.com", "microsoft.com", "duckduckgo.com", "google.com",
    "justdial.com", "sulekha.com", "dir.indiamart.com", "tradeindia.com",
    "dnb.com", "poidata.io", "wheree.com", "indiaonline.in", "idbf.in",
    "facebook.com", "instagram.com", "linkedin.com", "youtube.com",
    "twitter.com", "x.com", "pinterest.com", "wikipedia.org",
    "play.google.com", "apps.apple.com", "quora.com", "reddit.com",
    "nih.gov", "nps.gov", "nhs.net", "state.gov",
)
SKIP_TLDS = (".gov", ".gov.uk", ".gov.in", ".nic.in", ".edu", ".ac.uk", ".ac.in", ".mil")
RELEVANCE_TERMS = (
    "furniture", "table", "desk", "chair", "ergonomic", "modular",
    "workstation", "interior", "showroom", "seating", "sofa",
    "almirah", "cabinet", "furnishing", "coworking", "co-working",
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
_LAST_SEARCH_ERROR: str = ""

MAJOR_CITIES: tuple[tuple[str, str, str], ...] = (
    ("400001", "Mumbai", "Maharashtra"),
    ("110001", "New Delhi", "Delhi"),
    ("560001", "Bengaluru", "Karnataka"),
    ("500001", "Hyderabad", "Telangana"),
    ("600001", "Chennai", "Tamil Nadu"),
    ("411001", "Pune", "Maharashtra"),
    ("380001", "Ahmedabad", "Gujarat"),
    ("700001", "Kolkata", "West Bengal"),
    ("395001", "Surat", "Gujarat"),
    ("302001", "Jaipur", "Rajasthan"),
    ("226001", "Lucknow", "Uttar Pradesh"),
    ("452001", "Indore", "Madhya Pradesh"),
    ("160001", "Chandigarh", "Chandigarh"),
    ("440001", "Nagpur", "Maharashtra"),
    ("682001", "Kochi", "Kerala"),
    ("641001", "Coimbatore", "Tamil Nadu"),
    ("390001", "Vadodara", "Gujarat"),
    ("201301", "Noida", "Uttar Pradesh"),
    ("122001", "Gurugram", "Haryana"),
    ("141001", "Ludhiana", "Punjab"),
    ("530001", "Visakhapatnam", "Andhra Pradesh"),
    ("800001", "Patna", "Bihar"),
    ("462001", "Bhopal", "Madhya Pradesh"),
    ("751001", "Bhubaneswar", "Odisha"),
    ("360001", "Rajkot", "Gujarat"),
    ("422001", "Nashik", "Maharashtra"),
    ("208001", "Kanpur", "Uttar Pradesh"),
    ("695001", "Thiruvananthapuram", "Kerala"),
    ("625001", "Madurai", "Tamil Nadu"),
    ("520001", "Vijayawada", "Andhra Pradesh"),
)


def get_last_search_error() -> str:
    return _LAST_SEARCH_ERROR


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
    """Pick an Indian city/pincode and combine with weighted B2B furniture search patterns."""
    if random.random() < 0.65:
        pin, city, state = random.choice(MAJOR_CITIES)
        area = city
    else:
        locations = load_pincode_locations()
        pin, city, state, area = random.choice(locations)

    roll = random.random()
    if roll < 0.60:
        kw = random.choice(STORE_TYPE_KEYWORDS)
        query = f"{kw} in {city}" if area == city or random.random() < 0.8 else f"{kw} in {area} {city}"
    elif roll < 0.85:
        kw = random.choice(PRODUCT_KEYWORDS)
        query = f"{kw} dealer in {city}"
    else:
        kw = random.choice(BUYER_BULK_KEYWORDS)
        query = f"{kw} in {city}"

    return {"city": city, "state": state, "pincode": pin, "keyword": query}


def _clean_text(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _decode_cf_email(encoded: str) -> str:
    try:
        key = int(encoded[:2], 16)
        return "".join(
            chr(int(encoded[i : i + 2], 16) ^ key)
            for i in range(2, len(encoded), 2)
        )
    except Exception:
        return ""


def _extract_email(html: str, soup: BeautifulSoup) -> str:
    candidates: list[str] = []
    for a_tag in soup.find_all("a", href=True):
        href = str(a_tag.get("href") or "").strip()
        if href.lower().startswith("mailto:"):
            addr = unquote(href[7:]).split("?")[0].strip()
            if addr:
                candidates.append(addr)

    for cf_el in soup.select("[data-cfemail]"):
        decoded = _decode_cf_email(str(cf_el.get("data-cfemail") or ""))
        if decoded:
            candidates.append(decoded)

    visible_text = soup.get_text(" ", strip=True)
    candidates.extend(EMAIL_REGEX.findall(visible_text))
    candidates.extend(EMAIL_REGEX.findall(html_lib.unescape(html)))

    for raw in candidates:
        email = raw.strip().strip(".,;:()[]<>\"'").lower()
        if not email or len(email) > 100:
            continue
        if not EMAIL_REGEX.fullmatch(email):
            continue
        if any(bad in email for bad in IGNORED_EMAILS):
            continue
        return email
    return ""


def _normalize_indian_phone(raw: str) -> str:
    digits = re.sub(r"\D+", "", raw or "")
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10 and digits[0] in "6789":
        return f"+91{digits}"
    return ""


def _extract_phone(text: str, soup: BeautifulSoup) -> str:
    for a_tag in soup.find_all("a", href=True):
        href = str(a_tag.get("href") or "").strip()
        if href.lower().startswith("tel:"):
            raw_num = unquote(href[4:]).strip()
            norm = _normalize_indian_phone(raw_num)
            if norm:
                return norm
            digits = re.sub(r"\D+", "", raw_num)
            if 10 <= len(digits) <= 13:
                return raw_num

    match = PHONE_REGEX.search(text)
    if match:
        norm = _normalize_indian_phone(match.group(1))
        if norm:
            return norm
    return ""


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
    """Fetch homepage (and contact pages if needed) for text, email, and phone."""
    if not url:
        return {"raw_scrape_text": "", "email": "", "phone": ""}
    if not url.startswith(("http://", "https://")):
        url = f"https://{url}"

    html = await _fetch_limited_html(client, url)
    if not html:
        return {"raw_scrape_text": "", "email": "", "phone": ""}

    soup = BeautifulSoup(html, "html.parser")
    # Collect same-origin contact page links before decomposing elements
    parsed = urlparse(url)
    base_origin = f"{parsed.scheme}://{parsed.netloc}"
    contact_urls: list[str] = []
    for a_tag in soup.find_all("a", href=True):
        href = str(a_tag.get("href") or "").strip()
        link_text = _clean_text(a_tag.get_text(" ", strip=True)).lower()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        if "contact" in href.lower() or "contact" in link_text:
            abs_url = urljoin(url, href)
            if urlparse(abs_url).netloc == parsed.netloc and abs_url not in contact_urls:
                contact_urls.append(abs_url)

    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = _clean_text(soup.get_text(" ", strip=True))
    email = _extract_email(html, soup)
    phone = _extract_phone(text, soup)

    # If email or phone is still missing, check discovered contact links + common paths
    if not email or not phone:
        for suffix in ("/contact", "/contact-us", "/contact.html", "/contact.php"):
            candidate = f"{base_origin}{suffix}"
            if candidate not in contact_urls:
                contact_urls.append(candidate)

        fetched_subpages = 0
        for c_url in contact_urls:
            if fetched_subpages >= 3 or (email and phone):
                break
            if c_url.rstrip("/") == url.rstrip("/"):
                continue
            fetched_subpages += 1
            c_html = await _fetch_limited_html(client, c_url)
            if not c_html:
                continue
            c_soup = BeautifulSoup(c_html, "html.parser")
            for tag in c_soup(["script", "style", "noscript"]):
                tag.decompose()
            c_text = _clean_text(c_soup.get_text(" ", strip=True))
            if not email:
                email = _extract_email(c_html, c_soup)
            if not phone:
                phone = _extract_phone(c_text, c_soup)
            if len(text) < 400 and c_text:
                text = f"{text} {c_text}".strip()

    return {
        "raw_scrape_text": text[:3000],
        "email": email,
        "phone": phone,
    }


def _decode_ddg_url(href: str) -> str:
    if href.startswith("//"):
        href = f"https:{href}"
    if "uddg=" in href:
        parsed = urlparse(href)
        qs = parse_qs(parsed.query)
        if "uddg" in qs and qs["uddg"]:
            return unquote(qs["uddg"][0])
    return href


def _is_skipped_url(url: str) -> bool:
    lower = url.lower()
    if lower.endswith((".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp", ".ico", ".css", ".js", ".woff", ".woff2", ".pdf")):
        return True
    netloc = urlparse(url).netloc.lower()
    if not netloc:
        return True
    if any(netloc.endswith(tld) for tld in SKIP_TLDS):
        return True
    if any(bad in netloc for bad in ("brave.", "imimg.com", "gstatic.com", "googleusercontent.com", "w3.org", "schema.org", "hackerone.com")):
        return True
    return any(netloc == dom or netloc.endswith(f".{dom}") for dom in SKIP_DOMAINS)


def _is_relevant_lead(title: str, snippet: str, raw_text: str, url: str) -> bool:
    blob = f"{title} {snippet} {raw_text} {url}".lower()
    return any(term in blob for term in RELEVANCE_TERMS)


def _parse_brave_html(html_text: str) -> list[tuple[str, str, str]]:
    found: list[tuple[str, str, str]] = []
    seen: set[str] = set()

    for m in re.finditer(r'title:"((?:[^"\\]|\\.)*)",url:"(https?://[^"]+)"', html_text):
        title = _clean_text(m.group(1).replace('\\"', '"'))
        href = m.group(2).strip()
        if href in seen or _is_skipped_url(href):
            continue
        seen.add(href)
        found.append((href, title, ""))

    for m in re.finditer(r'(?:provider_)?url:"(https?://[^"]+)"', html_text):
        href = m.group(1).strip()
        if href in seen or _is_skipped_url(href):
            continue
        seen.add(href)
        found.append((href, urlparse(href).netloc, ""))

    if not found:
        soup = BeautifulSoup(html_text, "html.parser")
        for a_tag in soup.find_all("a", href=True):
            href = str(a_tag.get("href") or "").strip()
            if not href.startswith(("http://", "https://")) or href in seen or _is_skipped_url(href):
                continue
            seen.add(href)
            found.append((href, _clean_text(a_tag.get_text(" ", strip=True)), ""))

    return found


def _parse_ddg_lite_html(html_text: str) -> list[tuple[str, str, str]]:
    found: list[tuple[str, str, str]] = []
    soup = BeautifulSoup(html_text, "html.parser")
    snippets = [
        _clean_text(td.get_text(" ", strip=True))
        for td in soup.select("td.result-snippet")
    ]
    for idx, a_tag in enumerate(soup.select("a.result-link")):
        href = _decode_ddg_url(str(a_tag.get("href") or ""))
        if not href.startswith("http") or _is_skipped_url(href):
            continue
        title = _clean_text(a_tag.get_text(" ", strip=True))
        snippet = snippets[idx] if idx < len(snippets) else ""
        found.append((href, title, snippet))
    return found


def _parse_ddg_html(html_text: str) -> list[tuple[str, str, str]]:
    found: list[tuple[str, str, str]] = []
    soup = BeautifulSoup(html_text, "html.parser")
    for res in soup.select("div.result"):
        a_tag = res.select_one("a.result__a")
        if not a_tag:
            continue
        href = _decode_ddg_url(str(a_tag.get("href") or ""))
        if not href.startswith("http") or _is_skipped_url(href):
            continue
        title = _clean_text(a_tag.get_text(" ", strip=True))
        snip_el = res.select_one(".result__snippet")
        snippet = _clean_text(snip_el.get_text(" ", strip=True)) if snip_el else ""
        found.append((href, title, snippet))
    return found


async def _search_brave(
    client: httpx.AsyncClient,
    query: str,
    notes: list[str],
) -> list[tuple[str, str, str]]:
    try:
        resp = await client.get(
            "https://search.brave.com/search",
            params={"q": query},
            headers={"Accept": "text/html,application/xhtml+xml"},
        )
        if resp.status_code != 200:
            notes.append(f"brave: HTTP {resp.status_code}")
            return []
        found = _parse_brave_html(resp.text)
        if not found:
            notes.append("brave: 0 results" + (" (challenge)" if "captcha" in resp.text.lower() else ""))
        return found
    except Exception as exc:
        logger.warning("Brave search failed: %s", exc)
        notes.append(f"brave: {exc}")
        return []


async def _search_ddg_lite(
    client: httpx.AsyncClient,
    query: str,
    notes: list[str],
) -> list[tuple[str, str, str]]:
    try:
        resp = await client.post(
            "https://lite.duckduckgo.com/lite/",
            data={"q": query, "kl": "in-en"},
        )
        if resp.status_code != 200:
            notes.append(f"ddg_lite: HTTP {resp.status_code}")
            return []
        found = _parse_ddg_lite_html(resp.text)
        if not found:
            notes.append("ddg_lite: 0 results")
        return found
    except Exception as exc:
        logger.warning("DDG Lite search failed: %s", exc)
        notes.append(f"ddg_lite: {exc}")
        return []


async def _search_ddg_html(
    client: httpx.AsyncClient,
    query: str,
    notes: list[str],
) -> list[tuple[str, str, str]]:
    try:
        resp = await client.post(
            "https://html.duckduckgo.com/html/",
            data={"q": query, "kl": "in-en"},
        )
        if resp.status_code != 200:
            notes.append(f"ddg_html: HTTP {resp.status_code}")
            return []
        found = _parse_ddg_html(resp.text)
        if not found:
            notes.append("ddg_html: 0 results")
        return found
    except Exception as exc:
        logger.warning("DDG HTML search failed: %s", exc)
        notes.append(f"ddg_html: {exc}")
        return []


async def _search_via_hostinger(
    client: httpx.AsyncClient,
    hostinger_url: str,
    query: str,
    notes: list[str],
) -> list[tuple[str, str, str]]:
    if not hostinger_url:
        return []
    try:
        resp = await client.get(
            hostinger_url,
            params={"action": "search_web", "q": query},
            timeout=15.0,
        )
        if resp.status_code != 200:
            notes.append(f"hostinger_relay: HTTP {resp.status_code}")
            return []
        data = resp.json()
        html_text = str(data.get("html") or "")
        engine = str(data.get("engine") or "")
        if not data.get("ok") or not html_text:
            notes.append(f"hostinger_relay({engine}): HTTP {data.get('status')}")
            return []
        if engine == "ddg_lite":
            return _parse_ddg_lite_html(html_text)
        return _parse_brave_html(html_text)
    except Exception as exc:
        logger.warning("Hostinger search relay failed: %s", exc)
        notes.append(f"hostinger_relay: {exc}")
        return []


async def scrape_target_leads(
    city: str,
    state: str,
    keyword: str,
    max_results: int = 100,
    hostinger_url: str = "",
) -> list[dict[str, Any]]:
    """
    Lightweight search + page extraction for up to max_results Indian B2B leads.
    Tries Brave Search -> DuckDuckGo Lite -> DuckDuckGo HTML -> Hostinger relay,
    with strict furniture/B2B relevance filtering.
    """
    global _LAST_SEARCH_ERROR
    _LAST_SEARCH_ERROR = ""

    parts = [keyword]
    if city and city.lower() not in keyword.lower():
        parts.append(city)
    if state and state.lower() not in keyword.lower():
        parts.append(state)
    parts.append("India")
    query = " ".join(parts).strip()

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-IN,en;q=0.9",
    }

    candidates: list[tuple[str, str, str]] = []  # (url, title, snippet)
    seen_cand: set[str] = set()
    notes: list[str] = []

    def _add_candidates(items: list[tuple[str, str, str]]) -> None:
        for item in items:
            if item[0] not in seen_cand:
                seen_cand.add(item[0])
                candidates.append(item)

    async with httpx.AsyncClient(timeout=10.0, follow_redirects=True, headers=headers) as client:
        # 1. Primary: Brave Search
        _add_candidates(await _search_brave(client, query, notes))

        # 2. Fallback: DDG Lite (direct)
        if len(candidates) < max_results:
            _add_candidates(await _search_ddg_lite(client, query, notes))

        # 3. Broaden to city furniture dealers on DDG HTML if still under max_results
        if len(candidates) < max_results and city:
            broad_query = f"office furniture dealer {city} {state} India".strip()
            _add_candidates(await _search_ddg_html(client, broad_query, notes))

        # 4. Last-resort relay via Hostinger IP if still short
        if len(candidates) < 20 and hostinger_url:
            relay_query = f"office furniture dealer {city} India".strip() if city else query
            _add_candidates(await _search_via_hostinger(client, hostinger_url, relay_query, notes))

        if not candidates and notes:
            _LAST_SEARCH_ERROR = "; ".join(notes)
            logger.warning("Search yielded 0 candidates for %r (%s)", query, _LAST_SEARCH_ERROR)

        # Fetch all candidate pages concurrently (10 at a time) for speed
        sem = asyncio.Semaphore(10)

        async def _process_candidate(target_url: str, title: str, snippet: str) -> dict[str, Any] | None:
            async with sem:
                page_info = await fetch_website_text(client, target_url)
                if not page_info["email"] and not page_info["phone"]:
                    return None
                raw_text = page_info["raw_scrape_text"] or snippet
                if not _is_relevant_lead(title, snippet, raw_text, target_url):
                    return None
                return {
                    "company_name": title[:120] or urlparse(target_url).netloc,
                    "contact_name": "",
                    "phone": page_info["phone"],
                    "email": page_info["email"],
                    "website": target_url,
                    "city": city,
                    "state": state,
                    "raw_scrape_text": raw_text[:3000],
                }

        results = await asyncio.gather(
            *[_process_candidate(u, t, s) for u, t, s in candidates[:max_results]],
            return_exceptions=True,
        )
        leads = [r for r in results if isinstance(r, dict)]

    return leads


def _clean_html_for_llm(html: str, base_url: str, max_chars: int = 12000) -> str:
    """
    Strip scripts, styles, SVGs, iframes, and layout noise, preserving
    links as `[LINK: resolved_url]` markers and capping payload size.
    """
    soup = BeautifulSoup(html[:MAX_HTML_BYTES], "html.parser")
    for tag in soup(["script", "style", "svg", "noscript", "iframe", "header", "footer", "nav"]):
        tag.decompose()

    for a_tag in soup.find_all("a", href=True):
        href = a_tag["href"].strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        abs_url = urljoin(base_url, href)
        link_text = a_tag.get_text(" ", strip=True)
        a_tag.replace_with(f"{link_text} [LINK: {abs_url}]" if link_text else f"[LINK: {abs_url}]")

    text = re.sub(r"\s+", " ", soup.get_text(separator=" ", strip=True)).strip()
    if len(text) > max_chars:
        text = text[:max_chars] + " ... [TRUNCATED]"
    return text


async def fetch_page_with_lightpanda(url: str, timeout_ms: int = 25000) -> str:
    """
    Connect to Lightpanda over CDP under a strict single-browser semaphore
    (< 400 MB RAM) and return rendered HTML. Always closes page, context, and browser.
    """
    async with _browser_lock:
        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(LIGHTPANDA_CDP_URL)
            context = None
            page = None
            try:
                context = await browser.new_context(
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                    )
                )
                page = await context.new_page()
                await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                return await page.content()
            finally:
                if page is not None:
                    try:
                        await page.close()
                    except Exception:
                        pass
                if context is not None:
                    try:
                        await context.close()
                    except Exception:
                        pass
                try:
                    await browser.close()
                except Exception:
                    pass
                gc.collect()


async def autonomous_ai_scrape(
    start_url: str,
    instruction: str,
    max_pages: int = 3,
) -> dict[str, Any]:
    """
    Autonomous AI web scraper: navigates start_url via Lightpanda CDP,
    cleans HTML, extracts structured JSON via Groq LLM, and follows
    LLM-identified next_page_url up to max_pages.
    """
    max_pages = max(1, min(int(max_pages), 10))
    current_url: str | None = start_url
    visited: set[str] = set()
    visited_order: list[str] = []
    all_items: list[Any] = []

    while current_url and len(visited_order) < max_pages:
        if current_url in visited:
            break
        visited.add(current_url)
        visited_order.append(current_url)

        html = await fetch_page_with_lightpanda(current_url)
        cleaned = _clean_html_for_llm(html, current_url)
        extracted = await groq_client.extract_structured_data(
            cleaned_text=cleaned,
            instruction=instruction,
            current_url=current_url,
        )
        all_items.extend(extracted.get("items", []))

        next_url = extracted.get("next_page_url")
        current_url = urljoin(current_url, next_url) if next_url else None

    return {
        "ok": True,
        "start_url": start_url,
        "pages_scraped": len(visited_order),
        "total_items": len(all_items),
        "visited_urls": visited_order,
        "data": all_items,
    }
