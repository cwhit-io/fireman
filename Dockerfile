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

# ── Stage 2: Python runtime image ────────────────────────────────────────────
FROM python:3.13-slim AS runtime

ARG APP_UID=1000
ARG APP_GID=1000

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# System runtime dependencies:
# - cups-client: lp, lpstat (IPP/CUPS job submission & queue checks)
# - cups-bsd: lpr (LPD/CUPS job submission used by web views)
# - cups-ipp-utils: ipptool diagnostics
# - poppler-utils: pdftoppm (PDF thumbnail rasterization)
# - libcairo2 + fontconfig + fonts-dejavu-core: cairosvg (Brand Assets PNG/PDF)
# - ca-certificates + curl: TLS roots and container healthcheck
RUN apt-get update && apt-get install -y --no-install-recommends \
    cups-client \
    cups-bsd \
    cups-ipp-utils \
    poppler-utils \
    libcairo2 \
    fontconfig \
    fonts-dejavu-core \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Fast Python package installer (uv)
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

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

# Verify required printing and PDF tools are on PATH
RUN command -v lp lpr lpstat pdftoppm

USER app

EXPOSE 8085

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:${PORT:-8085}/ping/ >/dev/null || exit 1

ENTRYPOINT ["/app/scripts/docker-entrypoint.sh"]
CMD ["sh", "-c", "exec daphne -b 0.0.0.0 -p ${PORT:-8085} config.asgi:application"]
