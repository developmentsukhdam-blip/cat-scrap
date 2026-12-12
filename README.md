# Distributed Outbound AI Sales Agent (`/hostinger` + `/onrender`)

A two-folder outbound AI sales agent for Indian manufacturing businesses:
- **`/hostinger`** — PHP 8.x + SQLite (`WAL` mode) persistent database, REST API (`api.php`), and admin lead/conversation viewer (`index.php`).
- **`/onrender`** — Stateless Python 3.11 + FastAPI + Groq Free API worker (`uvicorn main:app --host 0.0.0.0 --port $PORT`), using lightweight `httpx` + `BeautifulSoup4` (< 300 MB RAM).

## 1. Deploy `/hostinger`
1. Edit `hostinger/config.php` and set `API_KEY` and `ADMIN_PASSWORD`.
2. Upload the `hostinger/` folder to `public_html/hostinger/` on Hostinger.
3. Open `https://yourdomain.com/hostinger/index.php` and sign in with `ADMIN_PASSWORD` to add Indian city/keyword targets and view leads/threads.

## 2. Deploy `/onrender`
1. Create a **New Web Service** on Render pointing to the `onrender/` root directory (`render.yaml` included).
2. Set environment variables from `onrender/.env.example`:
   - `HOSTINGER_API_URL=https://yourdomain.com/hostinger/api.php`
   - `HOSTINGER_API_KEY` (must match `API_KEY` in `hostinger/config.php`)
   - `CRON_SECRET`, `GROQ_API_KEY`, `COMPANY_PROFILE`, and optional `SMTP_*` / `WHATSAPP_*`
3. Trigger cycles via external cron (e.g. every 10–15 minutes):
   `GET https://your-render-app.onrender.com/run-cycle?token=YOUR_CRON_SECRET`
