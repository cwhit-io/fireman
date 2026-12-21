# syntax=docker/dockerfile:1

# ── Stage 1: Build Tailwind CSS + copy vendored JS ───────────────────────────
FROM node:22-alpine AS assets

WORKDIR /src

COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts

COPY static/ ./static/
COPY templates/ ./templates/
COPY apps/ ./apps/
COPY core/ ./core/

RUN npm run copy:js && npm run tailwind:build

# ── Stage 2: Compile standalone Rust ember-engine CLI ────────────────────────
# Built on Debian bookworm (glibc 2.36) so the release binary is forward-
# compatible with python:3.13-slim across Debian bookworm/trixie releases.
FROM rust:1-slim-bookworm AS rust-builder

WORKDIR /src/crates/ember-engine

COPY crates/ember-engine/Cargo.toml crates/ember-engine/Cargo.lock ./
COPY crates/ember-engine/src ./src
COPY crates/ember-engine/tests ./tests

RUN cargo build --release --locked \
    && strip target/release/ember-engine

# ── Stage 3: Fetch pinned official Typst release binary ──────────────────────
FROM debian:bookworm-slim AS typst

ARG TARGETARCH
ARG TYPST_VERSION=0.15.1

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    xz-utils \
    && rm -rf /var/lib/apt/lists/* \
    && ARCH="${TARGETARCH:-$(dpkg --print-architecture)}" \
    && case "${ARCH}" in \
        amd64) TYPST_TARGET="x86_64-unknown-linux-musl"; TYPST_SHA256="a6d077d0a95eed5a2eba715b2dae06be954f624ccbf85758a03f389ded33118c" ;; \
        arm64) TYPST_TARGET="aarch64-unknown-linux-musl"; TYPST_SHA256="5aa8d74a3d906e60ea12a66ac2f37f8eef1b14cbad7182a745e393a10c23dcee" ;; \
        *) echo "Unsupported TARGETARCH: ${ARCH}" >&2; exit 1 ;; \
    esac \
    && curl -fsSL "https://github.com/typst/typst/releases/download/v${TYPST_VERSION}/typst-${TYPST_TARGET}.tar.xz" -o /tmp/typst.tar.xz \
    && echo "${TYPST_SHA256}  /tmp/typst.tar.xz" | sha256sum -c - \
    && tar -xJf /tmp/typst.tar.xz -C /tmp \
    && install -m 0755 "/tmp/typst-${TYPST_TARGET}/typst" /usr/local/bin/typst \
    && rm -rf /tmp/typst.tar.xz "/tmp/typst-${TYPST_TARGET}"

# ── Stage 4: Python runtime image ────────────────────────────────────────────
FROM python:3.13-slim AS runtime

ARG APP_UID=1000
ARG APP_GID=1000

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    EMBER_ENGINE_BIN=/usr/local/bin/ember-engine

WORKDIR /app

# System runtime dependencies:
# - cups-client: lp, lpstat (IPP/CUPS job submission & queue checks)
# - cups-bsd: lpr (LPD/CUPS job submission used by web views)
# - cups-ipp-utils: ipptool diagnostics
# - poppler-utils: pdftoppm (PDF thumbnail rasterization)
# - qpdf: PDF structural checks, repair, and linearization via ember-engine
# - libcairo2 + fontconfig + fonts-dejavu-core: cairosvg fallback + system fonts
# - ca-certificates + curl: TLS roots and container healthcheck
RUN apt-get update && apt-get install -y --no-install-recommends \
    cups-client \
    cups-bsd \
    cups-ipp-utils \
    poppler-utils \
    qpdf \
    libcairo2 \
    fontconfig \
    fonts-dejavu-core \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Fast Python package installer (uv)
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# Standalone Rust engine binary and pinned Typst CLI
COPY --from=rust-builder --chmod=0755 /src/crates/ember-engine/target/release/ember-engine /usr/local/bin/ember-engine
COPY --from=typst --chmod=0755 /usr/local/bin/typst /usr/local/bin/typst

# Python dependencies
COPY requirements.txt ./
RUN uv pip install --system --no-cache -r requirements.txt

# Non-root runtime user matching host media permissions
RUN groupadd -g "${APP_GID}" app \
    && useradd -m -u "${APP_UID}" -g "${APP_GID}" -s /bin/bash app \
    && mkdir -p /var/lib/fireman /app/staticfiles /app/runtime/printer-assets \
    && chown -R app:app /app /var/lib/fireman

# Application source
COPY --chown=app:app . .

# Built frontend assets from Stage 1
COPY --from=assets --chown=app:app /src/static/css/output.css /app/static/css/output.css
COPY --from=assets --chown=app:app /src/static/js/alpine.min.js /app/static/js/alpine.min.js
COPY --from=assets --chown=app:app /src/static/js/htmx.min.js /app/static/js/htmx.min.js

RUN chmod +x /app/scripts/docker-entrypoint.sh

# Pre-collect static files for WhiteNoise CompressedManifestStaticFilesStorage
RUN DJANGO_SETTINGS_MODULE=config.settings.prod \
    SECRET_KEY=build-time-collectstatic-only \
    DATABASE_URL=sqlite:////tmp/build.sqlite3 \
    REDIS_URL=redis://localhost:6379/0 \
    python manage.py collectstatic --noinput \
    && chown -R app:app /app/staticfiles \
    && rm -f /tmp/build.sqlite3

USER app

# Verify required printing, PDF, Typst, and Rust engine tools are on PATH and healthy
RUN command -v lp lpr lpstat pdftoppm qpdf typst ember-engine \
    && ember-engine health | python -c 'import json, sys; d = json.load(sys.stdin); print(json.dumps(d)); assert d["ok"] and d["tools"]["qpdf"]["available"] and d["tools"]["typst"]["available"], d'

EXPOSE 8085

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:${PORT:-8085}/ping/ >/dev/null || exit 1

ENTRYPOINT ["/app/scripts/docker-entrypoint.sh"]
CMD ["sh", "-c", "exec daphne -b 0.0.0.0 -p ${PORT:-8085} config.asgi:application"]
