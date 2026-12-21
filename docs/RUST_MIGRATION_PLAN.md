# Fireman / Ember: Rust Strangler-Fig Migration Plan (Path A → Path B)

This document defines the incremental, reversible **strangler-fig migration** from the current Django + Celery + Redis + Cairo/Poppler stack (**Path A**) to a native Rust engine and Postgres-backed worker architecture (**Path B**), without a big-bang rewrite or downtime for shop staff at `https://ember.bhm.li`.

---

## Guiding Principles

1. **Every step is independently shippable and reversible.** Feature flags (e.g. `EMBER_ENGINE_BIN`), reverse-proxy route seams (`docker/Caddyfile`), and additive SQL tables allow rolling forward or back per workload.
2. **PostgreSQL and the shared media volume are the integration boundary.** Both Django and Rust services read/write plain relational tables, JSON/JSONB columns, and relative paths under `MEDIA_ROOT`.
3. **Preserve press fidelity.** Golden regression fixtures (`scripts/golden_fixtures.py`, `tests/golden/README.md`) verify PDF metadata, preflight rules, and raster output hashes before and after every engine swap.
4. **Shrink runtime dependencies gradually.** Replacing `cairosvg` (`libcairo2`), `poppler-utils` (`pdftoppm`), `pypdf` hot paths, and `reportlab` mail merge removes fragile C/Python glue one bounded subsystem at a time.

---

## Five-Step Strangler-Fig Sequence

```mermaid
flowchart LR
    S1["1. Seams & Contracts<br/>Golden fixtures, Caddy,<br/>plain Postgres/media rules"]
    S2["2. Rust Engine CLI<br/>ember-engine binary<br/>resvg/svg2pdf, qpdf, typst, pdfium"]
    S3["3. Postgres Queue<br/>SKIP LOCKED worker loop<br/>replaces Celery/Beat/Redis"]
    S4["4. Heavy I/O Routes<br/>Uploads, downloads, thumbs,<br/>CUPS/Fiery behind proxy"]
    S5["5. HTMX CRUD Views<br/>askama/maud or Go templ<br/>retires remaining Django views"]

    S1 --> S2 --> S3 --> S4 --> S5
```

### Step 1 — Golden Fixtures, Reverse-Proxy Seam, and Plain Data Contracts *(Milestone 1)*

- **Golden fixture harness:** `scripts/golden_fixtures.py` and `tests/golden/README.md` capture and compare PDF metadata, preflight rule outputs, and optional `pdftoppm` page-render SHA-256 hashes.
- **Reverse-proxy seam:** `docker/Caddyfile` fronts `web:8085` with large-upload support and explicit commented route seams (`/brand-assets/*`, `/thumbnails/*`, `/jobs/upload`, `/api/*`) ready to peel traffic off Django when later steps land.
- **Faster container iteration:** `Dockerfile` uses `uv pip install --system --no-cache -r requirements.txt` while keeping `requirements.txt` intact.
- **Contract lock-in:** Enforce the plain Postgres/JSON/media contracts documented below so nothing new introduces Python-only coupling.

### Step 2 — Standalone Rust Engine Binary (`crates/ember-engine/`) *(Started in Milestone 1)*

- Introduce a single self-contained CLI binary (`ember-engine`) invoked via subprocess with a strict file-path + JSON stdout/stderr contract:
  - **`svg2png`** (`resvg` + `tiny-skia`): replaces `cairosvg.svg2png` in `apps/brand_assets/` without requiring `libcairo2` at runtime (see font-loading notes in `crates/ember-engine/README.md`).
  - **`svg2pdf`** (`svg2pdf` + `usvg`): replaces `cairosvg.svg2pdf` for vector logo downloads, gated behind `EMBER_ENGINE_BIN` so `cairosvg` remains the default fallback until shop SVGs pass visual sign-off.
  - **`qpdf` wrapper** (`qpdf-check` / passthrough): wraps `qpdf` for PDF structural inspection, linearization, and repair under a uniform JSON contract, failing cleanly when `qpdf` is not installed.
  - **`typst` mail merge** (starter template in `crates/ember-engine/templates/address_sheet.typ`): defines the JSON → Typst → PDF contract for USPS Intelligent Mail address sheets as the future replacement for `apps/mailmerge/` ReportLab rendering.
  - **`pdfium` rasterization** *(planned next in Step 2)*: replaces `pdftoppm` (`poppler-utils`) for first-page job thumbnails (`apps/jobs/services.py`) and preflight visual inspection.
- **Django shim:** `apps/brand_assets/` checks `settings.EMBER_ENGINE_BIN` (backed by env var `EMBER_ENGINE_BIN`). When unset, existing `cairosvg` behavior is unchanged; when set, Django shells out to `ember-engine` with temp input/output files and structured error reporting.

### Step 3 — Postgres `SKIP LOCKED` Worker Loop (Replacing Celery, Beat, and Redis)

- Add a plain PostgreSQL job queue table (`ember_job_queue`) and periodic schedule table (`ember_periodic_schedules`) — see the SQL draft in [`docs/sql/job_queue_draft.sql`](./sql/job_queue_draft.sql).
- **Do NOT replace Celery in Milestone 1.** Transition sequence for Step 3:
  1. Ship the SQL migration alongside Celery so Django can dual-write or route selected tasks (`process_job_task`, `generate_job_thumbnail`, `reconcile_printer_status_task`, `purge_old_jobs_task`, `cleanup_qr_logos_task`) via a feature flag.
  2. Run a Rust worker binary (polling `SELECT ... FOR UPDATE SKIP LOCKED` + `LISTEN/NOTIFY` wakeups) against the shared Postgres 18 database and `/mnt/ember-media` mount.
  3. Decommission `worker`, `beat`, and `redis` containers once all task types and Channels/WebSocket notifications are migrated (SSE or Postgres `NOTIFY` replaces `channels-redis`).

