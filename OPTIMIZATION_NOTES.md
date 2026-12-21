# Ember / Fireman PDF Optimization Notes

Handoff notes from implementing the revised PDF/impose/mailmerge optimization plan on this dev workspace (branch `cwhit-io/greeting-chat`, live `ember.bhm.li` untouched).

## Benchmark Summary (Before vs After)

Command to reproduce:

```bash
DATABASE_URL=sqlite:///:memory: SECRET_KEY=bench .venv/bin/python scripts/bench_pdf.py
```

| Benchmark | Baseline | After | Speedup / Size |
|---|---|---|---|
| `impose_nup vec 10p (4up)` | 47.9 ms / 6.4 KB | **6.0 ms** / 6.2 KB | **8.0x faster** |
| `impose_nup vec 100p (4up)` | 2,153.1 ms / 60.9 KB | **40.3 ms** / 55.4 KB | **53.4x faster** |
| `impose_nup img 10p (4up)` | 56.6 ms / 3,585.3 KB | **6.4 ms** / **364.8 KB** | **8.8x faster, 9.8x smaller** |
| `impose_step_repeat vec 1p (21up)` | 138.4 ms / 12.0 KB | **1.6 ms** / 2.4 KB | **86.5x faster, 5.0x smaller** |
| `impose_step_repeat img 1p (21up)` | 193.3 ms / 7,532.9 KB | **1.9 ms** / **360.5 KB** | **101.7x faster, 20.9x smaller** |
| `impose_double_sided_nup vec 10p (4up)` | 173.3 ms / 24.4 KB | **6.6 ms** / 9.3 KB | **26.3x faster, 2.6x smaller** |
| `impose_double_sided_nup img 2p (4up)` | 49.4 ms / 2,870.0 KB | **2.2 ms** / **360.5 KB** | **22.5x faster, 8.0x smaller** |
| `impose_from_template img 2p DS+BC+marks` | 108.1 ms / 3,311.8 KB | **37.1 ms** / **366.8 KB** | **2.9x faster, 9.0x smaller** |
| `impose_from_template vec 10p BC+marks` | 56.5 ms / 669.6 KB | **5.8 ms** / **13.9 KB** | **9.7x faster, 48.2x smaller** |
| `preflight vec 1p` | 1.9 ms | 1.6 ms | — |
| `preflight img 1p` | 1.7 ms | 1.7 ms | — |
| `build_address_steprepeat 10 recs` | 9.1 ms / 4.1 KB | **4.0 ms** / **2.7 KB** | **2.3x faster, 1.5x smaller** |
| `build_address_steprepeat 100 recs` | 55.7 ms / 36.7 KB | **15.4 ms** / **16.3 KB** | **3.6x faster, 2.3x smaller** |
| `build_address_steprepeat 1000 recs` | 561.7 ms / 366.1 KB | **151.4 ms** / **155.4 KB** | **3.7x faster, 2.4x smaller** |
| `merge_postcards vec 1p x 10 recs` | 49.4 ms / 10.5 KB | **3.4 ms** / **6.8 KB** | **14.5x faster, 1.5x smaller** |
| `merge_postcards vec 1p x 100 recs` | 591.3 ms / 102.8 KB | **20.4 ms** / **58.5 KB** | **29.0x faster, 1.8x smaller** |
| `merge_postcards img 2p x 10 recs` | 66.9 ms / 7,180.4 KB | **5.5 ms** / **367.8 KB** | **12.2x faster, 19.5x smaller** |
| **Peak RSS (full benchmark process)** | **341.2 MB** | **130.0 MB** | **-211 MB (-62%)** |

> Note: Barcode TIF `001.tif` is 590x191 RGBA (451 KB on disk). Previously embedded inline as uncompressed ASCIIHex per sheet (**225,380 bytes/sheet**). Now Flate-compressed `/DeviceGray` Image XObject embedded **once per PDF** (**3,106 bytes total**, 72.6x smaller per sheet).

## What Was Changed

### Phase 0 — Benchmark
- Added `scripts/bench_pdf.py` (standalone synthetic vector + noisy image PDF benchmark).
- Created local `.venv` with `uv venv --python 3.13 .venv` (gitignored).

