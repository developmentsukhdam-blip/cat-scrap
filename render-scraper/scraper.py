"""
Memory-optimized Google Maps B2B Lead Scraper & Hostinger HTTP Pusher.

Designed for Render's 512MB RAM free tier (target peak RSS < 380MB):
1. Zero local database persistence: keeps only a lightweight set() of seen place_ids
   and streams every scraped lead directly to Hostinger via HTTP POST.
2. Chromium launches with strict low-memory flags (--single-process, --no-zygote,
   --renderer-process-limit=1, --js-flags=--max-old-space-size=192, etc.).
3. All image, media, font, and stylesheet requests are aborted via page.route().
4. Processes one (city, query) pair sequentially; closes and restarts the browser
   context every 25 scraped businesses, followed by gc.collect().
5. Email enrichment uses httpx + regex/BeautifulSoup (no browser), capped at 512KB.
"""

from __future__ import annotations

import asyncio
import gc
import hashlib
import logging
import os
import random
import re
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote_plus, urljoin, urlparse

import httpx
import psutil
from bs4 import BeautifulSoup
from playwright.async_api import Browser, BrowserContext, Page, Playwright, Route, async_playwright

logger = logging.getLogger("render_scraper")

DEFAULT_QUERIES: list[str] = [
    "physiotherapy equipment distributor",
    "rehabilitation equipment wholesaler",
    "medical surgical equipment dealer",
    "orthopedic rehabilitation supplier",
]

DEFAULT_CITIES: list[str] = [
    "Mumbai",
    "Pune",
    "Ahmedabad",
    "Delhi",
    "Bengaluru",
    "Chennai",
    "Hyderabad",
    "Kolkata",
    "Jaipur",
    "Surat",
]

LOW_MEMORY_CHROMIUM_ARGS: list[str] = [
    "--no-sandbox",
    "--disable-setuid-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--no-zygote",
    "--single-process",
    "--disable-extensions",
    "--disable-background-networking",
    "--renderer-process-limit=1",
    "--js-flags=--max-old-space-size=192",
    "--disable-software-rasterizer",
    "--mute-audio",
]

BLOCKED_RESOURCE_TYPES: set[str] = {"image", "media", "font", "stylesheet"}
CONTEXT_RESTART_INTERVAL = 25
MAX_HTML_BYTES = 512 * 1024  # 512KB cap per fetched page during email enrichment
MAX_RETRY_QUEUE = 500        # Bound in-memory retry buffer to protect 512MB RAM

POSITIVE_KEYWORDS: tuple[str, ...] = (
    "distributor",
    "distributors",
    "surgical",
    "surgicals",
    "enterprises",
    "meditech",
    "devices",
    "corporation",
    "agency",
    "agencies",
    "traders",
    "trading",
    "healthcare",
    "equipment",
    "instruments",
    "supplies",
    "wholesale",
    "pvt ltd",
    "llp",
)

NEGATIVE_KEYWORDS: tuple[str, ...] = (
    "clinic",
    "hospital",
    "nursing home",
    "polyclinic",
    "diagnostic",
)

EMAIL_REGEX = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,24}")
GST_REGEX = re.compile(r"\b[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")
PHONE_REGEX = re.compile(r"(?:\+91[\-\s]?)?[6-9][0-9]{9}\b")

IGNORED_EMAIL_SUBSTRINGS: tuple[str, ...] = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".css",
    ".js",
    ".woff",
    "sentry",
    "wixpress",
    "example.com",
    "domain.com",
    "yourdomain",
    "email.com",
    "test.com",
    "schema.org",
    "w3.org",
    "googleapis.com",
    "cloudflare",
)


def get_ram_mb() -> float:
    """Measure total RSS (MB) of Python + child Chromium processes."""
    try:
        proc = psutil.Process(os.getpid())
        total_bytes = proc.memory_info().rss
        for child in proc.children(recursive=True):
            try:
                total_bytes += child.memory_info().rss
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return round(total_bytes / (1024 * 1024), 1)
    except Exception:
        return 0.0


