#!/usr/bin/env python3
"""Golden regression fixture harness for Fireman / Ember PDF pipelines.

Captures and compares deterministic PDF metadata, preflight JSON results, and
optional ``pdftoppm`` page-render SHA-256 hashes across a set of PDF fixtures.

Examples:
    # Generate small synthetic shop-style sample PDFs locally
    .venv/bin/python scripts/golden_fixtures.py generate-samples --out-dir /tmp/ember-golden

    # Capture a golden baseline manifest (JSON)
    .venv/bin/python scripts/golden_fixtures.py capture \
        --spec /tmp/ember-golden/spec.json \
        --output /tmp/ember-golden/baseline.json

    # Compare current engine output against a saved baseline
    .venv/bin/python scripts/golden_fixtures.py compare \
        --spec /tmp/ember-golden/spec.json \
        --baseline /tmp/ember-golden/baseline.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent


def _bootstrap_django() -> None:
    """Configure minimal Django settings so ``apps.jobs.preflight`` can run."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")
    os.environ.setdefault("SECRET_KEY", "golden-fixtures-not-for-production")
    os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
    os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
    import django
    from django.conf import settings

    if not settings.configured or not django.apps.apps.ready:
        django.setup()


@dataclass(frozen=True)
class SampleFixtureSpec:
    name: str
    filename: str
    page_w_pt: float
    page_h_pt: float
    trim_w_pt: float
    trim_h_pt: float
    fit_mode: str = "cover"
    label: str = ""
    cmyk: bool = True


DEFAULT_SAMPLES: tuple[SampleFixtureSpec, ...] = (
    SampleFixtureSpec(
        name="business_card_exact_trim",
        filename="business_card_exact_trim.pdf",
        page_w_pt=252.0,  # 3.5 in
        page_h_pt=144.0,  # 2.0 in
        trim_w_pt=252.0,
        trim_h_pt=144.0,
        label="Business Card 3.5x2 exact trim (expects R1)",
    ),
    SampleFixtureSpec(
        name="business_card_clean_bleed",
        filename="business_card_clean_bleed.pdf",
        page_w_pt=270.0,  # 3.5 in + 0.125 in bleed/side
        page_h_pt=162.0,  # 2.0 in + 0.125 in bleed/side
        trim_w_pt=252.0,
        trim_h_pt=144.0,
        label="Business Card 3.5x2 with 0.125 in bleed (expects R2)",
    ),
    SampleFixtureSpec(
        name="postcard_canva_crop_margin",
        filename="postcard_canva_crop_margin.pdf",
        page_w_pt=466.0,  # 6 in + ~17 pt Canva crop margin/side
        page_h_pt=322.0,  # 4 in + ~17 pt Canva crop margin/side
        trim_w_pt=432.0,
        trim_h_pt=288.0,
        label="Postcard 6x4 Canva-style crop margin (expects R3)",
    ),
    SampleFixtureSpec(
        name="flyer_rotated_landscape",
        filename="flyer_rotated_landscape.pdf",
        page_w_pt=792.0,  # 11 in wide (landscape)
        page_h_pt=612.0,  # 8.5 in tall
        trim_w_pt=612.0,  # 8.5x11 portrait target
        trim_h_pt=792.0,
        label="Letter flyer rotated 90 deg (expects R5_ROTATED)",
    ),
)


def _create_synthetic_pdf(path: Path, spec: SampleFixtureSpec) -> None:
    """Create a deterministic, lightweight PDF with ReportLab."""
    from reportlab.lib.colors import CMYKColor, Color
    from reportlab.pdfgen import canvas

    path.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(path), pagesize=(spec.page_w_pt, spec.page_h_pt))
    c.setAuthor("Ember Golden Harness")
    c.setTitle(spec.name)
    c.setCreator("scripts/golden_fixtures.py")

    if spec.cmyk:
        c.setFillColor(CMYKColor(0.8, 0.3, 0.0, 0.1))
        c.setStrokeColor(CMYKColor(0.0, 0.6, 0.9, 0.0))
    else:
        c.setFillColor(Color(0.1, 0.3, 0.8))
        c.setStrokeColor(Color(0.9, 0.3, 0.1))

    margin = 24.0
    w = max(spec.page_w_pt - 2 * margin, 10.0)
    h = max(spec.page_h_pt - 2 * margin, 10.0)
    c.rect(margin, margin, w, h, stroke=1, fill=0)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(margin + 12, spec.page_h_pt / 2.0, spec.label or spec.name)
    c.showPage()
    c.save()