### Step 4 — Heavy I/O Routes Behind the Reverse Proxy

- Stand up a Rust HTTP service (`axum`) on the internal Docker network and uncomment route blocks in `docker/Caddyfile` one prefix at a time:
  1. `/brand-assets/*/download/` and `/thumbnails/*` (stateless read + render caching).
  2. `/jobs/upload/` (streaming multipart PDF upload, preflight, and direct write to `MEDIA_ROOT/jobs/originals/`).
  3. `/api/*` PrintOps endpoints and CUPS/IPP Fiery submission (`apps/routing/ipp.py` equivalent).
- Session/auth interop: read the shared PostgreSQL `django_session` table (JSON-serialized sessions) or bearer token (`PRINTOPS_API_TOKEN`) so staff never sign in twice.

### Step 5 — Remaining HTMX CRUD Views

- Port the remaining low-throughput server-rendered HTMX views (job list/detail, imposition templates, estimates, links, mail merge UI) to Rust (`askama` or `maud`) or Go (`templ`) reusing the existing Tailwind stylesheet (`static/css/output.css`), HTMX, and Alpine.js fragments.
- Retire Django admin only after operator CRUD covers all daily workflows (`BrandAsset`, `ImpositionTemplate`, `RoutingPreset`, `CutterProgram`, pricing tables).

---

## Plain PostgreSQL, Session, and Media Contracts

All new code in Django and Rust **must** adhere to these cross-language contracts so Path A and Path B can share the database and filesystem safely:

### 1. JSON-Only Payloads (No Pickled Objects)

- Task payloads, preflight data, and API contracts must be plain UTF-8 JSON (`jsonb` in Postgres).
- Never use Python `pickle` in Celery tasks, cache values, or database fields. (`config/settings/base.py` already enforces `CELERY_ACCEPT_CONTENT = ["json"]`, `CELERY_TASK_SERIALIZER = "json"`, and `CELERY_RESULT_SERIALIZER = "json"`.)
- Every job queue message carries explicit scalar IDs and relative paths, e.g.:
  ```json
  {
    "job_id": "550e8400-e29b-41d4-a716-446655440000",
    "source_path": "jobs/originals/flyer.pdf",
    "imposition_template_id": 12,
    "fit_mode": "cover",
    "is_double_sided": true,
    "pages_are_unique": true
  }
  ```

### 2. Relative Paths Under `MEDIA_ROOT`

- Database columns (`jobs_printjob.file`, `jobs_printjob.imposed_file`, `jobs_printjob.thumbnail`, `mailmerge_mailmergejob.*`, `brand_assets_brandasset.svg_file`) store **relative POSIX paths** beneath `MEDIA_ROOT` (e.g. `jobs/originals/foo.pdf`, `brand_assets/svg/logo.svg`).
- Never store absolute host paths in the database. Both Django and Rust resolve `Path(MEDIA_ROOT) / relative_path` and reject path traversal (`..` or leading `/`).
- Keep container/host bind mount parity (`/mnt/ember-media:/mnt/ember-media`) as configured in `docker-compose.yml`.

### 3. JSON-Serialized Sessions

- Django 6 defaults to `django.contrib.sessions.serializers.JSONSerializer`, storing base64-encoded `{hash}:{json}` in `django_session.session_data` (database-backed sessions).
- Keep `SESSION_SERIALIZER` as JSON and avoid storing non-JSON Python objects in `request.session`.
- When Step 4 services authenticate browser requests behind Caddy, they can verify Django's HMAC signature with `SECRET_KEY` (salt `django.contrib.sessions.SessionStore`) and decode the JSON payload directly from `django_session`, or switch both sides to an opaque session table with `user_id` as an indexed foreign key.

### 4. Plain SQL-Friendly Core Print Tables

- Core print tables (`jobs_printjob`, `impose_impositiontemplate`, `cutter_cutterprogram`, `routing_routingpreset`, `mailmerge_mailmergejob`, `brand_assets_*`, `estimates_*`, `tracking_*`) must remain plain normalized PostgreSQL tables with standard types (`uuid`, `bigint`, `varchar`, `text`, `numeric`, `boolean`, `timestamptz`, `jsonb`).
- **No ORM magic:** Do not introduce `django-taggit` (`GenericForeignKey` / `ContentType` indirection), `django-modelcluster` (in-memory parental cluster serialization), Wagtail page trees, or polymorphic models into core print tables. Note: `django-modelcluster` and `django-taggit` remain in `requirements.txt` only as legacy packages and are not mounted in `INSTALLED_APPS`; they should be removed in a dedicated cleanup PR rather than reused.

---

## Rollback & Operational Safety

- **Brand assets engine (`EMBER_ENGINE_BIN`):** Unset `EMBER_ENGINE_BIN` (or set to empty string) and restart `web` to immediately fall back to `cairosvg`.
- **Reverse proxy (`docker/Caddyfile`):** The `proxy` service is behind an opt-in Docker Compose profile (`--profile proxy`), leaving default `docker compose up` behavior untouched.
- **Database queue (`docs/sql/job_queue_draft.sql`):** Not executed in Milestone 1. When adopted in Step 3, tables are additive and isolated from Celery until cutover is complete.
