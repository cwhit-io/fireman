# Deploy files: apps-1

Copies of the files that run this app on **apps-1** (saved from the host on 2026-12-29, server-maintenance unsaved-work sweep). The host runs them as-is; this repo did not hold them before.

Files:

- `docker-compose.yml`

Placeholders:

- `.env.example` lists the variable names; real values stay on the host

Secrets (`.env` and similar) are never committed. Copy the example, fill in the values, keep mode 600.

Note: the compose falls back to password `fireman` for POSTGRES_PASSWORD when unset; set a real one in .env.

Host path: `/data/apps/<app>/` on apps-1. Images are pinned to a tag or digest; the host copy is the source of truth for what is running.
