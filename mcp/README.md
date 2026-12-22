# Fireman PrintOps MCP

MCP server that lets AI agents upload PDFs and queue prints through the **existing** Fireman (PrintOps) app on this host.

It only calls Fireman’s HTTP API. It does **not** talk to CUPS/Fiery itself, does **not** use Brother email-to-print, and must **not** restart `fireman-daphne` / `fireman-celery` unless an operator is applying Fireman API code (bearer auth).

Public hostname: **`https://ember.bhm.li/mcp`**. The process still binds **`127.0.0.1:8766`** and is never exposed directly: Ember's Daphne process reverse-proxies the MCP paths (`core/mcp_proxy.py` in the Fireman repo) from the public hostname to the loopback port. Human MCP login uses the same Ember Django username/password as `/accounts/login/` (`EmailOrUsernameBackend`).

`https://fireman-mcp.bhm.li/mcp` remains published by the tunnel as a second hostname and serves the same server.

Source: the `mcp/` folder of the Fireman repo (`cwhit-io/fireman`). It keeps its own `pyproject.toml`, `requirements.txt`, and `Dockerfile`. CI publishes the image `ghcr.io/cwhit-io/fireman-mcp`; Docker Compose runs it as the `mcp` service when `COMPOSE_PROFILES=mcp`. The paths below that mention `/home/blackhawk/fireman-mcp` describe the dev-1 host install, which still runs from that old checkout.

Live target on this machine:

- Fireman repo: `/home/blackhawk/fireman`
- Daphne: `0.0.0.0:8085` (ember.bhm.li)
- API: Django Ninja “PrintOps API”

## How to run (stdio)

```bash
cd /home/blackhawk/fireman-mcp
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m fireman_mcp
```

This server uses standalone **FastMCP** (`fastmcp>=2.12`) so it can attach `EmberLoginOAuthProvider` (OAuth 2.1 + PKCE + Dynamic Client Registration). Do not switch back to `from mcp.server.fastmcp import FastMCP`.

Default transport is **stdio** (stdin/stdout). That is what local MCP hosts expect. Remote clients use Streamable HTTP at `https://ember.bhm.li/mcp`.

### HTTP / SSE (localhost user unit)

```bash
.venv/bin/python -m fireman_mcp --transport streamable-http --host 127.0.0.1 --port 8766
# legacy:
.venv/bin/python -m fireman_mcp --transport sse --host 127.0.0.1 --port 8766
```

Bind **127.0.0.1 only**. Local Streamable HTTP URL is `http://127.0.0.1:8766/mcp`; the published URL is `https://ember.bhm.li/mcp`.

A **user** systemd unit is installed at `~/.config/systemd/user/fireman-mcp.service` (source: `packaging/systemd/fireman-mcp.service`):

```bash
systemctl --user daemon-reload
systemctl --user enable --now fireman-mcp.service
```

Do **not** install it as a system multi-user unit and do **not** bind `0.0.0.0`.

## Environment

| Variable | Default | Purpose |
|---|---|---|
| `FIREMAN_BASE_URL` | `http://127.0.0.1:8085` | Fireman PrintOps base URL |
| `FIREMAN_API_TOKEN` | required | `Authorization: Bearer …` (same value as Fireman `PRINTOPS_API_TOKEN`) |
| `FIREMAN_API_HEADER` | unset | Optional extra header (`Name: value`) |
| `FIREMAN_TIMEOUT` | `30` | HTTP timeout (seconds) |
| `MCP_HOST` | `127.0.0.1` | HTTP/SSE bind host (never `0.0.0.0`) |
| `MCP_PORT` | `8766` | HTTP/SSE bind port |
| `MCP_TRANSPORT` | `stdio` | `stdio` / `streamable-http` / `http` / `sse` |
| `PUBLIC_BASE_URL` | `https://ember.bhm.li` | Issuer / authorize redirect base for OAuth discovery |
| `PUBLIC_HOSTNAMES` | `ember.bhm.li,fireman-mcp.bhm.li` | Comma-separated hostnames allowed by the HTTP host/origin guard |
| `EMBER_LOGIN_URL` | `http://127.0.0.1:8085/accounts/login/` | Local Ember Django login used to verify username/password |
| `OAUTH_STORE_PATH` | `<repo>/data/oauth_store.json` | Owner-only JSON store for DCR clients + tokens (survives restarts) |
| `FIREMAN_MCP_ALLOW_PRINT` | unset | Smoke-test gate only (see below) |

Copy `.env.example` to `.env` and set `FIREMAN_API_TOKEN` (never commit `.env`). The client fills **unset** process env from that file; systemd `EnvironmentFile` also injects it.

## Cursor / MCP connect snippet

Stdio (recommended):

