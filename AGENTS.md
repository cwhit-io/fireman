# Ember (this repo)

In-house print desk for the shop. Staff use it at `https://ember.bhm.li`. The git repo is Fireman (`cwhit-io/fireman`). The live checkout is `/home/blackhawk/fireman` on `main`.

Staff upload a PDF, pick a product size, impose it, and send it to the Fiery. The same site prices estimates, runs mail merge, stores brand files, and makes Zipline short links with QR codes. Ask Ember is the chat button on the page.

## Layout

Django 6, Daphne, Channels, Celery, Redis, Django Ninja, HTMX, Alpine, Tailwind. Auth user is `core.User`. Settings module on this host is `config.settings.dev`. Python is `.venv` (3.13).

| Path | What it is |
|---|---|
| `config/` | Settings, root URLs, ASGI, Celery, PrintOps Ninja API (`/api/`) |
| `core/` | Homepage, login-related pages, Ask Ember, Zipline links, MCP proxy, PDF helpers |
| `apps/jobs/` | Upload, preflight, job list and detail. Pages under `/jobs/` |
| `apps/impose/` | Imposition templates and the impose engine. Pages under `/templates/` |
| `apps/routing/` | Fiery / CUPS send presets. `/presets/` mostly redirects |
| `apps/cutter/` | Cutter programs and barcodes |
| `apps/mailmerge/` | Mail merge, including Planning Center lists. Gated by `can_use_mail_merge` |
| `apps/estimates/` | Quotes. Prices come only from `apps/estimates/pricing.py` |
| `apps/brand_assets/` | Logo and file library at `/brand-assets/` |
| `apps/tracking/` | Stored per-page cost rates. No public page |
| `templates/` `static/` | UI. Live CSS is `static/css/output.css` |
| `eexpress/` | CUPS queue named EmberExpress that fronts the Fiery. Separate Makefile |
| `mcp/` | MCP server (`fireman_mcp`). Own deps and Dockerfile. Not part of the Django app |

Useful URLs: `/` home, `/jobs/upload/`, `/estimates/`, `/links/` (old `/qr/` redirects here), `/accounts/login/`, `/ping/` returns `pong`, `/admin/`.

## Data and services

Live database is sqlite `data/db.sqlite3`. Media is `MEDIA_ROOT=/mnt/ember-media/media`, not inside the checkout. Secrets are in the gitignored `.env`. Do not print tokens, passwords, or Zipline keys.

User systemd units, from `~/.config/systemd/user/`:

- `fireman-daphne` serves the site on `0.0.0.0:8085`. Logs: `logs/daphne.log`.
- `fireman-celery` runs background impose, preflight, and send work.
- `fireman-mcp` is the MCP process. Its source is `mcp/` in this repo. The host unit still runs the old checkout at `/home/blackhawk/fireman-mcp` until it is switched over.

Django holds imported code and templates until the process restarts. A template or Python change is not on `ember.bhm.li` until `systemctl --user restart fireman-daphne`. That restart interrupts the print UI for a few seconds and ships every uncommitted template in the checkout. Ask before restarting. `make service-restart` also restarts Celery. Do not restart Celery unless the work needs it.

New Tailwind classes are missing until `npm run tailwind:build`. The live server reads `static/css/output.css` directly, so a rebuild does not need `collectstatic`. Prefer classes already in that file. `has-[:checked]` utilities are not built. Use a page `<style>` rule when a state selector is missing.

Tests: `.venv/bin/pytest <path> --no-cov -q`. Lint: `.venv/bin/ruff check` on the files you changed. The full suite has old failures that are not yours. Do not point tests at the live media disk or the live sqlite file. `manage.py` loads `.env`, so an override of `DATABASE_URL` has to be in the environment before Django starts.

## MCP

Agents do not talk to CUPS. They talk to the PrintOps HTTP API, and the MCP server is the only supported door.

The MCP package is `fireman_mcp` in `mcp/` (its own `pyproject.toml`, `requirements.txt`, and `Dockerfile`; image `ghcr.io/cwhit-io/fireman-mcp`). It binds `127.0.0.1:8766` only. This repo publishes it: `core/mcp_proxy.py` forwards `/mcp`, `/login`, `/authorize`, `/token`, `/register`, `/revoke`, and the OAuth `/.well-known/` paths to that port. Everything else stays in Django. Public URL: `https://ember.bhm.li/mcp`. Do not bind the MCP process on a public address. In Docker, the `mcp` compose service runs only with `COMPOSE_PROFILES=mcp`; without it nothing listens on 8766, so set `MCP_PROXY_ENABLED=False`.

Two logins:

1. The MCP process calls Fireman with `Authorization: Bearer` equal to `PRINTOPS_API_TOKEN` (`FIREMAN_API_TOKEN` on the MCP side). `/api/*` and the OpenAPI docs reject anything else.
2. A person connecting to MCP signs in with their Ember username and password (OAuth 2.1 + PKCE). The login check hits `/accounts/login/`.

Tools: `fireman_health`, `fireman_list_jobs`, `fireman_get_job`, `fireman_list_imposition_templates`, `fireman_upload`, `fireman_impose`, `fireman_list_presets`, `fireman_send`, `fireman_upload_and_print`. Standard presets hold the job on the Fiery instead of printing immediately.

## Working agreement

Change only what was asked. Match the surrounding code. Do not invent paper prices, ministry accounts, or GL codes. Do not commit `.env`. Commit and push only when asked. A direct push to `main` is how this repo ships, and the remote may say a pull request was bypassed.
