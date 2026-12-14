FROM python:3.12-slim

WORKDIR /app

COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ ./backend/
COPY frontend/build/ ./frontend/build/
# data/ (source PDFs) is only read by offline ingestion scripts, so it stays out of the image.
# backend/static/figures/ and backend/bm25_cache.pkl ship via COPY backend/ above.

RUN adduser --disabled-password --no-create-home --gecos "" appuser \
    && chown -R appuser:appuser /app
USER appuser

WORKDIR /app/backend

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