### Phase 1 — Impose Engine (`apps/impose/services.py`)
- Replaced per-cell `_clip_page_content_to_box()` (`deepcopy` + `PdfWriter` -> `BytesIO` -> `PdfReader`) with `_page_to_form_xobject()` using PDF native Form XObject `/BBox` clipping.
  - Handles inherited `/Resources` via `/Parent` walk.
  - Preserves raw compressed `/Contents` stream + `/Filter`/`/DecodeParms` on single-stream pages; Flate-encodes multi-stream arrays.
  - Caches Form XObjects per `(src_idx, clip_rect)` and reuses them across cells/sheets (`q s 0 0 s tx ty cm /FmN Do Q`).
- Rewrote `impose_nup`, `impose_step_repeat`, `impose_double_sided_nup`, and `impose_from_template` around a single `PdfReader` -> single `PdfWriter` helper (`_impose_pages_to_writer`).
  - Added `first_page_only` flag to `impose_step_repeat`.
  - Cut marks are appended directly to each sheet's content stream (no `_make_overlay_page` round-trip).
- Replaced per-sheet ASCIIHex inline barcode with `_load_barcode_flate` (`@lru_cache(maxsize=64)` keyed by `(tif_path, mtime_ns)`) + `_build_barcode_image_xobject` (single shared Flate `/DeviceGray` Image XObject per PDF).
- Kept legacy helpers (`_clip_page_content_to_box`, `_make_overlay_page`, `_barcode_tif_pdf_stream`) in place for backwards compatibility.

### Phase 2 — Streaming I/O
- `core/pdf_utils.py`: Added `validate_pdf_file(file_field) -> (ok, repaired_bytes, warnings, metadata)` to validate clean PDFs straight from the file handle and return page count/size metadata. Kept `validate_and_repair_pdf` as a compatibility wrapper.
- `apps/jobs/services.py`:
  - Added `impose_job_to_storage(job, tmpl=None)` streaming `job.file.open("rb")` -> temp file under `MEDIA_ROOT` -> `File(fh_save)`, deleting any old `job.imposed_file` first so re-impose does not leak orphaned PDFs.
  - Added `_run_pdftoppm_on_path` and `render_file_field_first_page_jpeg` so `pdftoppm` reads local `FileField.path` directly without buffering PDF bytes into RAM (timeout lowered 30 s -> 15 s).
- `apps/jobs/tasks.py` & `apps/impose/tasks.py`: Unified both tasks onto `impose_job_to_storage`.
- `apps/jobs/views.py`:
  - `JobUploadView.post`: checks `file.size > MAX_PDF_UPLOAD_BYTES` *before* `image_to_contentfile`, builds `_template_context` lazily on error paths only, validates via `validate_pdf_file`, saves clean uploads directly from `file`, and persists `page_count`/`page_width`/`page_height`.
  - `JobResendView.post`: passes `job.imposed_file.path` directly to `lpr` when local, with `shutil.copyfileobj` temp fallback.

### Phase 3 — Mail Merge Engine & Views
- `apps/mailmerge/services.py`:
  - `_template_to_slot_lines` accepts pre-parsed `template_ast`.
  - `_make_barcode_overlay` returns `None` immediately when `_BARCODE_FONT_PATH` is `None` (fixes traceback spam when font file is absent).
  - `inspect_artwork_pdf` parses from the file handle directly (no `artwork_pdf.read()` copy).
  - `build_artwork_gangup` rewritten with single `PdfReader` -> single `PdfWriter` + shared Form XObjects, preserving 90° auto-rotation.
  - `build_address_steprepeat` rewritten to precompute cell placement transforms once (`_build_cell_transforms`), pre-parse `address_template` once, and draw both text + IMb barcodes directly in **one ReportLab `Canvas`** (no `pypdf` round-trips).
  - `merge_postcards` rewritten to parse artwork once, embed each artwork page once as a Form XObject, isolate address text state with `q 0 g ... Q` and a collision-free shared `/EmberAddrF1` font dict, pre-parse `address_template`, and batch all IMb barcodes into one ReportLab document.
