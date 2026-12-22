"""Standalone benchmark for Fireman PDF imposition, mail merge, and preflight.

Usage:
    DATABASE_URL=sqlite:///:memory: SECRET_KEY=bench .venv/bin/python scripts/bench_pdf.py
"""

from __future__ import annotations

import io
import os
import resource
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("SECRET_KEY", "bench-secret-key")

import django  # noqa: E402

django.setup()

from PIL import Image  # noqa: E402
from reportlab.lib.utils import ImageReader  # noqa: E402
from reportlab.pdfgen import canvas as rl_canvas  # noqa: E402

from apps.cutter.models import CutterProfile  # noqa: E402
from apps.impose.models import Size  # noqa: E402
from apps.impose.services import (  # noqa: E402
    impose_double_sided_nup,
    impose_from_template,
    impose_nup,
    impose_step_repeat,
    profile_imposition_target,
)
from apps.jobs.preflight import run_preflight  # noqa: E402
from apps.mailmerge.services import (  # noqa: E402
    build_address_steprepeat,
    merge_postcards,
)


def make_vector_pdf(
    num_pages: int, width_pt: float = 288.0, height_pt: float = 432.0
) -> bytes:
    """Create a synthetic vector-only PDF with a bit of text & graphics per page."""
    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=(width_pt, height_pt))
    for i in range(num_pages):
        c.setFillColorRGB(0.2, 0.4, 0.7)
        c.rect(10, 10, width_pt - 20, height_pt - 20, fill=1, stroke=0)
        c.setFillColorRGB(1, 1, 1)
        c.setFont("Helvetica-Bold", 18)
        c.drawString(36, height_pt / 2, f"Page {i + 1}")
        c.showPage()
    c.save()
    return buf.getvalue()


def make_image_pdf(
    num_pages: int, width_pt: float = 306.0, height_pt: float = 450.0
) -> bytes:
    """Create a synthetic PDF containing a realistic noisy raster image per page."""
    img = Image.effect_noise((600, 900), 40).convert("RGB")
    img_buf = io.BytesIO()
    img.save(img_buf, format="JPEG", quality=85)
    img_buf.seek(0)
    reader = ImageReader(img_buf)

    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=(width_pt, height_pt))
    for i in range(num_pages):
        c.drawImage(reader, 0, 0, width=width_pt, height=height_pt)
        c.setFillColorRGB(0, 0, 0)
        c.setFont("Helvetica", 12)
        c.drawString(24, 24, f"Flyer page {i + 1}")
        c.showPage()
    c.save()
    return buf.getvalue()


def make_records(n: int) -> list[dict[str, str]]:
    return [
        {
            "name": f"Recipient {i}",
            "company": f"Org {i % 10}",
            "primary street": f"{100 + i} Main St",
            "city-state-zip": "Fort Wayne, IN 46802",
            "presorttrayid": f"T{i % 20:02d}",
            "encodedimbno": "ADFFTTDFADTTDFADTTDFADTTDFADTTDFADTTDFADTTDFADTTDFADTTDFADTTDFAD",
        }
        for i in range(n)
    ]


def bench(name: str, fn) -> None:
    t0 = time.perf_counter()
    out_bytes = fn()
    dt = (time.perf_counter() - t0) * 1000.0
    rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    size_kb = (out_bytes / 1024.0) if out_bytes is not None else 0.0
    print(f"{name:44s} {dt:9.1f} ms  {size_kb:9.1f} KB  rss={rss_mb:6.1f} MB")


