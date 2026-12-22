# Ember Print Engine — Target Model and Stage 1 Foundation

This document captures the target structure/engine proposed in the
2026-12-22 Ember cutter/press/template proposal and the **Stage 1** additive
foundation shipped in this repository. Stage 1 deliberately keeps every
existing runtime path working (dual-read / old fields retained) while building
the new data foundation, backfills, admin, and Fiery paper-catalog sync.

---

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
| Fiery identity (read-only sync) | `fiery_pcmid`, `fiery_catalog_name`, `fiery_media_type`, `fiery_media_weight`, `fiery_weight_gsm`, `fiery_media_color`, `fiery_print_size`, `fiery_dimension`, `fiery_synced_at` |
| Audit | `created_at`, `updated_at` |

Rules:

- Saved estimate lines keep resolving because `key` preserves the 30 old
  `STOCKS` keys exactly.
- No tray numbers are stored as fields. (The one legacy source note
  `"Was tray 3."` is preserved verbatim as free-text history.)
- **Local pricing is authoritative and is never overwritten by the Fiery
  catalog sync.** The sync only writes `fiery_*` identity fields and never
  creates or deletes `PaperStock` rows.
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
- `sync_fiery_paper_catalog` writes only `fiery_*` fields + `fiery_synced_at`;
  local pricing fields are never in the update list. Unmatched rows are left
  alone (existing links are not cleared) and rows are never deleted.
- The shadow report lists matched pairs, ambiguous stocks with candidate
  catalog entries, unmatched local stocks with near-miss possible candidates
  and mismatch reasons, unmatched catalog entries (with possible local stocks),
  and a local pricing drift check against `apps.estimates.pricing.STOCKS`.

Celery task: `apps.estimates.tasks.sync_fiery_paper_catalog_task` (optional
`dry_run=True`). It is not added to Celery Beat yet so it stays manual/read-only.

### Admin (cohesive `ImpositionTemplate` card style)

- **Paper stocks** (`/admin/estimates/paperstock/`): grouped cards; sync-status
  badge (`Synced` / `No catalog match` / `Not synced` / `Inactive`) and
  read-only Fiery identity fields; editable local pricing; sync-status filter;
  duplicate action/button.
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
  from `PrinterProfile` (copies, duplex, color, finishing, fiery options, extra
  lpr options, preset id, Hold/queue) and media identity from its `PaperStock`
  (`fiery_pcmid` + catalog attrs). `pcmid` and `preset` are sent as the
  top-level Fiery API submit fields / PUT query parameters; CUPS fallback uses
  an equivalent preset adapter (`EFPCMID` + media/print options).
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

**`.Jm646` codec (`apps/cutter/duplo.py`)**

The 696-byte DC-646 PC Controller single-job format has five chunks with
4-byte headers (`0x006c` marker + tag) in observed order tags
`0, 0x0101, 3, 2, 4` and sizes `190, 64, 190, 126, 126`.

| Offset | Field | Confidence | Notes |
|---|---|---|---|
| `0x004` / `0x006` | sheet length / width (0.1 mm) | high | 19 in / 13 in in sample |
| `0x00A` / `0x00C` | right trim / left trim position from right | high | 0.375 in / 12.625 in |
| `0x00E` + 4-byte records | up to 4 inner longitudinal slit records (position + secondary word) | medium | sample records 6.375 in, 6.625 in, 0; secondary word unverified (zero) |
| `0x01E` | up to 25 transverse cut positions from lead edge | high | sample 0.375, 9.375, 9.625, 18.625 in |
| `0x050` | up to 24 crease positions from lead edge | high | sample 4.875, 14.125 in |
| `0x080` / `0x082` | unknown words | unverified | sample 4738 (≈ trailing cut + 0.8 mm) and 1; writer uses those heuristics |
| `0x084` | job name (58-byte NUL-padded ASCII buffer) | high | manual max 30 chars |
| `0x0C2` / `0x0C4` | lead / right trim margins | medium | sample 0.375 in |
| `0x0C6` / `0x0C8` | finished card width / length | high | sample 6×9 in |
| `0x0CA` | cards-per-sheet bytes | medium | sample 2×2; axes order unverified |
| `0x0CC` / `0x0D0` | inferred longitudinal / transverse gutter counts | low | sample 1 / 1; writer uses columns−1 / rows−1 |
| `0x0CE`, `0x0D2`, `0x0EA` | zero/unmapped padding | unverified | preserved/flagged when non-zero |
| `0x0E6` / `0x0E8` | duplicated sheet-length words | unverified | equal sheet length in sample |
| `0x102` | **candidate task/job number** | low | sample value 1; filename prefix `0003` is not assumed to be the task number |
| `0x104`–`0x1BB` | remaining job chunk payload | unverified | zero in sample |
| `0x1BC` / `0x23A` chunks | optional-module channels (tags 2 and 4) | unverified | all zero in sample; no perforation fields known |

