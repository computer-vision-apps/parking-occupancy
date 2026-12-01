# Multi-stage container image: Node builds static UI, Python slim runs inference API with onnxruntime (no PyTorch).

FROM node:22-bookworm-slim AS web
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts
COPY index.html tsconfig.json vite.config.mjs ./
COPY public ./public
COPY web ./web
RUN npm run build

FROM python:3.13-slim AS runtime
WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/* \
    && addgroup --system --gid 10001 parking \
    && adduser --system --uid 10001 --ingroup parking --no-create-home parking

COPY backend/requirements.lock.txt backend/requirements.lock.txt
RUN pip install --no-cache-dir --require-hashes -r backend/requirements.lock.txt

COPY backend ./backend
COPY migrations ./migrations
COPY models ./models
COPY assets ./assets
COPY public ./public
COPY docs/failures ./docs/failures
COPY --from=web /app/dist ./dist

RUN mkdir -p /tmp/parking-demo /app/.parking/models \
    && chown -R parking:parking /tmp/parking-demo

ENV PYTHONUNBUFFERED=1 \
    PARKING_MODE=demo \
    PARKING_DATA_DIR=/tmp/parking-demo \
    PARKING_DEMO_TTL_SECONDS=900 \
    PARKING_DEMO_RPM=12 \
    PARKING_DEMO_CPU_SECONDS=15

USER parking
EXPOSE 8040

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.getenv(\"PORT\", \"8040\")}/health/live', timeout=3)"]

CMD ["sh", "-c", "python -m backend.serve --host 0.0.0.0 --port ${PORT:-8040}"]
