# MigrateOS in one container: the React app is built, then served by Django (gunicorn) next to the API.
# Data (snapshot, files, ledger) lives in /data, a volume: customer data never goes into the image.

FROM node:22-alpine AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    MIGRATEOS_DATA=/data MIGRATEOS_DEBUG=0 MIGRATEOS_ALLOWED_HOSTS=localhost,127.0.0.1
WORKDIR /app
COPY server/requirements.txt server/requirements.txt
RUN pip install --no-cache-dir -r server/requirements.txt && useradd --create-home --uid 10001 migrateos
COPY engine/migrateos engine/migrateos
COPY server server
COPY --from=web /web/dist web/dist
RUN mkdir -p /data && chown migrateos /data
USER migrateos
VOLUME ["/data"]
EXPOSE 8765
WORKDIR /app/server
# One process: background jobs run in threads and are tracked in memory. Threads serve the polling screens.
CMD ["gunicorn", "migrateos_server.wsgi:application", "--bind", "0.0.0.0:8765", "--workers", "1", \
     "--threads", "8", "--timeout", "120", "--access-logfile", "-"]