Reader (`parse_duplo_file`) validates the 696-byte length and chunk headers,
decodes the known fields, and returns a `DuploJob` with an `unknown_fields`
list (offset, raw value/hex, note, non-zero flag) plus warnings. It preserves
raw chunk payloads so read→write with no field changes is byte-identical even
when unknown bytes are populated.

Writer (`duplo_job_from_profile` / `write_duplo_file` / `serialize_duplo_job`)
validates the profile and emits the observed byte layout for a CutterProfile:
job name, sheet/trim/cut lines, creases, grid counts, gutter counts,
finished size, task number, chunk tags and unused slots zeroed. Profiles with
`perforation_lines` are rejected for `.Jm646` export because the optional
module/perforation bytes are not verified.

Import conversion (`duplo_job_to_profile_fields` /
`apply_duplo_job_to_profile`) reconstructs a CutterProfile with:

- sheet/cut `Size` rows and rows/columns from the file,
- **bleed = 0** (not encoded in `.Jm646`) with the full trim gap stored as the
  gutter, so derived cut lines round-trip exactly,
- explicit crease overrides from the file's crease positions; a no-crease file
  stores `[{"enabled": false}]` so default midpoint creases are not invented,
- the candidate task number as a 3-digit `duplo_code` (e.g. `1` → `"001"`),
- preserves name, notes, active, and barcode placement when populating an
  existing profile; new profiles leave barcode placement unset (not in file).

**Admin (`/admin/cutter/cutterprofile/`)**

- The change form shows a **Duplo DC-646 layout** card with derived
  longitudinal cuts/slits (from right), transverse cuts (from lead), creases,
  perforations, grid rows/cols, job name, task number and barcode, plus
  pass/fail consistency checks. The live preview endpoint returns the same
  payload as fields change (including JSON line overrides).
- **Export `.Jm646`** downloads a generated file for the saved profile
  (attachment; invalid/incomplete profiles get an explanatory admin error).
- **Import `.Jm646`** (changelist action, add-form link, profile object tool)
  parses a `.Jm646` read-only and either creates a new CutterProfile or
  populates the existing one. It never contacts PC Controller or the DC-646
  and never sends anything to hardware.
- Duplicate, start-from-template/profile, and **pair into template** flows are
  unchanged.

**End-to-end verification tests**

- Synthetic 13×19 ThankYou fixture (no customer binary committed): decoded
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

The `.Jm646` format is reverse-engineered from one sample file, not a public
Duplo specification. Before relying on generated files on the press/cutter:

1. Open a generated `.Jm646` in Duplo PC Controller and compare every screen
   value (sheet, trims, slits, cuts, creases, cards per sheet, job name,
   **task number**, lock/optional module settings).
2. Test-download it to a real DC-646 and run a test sheet to confirm cut and
   crease positions, slot ordering, gutter/count words, duplicated
   sheet-length words, `0x080`/`0x082`, and the task-number location
   (`0x102` is a low-confidence candidate; the sample's `0003` filename
   prefix is not assumed to be the task number).
3. Confirm barcode-to-task matching on the cutter (Code-39 barcode printed
   from `CutterProfile.duplo_code` selects the stored task).
4. Verify no-crease profiles, multi-column/row layouts, and (when hardware
   supports it) optional-module/perforation settings that are not yet encoded.

Never auto-send generated files to the cutter/PC Controller; there is no
hardware/network path in this code. Barcode placement and the cutter's
`Read Barcode` setting are not encoded in `.Jm646`; bleed is also not encoded
and is reconstructed as 0 with gutters absorbing the trim gap on import.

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
