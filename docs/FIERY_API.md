# Fiery REST API v5 Routing & Job Attribute Client

Fireman supports a feature-flagged Fiery REST API v5 routing transport (`apps/routing/fiery_api.py`) alongside the existing CUPS (`lp`/`lpr`) path.

**`FIERY_TRANSPORT` defaults to `"cups"`** so production behavior is unchanged until explicitly switched to `"api"`.

## Verified Fiery-C4070 Endpoints

Verified against shop press `Fiery-C4070` (`v3.0`, `AgaliVersion: 5.2.72.00`) over HTTPS (both TLS 1.2 and TLS 1.3 supported):

| Endpoint | Method | Auth | Notes |
|---|---|---|---|
| `/live/api/v5/status` | `GET` | None | Public health check (`data.item.fiery == "running"`) |
| `/live/api/v5/login` | `POST` | JSON credentials | `{"username", "password", "accessrights"}` → `HTTP 200` + `Set-Cookie` (`v4/login` also works as fallback) |
| `/live/logout` | `POST` | Session cookie | Returns `HTTP 201` |
| `/live/api/v5/jobs` | `POST` | Session cookie | Multipart `file` + `attributes[...]` → `HTTP 200` with `data.item.id` (e.g. `A00244361.6B2993A6.1289`) |
| `/live/api/v5/jobs/{id}` | `GET` | Session cookie | Returns job item (`status`, `state`, `queue`, `InputSlot`, `num copies`, etc.) |
| `/live/api/v5/jobs/{id}` | `PUT` | Session cookie | JSON `{"attributes": {...}}` → `HTTP 200` (`attributes: true`); edits persist on re-read |
| `/live/api/v5/jobs/{id}` | `DELETE` | Session cookie | Returns `HTTP 204` (async removal; subsequent `GET` returns `404`) |
| `/live/api/v5/queues` | `GET` | Session cookie | `HTTP 200` |
| `/live/api/v5/papercatalog` | `GET` | Session cookie | `HTTP 200` |
| `/live/api/v5/presets` | `GET` | Session cookie | `HTTP 200` |
| `/live/api/v5/consumables` | `GET` | Session cookie | `HTTP 200` |
| `/live/api/v5/{info,devices,features,jobs}` | `GET` | Session cookie | `HTTP 200` |
| **`/live/api/v4/properties`** | `GET` | Session cookie | **`HTTP 200`** — returns all 375 properties with allowed values and constraints |

> **Important (`v4` vs `v5` for `/properties`):** `GET /live/api/v5/properties` timed out on `Fiery-C4070` (`AgaliVersion 5.2.72.00`). `FieryClient.list_properties()` intentionally calls **`/live/api/v4/properties`** instead of `v5`.

## Live Benchmark (`dev-1` → Fiery Hold Queue)

Measured end-to-end submission latency to the Hold queue on `Fiery-C4070`:

| Payload | Fiery API v5 | CUPS Raw LPD | CUPS `EF604620.PPD` | Speedup |
|---|---:|---:|---:|---:|
| 4.00 MB synthetic PDF | **169.6 ms** median (23.6 MB/s) | 9,109.9 ms | 9,199.1 ms | **54×** faster |
| 16.00 MB synthetic PDF | **562.1 ms** (28.5 MB/s) | 9,135.9 ms | 9,180.4 ms | **16×** faster |
| `Ruth Card Front.pdf` (4.24 MB CMYK) | **171.9 / 187.2 ms** | 9,085 / 9,103 ms | 23,227 / 23,398 ms | **~130×** faster |

## Configuration

Set in `.env` (never commit secrets):

```dotenv
# Default is "cups". Flip to "api" only after completing the rollout checklist below.
FIERY_TRANSPORT=cups

# Shared with apps.tracking (FIERY_HOST is accepted as an alias for FIERY_IP)
FIERY_IP=10.10.96.103
FIERY_API_USER=admin
FIERY_API_PASS=change-me
FIERY_API_KEY=your-fiery-api-access-key
FIERY_VERIFY_SSL=False
```

## Safety Guardrails

