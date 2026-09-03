FROM node:22-alpine AS frontend-build

WORKDIR /web
COPY frontend/package.json ./
COPY frontend/package-lock.json ./
RUN npm ci --ignore-scripts
COPY frontend ./
RUN npm run build

FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000

WORKDIR /app

RUN addgroup --system app && adduser --system --ingroup app app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY --from=frontend-build /web/dist ./app/static
COPY scripts ./scripts
RUN mkdir -p /app/data
# Render's free filesystem is ephemeral. Seed the SQLite catalogue into the
# immutable image so it is restored on every cold start or instance restart.
RUN python -m scripts.scrape
RUN python -c "from pathlib import Path; import sqlite3; p=Path('/app/data/listings.db'); assert p.exists() and sqlite3.connect(p).execute('SELECT count(*) FROM listings').fetchone()[0] > 0, 'catalogue seed is empty'"
RUN chown -R app:app /app

USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
