# Golden Regression Fixtures

This directory defines the golden PDF regression workflow for Fireman / Ember's Path A → Path B migration (`docs/RUST_MIGRATION_PLAN.md`).

Real shop customer PDFs are **not** committed to git. Instead:
- CI and local developer runs use small synthetic PDFs generated on demand by `scripts/golden_fixtures.py generate-samples`.
- Staff / operators can point `scripts/golden_fixtures.py capture` and `compare` at a private directory of real shop PDFs (Canva exports, bleed-heavy postcards, multi-page booklets, duplex flyers) stored outside the repo.

## Quick Start (Synthetic Fixtures)

```bash
# 1. Generate synthetic shop-style PDFs + spec.json
.venv/bin/python scripts/golden_fixtures.py generate-samples --out-dir /tmp/ember-golden

# 2. Capture baseline manifest (metadata + preflight JSON + optional pdftoppm hashes)
.venv/bin/python scripts/golden_fixtures.py capture \
  --spec /tmp/ember-golden/spec.json \
  --output /tmp/ember-golden/baseline.json

# 3. After an engine change, compare against the saved baseline
.venv/bin/python scripts/golden_fixtures.py compare \
  --spec /tmp/ember-golden/spec.json \
  --baseline /tmp/ember-golden/baseline.json
```

## Real Shop PDF Spec Format

Create a local `shop_spec.json` outside git pointing at representative PDFs:

```json
{
  "fixtures": [
    {
      "name": "canva_postcard_6x4",
      "path": "/mnt/ember-media/golden/canva_postcard_6x4.pdf",
      "trim_w_pt": 432.0,
      "trim_h_pt": 288.0,
      "fit_mode": "cover"
    },
    {
      "name": "business_card_bleed",
      "path": "/mnt/ember-media/golden/business_card_bleed.pdf",
      "trim_w_pt": 252.0,
      "trim_h_pt": 144.0,
      "fit_mode": "cover"
    }
  ]
}
```

When `pdftoppm` (`poppler-utils`) is installed, `capture` records per-page 72 DPI PNG SHA-256 hashes alongside PDF geometry and preflight rule outputs. When `pdftoppm` is absent, render hashing is recorded as `available: false` and skipped cleanly so metadata and preflight checks still run.

## Running the Pytest Suite

```bash
.venv/bin/pytest tests/golden/test_golden_fixtures.py --no-cov -q
```
