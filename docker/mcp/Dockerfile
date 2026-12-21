# syntax=docker/dockerfile:1
FROM python:3.13-slim

ARG APP_UID=1000
ARG APP_GID=1000

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MCP_HOST=127.0.0.1 \
    MCP_PORT=8766 \
    MCP_TRANSPORT=streamable-http \
    OAUTH_STORE_PATH=/app/data/oauth_store.json

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Source comes from the sibling fireman-mcp repo via additional build context `mcp_src`
COPY --from=mcp_src requirements.txt pyproject.toml README.md ./
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY --from=mcp_src fireman_mcp ./fireman_mcp
RUN pip install --no-deps .

RUN groupadd -g "${APP_GID}" mcp \
    && useradd -m -u "${APP_UID}" -g "${APP_GID}" -s /bin/bash mcp \
    && mkdir -p /app/data \
    && chown -R mcp:mcp /app

USER mcp

# Always bind 127.0.0.1 only. In Compose this service uses
# `network_mode: "service:web"` so only Ember's McpProxy can reach 127.0.0.1:8766.
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:${MCP_PORT:-8766}/.well-known/oauth-authorization-server >/dev/null || exit 1

CMD ["sh", "-c", "exec python -m fireman_mcp --transport ${MCP_TRANSPORT:-streamable-http} --host ${MCP_HOST:-127.0.0.1} --port ${MCP_PORT:-8766}"]
