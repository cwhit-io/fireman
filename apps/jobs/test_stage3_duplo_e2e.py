"""Stage 3 end-to-end: upload → product option → impose → barcode → .Jm646 parity."""

from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from pypdf import PdfReader

from apps.cutter.duplo import parse_duplo_file, write_duplo_file
from apps.cutter.duplo_geometry import (
    derive_duplo_layout,
    profile_barcode_value,
    validate_duplo_profile,
)
from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.barcode import encode_job_number
from apps.impose.jobspec import job_spec_from_job
from apps.impose.models import Product
from apps.jobs.models import PrintJob
from apps.jobs.services import impose_job_to_storage

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("legacy_active_stocks")]


def _minimal_pdf_bytes():
    return (
        b"%PDF-1.4\n"
        b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 288 432]>>endobj\n"
        b"xref\n0 4\n0000000000 65535 f\n0000000009 00000 n\n"
        b"0000000058 00000 n\n0000000115 00000 n\n"
        b"trailer<</Size 4/Root 1 0 R>>\nstartxref\n190\n%%EOF"
    )


def _size(width, height, name):
    """Dimension values in points (the Size table is retired)."""
    from types import SimpleNamespace

    return SimpleNamespace(
        width=Decimal(f"{width:.3f}"), height=Decimal(f"{height:.3f}")
    )


def _option_26_28(name, code, cut_w, cut_h):
    """Product + cutter profile + stock for the template 26/28 geometries."""
    sheet = _size(936, 1368, "Stage3 13 × 19 in")
    cut = _size(cut_w, cut_h, f"Stage3 {cut_w / 72:g} × {cut_h / 72:g} in")
    profile = CutterProfile.objects.create(
        name=(f"Stage3 {name}")[:30],
        duplo_code=code,
        sheet_width=sheet.width,
        sheet_height=sheet.height,
        cut_width=cut.width,
        cut_height=cut.height,
        bleed=Decimal("9.000"),
        columns=2,
        rows=2,
        barcode_x=Decimal("14.184"),
        barcode_y=Decimal("14.184"),
        barcode_width=Decimal("57.600"),
        barcode_height=Decimal("18.000"),
        print_barcode=True,
    )
    product = Product.objects.create(
        name=f"Stage3 {name}",
        final_width=Decimal(f"{cut_w:.3f}"),
        final_height=Decimal(f"{cut_h:.3f}"),
    )
    stock = PaperStock.objects.get(key="13x19-60-omnilux")
    return product, profile, stock


def _full_paired_option():
    sheet = _size(936, 1368, "Stage3 Full 13 × 19 in")
    cut = _size(432, 648, "Stage3 Full 6 × 9 in")
    profile = CutterProfile.objects.create(
        name="Stage3 Full 13x19 Synthetic",
        duplo_code="003",
        sheet_width=sheet.width,
        sheet_height=sheet.height,
        cut_width=cut.width,
        cut_height=cut.height,
        bleed=Decimal("0.000"),
        margin_top=Decimal("27.000"),
        margin_right=Decimal("27.000"),
        margin_bottom=Decimal("27.000"),
        margin_left=Decimal("27.000"),
        gutter_horizontal=Decimal("18.000"),
        gutter_vertical=Decimal("18.000"),
        columns=2,
        rows=2,
        barcode_x=Decimal("14.184"),
        barcode_y=Decimal("14.184"),
        barcode_width=Decimal("57.600"),
        barcode_height=Decimal("18.000"),
        print_barcode=True,
    )
    stock = PaperStock.objects.get(key="13x19-60-omnilux")
    product = Product.objects.create(
        name="Stage3 Full 6x9 Product",
        final_width=Decimal("432.000"),
        final_height=Decimal("648.000"),
    )
    return product, profile, stock


def _upload_job(client, user, product, profile, stock, monkeypatch):
    monkeypatch.setattr("apps.jobs.views.process_job_task.delay", lambda *a, **kw: None)
    client.force_login(user)
    pdf = SimpleUploadedFile(
        "stage3.pdf", _minimal_pdf_bytes(), content_type="application/pdf"
    )
    response = client.post(
        reverse("jobs:upload"),
        {
            "file": pdf,
            "product_id": str(product.pk),
            "option": f"{profile.pk}:{stock.pk}",
        },
    )
    assert response.status_code == 302
    return PrintJob.objects.get()


def _imposed_pdf_bytes(job):
    with job.imposed_file.open("rb") as fh:
        return fh.read()