def generate_samples(out_dir: Path) -> Path:
    """Generate synthetic PDFs and a ``spec.json`` manifest in *out_dir*."""
    out_dir.mkdir(parents=True, exist_ok=True)
    entries: list[dict[str, Any]] = []
    for spec in DEFAULT_SAMPLES:
        pdf_path = out_dir / spec.filename
        _create_synthetic_pdf(pdf_path, spec)
        entries.append(
            {
                "name": spec.name,
                "path": spec.filename,
                "trim_w_pt": spec.trim_w_pt,
                "trim_h_pt": spec.trim_h_pt,
                "fit_mode": spec.fit_mode,
            }
        )

    spec_path = out_dir / "spec.json"
    spec_path.write_text(
        json.dumps({"fixtures": entries}, indent=2) + "\n", encoding="utf-8"
    )
    return spec_path


def _extract_pdf_metadata(pdf_path: Path) -> dict[str, Any]:
    from pypdf import PdfReader

    raw = pdf_path.read_bytes()
    reader = PdfReader(str(pdf_path), strict=False)
    pages_meta: list[dict[str, Any]] = []
    for idx, page in enumerate(reader.pages, start=1):
        mb = page.mediabox
        entry: dict[str, Any] = {
            "page": idx,
            "width_pt": round(float(mb.width), 3),
            "height_pt": round(float(mb.height), 3),
            "mediabox": [round(float(v), 3) for v in mb],
        }
        for box_name in ("/TrimBox", "/BleedBox", "/CropBox"):
            box = page.get(box_name)
            if box is not None:
                entry[box_name.lstrip("/").lower()] = [round(float(v), 3) for v in box]
        pages_meta.append(entry)

    return {
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "page_count": len(reader.pages),
        "pages": pages_meta,
    }


def _run_preflight_snapshot(
    pdf_path: Path, *, trim_w_pt: float, trim_h_pt: float, fit_mode: str = "cover"
) -> dict[str, Any]:
    _bootstrap_django()
    from apps.jobs.preflight import run_preflight

    result = run_preflight(
        pdf_path.read_bytes(),
        trim_w_pt,
        trim_h_pt,
        fit_mode=fit_mode,
    )
    return {
        "status": result.status,
        "rules_triggered": list(result.rules_triggered),
        "modified": bool(result.modified),
        "original_size": [round(float(v), 3) for v in result.original_size],
        "output_size": [round(float(v), 3) for v in result.output_size],
    }


def _render_pdftoppm_hashes(pdf_path: Path, *, dpi: int = 72) -> dict[str, Any]:
    pdftoppm = shutil.which("pdftoppm")
    if not pdftoppm:
        return {"available": False, "reason": "pdftoppm not found on PATH", "pages": []}

    with tempfile.TemporaryDirectory(prefix="ember-golden-render-") as tmp:
        prefix = Path(tmp) / "page"
        subprocess.run(
            [pdftoppm, "-png", "-r", str(dpi), str(pdf_path), str(prefix)],
            check=True,
            capture_output=True,
            timeout=60,
        )
        rendered = sorted(Path(tmp).glob("page-*.png"))
        hashes = [
            {
                "page": idx,
                "sha256": hashlib.sha256(png.read_bytes()).hexdigest(),
                "bytes": png.stat().st_size,
            }
            for idx, png in enumerate(rendered, start=1)
        ]
        return {"available": True, "dpi": dpi, "pages": hashes}


def capture_fixtures(
    spec_path: Path,
    *,
    include_render: bool = True,
    render_dpi: int = 72,
) -> dict[str, Any]:
    """Capture metadata, preflight JSON, and optional render hashes for *spec_path*."""
    spec_data = json.loads(spec_path.read_text(encoding="utf-8"))
    base_dir = spec_path.parent
    captured: dict[str, Any] = {}

    for item in spec_data.get("fixtures", []):
        name = item["name"]
        pdf_path = Path(item["path"])
        if not pdf_path.is_absolute():
            pdf_path = (base_dir / pdf_path).resolve()

        record: dict[str, Any] = {
            "path": item["path"],
            "metadata": _extract_pdf_metadata(pdf_path),
            "preflight": _run_preflight_snapshot(
                pdf_path,
                trim_w_pt=float(item.get("trim_w_pt", 0.0)),
                trim_h_pt=float(item.get("trim_h_pt", 0.0)),
                fit_mode=str(item.get("fit_mode", "cover")),
            ),
        }
        if include_render:
            record["render"] = _render_pdftoppm_hashes(pdf_path, dpi=render_dpi)
        captured[name] = record

    return {
        "schema_version": 1,
        "fixtures": captured,
    }


