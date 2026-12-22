# Ember Print Engine — Final Model (Option A, lane G complete)

> **Final state (2026-12-22, lane G retirement complete).** The print engine
> is now exactly four tables — **Product**, **ProductCategory**,
> **CutterProfile**, **PaperStock** — plus the PrintJob/MailMergeJob reference
> fields and JobSpec snapshots. The legacy `ImpositionTemplate`, `Size`,
> `PrinterProfile`, `PrintSize`, `CutterProgram`, and `RoutingPreset` tables
> are dropped. Everything below the "Final state" marker is the historical
> stage-by-stage design record, kept for context.
>
> ## Final state summary
>
> - **`Product`** (`apps/impose/models.py`) — one row per final cut size:
>   `name`, `final_width`/`final_height` (points), `category` FK, thumbnail,
>   Canva URL, `is_published`/`is_active`, `allow_mailmerge`, and optional
>   `default_cutter_profile` / `default_paper_stock`. The public `/templates/`
>   page, upload picker, estimates, and mail-merge all read Products.
> - **`ProductCategory`** — grouping for the public page and admin.
> - **`CutterProfile`** (`apps/cutter/models.py`) — geometry only: sheet/cut
>   dimensions as **point columns** (`sheet_width`/`sheet_height`/
>   `cut_width`/`cut_height`; the Size FKs are dropped), bleed, margins,
>   gutters, grid, barcode rect, crease/slit/perforation line lists,
>   `duplo_code`, `duplo_settings`. Populated by `.Jm646`/`.Am646` upload
>   (admin is upload-only; geometry is read-only in the UI).
> - **`PaperStock`** (`apps/estimates/models.py`) — paper identity + local
>   pricing + Fiery media identity (pcmid/catalog attrs) + the **print preset**
>   columns (`duplex`, `color_mode`, `finishing`, `fiery_options`,
>   `extra_lpr_options`, `fiery_preset_id`, `printer_queue`, `hold`) folded
>   from the retired PrinterProfile. Sheet dimensions are point columns
>   (`sheet_width`/`sheet_height`) populated authoritatively from the linked
>   Fiery catalog entry's `Dimension`. Every active PaperStock must have a
>   `fiery_pcmid` (model validation + DB check constraint); press-derived
>   fields (`fiery_*`, `fiery_ppd_settings`, sheet dims) are read-only in admin
>   and populated by the Fiery catalog lookup/selector or the sync command.
> - **Derived options** (`apps/impose/options.py`) pair a Product with the
>   CutterProfiles whose cut dimensions equal the product's final size and the
>   PaperStocks whose sheet dimensions match the cutter's sheet (0.01 pt
>   tolerance). Upload/estimates/mail-merge pick one derived option
>   (cutter_profile + paper_stock).
> - **JobSpec** (`apps/impose/jobspec.py`) — the immutable resolution
>   contract: geometry from the CutterProfile, media from the PaperStock,
>   print settings from the stock's preset (`PrintSpec.source ==
>   "paper_stock"`; older snapshots with `source == "printer_profile"` still
>   replay). Persisted on `PrintJob.job_spec` and replayed on resend.
> - **Retired-URL redirects** (`core/admin_site.py`, `config/urls.py`,
>   `apps/routing/urls.py`, `apps/impose/urls.py`) keep bookmarked legacy
>   admin/template/preset URLs resolving to the Option A screens.
> - **MCP** (`mcp/`) speaks the product-option API: `fireman_list_products`,
>   upload/impose/send take `product_id` + `cutter_profile_id` +
>   `paper_stock_id`.

---

## Historical design record (stages 1–3, pre-retirement)

This document originally captured the target structure/engine proposed in the
2026-12-22 Ember cutter/press/template proposal and the **Stage 1** additive
foundation shipped in this repository. Stage 1 deliberately kept every
existing runtime path working (dual-read / old fields retained) while building
the new data foundation, backfills, admin, and Fiery paper-catalog sync.

## Target model (end state)

There are two independent axes — **geometry** and **paper/print settings** —
joined by a pairing row (the template).

### 1. `Size` — one geometry identity (points)

`apps.impose.models.Size` is the single width/height row shared by `PaperStock`,
`CutterProfile`, and (during the transition) `PrintSize`.

- `name`, `width` (pt), `height` (pt); unique on `(width, height)`.
- Helpers: `label` (`3.5 × 2 in`), `width_in`, `height_in`, `preview_box`.
- **Stage 1 bridge (retired in Stage 2b):** `PrintSize.size` FK mapped every
  existing `PrintSize` row to a `Size` row. `PrintSize` was the staff-facing
  catalogue until Stage 2b moved its presentation metadata (thumbnail, Canva
  URL, category, published, size_type) onto `Size` and dropped the old table.
- Template scalar dimensions that had no `PrintSize` (notably template 26's
  6 × 9 in cut fallback) were captured as `Size` rows **without inventing a
  `PrintSize`**. Template 26's `cut_size` FK stays null.

### 2. `PaperStock` — single paper identity + local pricing

`apps.estimates.models.PaperStock` replaces the hardcoded `STOCKS` tuple.

| Group | Fields |
|---|---|
| Business identity | `key` (unique stable slug, same as old STOCKS keys), `name`, `kind` (`sheet` / `envelope`), `active` |
| Geometry | `sheet_size` FK → `Size` (null for envelopes; no invented envelope dimensions) |
| Local pricing | `cmp_item`, `carton`, `price_per_m`, `core`, `notes` |
| Fiery identity (read-only sync) | `fiery_pcmid`, `fiery_catalog_name`, `fiery_media_type`, `fiery_media_weight`, `fiery_weight_gsm`, `fiery_media_color`, `fiery_print_size`, `fiery_dimension`, `fiery_ppd_settings` (raw catalog `ppd_settings`), `fiery_synced_at`, `needs_manual_mapping` |
| Audit | `created_at`, `updated_at` |

Rules:

- Saved estimate lines keep resolving because `key` preserves the 30 old
  `STOCKS` keys exactly.
- No tray numbers are stored as fields. (The one legacy source note
  `"Was tray 3."` is preserved verbatim as free-text history.)
- **Local pricing is authoritative and is never overwritten by the Fiery
  catalog sync or admin lookup.** The sync writes only press-derived fields
  (`fiery_*`, raw `ppd_settings`, catalog sheet dimensions, `active` for
  unambiguous matches, `needs_manual_mapping`) and never creates or deletes
  `PaperStock` rows.
- **Every active PaperStock must have a `fiery_pcmid`** (`PaperStock.clean()`
  plus DB check constraint `paperstock_active_requires_fiery_pcmid`). Stocks
  without a catalog link are inactive and `needs_manual_mapping=True`; they
  remain valid rows so saved estimate keys/pricing references survive, but
  product options/pickers and send/JobSpec resolution do not expose/accept
  them. Use the admin Fiery catalog lookup to relink or create from the
  catalog.
- A cutter profile/paper stock pairing is valid only when both reference the
  same `Size` (same sheet dimensions in points).

### 3. `CutterProfile` — geometry-only, paper-agnostic

`apps.cutter.models.CutterProfile` absorbs `CutterProgram` and the geometry /
grid / barcode fields previously duplicated on `ImpositionTemplate`.

- Identity: `name`, `duplo_code` (Duplo task number / barcode value),
  `active`, `notes`.
- Geometry (all in points): `sheet_size` → `Size`, `cut_size` → `Size`,
  `bleed`, `margin_top/right/bottom/left`, `gutter_horizontal`,
  `gutter_vertical`, `columns`, `rows`.
- Barcode placement: `barcode_x`, `barcode_y` (bottom-left origin),
  `barcode_width`, `barcode_height`, `print_barcode`.
- Duplo line data: `crease_lines`, `slit_lines`, `perforation_lines` (structured
  JSON lists of line definitions; empty lists by default). See Stage 3 below.
- Duplo job settings (`duplo_settings`, JSON object, validated): marks, slot
  modules/tools/pattern units, machine flags, exact 0.1 mm slitter/cut/crease
  arrays and preserved opaque bytes. Leave `{}` to derive defaults from the
  geometry fields (migration `cutter/0005_cutterprofile_duplo_settings`).
- Stage 1 traceability: `legacy_cutter_program` FK → old `CutterProgram`.
- Validation (`clean()` / `full_clean()`): grid width/height fit the sheet
  including bleed and gutters; positive dimensions; non-negative margins/
  gutters; line fields must be lists.
- It stores **no paper, tray, duplex, color, or routing references**.

Stage 1 decision: `CutterProfile` was added alongside `CutterProgram` rather
than renaming the old table in place, so existing admin/API/code paths and
`ImpositionTemplate.cutter_program` keep working untouched. Old cutter programs
remain until Stage 2.

### 4. `PrinterProfile` — how to print on a `PaperStock`

`apps.routing.models.PrinterProfile` replaces `RoutingPreset` conceptually and
de-duplicates media attributes.

- Identity/state: `name`, `active`, `notes`, `needs_review` (backfill flag).
- Media: `paper_stock` FK → `PaperStock` (nullable where the legacy preset was
  ambiguous). `pcmid` and media type/weight/color/size come from that stock.
- Print settings: `copies` (default 1), `duplex` (`auto`/`simplex`/
  `duplex_long`/`duplex_short`), `color_mode` (`auto`/`color`/`bw`),
  `finishing`, `fiery_options` JSON (validated Fiery PPD options),
  `extra_lpr_options`, `fiery_preset_id` (optional Fiery server preset id),
  `printer_queue`, `hold` (Hold/queue behavior).
- Stage 1 traceability: `legacy_routing_preset` FK → old `RoutingPreset`.
- No geometry and no media/tray duplication. Existing `RoutingPreset` rows
  and runtime paths remain until Stage 2.

### 5. Template pairing

`ImpositionTemplate` gains three nullable FKs while keeping every old field:

- `cutter_profile` → `CutterProfile` (geometry + barcode/task number)
- `printer_profile` → `PrinterProfile` (print settings + paper identity)
- `paper_stock` → `PaperStock` (optional default paper stock for the template;
  a job/estimate may override it when the cutter geometry supports that sheet)

Export/import JSON now serializes these pairing FKs by reference
(`cutter_profile` name, `printer_profile` name, `paper_stock` key) and resolves
them tolerantly like the existing links. Legacy exports without the new keys
preserve existing pairing on overwrite.

Template `clean()` validates that a paired `cutter_profile` and `paper_stock`
share the same sheet dimensions; mismatches are rejected with a field error.

### JobSpec (Stage 2 engine contract, not yet wired)

Everything resolves into one immutable **JobSpec** before preflight/impose/send:

```
JobSpec
  geometry: sheet WxH, cut WxH, margins, bleed, columns/rows, gutters,
            cell rects, barcode rect + duplo_code/task, crease/slit lines
  media:    pcmid, catalog name, media_type/weight/color, sheet size
  print:    duplex, color, copies, finishing, queue/Hold, validated Fiery attrs
