FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LIGHTPANDA_CDP_URL=http://127.0.0.1:9222

WORKDIR /app

# Install minimal runtime dependencies and download Lightpanda (Linux x86_64)
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    ca-certificates \
    && curl -fsSL -o /usr/local/bin/lightpanda \
       https://github.com/lightpanda-io/browser/releases/download/nightly/lightpanda-x86_64-linux \
    && chmod +x /usr/local/bin/lightpanda \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies (Playwright client only; NO browser binaries)
COPY onrender/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY onrender/ .

EXPOSE 10000

# Start Lightpanda CDP server in background, then launch FastAPI
CMD ["sh", "-c", "lightpanda serve --host 127.0.0.1 --port 9222 & sleep 1 && exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-10000}"]