def main() -> None:
    print(f"{'Benchmark':44s} {'Time':>12s}  {'Output':>12s}  {'Peak RSS':>12s}")
    print("-" * 86)

    vec_1 = make_vector_pdf(1)
    vec_10 = make_vector_pdf(10)
    vec_100 = make_vector_pdf(100)
    img_1 = make_image_pdf(1)
    img_2 = make_image_pdf(2)
    img_10 = make_image_pdf(10)

    bench_profile = CutterProfile(
        name="bench-8up",
        sheet_size=Size(name="bench-sheet", width=936, height=1368),
        cut_size=Size(name="bench-cut", width=288, height=432),
        bleed=9,
        columns=2,
        rows=2,
        barcode_x=18,
        barcode_y=18,
        barcode_width=90,
        barcode_height=25.2,
        print_barcode=True,
    )
    tmpl_8up_bc = profile_imposition_target(bench_profile, name="bench-8up")

    def _nup(pdf_bytes, cols=2, rows=2):
        out = io.BytesIO()
        impose_nup(io.BytesIO(pdf_bytes), out, cols, rows, 936, 1368, bleed=9)
        return len(out.getvalue())

    def _step(pdf_bytes, cols=3, rows=7):
        out = io.BytesIO()
        impose_step_repeat(io.BytesIO(pdf_bytes), out, cols, rows, 900, 1368, bleed=9)
        return len(out.getvalue())

    def _ds(pdf_bytes, cols=2, rows=2):
        out = io.BytesIO()
        impose_double_sided_nup(
            io.BytesIO(pdf_bytes), out, cols, rows, 936, 1368, bleed=9
        )
        return len(out.getvalue())

    def _tmpl(pdf_bytes, *, unique=True, ds=False, bc=None, marks=False):
        out = io.BytesIO()
        impose_from_template(
            tmpl_8up_bc,
            io.BytesIO(pdf_bytes),
            out,
            pages_are_unique=unique,
            is_double_sided=ds,
            barcode_value=bc,
            cut_marks=marks,
        )
        return len(out.getvalue())

    bench("impose_nup vec 10p (4up)", lambda: _nup(vec_10))
    bench("impose_nup vec 100p (4up)", lambda: _nup(vec_100))
    bench("impose_nup img 10p (4up)", lambda: _nup(img_10))
    bench("impose_step_repeat vec 1p (21up)", lambda: _step(vec_1))
    bench("impose_step_repeat img 1p (21up)", lambda: _step(img_1))
    bench("impose_double_sided_nup vec 10p (4up)", lambda: _ds(vec_10))
    bench("impose_double_sided_nup img 2p (4up)", lambda: _ds(img_2))
    bench(
        "impose_from_template img 2p DS+BC+marks",
        lambda: _tmpl(img_2, ds=True, bc="1", marks=True),
    )
    bench(
        "impose_from_template vec 10p BC+marks",
        lambda: _tmpl(vec_10, bc="1", marks=True),
    )

    bench("preflight vec 1p", lambda: (run_preflight(vec_1, 288, 432), None)[1])
    bench("preflight img 1p", lambda: (run_preflight(img_1, 288, 432), None)[1])

    recs_10 = make_records(10)
    recs_100 = make_records(100)
    recs_1000 = make_records(1000)

    def _addr_sr(recs):
        out = io.BytesIO()
        build_address_steprepeat(
            recs,
            288,
            432,
            2,
            2,
            936,
            1368,
            addr_x=36,
            addr_y=180,
            output_pdf=out,
            bleed=9,
        )
        return len(out.getvalue())

    def _merge(pdf_bytes, recs):
        out = io.BytesIO()
        merge_postcards(io.BytesIO(pdf_bytes), recs, out, merge_page=1)
        return len(out.getvalue())

    bench("build_address_steprepeat 10 recs", lambda: _addr_sr(recs_10))
    bench("build_address_steprepeat 100 recs", lambda: _addr_sr(recs_100))
    bench("build_address_steprepeat 1000 recs", lambda: _addr_sr(recs_1000))
    bench("merge_postcards vec 1p x 10 recs", lambda: _merge(vec_1, recs_10))
    bench("merge_postcards vec 1p x 100 recs", lambda: _merge(vec_1, recs_100))
    bench("merge_postcards img 2p x 10 recs", lambda: _merge(img_2, recs_10))


if __name__ == "__main__":
    main()