def compare_manifests(
    baseline: dict[str, Any],
    current: dict[str, Any],
    *,
    compare_render: bool = True,
) -> list[str]:
    """Return a list of human-readable differences between two captured manifests."""
    diffs: list[str] = []
    base_fx = baseline.get("fixtures", {})
    curr_fx = current.get("fixtures", {})

    for name in sorted(set(base_fx) | set(curr_fx)):
        if name not in curr_fx:
            diffs.append(f"{name}: missing in current capture")
            continue
        if name not in base_fx:
            diffs.append(f"{name}: unexpected new fixture not in baseline")
            continue

        b = base_fx[name]
        c = curr_fx[name]

        # Compare structural PDF metadata (page count and page box dimensions;
        # ignore raw file sha256/bytes if regenerating PDFs with timestamps).
        b_meta = {
            "page_count": b["metadata"]["page_count"],
            "pages": b["metadata"]["pages"],
        }
        c_meta = {
            "page_count": c["metadata"]["page_count"],
            "pages": c["metadata"]["pages"],
        }
        if b_meta != c_meta:
            diffs.append(f"{name}.metadata: {b_meta} != {c_meta}")

        if b.get("preflight") != c.get("preflight"):
            diffs.append(
                f"{name}.preflight: {b.get('preflight')} != {c.get('preflight')}"
            )

        if compare_render:
            b_ren = b.get("render") or {}
            c_ren = c.get("render") or {}
            if b_ren.get("available") and c_ren.get("available"):
                if b_ren.get("pages") != c_ren.get("pages"):
                    diffs.append(
                        f"{name}.render: {b_ren.get('pages')} != {c_ren.get('pages')}"
                    )

    return diffs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Golden regression fixture harness for Fireman / Ember PDFs"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_gen = sub.add_parser(
        "generate-samples",
        help="Generate small synthetic shop-style PDF fixtures and spec.json",
    )
    p_gen.add_argument("--out-dir", type=Path, required=True)

    p_cap = sub.add_parser(
        "capture",
        help="Capture metadata, preflight JSON, and optional pdftoppm render hashes",
    )
    p_cap.add_argument("--spec", type=Path, required=True)
    p_cap.add_argument("--output", type=Path, required=True)
    p_cap.add_argument("--skip-render", action="store_true")
    p_cap.add_argument("--dpi", type=int, default=72)

    p_cmp = sub.add_parser(
        "compare",
        help="Compare current capture for --spec against a saved --baseline manifest",
    )
    p_cmp.add_argument("--spec", type=Path, required=True)
    p_cmp.add_argument("--baseline", type=Path, required=True)
    p_cmp.add_argument("--skip-render", action="store_true")
    p_cmp.add_argument("--dpi", type=int, default=72)

    args = parser.parse_args(argv)

    if args.command == "generate-samples":
        spec_path = generate_samples(args.out_dir)
        print(
            json.dumps(
                {
                    "ok": True,
                    "command": "generate-samples",
                    "spec": str(spec_path),
                    "count": len(DEFAULT_SAMPLES),
                }
            )
        )
        return 0

    if args.command == "capture":
        manifest = capture_fixtures(
            args.spec,
            include_render=not args.skip_render,
            render_dpi=args.dpi,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        print(
            json.dumps(
                {
                    "ok": True,
                    "command": "capture",
                    "output": str(args.output),
                    "fixtures": len(manifest["fixtures"]),
                }
            )
        )
        return 0

    if args.command == "compare":
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        current = capture_fixtures(
            args.spec,
            include_render=not args.skip_render,
            render_dpi=args.dpi,
        )
        diffs = compare_manifests(
            baseline, current, compare_render=not args.skip_render
        )
        if diffs:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "command": "compare",
                        "diffs": diffs,
                    },
                    indent=2,
                ),
                file=sys.stderr,
            )
            return 1
        print(
            json.dumps(
                {
                    "ok": True,
                    "command": "compare",
                    "fixtures": len(current["fixtures"]),
                }
            )
        )
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