def classify_b2b_distributor(business_name: str) -> int:
    """Return 1 for qualified B2B medical/rehab distributors, 0 for clinics/doctors."""
    if not business_name:
        return 0

    raw_lower = business_name.strip().lower()
    normalized = re.sub(r"[.\s]+", " ", raw_lower).strip()

    is_doctor = raw_lower.startswith("dr.") or normalized.startswith("dr ")
    has_clinical_term = any(term in normalized for term in NEGATIVE_KEYWORDS)
    has_equipment_override = "equipment" in normalized or "surgical" in normalized

    if (is_doctor or has_clinical_term) and not has_equipment_override:
        return 0

    if any(kw in normalized for kw in POSITIVE_KEYWORDS):
        return 1

    return 0


def extract_place_id(url: str, fallback_name: str = "", fallback_city: str = "") -> str:
    """Extract a stable Google Maps place identifier from a listing URL."""
    if url:
        chij_match = re.search(r"!19s(ChIJ[^!&?]+)", url)
        if chij_match:
            return chij_match.group(1)
        cid_match = re.search(r"!1s(0x[0-9a-fA-F]+:0x[0-9a-fA-F]+)", url)
        if cid_match:
            return cid_match.group(1)
        base_path = urlparse(url).path
        if base_path and "/maps/place/" in base_path:
            return hashlib.sha1(base_path.encode("utf-8")).hexdigest()[:24]

    seed = f"{fallback_name.strip().lower()}|{fallback_city.strip().lower()}"
    return f"hash_{hashlib.sha1(seed.encode('utf-8')).hexdigest()[:20]}"


def _clean_text(text: str | None) -> str | None:
    if not text:
        return None
    cleaned = re.sub(r"\s+", " ", text).strip()
    return cleaned or None


def _filter_valid_emails(candidates: list[str]) -> list[str]:
    seen: set[str] = set()
    valid: list[str] = []
    for raw in candidates:
        email = raw.strip().strip(".,;:()[]<>\"'").lower()
        if not email or len(email) > 100:
            continue
        if any(bad in email for bad in IGNORED_EMAIL_SUBSTRINGS):
            continue
        if email not in seen:
            seen.add(email)
            valid.append(email)
    return valid


