# syntax=docker/dockerfile:1
# One container: the read API (FastAPI) serving the built workbench on the same origin.
# Build:  docker build -t inforce .
# Run:    docker run -p 8000:8000 -e MONGODB_URI=... inforce      (see docs/DEPLOY.md)

# -- 1. The workbench: a static build ----------------------------------------------------------
FROM node:24-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
# Source maps stay out of the image: a public deployment would otherwise publish the source.
RUN npm run build && find dist -name '*.map' -delete

# -- 2. The API, with locked dependencies and no dev tools -----------------------------------------
FROM python:3.12-slim AS app
COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONUNBUFFERED=1
WORKDIR /app
# Dependencies first, so a code change does not reinstall them.
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY backend/src ./src
RUN uv sync --locked --no-dev
# The query encoder (BAAI/bge-small-en-v1.5, ONNX) is part of the image: the container never
# downloads at runtime, and a cold start does not wait for the network (DESIGN §9).
ENV INFORCE_MODEL_CACHE=/app/models
RUN /app/.venv/bin/python -c "from inforce.retrieval.embed import FastEmbedder; FastEmbedder()"
COPY --from=web /web/dist ./static

RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin inforce \
    && chown -R inforce /app/models
USER inforce
ENV PATH="/app/.venv/bin:$PATH" \
    INFORCE_STATIC_DIR=/app/static \
    HF_HUB_OFFLINE=1 \
    PORT=8000
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/api/health', timeout=4)"
# The host's proxy is the only client: listen on all interfaces, trust its forwarding headers.
CMD ["inforce", "serve", "--host", "0.0.0.0", "--forwarded-allow-ips", "*"]
