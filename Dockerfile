FROM node:22-slim AS frontend
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.11-slim
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/*

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    PYTHONUNBUFFERED=1 \
    PULSE_ROOT=/app \
    PULSE_READONLY=1 \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml uv.lock .python-version ./
RUN uv export --locked --no-dev --no-emit-project \
      --prune torch --prune sentence-transformers \
      --prune mcp --prune google-play-scraper \
      -o /tmp/requirements.txt \
 && uv venv /app/.venv \
 && uv pip install -r /tmp/requirements.txt \
 && rm /tmp/requirements.txt

COPY pulse ./pulse
RUN uv pip install --no-deps .

COPY config ./config
COPY .github/workflows/weekly-pulse.yml ./.github/workflows/weekly-pulse.yml
COPY --from=frontend /src/frontend/dist ./frontend/dist

CMD ["pulse", "serve"]