```

Pipeline: upload + template (+ optional stock override) → resolve JobSpec
(pure; validates grid fit, stock/sheet match, live v4 Fiery property
constraints) → preflight against geometry → impose with geometry only + stamp
barcode from cutter profile → send with media/print only (`pcmid`/preset or CUPS
fallback) → persist the JobSpec snapshot on `PrintJob` → reconcile/accounting
read the snapshot.

---

## Stage 1 implementation map

### Migrations

| App | Migration | What it does |
|---|---|---|
| `impose` | `0018_size_unification` | Creates `Size`, adds `PrintSize.size`, backfills `Size` from `PrintSize`, canonical stock sheet sizes (including 12×18), and template scalar fallbacks (including template 26 6×9) without creating `PrintSize` rows. |
| `estimates` | `0002_paperstock` | Creates `PaperStock` (schema). |
| `estimates` | `0003_backfill_paper_stocks` | Imports the frozen 30 `STOCKS` entries into `PaperStock` with stable keys, pricing, kinds, sizes, and notes; no tray fields and no invented Fiery identity/pricing. |
| `estimates` | `0009_paperstock_fiery_catalog_link_required` | Adds `fiery_ppd_settings`, `needs_manual_mapping`, and the active-requires-pcmid check constraint; links the 6 unambiguous live-catalog matches, deactivates/marks the remaining 24 local stocks for manual mapping, and leaves pricing/rows intact. |
| `cutter` | `0003_cutterprofile` | Creates `CutterProfile` and backfills profiles from current `CutterProgram` rows, the 60 seeded program codes (current rows win by code), and all `ImpositionTemplate` rows. |
| `routing` | `0006_printerprofile` | Creates `PrinterProfile` and backfills the 6 existing `RoutingPreset` rows, mapping paper stock only where unambiguous and flagging the rest. |
| `impose` | `0019_template_pairing` | Adds `cutter_profile`, `printer_profile`, `paper_stock` FKs and backfills them from legacy cutter/routing links. |

All data migrations are idempotent (`get_or_create` / find-or-create) and use
`RunPython.noop` as reverse.

### Backfill decisions

**Stocks → PaperStock**

- 30 entries, stable keys unchanged, `price_per_m` copied exactly (including
  `None` for `#10 window envelope`), `cmp_item`, `carton`, `core`, `notes` and
  `kind` preserved.
- Sheet stocks map to `Size` rows: 8.5×11 = 612×792, 11×17 = 792×1224,
  12×18 = 864×1296, 13×19 = 936×1368 points. Envelopes leave `sheet_size` null
  because the source only says `"envelope"`; no envelope dimensions were
  invented.

**CutterProfile**

- One profile per current `CutterProgram` row (carrying its `duplo_code` and
  barcode fields), plus profiles for the 20 seeded standard codes not currently
  in the DB (so the full 60-program seed list is represented without mutating
  the old `CutterProgram` table).
- Every existing `ImpositionTemplate` row backfills geometry from its effective
  sheet/cut size, bleed, margins, and grid. Templates with no legacy cutter
  program are matched by exact profile name (template 26 → code `049`
  profile, template 28 → code `056` profile); the two remaining template-only
  rows (`Program Inserts`, `Normal Letter (8.5x11)`) get their own profiles.