- `apps/mailmerge/tasks.py`: Streams outputs through temp files under `MEDIA_ROOT` via `django.core.files.File`, and runs `generate_mailmerge_thumbnail(job)` inside the task.
- `apps/mailmerge/views.py`:
  - Added size limit before `image_to_contentfile` in `MailMergeArtworkInspectView`.
  - Removed `io.BytesIO(artwork.read())` copies in inspect & upload views.
  - Moved `generate_mailmerge_thumbnail(job)` out of `MailMergeJobUploadView.post`.
  - Switched artwork/output/gangup/address downloads to `FileResponse` streaming.
  - `MailMergeJobDownloadAddressesPrintPreviewView` streams via `tempfile.TemporaryFile` + `FileResponse`.
  - `MailMergeJobSendGangupToFieryView` passes `job.gangup_file.path` directly when local; `MailMergeJobSendAddressesToFieryView` writes directly to `NamedTemporaryFile`.

### Phase 4 — Async Preflight + Polling UX + Preflight Micro-Fixes
- Moved preflight execution from `JobUploadView.post` / `JobApplyTemplateView.post` into `process_job_task` (clears `preflight_status` on re-apply so it re-runs for the new template).
- `templates/jobs/job_detail.html`: Added HTMX 2-second poll alert when `job.status` is `pending` or `processing` (`hx-select="#main-content > *"`).
- `apps/jobs/preflight.py`:
  - `_rotate_pdf_pages` accepts optional `reader` to avoid re-parsing the PDF on rotation.
  - `_check_image_dpi` skips materializing `content.operations` when there are no `/XObject` entries and no `b"BI"` inline image marker.
  - `_check_safe_zone` calls `page.extract_text(visitor_text=...)` once instead of twice.
- Updated the 3 monkeypatches in `apps/jobs/tests.py` that stubbed `apps.jobs.views.run_preflight_for_job`.

### Phase 5 — Worker Tuning & Image OOM Guards
- `config/settings/base.py`: Added `CELERY_WORKER_PREFETCH_MULTIPLIER=1`, `CELERY_WORKER_CONCURRENCY=2`, `CELERY_WORKER_MAX_TASKS_PER_CHILD=30`, `CELERY_WORKER_MAX_MEMORY_PER_CHILD=512_000` (KB ≈ 500 MB), `CELERY_TASK_IGNORE_RESULT=True` (all env-configurable).
- `docker-compose.yml` & `Makefile`: Added matching worker CLI flags + `MALLOC_ARENA_MAX=2`.
- `apps/impose/image_utils.py`: Set `Image.MAX_IMAGE_PIXELS = 40_000_000`, lowered default `max_width`/`max_height` from 10000 -> 6000, eliminated duplicate `img.convert("RGBA")`.

### Phase 6 — Secondary Cleanups
- `core/views.py`: `_render_png_qr` uses `img.paste(..., mask=...)` for non-gradient QRs (~4x lower transient RAM at 2000 px); `upload_logo` enforces a 10 MB limit before reading bytes.
- `core/context_processors.py`: Cached `disk_usage` for 30 s.
- `apps/jobs/views.py`: Deferred unused `preflight_*` JSON columns on `JobListView` querysets.
- `apps/routing/services.py` & `apps/routing/tasks.py`: Optional `sheet_size_pt` fast path in `_page_size_ppd_name` to skip re-parsing imposed PDF headers on send.

## Verification Status