@pytest.mark.parametrize(
    ("name", "code", "cut_w", "cut_h"),
    [
        ("6x9_4up_Half_Crease_Bleed", "049", 432, 648),
        ("5.5x8.5_Crease_A9_Wide", "056", 396, 612),
    ],
)
def test_upload_impose_barcode_and_jm646_parity_for_options_26_28(
    client, user, monkeypatch, name, code, cut_w, cut_h
):
    product, profile, stock = _option_26_28(name, code, cut_w, cut_h)
    job = _upload_job(client, user, product, profile, stock, monkeypatch)

    # Upload captured the CutterProfile geometry in the JobSpec snapshot.
    geometry = job.job_spec["geometry"]
    assert geometry["sheet_width"] == 936.0
    assert geometry["sheet_height"] == 1368.0
    assert geometry["cut_width"] == float(cut_w)
    assert geometry["cut_height"] == float(cut_h)
    assert (geometry["columns"], geometry["rows"]) == (2, 2)
    assert geometry["duplo_code"] == code
    assert geometry["barcode_x"] == 14.184
    assert geometry["barcode_y"] == 14.184
    assert geometry["print_barcode"] is True
    assert job.paper_stock_id == stock.pk
    spec = job_spec_from_job(job, use_snapshot=False, validate_fiery=False)
    assert spec.geometry.duplo_code == code
    assert spec.geometry.cut_width == float(cut_w)

    # Imposition uses CutterProfile geometry and stamps the cutter barcode.
    impose_job_to_storage(job)
    job.refresh_from_db()
    assert job.imposed_file
    assert job.imposed_file.name.endswith(f"_{code}_imposed.pdf")
    pdf_bytes = _imposed_pdf_bytes(job)
    reader = PdfReader(__import__("io").BytesIO(pdf_bytes))
    assert len(reader.pages) == 1
    page = reader.pages[0]
    assert float(page.mediabox.width) == pytest.approx(936.0)
    assert float(page.mediabox.height) == pytest.approx(1368.0)
    assert "/Bc0" not in ((page.get("/Resources") or {}).get("/XObject") or {})
    content = page.get_contents().get_data()
    assert code == profile.duplo_code
    assert profile_barcode_value(profile) == code
    encoded = encode_job_number(code)
    if code == "049":
        # 049 centers 2×2 6×9 cells with only 6.35 mm clear lead waste
        # (insufficient for the 3 mm lead zone + 6 mm bar height), so the
        # Duplo-compliant placement is refused instead of stamped over art.
        assert b"Code 39" not in content
        assert content.count(b" re f") == 0
    else:
        assert f"% Code 39 {encoded}".encode() in content
        assert content.count(b" re f") == 30
    assert b"57.600 0 0 18.000 14.184 14.184 cm" not in content

    # Generated .Jm646 values match the CutterProfile used for imposition.
    generated = write_duplo_file(profile)
    parsed = parse_duplo_file(generated)
    layout = derive_duplo_layout(profile)
    assert parsed.job_name == profile.name
    assert parsed.task_number == int(profile.duplo_code)
    assert profile_barcode_value(profile) == code
    assert (
        validate_duplo_profile(
            profile, stamped_barcode_value=profile_barcode_value(profile)
        ).ok
        is True
    )
    assert (parsed.sheet_width_units, parsed.sheet_length_units) == (
        layout.sheet_width_units,
        layout.sheet_length_units,
    )
    assert (parsed.finished_width_units, parsed.finished_length_units) == (
        layout.cut_width_units,
        layout.cut_height_units,
    )
    assert (parsed.cards_across, parsed.cards_along) == (
        geometry["columns"],
        geometry["rows"],
    )
    assert parsed.longitudinal_cut_units == layout.longitudinal_cut_units
    assert parsed.transverse_cut_units == layout.transverse_cut_units
    assert parsed.crease_units == layout.crease_units

    if code == "049":
        # The 6x9 4up option reproduces the known 13×19 sample geometry.
        assert parsed.longitudinal_cut_units == (95, 1619, 1682, 3206)
        assert parsed.transverse_cut_units == (95, 2381, 2444, 4730)
        assert parsed.crease_units == (1238, 3587)


def test_fully_paired_upload_impose_barcode_matches_generated_jm646(
    client, user, monkeypatch
):
    product, profile, stock = _full_paired_option()
    job = _upload_job(client, user, product, profile, stock, monkeypatch)
    assert job.paper_stock_id == stock.pk
    assert job.job_spec["print"]["source"] == "paper_stock"
    geometry = job.job_spec["geometry"]
    assert geometry["duplo_code"] == "003"
    assert geometry["sheet_width"] == 936.0
    assert geometry["cut_width"] == 432.0
    assert geometry["cut_height"] == 648.0
    assert geometry["margin_top"] == 27.0
    assert geometry["margin_left"] == 27.0
    assert geometry["gutter_horizontal"] == 18.0

    impose_job_to_storage(job)
    job.refresh_from_db()
    pdf_bytes = _imposed_pdf_bytes(job)
    page = PdfReader(__import__("io").BytesIO(pdf_bytes)).pages[0]
    assert float(page.mediabox.width) == pytest.approx(936.0)
    assert float(page.mediabox.height) == pytest.approx(1368.0)
    assert "/Bc0" not in ((page.get("/Resources") or {}).get("/XObject") or {})
    content = page.get_contents().get_data()
    assert b"% Code 39 *0033*" in content
    assert content.count(b" re f") == 30
    assert b"57.600 0 0 18.000 14.184 14.184 cm" not in content
    assert job.imposed_file.name.endswith("_003_imposed.pdf")

    parsed = parse_duplo_file(write_duplo_file(profile))
    assert parsed.task_number == 3
    assert parsed.job_name == profile.name
    assert (parsed.sheet_width_units, parsed.sheet_length_units) == (3302, 4826)
    assert parsed.longitudinal_cut_units == (95, 1619, 1682, 3206)
    assert parsed.transverse_cut_units == (95, 2381, 2444, 4730)
    assert parsed.crease_units == (1238, 3587)
    assert profile_barcode_value(profile) == geometry["duplo_code"]
    assert (
        validate_duplo_profile(profile, stamped_barcode_value=geometry["duplo_code"]).ok
        is True
    )
