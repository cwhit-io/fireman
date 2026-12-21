#!/usr/bin/env sh
set -eu

# Wait for PostgreSQL when DATABASE_URL targets postgres:// or postgresql://
if [ -n "${DATABASE_URL:-}" ]; then
    case "${DATABASE_URL}" in
        postgres://*|postgresql://*)
            python - <<'PY'
import os
import socket
import sys
import time
from urllib.parse import urlparse

parsed = urlparse(os.environ["DATABASE_URL"])
host = parsed.hostname or "db"
port = parsed.port or 5432
deadline = time.monotonic() + float(os.environ.get("DB_WAIT_TIMEOUT", "60"))

while True:
    try:
        with socket.create_connection((host, port), timeout=2):
            break
    except OSError as exc:
        if time.monotonic() >= deadline:
            print(f"Timed out waiting for PostgreSQL at {host}:{port}: {exc}", file=sys.stderr)
            sys.exit(1)
        time.sleep(1)
PY
            ;;
    esac
fi

if [ "${RUN_MIGRATIONS:-false}" = "true" ]; then
    python manage.py migrate --noinput
fi

if [ "${RUN_COLLECTSTATIC:-false}" = "true" ]; then
    python manage.py collectstatic --noinput
fi

exec "$@"
