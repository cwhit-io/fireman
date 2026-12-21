# `ember-engine`

Standalone Rust CLI engine for Fireman / Ember (Step 2 of [`docs/RUST_MIGRATION_PLAN.md`](../../docs/RUST_MIGRATION_PLAN.md)).

Every subcommand prints a single JSON object to `stdout` on success (exit `0`) or a structured JSON error envelope to `stderr` on failure (non-zero exit).

## Subcommands

| Subcommand | Description | Runtime deps |
|---|---|---|
| `svg2png --input <in> --output <out> [--scale <f32>]` | Rasterize SVG to PNG via `resvg` + `tiny-skia` | Pure Rust (no `libcairo2` / `fontconfig`) |
| `svg2pdf --input <in> --output <out>` | Convert SVG to standalone vector PDF via `svg2pdf` | Pure Rust |
| `qpdf-check --input <in>` | Run `qpdf --check` with structured JSON output | External `qpdf` binary (optional; `EMBER_QPDF_BIN`) |
| `qpdf --input <in> --output <out> [--linearize]` | Pass PDF through `qpdf` | External `qpdf` binary (optional; `EMBER_QPDF_BIN`) |
| `health` | Report compiled features and external tool availability (`qpdf`, `typst`, `pdfium`) | None |

## Font & Fidelity Notes

- **Fonts (`svg2png` / `svg2pdf`):** `usvg` loads system fonts in pure Rust via `fontdb` without linking `fontconfig` or `libcairo2`. Path-only brand logos work with zero fonts installed; SVGs containing `<text>` elements need matching fonts installed in the container (e.g. `fonts-dejavu-core` or custom `--font-path` in future iterations).
- **`svg2pdf` fidelity caveats:** `svg2pdf 0.13` translates vector geometry, gradients, and CSS styles directly into PDF operators, while complex SVG filter effects (`<feGaussianBlur>`, etc.) are rasterized and some advanced blend modes/SMIL animations can differ subtly from `cairosvg`. Because of this, Django integration in `apps/brand_assets/` is opt-in via `EMBER_ENGINE_BIN` and keeps `cairosvg` as the default fallback.
- **Typst mail merge starter:** `templates/address_sheet.typ` and `templates/sample_records.json` document the variable-data JSON → PDF contract for future Step 2 mail-merge migration (ReportLab remains active in `apps/mailmerge/`).

## Build & Test

```bash
cd crates/ember-engine
cargo test
cargo clippy --all-targets -- -D warnings
```