async def enrich_from_website(
    client: httpx.AsyncClient,
    website_url: str | None,
) -> dict[str, str | None]:
    """
    Fetch business website or B2B directory listing (e.g. IndiaMART, Justdial,
    TradeIndia) via httpx (no browser) to extract email, GSTIN, and phone.
    """
    empty: dict[str, str | None] = {"email": None, "gst_number": None, "phone": None, "address": None}
    if not website_url:
        return empty

    url = website_url.strip()
    if not url.startswith(("http://", "https://")):
        url = f"https://{url}"

    parsed = urlparse(url)
    if not parsed.netloc:
        return empty

    host_lower = parsed.netloc.lower()
    # Skip pure social networks; allow B2B directories like IndiaMART/Justdial/TradeIndia
    skip_hosts = ("facebook.com", "instagram.com", "linkedin.com", "youtube.com", "twitter.com", "x.com")
    if any(host in host_lower for host in skip_hosts):
        return empty

    directory_hosts = ("indiamart.com", "justdial.com", "tradeindia.com", "exportersindia.com")
    is_directory = any(host in host_lower for host in directory_hosts)

    base_origin = f"{parsed.scheme}://{parsed.netloc}"
    target_urls = [url]
    if not is_directory:
        for suffix in ("/contact", "/contact-us", "/about", "/about-us"):
            candidate = urljoin(base_origin, suffix)
            if candidate.rstrip("/") != url.rstrip("/"):
                target_urls.append(candidate)

    found_emails: list[str] = []
    found_gst: str | None = None
    found_phone: str | None = None
    found_address: str | None = None

    for target in target_urls:
        try:
            async with client.stream("GET", target) as resp:
                if resp.status_code >= 400:
                    continue
                content_type = resp.headers.get("content-type", "").lower()
                if content_type and "html" not in content_type and "text" not in content_type:
                    continue

                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.aiter_bytes(chunk_size=16384):
                    chunks.append(chunk)
                    total += len(chunk)
                    if total >= MAX_HTML_BYTES:
                        break
                html = b"".join(chunks).decode("utf-8", errors="ignore")
        except Exception:
            continue

        regex_hits = EMAIL_REGEX.findall(html)
        mailto_hits: list[str] = []
        tel_hits: list[str] = []
        visible_text = html
        try:
            soup = BeautifulSoup(html, "html.parser")
            for a_tag in soup.select("a[href^='mailto:']"):
                href = a_tag.get("href", "")
                addr = href.replace("mailto:", "").split("?")[0].strip()
                if addr:
                    mailto_hits.append(addr)
            for a_tag in soup.select("a[href^='tel:']"):
                href = a_tag.get("href", "")
                num = href.replace("tel:", "").strip()
                if num:
                    tel_hits.append(num)
            if not found_address:
                addr_el = soup.find("address")
                if addr_el:
                    found_address = _clean_text(addr_el.get_text(" ", strip=True))
            visible_text = soup.get_text(" ", strip=True)
        except Exception:
            pass

        for email in _filter_valid_emails(mailto_hits + regex_hits):
            if email not in found_emails:
                found_emails.append(email)

        if not found_gst:
            gst_match = GST_REGEX.search(visible_text.upper())
            if gst_match:
                found_gst = gst_match.group(0)

        if not found_phone:
            if tel_hits:
                found_phone = tel_hits[0]
            else:
                phone_match = PHONE_REGEX.search(visible_text)
                if phone_match:
                    found_phone = phone_match.group(0)

        if found_emails and found_gst:
            break

    email_str: str | None = None
    if found_emails:
        priority_prefixes = ("sales@", "info@", "contact@", "support@", "export@", "enquiry@", "admin@")
        found_emails.sort(key=lambda e: (0 if e.startswith(priority_prefixes) else 1, e))
        email_str = ", ".join(found_emails[:3])

    return {
        "email": email_str,
        "gst_number": found_gst,
        "phone": found_phone,
        "address": found_address,
    }


@dataclass
class ScrapeStatus:
    """In-memory state for live dashboard reporting, push logs, and retry queue."""

    running: bool = False
    stop_requested: bool = False
    current_city: str = ""
    current_query: str = ""
    completed_tasks: int = 0
    total_tasks: int = 0
    leads_scraped_session: int = 0
    qualified_session: int = 0
    pushed_ok: int = 0
    pushed_failed: int = 0
    last_message: str = "Idle"
    last_error: str | None = None
    seen_place_ids: set[str] = field(default_factory=set)
    seen_business_keys: set[str] = field(default_factory=set)
    seen_phones: set[str] = field(default_factory=set)
    retry_queue: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=MAX_RETRY_QUEUE))
    push_logs: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=30))
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    active_task: asyncio.Task[None] | None = None

    def add_push_log(self, ok: bool, detail: str) -> None:
        self.push_logs.appendleft(
            {
                "time": datetime.now(timezone.utc).strftime("%H:%M:%S UTC"),
                "ok": ok,
                "detail": detail,
            }
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "stop_requested": self.stop_requested,
            "current_city": self.current_city,
            "current_query": self.current_query,
            "completed_tasks": self.completed_tasks,
            "total_tasks": self.total_tasks,
            "leads_scraped_session": self.leads_scraped_session,
            "qualified_session": self.qualified_session,
            "pushed_ok": self.pushed_ok,
            "pushed_failed": self.pushed_failed,
            "retry_queue_size": len(self.retry_queue),
            "seen_session_count": len(self.seen_place_ids),
            "last_message": self.last_message,
            "last_error": self.last_error,
            "push_logs": list(self.push_logs),
            "ram_mb": get_ram_mb(),
            "hostinger_configured": bool(os.getenv("HOSTINGER_INGEST_URL", "").strip()),
        }


scrape_status = ScrapeStatus()


