# Two-Part B2B Google Maps Lead Scraper & Permanent Storage

A split-architecture B2B lead generation system:
1. **`render-scraper/`** — Stateless, memory-optimized Python + Playwright Google Maps scraper designed for Render's 512MB RAM free tier (peak RAM < 380MB). Pushes scraped & email-enriched leads in real time via HTTP POST.
2. **`hostinger-receiver/`** — Self-contained Core PHP 8+ + SQLite PDO receiver for Hostinger shared hosting. Permanently deduplicates leads, tracks outreach status, and provides a password-protected dashboard + CSV export.

---

## Step 1: Deploy Part B (`hostinger-receiver/`) to Hostinger

1. Open `hostinger-receiver/config.php` and set:
   - `API_KEY` — a strong random secret string (e.g., `openssl rand -hex 32`).
   - `ADMIN_PASSWORD` — your password for logging into the lead viewer.
2. Upload the entire `hostinger-receiver/` folder to your Hostinger `public_html/lead-receiver/` directory (via File Manager or FTP).
3. Ensure PHP 8.0+ with `pdo_sqlite` is enabled (enabled by default on Hostinger).
4. Visit `https://yourdomain.com/lead-receiver/index.php` and log in with `ADMIN_PASSWORD`.
   - `db.php` automatically creates `data/leads.sqlite` in WAL mode and protects `/data/` and `config.php` via `.htaccess`.

---

## Step 2: Deploy Part A (`render-scraper/`) to Render

1. Push this repository to GitHub/GitLab.
2. In Render Dashboard, create a **New Web Service** (or **Blueprint** using `render-scraper/render.yaml`):
   - **Root Directory:** `render-scraper`
   - **Runtime:** `Docker`
   - **Plan:** `Free` (512MB RAM)
3. Add the following **Environment Variables** in Render:
   - `HOSTINGER_INGEST_URL`: `https://yourdomain.com/lead-receiver/ingest.php`
   - `HOSTINGER_API_KEY`: *(exact same secret as `API_KEY` in `config.php`)*
   - `DASHBOARD_PASSWORD`: *(optional password for the Render control UI)*
4. Deploy and open your Render URL to start/stop scraping jobs and monitor live RAM usage.
5. *(Recommended for long scrapes)* Set up a free cron job (e.g., cron-job.org) to ping `https://your-render-app.onrender.com/health` every **10 minutes** so Render's free tier does not sleep mid-scrape.

---

## Local Testing (Docker)

```bash
cd render-scraper
cp .env.example .env
# Edit .env with your Hostinger URL and API key
docker build -t render-b2b-scraper .
docker run --env-file .env -p 8000:8000 -m 512m render-b2b-scraper
```
