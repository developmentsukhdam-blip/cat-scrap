# Base image includes Playwright + Chromium and all OS dependencies preinstalled,
# matching playwright==1.49.0 in requirements.txt.
FROM mcr.microsoft.com/playwright/python:v1.49.0-noble

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    MALLOC_ARENA_MAX=2

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

RUN playwright install chromium

COPY scraper.py main.py ./

ENV PORT=8000
EXPOSE 8000

# Strictly single worker (--workers 1) to stay within Render's 512MB RAM limit
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --no-access-log"]