async def _post_leads_to_hostinger(
    client: httpx.AsyncClient,
    leads: list[dict[str, Any]],
    max_attempts: int = 3,
) -> bool:
    """
    POST a batch of leads to Hostinger's ingest.php with exponential backoff.
    Returns True on 2xx success, False if all attempts fail.
    """
    ingest_url = os.getenv("HOSTINGER_INGEST_URL", "").strip()
    api_key = os.getenv("HOSTINGER_API_KEY", "").strip()

    if not ingest_url:
        scrape_status.add_push_log(False, "HOSTINGER_INGEST_URL not configured")
        return False

    headers = {
        "Content-Type": "application/json",
        "X-API-Key": api_key,
    }
    payload = {"leads": leads}

    for attempt in range(1, max_attempts + 1):
        try:
            resp = await client.post(ingest_url, json=payload, headers=headers, timeout=12.0)
            if 200 <= resp.status_code < 300:
                scrape_status.pushed_ok += len(leads)
                scrape_status.add_push_log(
                    True, f"Pushed {len(leads)} lead(s) -> HTTP {resp.status_code}"
                )
                return True
            if 400 <= resp.status_code < 500:
                # Client/auth error (e.g. 401 Invalid API Key) - don't retry blindly
                scrape_status.pushed_failed += len(leads)
                scrape_status.add_push_log(
                    False, f"Rejected HTTP {resp.status_code}: {resp.text[:120]}"
                )
                return False
            # 5xx server error -> retry with exponential backoff
            logger.warning("Hostinger 5xx (%s) on attempt %d", resp.status_code, attempt)
        except Exception as exc:
            logger.warning("Hostinger push error on attempt %d: %s", attempt, exc)

        if attempt < max_attempts:
            await asyncio.sleep(2 ** (attempt - 1))

    scrape_status.pushed_failed += len(leads)
    scrape_status.add_push_log(False, f"Failed to push {len(leads)} lead(s) after {max_attempts} tries")
    return False


async def push_or_queue_leads(client: httpx.AsyncClient, leads: list[dict[str, Any]]) -> None:
    """Push leads to Hostinger; on network/5xx failure, buffer in retry_queue."""
    if not leads:
        return
    ok = await _post_leads_to_hostinger(client, leads)
    if not ok:
        for lead in leads:
            scrape_status.retry_queue.append(lead)


async def flush_retry_queue() -> dict[str, int]:
    """Attempt to resend all leads currently buffered in scrape_status.retry_queue."""
    if not scrape_status.retry_queue:
        return {"attempted": 0, "sent": 0, "remaining": 0}

    pending = list(scrape_status.retry_queue)
    scrape_status.retry_queue.clear()

    sent = 0
    async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
        for i in range(0, len(pending), 5):
            batch = pending[i : i + 5]
            if await _post_leads_to_hostinger(client, batch, max_attempts=2):
                sent += len(batch)
            else:
                for item in batch:
                    scrape_status.retry_queue.append(item)

    return {
        "attempted": len(pending),
        "sent": sent,
        "remaining": len(scrape_status.retry_queue),
    }


async def _handle_route(route: Route) -> None:
    try:
        if route.request.resource_type in BLOCKED_RESOURCE_TYPES:
            await route.abort()
        else:
            await route.continue_()
    except Exception:
        pass