1. **Hold-only submission:** `FieryClient.submit_pdf_to_hold()` unconditionally writes `attributes[action]=hold`, `attributes[queue]=hold`, and `attributes[job action]=hold` in the multipart request payload. Passing `print` or `direct` (or non-hold `queue` / `action` / `job action` / `EFRaster=False|PrintNDelete`) via `extra_attributes` raises `FieryValidationError`.
2. **Exact-ID operations only:** `get_job(job_id)`, `update_job_attributes(job_id, attributes)`, and `delete_job(job_id)` validate `job_id` against `^[A-Za-z0-9._-]+$` and reject empty strings, whitespace, `/`, `\`, `?`, `*`, and `..`. Substring or batch deletions are never supported.
3. **Secret hygiene:** `FieryClient` never includes passwords, API keys (`accessrights`), or session cookies in logs, `__repr__`, or `FieryApiError` messages.
4. **Streaming uploads:** `submit_pdf_to_hold()` streams the PDF directly from an open disk file handle rather than loading the entire PDF into RAM.

## Paper Catalog (`pcmid`) and Server Preset (`preset`) Parameters

Fiery API v5 documents `pcmid` and `preset` as job submission parameters
(`POST /live/api/v5/jobs`) and PUT parameters (`PUT /live/api/v5/jobs/{id}`).
`FieryClient.submit_pdf_to_hold()` sends them as top-level multipart fields,
and `FieryClient.update_job_attributes()` sends them as PUT query parameters.
JobSpec-based sends derive `pcmid` from the linked `PaperStock.fiery_pcmid` and
`preset` from the PaperStock print preset (`fiery_preset_id`); the Hold-only
guardrails remain unconditional. Every active PaperStock must be linked to a
Fiery paper catalog entry, and JobSpec resolution/send refuse a stock without a
`pcmid` instead of silently sending attributes only. Media type/weight/color/
print size and sheet dimensions come from the catalog entry (`ppd_settings` +
`Dimension`) populated by the admin lookup or `sync_fiery_paper_catalog`, while
the stock's duplex/color/finishing/options/preset/queue/hold still apply. For
CUPS fallback the equivalent preset adapter maps media identity to the Fiery
PPD keys, including `EFPCMID`.

## Preset Mapping & Unmapped-Option Warnings

`map_preset_to_fiery_attributes(preset, pdf_path=..., sheet_size_pt=..., copies=...)` converts an Ember `RoutingPreset` into Fiery API attributes:

- Sets `EFScaleToFit=OFF` by default to match the CUPS no-scaling policy.
- Derives PPD `PageSize` via `apps.routing.services._page_size_ppd_name` unless already specified by the preset.
- Maps `copies` → `num copies`, `duplex_override` → `EFDuplex`, known PPD keys from `apps/routing/fiery_options.py`, and recognizable `extra_lpr_options` (`key=val` or `-o key=val`, including CUPS aliases `sides`, `fit-to-page`, `copies`, `media`, `ColorModel`).
- Returns `(attributes, warnings)`. Any unrecognized option or blocked Hold override is explicitly appended to `warnings` and logged at `WARNING` level — never silently dropped without notice, and never allowed to override `queue`/`action`.

## Rollout Checklist Before Retiring `docker/cups`

Keep `docker/cups` intact and `FIERY_TRANSPORT=cups` as the default until every item below is verified:

- [ ] **Credentials & health:** Populate `FIERY_API_USER`, `FIERY_API_PASS`, and `FIERY_API_KEY` in the deployment `.env` and confirm `check_fiery_health()` returns `{"ok": True, "fiery": "running"}` via unauthenticated `GET /live/api/v5/status`.
- [ ] **Preset verification on Hold:** Test every active `RoutingPreset` against the Hold queue with `FIERY_TRANSPORT=api`, inspect each landed job in Fiery Command WorkStation (and via `get_job(fiery_job_id)`), and verify `PageSize`, `InputSlot`, `EFMediaType`, `EFDuplex`, `EFColorMode`, `num copies`, finishing options, and zero unexpected `warnings`.
- [ ] **Retry / durability semantics:** CUPS currently provides local spooling if the Fiery is temporarily rebooting or unreachable. Before removing `docker/cups`, add Celery retry/backoff handling (and operator visibility for transient failures) on `send_job_task`.
- [ ] **Remaining `lpr` callers:** Migrate or verify `JobResendView` (`apps/jobs/views.py`) and mail-merge master/address sends (`apps/mailmerge/views.py`, which pass `EFCreateMaster`/`EFUseMaster`) against the API transport, and confirm status reconciliation (`apps/routing/reconcile.py`) matches API-submitted jobs cleanly.
- [ ] **Rollback drill:** Confirm flipping `FIERY_TRANSPORT=cups` + restarting workers immediately restores CUPS routing without data loss or migrations.