- Barcode precedence matches live behaviour: when a template links a
  `CutterProgram`, the program's width/height win and non-blank `barcode_x/y`
  override the template fallback; template-only rows keep the template's
  barcode rectangle. Template 26's scalar 6×9 cut is a `Size` row; its
  `PrintSize` FK remains null and no `PrintSize` row is created.

**PrinterProfile**

| Legacy `RoutingPreset` | Paper stock mapping | Rationale |
|---|---|---|
| `12x18 Cover` | `12x18-80-blazer-cover` | Only 12×18 cover stock |
| `Program Inserts` | `11x17-60-omnilux` | Only 11×17 stock |
| `8.5x11` | `8.5x11-60-omnilux` | Legacy `InputSlot=Tray2` uniquely matches legacy STOCKS tray 2 (tray value not stored) |
| `13x19 Cover` | `null`, `needs_review=True` | Several 13×19 cover stocks match the options |
| `13x19 Text` | `null`, `needs_review=True` | Several 13×19 stocks match the options |
| `Print to PDF (Debug)` | `null`, `needs_review=True` | PDF debug queue, not a press profile |

`duplex`/`color_mode` are derived as hints from `EFDuplex`/`EFColorMode` while
the original `fiery_options` are copied verbatim. `printer_queue` is preserved;
`hold` is derived from the queue name (Hold queues true, PDF debug false).

**Template pairing**