async def _launch_low_mem_browser(
    pw: Playwright,
) -> tuple[Browser, BrowserContext, Page]:
    browser = await pw.chromium.launch(
        headless=True,
        args=LOW_MEMORY_CHROMIUM_ARGS,
    )
    context = await browser.new_context(
        locale="en-US",
        viewport={"width": 1280, "height": 800},
        user_agent=(
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        java_script_enabled=True,
    )
    page = await context.new_page()
    page.set_default_timeout(15000)
    await page.route("**/*", _handle_route)
    return browser, context, page


async def _close_browser_cleanly(
    browser: Browser | None,
    context: BrowserContext | None,
    page: Page | None,
) -> None:
    for obj in (page, context, browser):
        if obj is not None:
            try:
                await obj.close()
            except Exception:
                pass
    gc.collect()


async def _dismiss_consent_if_present(page: Page) -> None:
    for selector in (
        'button:has-text("Accept all")',
        'button:has-text("Reject all")',
        'form[action*="consent"] button',
    ):
        try:
            btn = page.locator(selector).first
            if await btn.is_visible(timeout=1500):
                await btn.click()
                await asyncio.sleep(1.0)
                return
        except Exception:
            continue


async def _collect_listing_urls(
    page: Page,
    query: str,
    city: str,
    max_results: int,
    stop_event: asyncio.Event,
) -> list[dict[str, str]]:
    search_term = quote_plus(f"{query} in {city}")
    url = f"https://www.google.com/maps/search/{search_term}?hl=en"
    logger.info("Navigating to %s", url)

    await page.goto(url, wait_until="domcontentloaded", timeout=25000)
    await _dismiss_consent_if_present(page)

    feed = page.locator('div[role="feed"]').first
    try:
        await feed.wait_for(state="visible", timeout=12000)
    except Exception:
        if "/maps/place/" in page.url:
            title = _clean_text(await page.locator("h1").first.text_content()) or query
            return [
                {
                    "url": page.url,
                    "name": title,
                    "place_id": extract_place_id(page.url, title, city),
                }
            ]
        return []

    stagnant_scrolls = 0
    last_count = 0

    while not stop_event.is_set():
        count = await page.locator('div[role="feed"] a.hfpxzc').count()
        if count >= max_results:
            break

        try:
            end_banner = page.locator("text=You've reached the end of the list").first
            if await end_banner.is_visible(timeout=300):
                break
        except Exception:
            pass

        await page.evaluate(
            """() => {
                const el = document.querySelector('div[role="feed"]');
                if (el) el.scrollBy(0, el.scrollHeight);
            }"""
        )
        await asyncio.sleep(random.uniform(1.5, 3.5))

        new_count = await page.locator('div[role="feed"] a.hfpxzc').count()
        if new_count == last_count:
            stagnant_scrolls += 1
            if stagnant_scrolls >= 4:
                break
        else:
            stagnant_scrolls = 0
            last_count = new_count

    raw_items: list[dict[str, str]] = await page.evaluate(
        """(limit) => {
            const anchors = Array.from(document.querySelectorAll('div[role="feed"] a.hfpxzc'));
            const seen = new Set();
            const results = [];
            for (const a of anchors) {
                const href = a.getAttribute('href') || '';
                if (!href || seen.has(href)) continue;
                seen.add(href);
                results.push({
                    url: href,
                    name: (a.getAttribute('aria-label') || '').trim()
                });
                if (results.length >= limit) break;
            }
            return results;
        }""",
        max_results,
    )

    for item in raw_items:
        item["place_id"] = extract_place_id(item["url"], item["name"], city)
    return raw_items


async def _extract_place_details(
    page: Page,
    place_url: str,
    fallback_name: str,
    place_id: str,
    city: str,
    query: str,
) -> dict[str, Any] | None:
    await page.goto(place_url, wait_until="domcontentloaded", timeout=20000)

    try:
        await page.locator("h1").first.wait_for(state="visible", timeout=8000)
    except Exception:
        return None

    details: dict[str, Any] = await page.evaluate(
        """() => {
            const text = (sel) => {
                const el = document.querySelector(sel);
                return el ? el.textContent.trim() : null;
            };
            const attr = (sel, name) => {
                const el = document.querySelector(sel);
                return el ? el.getAttribute(name) : null;
            };

            const businessName = text('h1.DUwDvf') || text('h1');
            const category = text('button[jsaction*="category"]') || text('button.DkEaL');

            let rating = null;
            const ratingText = text('div.F7nice span[aria-hidden="true"]');
            if (ratingText) {
                const parsed = parseFloat(ratingText.replace(',', '.'));
                if (!isNaN(parsed)) rating = parsed;
            }

            let reviewsCount = null;
            const revLabel = attr('div.F7nice span[aria-label*="review"]', 'aria-label')
                || text('div.F7nice span[aria-label*="review"]');
            if (revLabel) {
                const digits = revLabel.replace(/[^0-9]/g, '');
                if (digits) reviewsCount = parseInt(digits, 10);
            } else {
                const parens = text('div.F7nice');
                if (parens) {
                    const m = parens.match(/\\(([0-9,]+)\\)/);
                    if (m) reviewsCount = parseInt(m[1].replace(/,/g, ''), 10);
                }
            }

            let address = text('button[data-item-id="address"] .Io6YTe');
            if (!address) {
                const addrLabel = attr('button[data-item-id="address"]', 'aria-label');
                if (addrLabel) address = addrLabel.replace(/^Address:\\s*/i, '').trim();
            }

            let phone = null;
            const phoneBtn = document.querySelector('button[data-item-id^="phone:tel:"]');
            if (phoneBtn) {
                const itemId = phoneBtn.getAttribute('data-item-id') || '';
                phone = itemId.replace(/^phone:tel:/i, '').trim()
                    || (phoneBtn.querySelector('.Io6YTe')?.textContent.trim() || null);
            }

            const website = attr('a[data-item-id="authority"]', 'href');

            return {
                business_name: businessName,
                category,
                rating,
                reviews_count: reviewsCount,
                address,
                phone,
                website,
            };
        }"""
    )

    name = _clean_text(details.get("business_name")) or _clean_text(fallback_name)
    if not name:
        return None

    return {
        "place_id": place_id,
        "business_name": name,
        "category": _clean_text(details.get("category")),
        "city": city,
        "query_used": query,
        "phone": _clean_text(details.get("phone")),
        "website": _clean_text(details.get("website")),
        "email": None,
        "gst_number": None,
        "address": _clean_text(details.get("address")),
        "rating": details.get("rating"),
        "reviews_count": details.get("reviews_count"),
        "is_distributor_match": classify_b2b_distributor(name),
    }


async def run_scrape_job(
    cities: list[str] | None = None,
    queries: list[str] | None = None,
    max_results_per_query: int = 40,
    only_push_matches: bool = False,
) -> None:
    """
    Sequential scraping pipeline protected by scrape_status.lock.
    Pushes leads in batches of 5 (or immediately on query end) to Hostinger.
    """
    target_cities = [c.strip() for c in (cities or DEFAULT_CITIES) if c.strip()]
    target_queries = [q.strip() for q in (queries or DEFAULT_QUERIES) if q.strip()]
    max_results = max(1, min(int(max_results_per_query), 120))

    async with scrape_status.lock:
        scrape_status.running = True
        scrape_status.stop_requested = False
        scrape_status.stop_event.clear()
        scrape_status.completed_tasks = 0
        scrape_status.total_tasks = len(target_cities) * len(target_queries)
        scrape_status.leads_scraped_session = 0
        scrape_status.qualified_session = 0
        scrape_status.pushed_ok = 0
        scrape_status.pushed_failed = 0
        scrape_status.last_error = None
        scrape_status.last_message = "Starting Chromium in low-memory mode..."

        pw: Playwright | None = None
        browser: Browser | None = None
        context: BrowserContext | None = None
        page: Page | None = None
        businesses_since_restart = 0
        pending_batch: list[dict[str, Any]] = []

        try:
            pw = await async_playwright().start()
            browser, context, page = await _launch_low_mem_browser(pw)

            async with httpx.AsyncClient(
                timeout=8.0,
                follow_redirects=True,
                limits=httpx.Limits(max_connections=5, max_keepalive_connections=2),
                headers={"User-Agent": "Mozilla/5.0 (compatible; LeadEnricher/1.0)"},
            ) as http_client:
                for city in target_cities:
                    for query in target_queries:
                        if scrape_status.stop_event.is_set():
                            break

                        scrape_status.current_city = city
                        scrape_status.current_query = query
                        scrape_status.last_message = f"Searching '{query}' in {city}..."

                        try:
                            listings = await _collect_listing_urls(
                                page=page,
                                query=query,
                                city=city,
                                max_results=max_results,
                                stop_event=scrape_status.stop_event,
                            )
                        except Exception as exc:
                            logger.warning("Feed error for %s / %s: %s", city, query, exc)
                            scrape_status.last_error = f"{city} / {query}: {exc}"
                            await _close_browser_cleanly(browser, context, page)
                            browser, context, page = await _launch_low_mem_browser(pw)
                            businesses_since_restart = 0
                            scrape_status.completed_tasks += 1
                            continue

                        for item in listings:
                            if scrape_status.stop_event.is_set():
                                break

                            if item["place_id"] in scrape_status.seen_place_ids:
                                continue

                            if businesses_since_restart >= CONTEXT_RESTART_INTERVAL:
                                scrape_status.last_message = (
                                    f"Recycling Chromium context after {CONTEXT_RESTART_INTERVAL} businesses..."
                                )
                                await _close_browser_cleanly(browser, context, page)
                                browser, context, page = await _launch_low_mem_browser(pw)
                                businesses_since_restart = 0

                            try:
                                lead = await _extract_place_details(
                                    page=page,
                                    place_url=item["url"],
                                    fallback_name=item["name"],
                                    place_id=item["place_id"],
                                    city=city,
                                    query=query,
                                )
                                businesses_since_restart += 1
                            except Exception as exc:
                                logger.warning("Detail error for %s: %s", item.get("name"), exc)
                                businesses_since_restart += 1
                                continue

                            if lead is None:
                                continue

                            # Deduplicate by place_id, normalized (business_name, city), and phone
                            biz_key = f"{re.sub(r'[^a-z0-9]+', '', lead['business_name'].lower())}|{city.lower()}"
                            norm_phone = re.sub(r"\D+", "", lead.get("phone") or "")[-10:]
                            if (
                                lead["place_id"] in scrape_status.seen_place_ids
                                or biz_key in scrape_status.seen_business_keys
                                or (len(norm_phone) >= 10 and norm_phone in scrape_status.seen_phones)
                            ):
                                continue

                            scrape_status.seen_place_ids.add(lead["place_id"])
                            scrape_status.seen_business_keys.add(biz_key)
                            if len(norm_phone) >= 10:
                                scrape_status.seen_phones.add(norm_phone)

                            if only_push_matches and not lead["is_distributor_match"]:
                                continue

                            if lead.get("website"):
                                enriched = await enrich_from_website(http_client, lead["website"])
                                lead["email"] = enriched["email"]
                                lead["gst_number"] = enriched["gst_number"]
                                if not lead.get("phone") and enriched["phone"]:
                                    lead["phone"] = enriched["phone"]
                                if not lead.get("address") and enriched["address"]:
                                    lead["address"] = enriched["address"]

                            scrape_status.leads_scraped_session += 1
                            if lead["is_distributor_match"]:
                                scrape_status.qualified_session += 1

                            pending_batch.append(lead)
                            if len(pending_batch) >= 5:
                                await push_or_queue_leads(http_client, pending_batch)
                                pending_batch.clear()

                            scrape_status.last_message = (
                                f"Scraped {lead['business_name']} ({city})"
                            )
                            await asyncio.sleep(random.uniform(0.6, 1.4))

                        # Flush any remaining leads at end of query
                        if pending_batch:
                            await push_or_queue_leads(http_client, pending_batch)
                            pending_batch.clear()

                        scrape_status.completed_tasks += 1

                    if scrape_status.stop_event.is_set():
                        break

                if pending_batch:
                    await push_or_queue_leads(http_client, pending_batch)
                    pending_batch.clear()

            scrape_status.last_message = (
                "Stopped by user" if scrape_status.stop_event.is_set() else "Completed"
            )
        except Exception as exc:
            logger.exception("Fatal scrape job error")
            scrape_status.last_error = str(exc)
            scrape_status.last_message = f"Failed: {exc}"
        finally:
            await _close_browser_cleanly(browser, context, page)
            if pw is not None:
                try:
                    await pw.stop()
                except Exception:
                    pass
            gc.collect()
            scrape_status.running = False
            scrape_status.stop_requested = False
            scrape_status.current_city = ""
            scrape_status.current_query = ""
            scrape_status.active_task = None