```json
{
  "mcpServers": {
    "fireman": {
      "command": "/home/blackhawk/fireman-mcp/.venv/bin/python",
      "args": ["-m", "fireman_mcp"],
      "cwd": "/home/blackhawk/fireman-mcp",
      "env": {
        "FIREMAN_BASE_URL": "http://127.0.0.1:8085",
        "FIREMAN_API_TOKEN": "<from fireman-mcp/.env — do not commit>"
      }
    }
  }
}
```

Claude Desktop uses the same `mcpServers` shape in its config file.

Remote client (the published URL):

```json
{
  "mcpServers": {
    "fireman": {
      "url": "https://ember.bhm.li/mcp"
    }
  }
}
```

Local HTTP, bypassing the proxy (stdio equivalent for debugging):

```json
{
  "mcpServers": {
    "fireman": {
      "url": "http://127.0.0.1:8766/mcp"
    }
  }
}
```

Cursor **Add MCP** URL: **`https://ember.bhm.li/mcp`**. Cursor registers via OAuth Dynamic Client Registration, then opens the MCP login page. Sign in with Ember username (or email) and password. Redirect/callback is handled by this server’s OAuth endpoints (`/authorize`, `/token`, `/login`) — there is no Google redirect URI to configure. For a command-line client: `claude mcp add --transport http ember https://ember.bhm.li/mcp`.

## Tools

| Tool | Fireman API | Side effects |
|---|---|---|
| `fireman_health` | `GET /api/hello` (+ `GET /api/openapi.json`) | none; also reports `job_option_support` |
| `fireman_list_jobs` | `GET /api/jobs/` | none (up to 100 jobs) |
| `fireman_get_job` | `GET /api/jobs/{id}` | none |
| `fireman_list_products` | `GET /api/impose/products` | none; products + derived options (cutter profile x paper stock ids) |
| `fireman_upload` | `POST /api/jobs/upload` | creates a PrintJob, queues `process_job_task` (no print) |
| `fireman_impose` | `POST /api/impose/{job_id}/impose` | writes `imposed_file` (no print) |
| `fireman_send` | `POST /api/routing/{job_id}/send` | queues `send_job_task` → Fiery via CUPS |
| `fireman_upload_and_print` | upload, poll, send | same as upload + send |

### Deprecated aliases (lane G compat)

`ImpositionTemplate` and `PrinterProfile` are retired (Option A). Old tool
names and API paths keep working as deprecated aliases so existing clients
never see a 500 or a dangling endpoint:

| Deprecated name | Behavior |
|---|---|
| `fireman_list_imposition_templates` | Alias of `fireman_list_products` (returns products + derived options, with a deprecation note) |
| `fireman_list_printer_profiles`, `fireman_list_presets` | List active PaperStock print presets via `GET /api/routing/printer-profiles` |
| `GET /api/impose/templates`, `GET /api/impose/templates/{id}` | Alias of the product list/read endpoints; unknown id → 404 with guidance |
| `POST /api/impose/templates` | 410 with guidance (template creation cannot map onto Option A) |
| `GET /api/routing/printer-profiles`, `GET /api/routing/presets` | List active PaperStock print presets |
| `POST /api/routing/printer-profiles` | 410 with guidance |
| `template_id` / `printer_profile_id` / `impose_template_id` params on `fireman_upload`, `fireman_impose`, `fireman_send`, `fireman_upload_and_print` | Accepted but refused with a clear error payload (`ok: false`, `side_effects: "none"`) pointing at `product_id` + `cutter_profile_id` + `paper_stock_id`; no side effects |

### Per-job options (exact Fireman enums)

| Param | Values | Tools | Fireman field |
|---|---|---|---|
| `duplex` | `simplex`, `duplex_long`, `duplex_short` | upload, impose, send, upload_and_print | API duplex override values; sets `PrintJob.is_double_sided` for imposition and the per-send `duplex_override` (EFDuplex / `sides=`) |
| `fit_mode` | `cover` (stretch to trim + bleed, default), `center` (actual size, centred in cut size) | upload, impose, upload_and_print | `PrintJob.FitMode` (applied at imposition; the send path always prints actual size, `fit-to-page=false` + `EFScaleToFit=OFF`) |

Fireman (Django Ninja) silently ignores unknown query parameters, so the MCP
checks `/api/openapi.json` first and **refuses** (no upload / impose / send)
when the live API does not declare `duplex` / `fit_mode` for that endpoint.
The Fireman API declares them (the old `docs/fireman-api-job-options.patch`
is merged into `apps/impose/api.py`); an older deployment without them makes
the MCP refuse. `fireman_health` → `job_option_support` shows the live state.

Print path: **Fiery / CUPS** (`fiery_hold`). Not `66494285487@print.brother.com`.

### `fireman_upload`

Exactly one PDF source:

- `file_url` — `https://` direct-download link; the MCP server fetches it server-side. Preferred for remote MCP clients (e.g. via `ember.bhm.li/mcp`). Guards: https only, no `user:pass@`, host must resolve to public IPs (no localhost / RFC1918 / link-local / metadata), every redirect re-checked (max 5), size cap `FIREMAN_MCP_URL_MAX_BYTES` (default 50 MB), timeout `FIREMAN_MCP_URL_TIMEOUT` (default 60 s), body must start with `%PDF`. Query strings are stripped from returned/logged URLs. Use a direct/signed download link, not a share/preview HTML page.
- `file_path` — PDF the MCP host can read
- `pdf_base64` — raw or data-URL base64 (small files only; large payloads exceed remote tool-call limits)
- optional `name`, `product_type` (`business_card`, `postcard`, `rack_card`, `flyer`, `brochure`, `envelope`, `sticker`, `other`) — sent as **query** params, which is what Fireman's upload endpoint reads (form fields are ignored), so they are preserved for every source including `file_url`
- optional `product_id` + `cutter_profile_id` + `paper_stock_id` — one derived product option (ids from `fireman_list_products`); Fireman validates the pairing. Required for impose/send to resolve a JobSpec.
- optional `duplex`, `fit_mode` (see above)

### `fireman_impose`

Imposition only — never sends to a printer.

- `job_id`
- optional `product_id` + `cutter_profile_id` + `paper_stock_id` — one derived product option (ids from `fireman_list_products`; validated first). Omit to impose through the job's currently assigned option.
- optional `duplex`, `fit_mode`
- `wait_seconds` (default 30), `poll_interval` (default 1) — poll until the job leaves `pending`/`processing`

### `fireman_send`

- `job_id`
- optional `duplex` — overrides the stock preset's duplex for this send only

### `fireman_upload_and_print`

Same upload args (`file_url` | `file_path` | `pdf_base64`), plus:

- `wait_seconds` (default 15) — poll job status
- `poll_interval` (default 0.5)
- `product_id` + `cutter_profile_id` + `paper_stock_id` — the derived product option assigned at upload (imposition and send both resolve through it)

**Limitations**

- `send_job_task` **no-ops** (warning in Celery logs) if the job's product option cannot resolve a JobSpec (the paper stock's print preset). Pass the option ids on upload, or use `fireman_impose` first.
- Without a product option, `process_job_task` may leave `status=processing`.
- Queued ≠ printed. Polling only watches Fireman job status, not the Fiery/CUPS queue or paper.
- First real print needs operator / Christian / CoS yes.

## Auth notes

Two layers:

1. **MCP ↔ Fireman** — unchanged. Every PrintOps Ninja `/api/` call sends `Authorization: Bearer $FIREMAN_API_TOKEN` (same value as Fireman `PRINTOPS_API_TOKEN`). This is server-side only; MCP clients never see it.
2. **MCP clients ↔ this server** — **OAuth 2.1 + PKCE**. This process is the authorization server (`EmberLoginOAuthProvider`, based on FastMCP `InMemoryOAuthProvider` with a durable DCR client/token store under `OAUTH_STORE_PATH`). `/authorize` redirects to `/login`. The login form posts username + password; credentials are checked against local Ember Daphne at `EMBER_LOGIN_URL` (default `http://127.0.0.1:8085/accounts/login/`) — the same `EmailOrUsernameBackend` staff use in the browser. Dynamic Client Registration (`POST /register`) is enabled so Cursor can register. Token revocation is enabled. Access tokens stamp `subject` with the Ember username or email entered at login.

HTTP MCP **fail closed**: `EmberLoginOAuthProvider` is always attached. Streamable HTTP will not start without auth. There is no Google OAuth path.

**Do not put secrets in this repo.** Do not invent Ember users. Use existing staff accounts.

Keep the MCP bound to `127.0.0.1:8766`. Do not bind `0.0.0.0`. Public hostname is `ember.bhm.li`, proxied by Ember's Daphne process.

## Smoke test

Read-only by default (hello only):

```bash
cd /home/blackhawk/fireman-mcp
.venv/bin/python scripts/smoke_test.py
.venv/bin/python scripts/smoke_test.py --read-more   # also list jobs + presets
```

Do **not** send a real print job unless:

```bash
FIREMAN_MCP_ALLOW_PRINT=1 .venv/bin/python scripts/smoke_test.py --send-test-job <JOB_UUID>
```

Even then, that only queues `send_job_task`. It still needs a routing preset and operator approval.

## What this project will not do

- Restart, rebuild, redeploy, or stop live Fireman
- Wipe or migrate the production DB
- Invent a second print pipeline
- Bind MCP HTTP to `0.0.0.0` or listen on a public interface (publish it through the Ember Daphne proxy instead)
- Add MCP paths to the Cloudflare tunnel (the Ember hostname already reaches Daphne, which proxies them)
