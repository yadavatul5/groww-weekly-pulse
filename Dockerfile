FROM node:22-slim AS frontend
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.11-slim
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl tzdata \
 && rm -rf /var/lib/apt/lists/*

# Pinned GitHub CLI release, verified against its published checksums.
ARG GH_VERSION=2.106.0
RUN set -eu; \
    case "$(dpkg --print-architecture)" in \
      amd64) arch=amd64; sum=a476449fa9625413c54a3734eded62e9e480e49f421ff08e7f3b3879c059a033 ;; \
      arm64) arch=arm64; sum=5e8a0c51e1a8345f36bd0b8bb88604b6a5388df16f3ab3e3b9b6d794fa223a67 ;; \
      *) echo "unsupported architecture" >&2; exit 1 ;; \
    esac; \
    name="gh_${GH_VERSION}_linux_${arch}"; \
    curl -fsSL -o /tmp/gh.tar.gz "https://github.com/cli/cli/releases/download/v${GH_VERSION}/${name}.tar.gz"; \
    echo "${sum}  /tmp/gh.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/gh.tar.gz -C /usr/local/bin --strip-components=2 "${name}/bin/gh"; \
    rm /tmp/gh.tar.gz; \
    gh --version

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    PYTHONUNBUFFERED=1 \
    PULSE_ROOT=/app \
    PULSE_READONLY=1 \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    GH_NO_UPDATE_NOTIFIER=1 \
    GH_PROMPT_DISABLED=1 \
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