- `cutter_profile` backfilled from the legacy cutter program profile, else the
  exact-name profile (covers the 4 templates without a legacy cutter program,
  including template 26's scalar fallback).
- `printer_profile` backfilled from the template's routing preset's profile.
- `paper_stock` backfilled from the printer profile's mapped stock when
  present; left null whenever the paper stock was ambiguous (no guessed links).

### Fiery paper catalog sync

Read-only management command and Celery task (uses the existing
`FieryClient.list_paper_catalog()`, never a direct `/live/api` call):

```sh
.venv/bin/python manage.py sync_fiery_paper_catalog --dry-run
.venv/bin/python manage.py sync_fiery_paper_catalog
.venv/bin/python manage.py paper_catalog_shadow_report
.venv/bin/python manage.py paper_catalog_shadow_report --json
.venv/bin/python manage.py paper_catalog_coverage
.venv/bin/python manage.py paper_catalog_coverage --json
```

`apps/estimates/paper_catalog.py` parses catalog entries (`ppd_settings`
`EFPCMID`/`EFMediaType`/`EFMediaWeight`/`EFMediaColor`/`EFPrintSize`, catalog
`name`, `Weight`, `Dimension`) and matches conservatively:

- kind must match (sheet vs envelope);
- sheets must match exact dimensions (orientation tolerant), pound weight
  (`80#` etc.), paper class (text/cover when known), finish
  (gloss/satin/plain when known), and color (only white catalog entries
  currently exist, so colored stocks do not match);
- envelopes match their size token (`A-9`/`#9`/`#6-3/4`, etc.);
- a pair is synced only when **one local stock and one catalog entry match each
  other uniquely**. Multiple local stocks sharing a catalog entry (e.g. A-6
  Lynx vs A-6 Wove, or 13×19 100# Blazer Satin vs Platinum Silk) and
  orientation duplicates (`8.5x11` vs `8.5x11S` Letter/LetterR) are reported as
  ambiguous instead of being linked.
- `sync_fiery_paper_catalog` populates all press-derived fields (`fiery_*`,
  raw `fiery_ppd_settings`, catalog `Dimension` -> `sheet_width`/`sheet_height`,
  `fiery_synced_at`), activates unambiguous matches, refreshes already-linked
  stocks from the current catalog by pcmid (including manual/ambiguous links),
  and never touches local pricing/identity/print preset or deletes rows.
  Stocks that remain without a pcmid are set inactive with
  `needs_manual_mapping=True`; existing links whose catalog entry disappears
  are reported as `missing_catalog` and left intact.
- Catalog `ppd_settings` map to media type (coated / plain / envelope), media
  weight bucket (thickness), media color, and print size; `Dimension` is
  orientation-normalized in points and is authoritative
  for cutter-profile pairing. Stock print settings (duplex, color mode,
  finishing, fiery options, preset, queue, hold) still apply on send. Send
  maps top-level `pcmid` plus the matching media attributes and validates
  against cached/live Fiery v4 properties.
- The shadow report lists matched pairs, ambiguous stocks with candidate
  catalog entries, unmatched local stocks with near-miss possible candidates
  and mismatch reasons, unmatched catalog entries (with possible local stocks),
  a local pricing drift check against the approved rate sheet, and pcmid
  coverage (`with`/`without` pcmid lists). `paper_catalog_coverage` gives the
  fast coverage check/list.

Celery task: `apps.estimates.tasks.sync_fiery_paper_catalog_task` (optional
`dry_run=True`). It is not added to Celery Beat yet so it stays manual/read-only.

### Admin (cohesive `ImpositionTemplate` card style)

- **Paper stocks** (`/admin/estimates/paperstock/`): grouped cards; sync-status
  badge (`Synced` / `Linked (inactive)` / `Needs manual mapping` / `Inactive`)
  and read-only press-derived fields (pcmid/catalog attrs, raw
  `fiery_ppd_settings`, authoritative sheet dimensions). A Fiery catalog lookup
  selector on add/change searches by pcmid, catalog name, dimension, weight,
  media type, or color (live press with cached fallback) and populates/relinks
  every press-derived field without touching local pricing. A "Create from
  Fiery catalog" changelist action/lookup page prefills a new stock from an
  entry. The change form shows the current mapping and collision warnings when
  multiple stocks share a pcmid. If the press/catalog cache is unavailable the
  admin shows a clear error and still allows local edits (no 500). Editable
  local fields remain key/name/kind/pricing/core/notes/active plus the print
  preset; duplicate action/button copies local pricing and the mapping.
- **Cutter profiles** (`/admin/cutter/cutterprofile/`): grouped geometry +
  barcode + line-list cards, live geometry preview, fit-grid helper, duplicate,
  and fast pairing:
  - `Pair into template` select on the profile form saves the profile and sets
    `template.cutter_profile` in the same save.
  - `New cutter profile` object tool on the template edit page opens the
    profile add form prefilled from that template (including legacy cutter
    program barcode precedence and `pair_template` preselected).
  - `Start from a template` / `Duplicate a profile` quick selects on add.
- **Printer profiles** (`/admin/routing/printerprofile/`): grouped cards using
  the existing Fiery PPD option widget, linked-paper identity badge, queue/Hold
  behavior, duplicate action/button, legacy preset traceability.
- **Template pairing** (`/admin/impose/impositiontemplate/`): new
  "Print engine pairing" card with cutter profile, printer profile, default
  paper stock; old geometry/barcode/routing fields remain visible for Stage 1.
- **Sizes** (`/admin/impose/size/`): simple geometry list/admin.

---

### Option A curation command (`curate_products`)

`manage.py curate_products` applies the Option A audit's data curation to the
Stage 1 models. It is **dry-run first**: the default mode builds the plan
read-only (no writes, not even a rolled-back transaction) and prints the
exact changes; `--apply` commits them in one transaction; `--json` emits the
full plan (changes, warnings, info, counts). The plan is idempotent — a
second run plans zero changes. No rows are ever deleted, and local pricing /
Fiery catalog identity columns are never touched.

What it does (audit sections 1.5, 3, 5):

- **Archives** the 10 listed test/duplicate/one-off `CutterProfile`s
  (id-based with a name-verification guard and a job-history safety skip):
  `active=False` plus `is_published=False` on the paired templates.
- **Products**: merges orientation-flipped duplicate `Product` rows (one
  active product per orientation-normalized final size; the duplicate is
  deactivated, never deleted), sets `is_published` from the published-`Size`
  match (0.01 in tolerance, either orientation), fills NULL categories
  (published Size → majority template category →
  `infer_product_category_name`; ambiguous stays NULL with a warning),
  renames dims-style product names to the published Size name, and sets
  `default_cutter_profile` / `default_paper_stock` only where unambiguous
  (exactly one active profile with a matching stock; stock from the paired
  template's default, sheet-verified).
- **PaperStock print presets**: clones the sheet-class `PrinterProfile`
  preset (8.5×11 / 11×17 / 12×18 / 13×19 sources) onto active sheet stocks
  with no mapped non-debug profile, with `InputSlot=Tray2` → `AutoSelect`
  and, for Fiery-synced stocks, `EFMediaType` / `EFMediaWeight` taken from
  the stock's own catalog columns. Unsynced stocks are cloned with a
  review warning. `13x19 Text` and `Print to PDF (Debug)` are never clone
  sources and stay unpaired/flagged.

Reported but **not** applied (decisions pending with the runtime/UI lanes or
the shop): the 9-profile hide list (needs a `hidden_from_picker` schema
flag), the 3 profile name/geometry mismatches (names feed option labels),
and the template default-stock vs printer-profile-stock mismatch (audit
gotcha 12). Also note `derive_option_groups` currently matches cut dims with
exact orientation, so profiles whose cut orientation differs from their
product's canonical orientation resolve options through their
exact-orientation product until the runtime lane normalizes orientation.

---

### Stage 2a implementation map (runtime cutover)

Stage 2a keeps the legacy tables/fields as fallback but makes the new model
authoritative at runtime:

- **JobSpec resolver** (`apps/impose/jobspec.py`): pure
  `resolve_job_spec(template, paper_stock_override=None)` returns an immutable
  `JobSpec` with geometry/media/print sections, cell rects, barcode/duplo/line
  data, and validated Fiery attributes. It validates grid fit, cutter/stock
  sheet-size agreement, and (when live/cached `v4/properties` are available)
  Fiery property values/constraints. `PrintJob.job_spec` stores the snapshot on
  upload/impose/send; resend/reprint replays the snapshot.
- **Imposition** (`apps/impose/services.py`): `get_template_effective_margins`
  and `impose_from_template` read geometry, gutters, barcode rect, duplo code,
  `print_barcode`, and line lists from `CutterProfile`; legacy template fields
  are a logged fallback only when `cutter_profile` is null. Admin template
  edits and model saves mirror CutterProfile geometry into the legacy duplicate
  columns until Stage 2b retires them. Mail merge geometry/send paths use the
  same resolver/imposition helpers.
- **Send** (`apps/routing/services.py`, `fiery_api.py`): Fiery attributes come
  from the stock's print preset (copies, duplex, color, finishing, fiery
  options, extra lpr options, preset id, Hold/queue) and media identity from
  its `PaperStock` (`fiery_pcmid` + catalog media attrs/ppd_settings).
  `pcmid` and `preset` are sent as the top-level Fiery API submit fields / PUT
  query parameters; CUPS fallback uses an equivalent preset adapter
  (`EFPCMID` + media/print options). JobSpec resolution and send refuse a stock
  without a pcmid (clear error, no silent attributes-only fallback).
- **Profiles** (`routing/0007_resolve_printer_profiles`): `13x19 Cover` is
  deterministically linked to `13x19-130-finch-cover` (13x19 Plain 301_350);
  `13x19 Text` (no local 13x19 80# cover stock) and `Print to PDF (Debug)`
  remain `needs_review=True` with notes. No pricing is invented.
- **Estimates/jobs/tracking**: estimates forms/views/pricing read active
  `PaperStock` rows (keys/grouping/custom path/None-price semantics and formula
  unchanged); `Estimate.paper_stock`, `PrintJob.paper_stock`, and
  `PrintLog.paper_stock` are nullable links; `PrintLog` links from the JobSpec
  snapshot or a unique conservative media match.
- **Job paper-stock selection**: upload (web) and upload API accept an optional
  paper stock (validated against cutter sheet size), job detail can change it,
  and the template/profile default is used when none is chosen.
- **Verification command**: `manage.py print_engine_parity [--json]
  [--live-fiery]` is read-only and reports 17-template geometry parity, 30
  PaperStock/rate-sheet parity, preset/profile resolution state, and saved
  estimate stock resolution.

### Stage 2b implementation map (legacy retirement + admin/UI consolidation)

Stage 2b makes the pairing model the only runtime structure and retires the
legacy tables/fields after a dev-1 data audit.

**Admin/UI**

- `ImpositionTemplate` admin is now a clean pairing screen: name, product
  category, notes, `cutter_profile`, `printer_profile`, optional default
  `paper_stock`, and publishing/mail-merge flags. No geometry, barcode, cutter
  program, routing preset, or manual fallback fields remain on the template.
  The live layout preview reads the selected `CutterProfile` (with its full
  geometry, grid, barcode rect, and duplo code). Fast flows stay: `New cutter
  profile` prefilled from the template, `Duplicate cutter profile` (duplicates
  the paired profile and re-pairs it into the template on save), duplicate
  template, and `Start from an existing template`.
- `CutterProfile` admin keeps its live geometry preview, duplicate, pair into
  template, and start-from-template/profile helpers. `CutterProgram` admin is
  retired; `/admin/cutter/cutterprogram/...` redirects to the cutter profiles
  changelist. API `/api/cutter/programs` is replaced by `/api/cutter/profiles`.
- `PrinterProfile` admin stays as the print settings screen. `RoutingPreset`
  admin is retired; `/admin/routing/routingpreset/...` redirects to printer
  profiles. API adds `/api/routing/printer-profiles` (GET/POST) and
  `/printer-profiles/options`; `/api/routing/presets` and `/presets/options`
  remain hidden legacy aliases returning PrinterProfile data. Send API/UI takes
  `printer_profile_id`.
- `PrintSize` is retired and its presentation metadata (`thumbnail`,
  `canva_template_url`, `category`, `is_published`, plus `size_type`) now lives
  on `Size`. `/admin/impose/printsize/...` redirects to the unified `Size`
  admin. The public `/templates/` page and PDF template downloads read
  published cut/both `Size` rows; size presentation import/export uses the
  `sizes` key and still accepts legacy `print_sizes` files. Resizing a `Size`
  validates linked `CutterProfile` grids (and refuses invalid resizes).
- Upload/detail/job APIs, job admin reroute, estimates, mail merge, template
  JSON export/import, and MCP use the pairing model. Template JSON export is
  version 2 and carries pairing references (`cutter_profile`,
  `printer_profile`, `paper_stock`, `product_category`); import still accepts
  legacy `cutter_program` / `routing_preset` keys (mapped to profiles by
  name/duplo code), ignores legacy flat geometry, and preserves existing links
  on overwrite when a reference is unresolved.

**Data audit before dropping (dev-1)**

- All 17 templates had a paired `CutterProfile`; 0 cutter/stock sheet-size
  mismatches (template default stock and printer profile stock); every saved
  canonical `Size` pairing validated via `resolve_job_spec`.
- `Estimate` table on dev-1 had 0 saved estimates/lines; the audit/parity
  command still verifies every historical estimate line `stock_key` resolves to
  a `PaperStock`.
- All 44 existing `PrintJob` rows had templates; all resolved a `JobSpec`
  through `job_spec_from_job`. `PrintJob.printer_profile` carries intentional
  per-job overrides (dev-1 had none that differed from the template).
- All 17 templates imposed identically: `resolve_job_spec` geometry and
  barcode/duplo values matched the legacy template scalar layout with 0 drift
  before dropping. Golden layouts are committed in
  `tests/golden/template_layouts.json` and checked by tests and
  `manage.py print_engine_parity`; the frozen approved rate sheet is
  `apps/estimates/rate_sheet_2026-11-04.json` (audit only).

**Needs-review PrinterProfiles (explicitly handled, no invented links)**

- `13x19 Text`: the legacy options (13x19, CoatedMatteOffset, 177_216 gsm) have
  only a Fiery catalog candidate and no local matching `PaperStock`. It stays
  `paper_stock=None`, `needs_review=True`, with no guessed pricing/paper link.
  JobSpec supports a nullable paper stock: profile `fiery_options` still carry
  media attributes, a warning is recorded, and a job can still use a valid
  per-job `paper_stock` override. Follow-up is to add a real local 13x19 text
  stock if purchasing wants to price it.
- `Print to PDF (Debug)`: a debug queue profile (`printer_queue="PDF"`,
  `hold=False`, `paper_stock=None`, `needs_review=True`). Nullable paper stock
  and non-Hold queues are accepted; the Fiery API transport is Hold-only and
  logs its existing warning when `hold=False`.
- Templates `S13_6x9_4up_Half_Crease_Bleed` (26) and
  `S13_5.5x8.5_Crease_A9_Wide` (28) have no paired `PrinterProfile` (they had
  no legacy routing preset either). Their imposition works through
  `CutterProfile`/`Size` — template 26's 6x9 cut is a `Size` row with no
  invented `PrintSize` (unpublished in the catalogue). Sending those templates
  is blocked until staff pair a `PrinterProfile` in admin.

**Migrations**

| App | Migration | What it does |
|---|---|---|
| `impose` | `0020_stage2b_presentation` | Adds presentation fields to `Size` and copies metadata from `PrintSize`; template-only sizes (e.g. 6x9) are marked unpublished with inferred `size_type`. |
| `jobs` | `0012_stage2b_presentation` | Adds `PrintJob.printer_profile` and preserves intentional legacy per-job routing overrides. |
| `impose` | `0021_drop_legacy_print_engine` | Removes template geometry/barcode/columns/print_barcode/cut_size/sheet_size/cutter_program/routing_preset fields and deletes `PrintSize`. |
| `jobs` | `0013_drop_legacy_print_engine` | Removes `PrintJob.cutter_program` and `PrintJob.routing_preset`. |
| `cutter` | `0004_drop_legacy_cutter_program` | Removes `CutterProfile.legacy_cutter_program` and deletes `CutterProgram`. |
| `routing` | `0008_drop_legacy_routing_preset` | Removes `PrinterProfile.legacy_routing_preset` and deletes `RoutingPreset`. |

**Runtime changes**

- `apps/estimates/pricing.py` no longer contains `STOCKS`, `STOCKS_BY_KEY`, or
  static point-to-size maps. Runtime pricing reads active `PaperStock` rows;
  stock size tokens and labels are derived from point dimensions, and
  `stock_size_for_sheet` uses that derivation.
- `apps/impose/jobspec.py` reads geometry only from `CutterProfile` and print
  settings only from `PrinterProfile` (template pairing or job override). Missing
  cutter profiles raise `JobSpecError`; there is no legacy scalar or routing
  preset fallback. `PrintSpec` snapshots no longer carry legacy preset fields.
- Every send path (`send_job_task`, job resend view/API, mail merge gang-up and
  address sends) resolves a `JobSpec`, persists it, and requires a paired
  `PrinterProfile`; no legacy preset fallback remains.
- Public templates page, public PDF template downloads, upload size cards, job
  detail geometry, estimates stock checks, mail merge pickers, and MCP all use
  unified `Size`/pairing data. MCP adds `fireman_list_printer_profiles`, takes
  `printer_profile_id` on upload/send/upload-and-print, and keeps
  `fireman_list_presets` as a deprecated alias.

**Verification**

- `manage.py print_engine_parity [--json] [--live-fiery]` verifies golden
  geometry parity, approved rate-sheet pricing, template/cutter/stock sheet
  matches, documented needs-review exceptions, estimate stock resolution, and
  job JobSpec resolution.
- `tests/golden/test_golden_fixtures.py` remains the synthetic preflight/PDF
  harness; `apps/impose/tests/test_golden_layouts.py` checks all 17 golden
  template layouts.

### Stage 3 implementation map (Duplo DC-646 `.Jm646` end-game)

Stage 3 makes the CutterProfile the single source for cutter geometry and
barcode/task number from upload through imposition and `.Jm646` export. It
adds no database migration.

**Geometry derivation (`apps/cutter/duplo_geometry.py`)**

- Converts CutterProfile geometry from PDF points to Duplo DC-646 **0.1 mm
  units by truncation**, matching the observed PC Controller sample (e.g.
  0.375 in = 27 pt → 95.25 → 95). `duplo_units_to_clean_points()` maps decoded
  units back to 1/64 in or 0.001 in point values that re-encode to the exact
  same unit (no 0.1 mm drift from the 3-decimal `CutterProfile` fields).
- Derives **longitudinal cuts/slits measured from the right edge** (outer
  right/left trims plus inner cell-boundary cuts) and **transverse cuts
  measured from the lead edge** (outer lead/trailing trims plus inner
  cell-boundary cuts) from the same `resolve_profile_geometry()` math used by
  imposition (`resolve_geometry` now delegates to it).
- Derives default **crease lines at each row's midpoint** measured from the
  lead edge. Explicit `crease_lines` override them:
  - `{"position": 351}` (points from the lead edge), or `position_pt`,
    `position_in`, `position_mm`, `position_units` (0.1 mm),
  - `{"row": 0, "fraction": 0.5}` / `{"row": 0, "at": "midpoint"}` for a
    computed cell-row position,
  - `{"enabled": false}`, `{"disabled": true}`, `{"mode": "none"}`, or
    `"none"` to explicitly emit **no** creases.
- Explicit `slit_lines` override the full longitudinal cut set (points from
  the right edge, same position keys); `perforation_lines` accept
  `orientation: "transverse" | "longitudinal"` plus position keys.
- Consistency validation (`validate_duplo_profile` / `derive_duplo_layout`)
  reports checks for:
  - sheet/cut sizes present and positive,
  - grid fits the sheet including bleed and gutters,
  - derived longitudinal line count/positions match columns, and transverse
    line count/positions match rows (custom overrides are validated in-bounds
    and flagged when they differ from the grid),
  - crease lines valid / midpoint count matches rows,
  - Duplo task number valid **1–250** and barcode value equals the stamped
    task number (an optional `stamped_barcode_value` lets callers prove
    equality with the imposed barcode),
  - barcode placement inside the sheet (or warning when overlay is on but
    `barcode_x`/`barcode_y` are unset),
  - `.Jm646` line capacity and ASCII job name (≤30 chars, writer truncates
    longer names with a warning).
- Shared helpers `profile_task_number()` / `profile_barcode_value()` are used
  by both imposition/barcode stamping (`apps/impose/services.py`,
  `core/services.py`, mail merge) and the `.Jm646` codec. Only a valid 1–250
  task code is ever stamped as a barcode; an invalid/blank code logs a warning
  and stamps no barcode.

**Confirmed format map (2026-12-22 ground-truth correction)**

The earlier Stage 3 map was inferred from one sample (`0x006c` was read as a
chunk marker, `0x0101`/`3`/`2`/`4` as chunk tags, `0x102` as a task number, and
the duplicated sheet-length words as duplicates) and was wrong in several
places. The shop's `jobs.Am646` (250 × 696-byte records) was correlated against
all 69 active rows of `jobs.CSV` (jobs 1–64, 240, 247–250; the other 181 slots
are empty zero records). The standalone `.Jm646` sample is the same 696-byte
record layout, not a different container.

All words are little-endian unless noted. **The job/task number (1–250) is
repeated as a 16-bit word at all five block starts:** `0x000`, `0x0BE`,
`0x0FE`, `0x1BC`, `0x23A`. There is no magic `0x006c` marker; the earlier
sample's repeated `0x006c` is job/task **108** (the filename prefix `0003` is
not the job number).

| Offset | Size | Field | Encoding / evidence |
|---|---|---|---|
| `0x000` | 2 | job/task number | Repeated at all 5 block starts; `0` = empty Am646 slot; range 1–250 |
| `0x002` | 2 | lock | 0 in all 69 ground-truth rows; CSV `Lock` blank (unconfirmed) |
| `0x004` | 2 | sheet length | CSV `Length`, 0.1 mm |
| `0x006` | 2 | sheet width | CSV `Width`, 0.1 mm |
| `0x008` | 1 | side mark | CSV `Side Mark`, 0.1 mm byte (e.g. 3.0 mm → 30) |
| `0x009` | 1 | lead mark | CSV `Lead Mark`, 0.1 mm byte |
| `0x00A`–`0x019` | 16 | Slitter1–8 | 8 × u16, 0.1 mm from right edge; channel slots match CSV Slitter order exactly |
| `0x01A`/`0x01C` | 4 | reserved | Zero in all ground-truth rows; preserved as opaque when non-zero |
| `0x01E`–`0x04F` | 50 | Cut1–25 | 25 × u16, 0.1 mm from lead edge, ascending order. CSV has Cut1–30 columns; Cut26–30 have no slot in this record and were always zero |
| `0x050`–`0x077` | 40 | Crease1–20 | 20 × u16, 0.1 mm from lead edge, ascending order (CSV Crease1–20) |
| `0x078`–`0x07F` | 8 | reserved | Zero in all ground-truth rows; preserved as opaque |
| `0x080` | 1 | machine flags 1 | bit0 Air Knife (1=Enable); bits1–2 Fan Register (1=Min, 2=Mid, 3=Max); bit4 Slitter Guide (1=Enable); bits6–7 Crease Depth (1=Mid, 2=Max); bits3/5 reserved |
| `0x081` | 1 | machine flags 2 | bit1 Speed (1=Fast, 0=Slow); bits4–5 Cut Trim Setting (1=Full Bleed mode, 3=Process All; bit4 is set in both observed modes) |
| `0x082` | 1 | Auto Trail Cut | 0=Disable, 1=Enable |
| `0x083` | 1 | reserved | Zero in ground truth; opaque when non-zero |
| `0x084`–`0x0BD` | 58 | job name | ASCII, NUL-padded; CSV `JOB Name` (ground truth max 30 chars) |
| `0x0BE` | 2 | job/task number repeat | Block B header |
| `0x0C0`/`0x0C1` | 2 | opaque flags `c0`/`c1` | Observed 0/1 each (values 0x0000/0x0001/0x0100/0x0101); meaning unresolved, preserved |
| `0x0C2` | 2 | lead trim | 0.1 mm from lead edge; 0 when no lead trim cut |
| `0x0C4` | 2 | right trim | 0.1 mm from right edge; equals Slitter1 (0 when absent) |
| `0x0C6`/`0x0C8` | 4 | finished cell width / length | 0.1 mm |
| `0x0CA`/`0x0CB` | 2 | columns / rows | bytes: cards across / cards along |
| `0x0CC` | 1 | column gutter mask | bitmask of internal column boundaries that have a two-cut gutter (0 when shared cuts) |
| `0x0D0` | 1 | row gutter mask | bitmask of internal row boundaries that have a two-cut gutter (e.g. 7 row gaps → 127) |
| `0x0D2`–`0x0E5` | 20 | reserved | Zero in ground truth; opaque when non-zero |
| `0x0E6`/`0x0E8` | 4 | duplicate sheet length words | Equal sheet length in all 69 rows; purpose unresolved but written deterministically |
| `0x0EA`–`0x0FD` | 20 | reserved | Zero except `0x0EC=20` on job 57; preserved opaque |
| `0x0FE` | 2 | job/task number repeat | Block C (Slot2) header |
| `0x100` | 2 | Slot2 module code | 1=Standard Module, 2=Slitter Module, 3=CPM Module, 6=RTM Module |
| `0x102`/`0x103` | 2 | Slot2 Tool L/R flags | bytes 1=Micro, 0=Perf. (RTM) or N/A; old "task number" reading was actually this tool flag |
| `0x104`–`0x1BB` | — | Slot2 module payload | Module-specific X/Y pattern positions (below); unused bytes opaque |
| `0x1BC` | 2 | job/task number repeat | Block D (Slot3) header |
| `0x1BE` | 2 | Slot3 module code | 2=Slitter Module, 6=RTM Module |
| `0x1C0`/`0x1C1` | 2 | Slot3 Tool L/R flags | bytes (1=Micro, 0=Perf./N/A) |
| `0x23A` | 2 | job/task number repeat | Block E (Slot4) header |
| `0x23C` | 2 | Slot4 module code | 4=Slitter Module (all 69 rows) |
| `0x23E`/`0x23F` | 2 | Slot4 Tool L/R flags | bytes (all N/A in ground truth) |

Slot pattern field layouts (relative to block start; all u16 0.1 mm):

- **Slot2 CPM module (code 3):** `X1-1..X1-12`, `X2-1..X2-12`, `X3-1..X3-12`,
  `X4-1..X4-12` start at `+0x0A` (48 words, CSV SLOT2 X1-1..X4-12), then
  `Y1..Y24` start at `+0x6A` (CSV SLOT2 Y1..Y24). Confirmed by jobs 12, 27,
  39, 41, 42 (X1-1/X1-2 and Y1–Y4 nonzero).
- **Slot2 RTM module (code 6):** `X1-1..X1-12` start at `+0x0E`, then `Y1..Y24`
  start at `+0x26`. Confirmed by jobs 11, 13, 29, 54 (X1-1/X1-2 and Y1–Y4).
- **Slot3 RTM module (code 6):** block-relative layout is the same as RTM:
  CSV `X1-R`, `X1-L`, `X2-R`, `X2-L` are the first four X words at
  `+0x0E..+0x14` (observed X1-R/X1-L), and `Y1..Y24` start at `+0x26`
  (observed Y1–Y8). Confirmed by job 12.
- **Standard/Slitter modules and Slot4:** no pattern fields were nonzero in the
  ground truth; Slot4 X/Y columns were all zero and their encoding is
  unconfirmed.

Action/CSV-only fields not separately encoded in the record (stored in
`duplo_settings` with defaults and rejected for non-default export):
CSV `Fold Type`/`Fold1–3` (always `No fold`/0), `Side Blow Fan` (always `Off`),
`REG. Mark` (always `Disable`), `REG. Mark Spec` (always `Standard`),
`Cut26–30`, and `Lock`. `Perf.` vs `N/A` tool labels share flag byte 0 for their
respective module types; the module code disambiguates them.

**Sample correction.** Re-parsing the earlier 13 × 19 `.Jm646` sample with the confirmed map gives: job/task
**108** (not 1), sheet 13 × 19 in (330.2 × 482.6 mm), 2 × 2 6 × 9 in cells,
0.375 in trims, 0.25 in gutters, Slitter slots `(95, 3206, 1619, 0, 1682, 0, 0,
0)` = [0.375, 12.625, 6.375, unused, 6.625, …] in from the right, Cut slots
[0.375, 9.375, 9.625, 18.625] in from lead, Creases [4.875, 14.125] in,
Slot2=CPM Module (Tool L=Micro, R=N/A), Slot3=Slitter, Slot4=Slitter, machine
settings Air Knife Disable / Fan Min / Slitter Guide Disable / Crease Depth Max
/ Speed Fast / Full Bleed mode / Auto Trail Cut Enable, and flags `c0=1,c1=1`.

**Codec (`apps/cutter/duplo.py`).** `parse_duplo_file` / `parse_duplo_record`
read a 696-byte record, validate that the five job-number words agree and are
1–250, decode every field above, and collect non-zero unknown bytes into
`opaque_bytes`/`unknown_fields`. `parse_am646_file` reads a multi-record
`.Am646` (returning empty slots as job 0); `parse_am646_jobs` filters active
jobs. `serialize_duplo_job`/`serialize_duplo_record` and
`serialize_am646_file` write records byte-exactly, preserving opaque bytes and
using the exact per-line 0.1 mm arrays from `duplo_settings` when present.

**Geometry corrections (`apps/cutter/duplo_geometry.py`).** Derived cut lines
now omit cuts at the sheet edge (margin + bleed == 0), so a 2×2 full-sheet grid
with shared cuts emits only the internal lines. Gutter counts are bitmasks of
gapped column/row boundaries, not simple column−1/row−1 counts. Longitudinal
lines are ordered from the right edge; transverse cuts and creases are ordered
ascending from the lead edge. Slitter channels follow the confirmed hardware
order: outer right=1, outer left=2, inner channels 3/5/6/4 etc. Trims use the
first/last outer cuts and bleed (`margin + bleed`); marks are stored as
0.1 mm byte units from `duplo_settings` (validated 0–255). Task/barcode
validation remains 1–250 with barcode value = task/job number.

**Import command.**

```sh
.venv/bin/python manage.py import_duplo_jobs /path/to/jobs.Am646 [--csv /path/to/jobs.CSV] [--dry-run] [--json]
```

It reads the `.Am646` records (skipping empty slots), optionally cross-checks
them against the CSV export, matches existing `CutterProfile` rows by numeric
`duplo_code`/job number, and creates/updates profiles while preserving template
pairing FKs, existing names, notes, barcode placement, print-barcode flag,
active state and any existing non-zero artwork bleed. When an existing profile
has bleed, the importer rebases decoded margins/gutters around it so trim lines
stay exact (bleed is not encoded in the binary/CSV). The
binary record's job name is preserved in `duplo_settings.job_name` so export
stays byte-exact even when an existing profile keeps its old name. Geometry
fields, 0.1 mm line arrays, slot modules/tools/patterns, machine flags, marks
and opaque bytes are populated from the record.

**Template sync command.**

```sh
.venv/bin/python manage.py sync_cutter_templates [--dry-run] [--json]
```

Idempotently creates one `ImpositionTemplate` for every geometry-valid
`CutterProfile` that has no paired template, using the profile name as the
template name (stable `(profile <id>)` suffix on name collisions) and leaving
existing templates/pairings untouched. It pairs a default `PrinterProfile` and
its `PaperStock` only when exactly one active printer's stock matches the
cutter sheet size (or a single unambiguous sheet stock when no printer matches),
otherwise both stay nullable. Product categories are inferred from clear
profile-name keywords only (Bookmark, Brochure, Business Card, Greeting Card,
Postcard, Poster, Square Card); ambiguous names stay uncategorized. New
templates are published for the upload picker, while the public `/templates/`
page stays Size-driven and no Size publication state is changed. Migration
`impose.0024_sync_cutter_profile_templates` runs the same sync on existing DBs.

**Admin (`/admin/cutter/cutterprofile/`)**

- The change form shows a **Duplo DC-646 layout** card with Slitter channels
  1–8, slot modules & tools, machine settings, marks/fold/flags, longitudinal
  cuts/slits (from right), transverse cuts (from lead), creases, perforations,
  grid rows/cols, job name, task number and barcode, plus pass/fail consistency
  checks. The live preview endpoint returns the same payload as fields change
  (including JSON line overrides and `duplo_settings`).
- **Export `.Jm646`** downloads a generated file for the saved profile
  (attachment; invalid/incomplete profiles get an explanatory admin error).
- **Import `.Jm646`** (changelist action, add-form link, profile object tool)
  parses a `.Jm646` read-only and either creates a new CutterProfile or
  populates the existing one. It never contacts PC Controller or the DC-646
  and never sends anything to hardware.
- Duplicate, start-from-template/profile, and **pair into template** flows are
  unchanged.

**End-to-end verification tests**

- Synthetic 13×19 2×2 6×9 fixture (no customer binary committed): decoded
  sheet 13×19, 2×2 6×9, 0.375 in trims, 0.25 in gutters, creases
  4.875/14.125 in; `read → profile → write → read` round-trips identically and
  reproduces the fixture bytes for the same task/name. A read-only local
  check against the customer sample (not committed) reproduced all 696 bytes
  with the candidate task number `1`; only `0x102` differed when writing a
  different task number.
- Upload → template → impose → barcode → `.Jm646` parity is covered for a
  fully paired template and for templates 26/28-shaped CutterProfiles
  (`S13_6x9_4up_Half_Crease_Bleed` code `049`, `S13_5.5x8.5_Crease_A9_Wide`
  code `056`). Imposed sheets use CutterProfile geometry and stamp `/Bc0` at
  the profile barcode rect with the profile task code; the generated
  `.Jm646` task/cut/crease/grid values match that same profile. Templates
  26/28 still impose without a `PrinterProfile` and remain unsendable until
  paired (unchanged).

**Hardware validation still required (explicit caveat)**

The `.Jm646`/`.Am646` field map is now grounded in 250 records × 69 active CSV
rows, not a public Duplo specification. Before relying on generated files on
the press/cutter:

1. Open a generated `.Jm646` in Duplo PC Controller and compare every screen
   value (sheet, trims, slits, cuts, creases, cards per sheet, job name,
   job/task number, slot modules/tools, machine settings, lock).
2. Test-download it to a real DC-646 and run a test sheet to confirm cut and
   crease positions, slitter channel ordering, gutter bitmasks, machine flag
   bits, and the meaning of the opaque `0x0C0`/`0x0C1` flags and `0x0EC`.
3. Confirm barcode-to-task matching on the cutter (Code-39 barcode printed
   from `CutterProfile.duplo_code` selects the stored task).
4. Verify no-crease profiles, multi-column/row layouts, Slot3/Slot4 patterns,
   fold settings, Side Blow Fan / REG. Mark settings, and Cut26–30 if hardware
   supports them.

Never auto-send generated files to the cutter/PC Controller; there is no
hardware/network path in this code. Barcode placement and the cutter's
`Read Barcode` setting are not encoded in `.Jm646`; bleed is also not encoded,
so new imported profiles use bleed=0 while existing profiles keep their
non-zero bleed with trim positions/margins/gutters reconstructed in points
(exact 0.1 mm lines live in `duplo_settings`). Non-default
Fold Type/Fold1–3, Side Blow Fan, REG. Mark/Spec, Cut26–30 and Slot4 X/Y are
not encodable until confirmed. The duplicate sheet-length words are written
equal to sheet length for compatibility; their purpose remains unresolved.

## Stage 2 cutover and retirement steps

Stage 2 should flip runtime reads to the new tables, verify parity, then drop
the old structure. Suggested order (each step shippable and revertible):

1. **JobSpec resolver + dual-read validation (no writes yet)**
   - Add a pure `resolve_job_spec(template, paper_stock_override=None)` returning
     the immutable JobSpec from `template.cutter_profile`,
     `template.printer_profile`, and the resolved `PaperStock` (template default
     or override).
   - Validate grid fit (CutterProfile), cutter/stock sheet-size match, and live
     v4 Fiery property constraints; compare against legacy template scalars in
     tests/telemetry and log mismatches before changing imposition output.
   - Add `PrintJob.job_spec` JSON snapshot field and start writing it on
     resolve/send; reconcile/accounting read it.

2. **Impose reads CutterProfile geometry only**
   - Switch `impose_from_template` / mail-merge / job imposition to read sheet,
     cut, bleed, margins, gutters, rows/columns, barcode rect, `duplo_code`, and
     line lists from the paired `CutterProfile`. Keep fallback to old template
     fields only when `cutter_profile` is null (should be zero rows after a
     parity audit) with a warning.
   - Remove template geometry/barcode duplicate writes from admin forms and
     stop stamping from old `cutter_program`.

3. **Send reads PrinterProfile + PaperStock pcmid**
   - Extend the routing layer to build Fiery attributes from
     `PrinterProfile` (`duplex`, `color_mode`, `copies`, `finishing`,
     `fiery_options`, `extra_lpr_options`, `fiery_preset_id`, Hold/queue) and
     media identity from `PrinterProfile.paper_stock.fiery_pcmid` /
     catalog attrs. Keep CUPS fallback mapping the same way.
   - Resume/reprint jobs must use the persisted JobSpec snapshot, not current
     defaults.
   - Before retirement, run `sync_fiery_paper_catalog` until press identities
     needing a pcmid are intentionally resolved or explicitly accepted as
     manual overrides; resolve `needs_review` PrinterProfile rows in admin.

4. **Estimates, jobs, and PrintLog reference PaperStock rows**
   - Replace reads of `pricing.STOCKS` in estimates forms/views/pricing with
     active `PaperStock` rows (preserve keys, core grouping, unlisted-custom
     path, and `price_per_m` unknown semantics). Keep the pricing formula
     itself; feed it the DB stock record.
   - Point overrides/defaults at `PaperStock` FKs; add nullable `paper_stock`
     snapshots to `Estimate`/line JSON and `PrintJob` where useful.
   - Parity check: every saved `Estimate` line's `stock_key` resolves to a
     `PaperStock.key`, and local pricing matches the previous rate sheet.

5. **Admin/UI consolidation**
   - Template admin becomes a pairing screen (pick/duplicate CutterProfile,
     pick PrinterProfile/PaperStock default); hide legacy geometry/cutter/
     routing fields behind read-only diagnostics during transition, then remove.
   - Retire `CutterProgram` and `RoutingPreset` admin screens (keep redirects/
     import history until data migration confirmed); sizes can become a
     presentation record on `Size` (move `PrintSize` thumbnail/Canva/category/
     published metadata) so the public Templates page no longer needs a
     separate geometry table.

6. **Drop legacy structure (separate migration release after audit)**
   - Data audit queries: no null `template.cutter_profile` where geometry
     exists; no mismatched sheet sizes; every estimate stock key resolves; all
     sends resolved from JobSpec.
   - Remove `ImpositionTemplate` geometry/barcode fields, `routing_preset`,
     `cutter_program`; remove `PrintSize` FK/table once display metadata is
     moved; remove `CutterProgram` and `RoutingPreset` tables; remove
     `STOCKS`/static size maps from `pricing.py`; remove `PaperStock`
     `legacy_*`? (only bridge FKs on CutterProfile/PrinterProfile are dropped
     with the old tables).
   - Re-run `makemigrations --check`, full pytest, and a staging/live migration
     dry run on a restored backup before applying.

7. **Phase 3 (Duplo)**
   - **Implemented in Stage 3** (see the Stage 3 implementation map above):
     derive Duplo lines from `CutterProfile` geometry + structured line
     overrides, expose the layout and consistency checks in CutterProfile
     admin, and read/write `.Jm646` files. Barcode value equals the cutter
     task number (`duplo_code`). A real PC Controller/DC-646 round-trip is
     still required before relying on generated files on hardware; never
     auto-send generated files to hardware.

### Verification checklist for Stage 2

- [ ] `sync_fiery_paper_catalog --dry-run` has no unexpected unmatched/ambiguous
      active stocks needed for send; ambiguous items reviewed manually.
- [ ] Shadow report local pricing check has zero mismatches against the
      approved rate sheet.
- [ ] Template 26-style scalar fallback works through CutterProfile/Size with
      no PrintSize dependency.
- [ ] All 17 existing templates produce identical imposed layouts (golden/
      geometry comparison) before old fields are dropped.
- [ ] Hold-only Fiery submission uses JobSpec media/print attributes and passes
      `/live/api/v5` presets/properties checks; CUPS fallback verified.
- [ ] Estimates resolve every historical stock key to PaperStock.