- `ruff check` on all 17 modified Python files: **0 errors** (after fixing `I001` in `apps/jobs/services.py`).
- `apps/impose/tests/test_imposition.py` + `test_template_parsing.py`: **68 passed**.
- `apps/mailmerge/tests.py` (service tests): **30 passed** (updated `test_bleed_template_maps_address_in_source_space` to accept ReportLab's `1 0 0 1 100 50 Tm` alongside legacy `100.000 50.000 Td`).
- `apps/jobs/tests.py` + `apps/routing/tests.py` (non-URLconf tests): **109 passed**.
- **Local deploy & smoke test**: Migrated an isolated temp sqlite DB + temp `MEDIA_ROOT` and exercised `POST /jobs/upload/` (`process_job_task` succeeded in 30 ms), `POST /mailmerge/upload/` (`process_mail_merge_task` succeeded in 10 ms), and 19 GET endpoints (`/`, `/ping/`, `/jobs/`, `/jobs/upload/`, detail/preview/download, `/templates/`, `/mailmerge/`, `/mailmerge/upload/`, detail/artwork/gangup/addresses/print-preview, `/estimates/`, `/links/`, `/admin/`, `/brand-assets/`). **19/19 returned HTTP 200, 0 runtime errors**.
  - **Bug caught & fixed by smoke test**: `validate_pdf_file` previously ran `with file_field.open("rb") as fh:`, which closed Django's `InMemoryUploadedFile` buffer before `job.file.save()` could read it (`ValueError: I/O operation on closed file`). Fixed in `core/pdf_utils.py` to leave already-open file-like uploads open and added `test_validate_pdf_file_keeps_uploaded_file_open`.
- **Full view/integration suite (with in-memory `cairosvg` stub)**: **201 passed, 5 failed** across `apps/jobs/tests.py`, `apps/mailmerge/tests.py`, `apps/routing/tests.py`, and `apps/impose/tests/`. All 5 failures are exclusively `pdftoppm not found` (`TestJobThumbnail` × 3, `TestMailMergeThumbnail` × 2) because `poppler-utils` is not installed in this container. Zero code failures.
- **New regression tests added** in `apps/impose/tests/test_imposition.py::TestFormXObjectOptimization`: **4 passed** (21-up image size bound + `/Subtype /Form` + `/BBox`, shared `/Bc0` indirect object across 3 sheets, `validate_pdf_file` clean-stream metadata, and `validate_pdf_file` keeping `InMemoryUploadedFile` open).
- **Environment note**: Neither system `libcairo2` (`libcairo.so.2`) nor `poppler-utils` (`pdftoppm`) is installed in this dev environment. Install both on CI/host to run the 5 thumbnail tests and URLconf tests without a `cairosvg` stub.

## Remaining / Follow-Up Items for the Next Dev

1. **Check `CELERY_TASK_ALWAYS_EAGER` on the live host** — `config/settings/dev.py` defaults it to `True`. Verify `.env` on the live host sets `CELERY_TASK_ALWAYS_EAGER=False`, otherwise async preflight + Celery worker tuning will run inline in Daphne.
2. **Host systemd units** (outside repo, `~/.config/systemd/user/fireman-celery.service`) — mirror the new flags (`--concurrency=2 --prefetch-multiplier=1 --max-tasks-per-child=30 --max-memory-per-child=512000`) and `Environment=MALLOC_ARENA_MAX=2` when deploying.
3. **Run view/integration tests with `libcairo2`** — specifically `TestJobUploadView`, `TestJobApplyTemplateView`, `TestUploadFileSizeLimit`, `TestJobListSearch`, `TestJobThumbnail`, `TestMailMerge*View`, and `TestRoutingSendApi`.
4. **Visual regression test with `pdftoppm`** — render before/after sheets on real shop PDFs (including Canva exports with pasteboard bleed, rotated PDFs, barcode overlays, and 2-page duplex mail merge) and verify pixel accuracy.
5. **Test `pikepdf` only if needed** — with Form XObjects, `pypdf` is already 8-107x faster and uses 62% less RSS on synthetic benchmarks. Re-evaluate `pikepdf` only if real 20-50 MB vector-heavy Canva exports remain slow (>2-3 s).
6. **Optional follow-up**: Add a `short_links` cache/task for Zipline view count refreshes (`core/views.py`), and consider moving `JobThumbnailView`/`MailMergeThumbnailView` lazy fallback from blocking `pdftoppm` to queueing a task + returning 404/placeholder.
7. **Test `apps/jobs/services.py` / `apps/mailmerge/services.py` for USPS font path**: In this workspace `assets/printer/fonts/trueType/USPSIMBStandard.ttf` is absent (gitignored runtime asset), so verify batched IMb barcode output in `merge_postcards` and direct ReportLab IMb rendering in `build_address_steprepeat` on a host that has the font installed.
