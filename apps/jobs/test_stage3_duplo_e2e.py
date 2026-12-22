"""Stage 3 end-to-end: upload → template → impose → barcode → .Jm646 parity."""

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
from apps.impose.jobspec import resolve_job_spec
from apps.impose.models import ImpositionTemplate, Size
from apps.jobs.models import PrintJob
from apps.jobs.services import impose_job_to_storage
from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db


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
    size = Size.objects.filter(
        width=Decimal(f"{width:.3f}"), height=Decimal(f"{height:.3f}")
    ).first()
    if size is not None:
        return size
    return Size.objects.create(
        name=name,
        width=Decimal(f"{width:.3f}"),
        height=Decimal(f"{height:.3f}"),
    )


def _template_26_28(name, code, cut_w, cut_h):
    sheet = _size(936, 1368, "Stage3 13 × 19 in")
    cut = _size(cut_w, cut_h, f"Stage3 {cut_w / 72:g} × {cut_h / 72:g} in")
    profile = CutterProfile.objects.create(
        name=(f"Stage3 {name}")[:30],
        duplo_code=code,
        sheet_size=sheet,
        cut_size=cut,
        bleed=Decimal("9.000"),
        columns=2,
        rows=2,
        barcode_x=Decimal("14.184"),
        barcode_y=Decimal("14.184"),
        barcode_width=Decimal("57.600"),
        barcode_height=Decimal("18.000"),
        print_barcode=True,
    )
    template = ImpositionTemplate.objects.create(
        name=f"Stage3 {name}",
        cutter_profile=profile,
    )
    return template, profile


def _full_paired_template():
    sheet = _size(936, 1368, "Stage3 Full 13 × 19 in")
    cut = _size(432, 648, "Stage3 Full 6 × 9 in")
    profile = CutterProfile.objects.create(
        name="Stage3 Full 13x19 Synthetic",
        duplo_code="003",
        sheet_size=sheet,
        cut_size=cut,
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
    profile_obj = PrinterProfile.objects.create(
        name="Stage3 Full 13x19 Printer", paper_stock=stock
    )
    template = ImpositionTemplate.objects.create(
        name="Stage3 Full 13x19 Synthetic",
        cutter_profile=profile,
        printer_profile=profile_obj,
        paper_stock=stock,
    )
    return template, profile, stock


def _upload_job(client, user, template, monkeypatch):
    monkeypatch.setattr("apps.jobs.views.process_job_task.delay", lambda *a, **kw: None)
    client.force_login(user)
    pdf = SimpleUploadedFile(
        "stage3.pdf", _minimal_pdf_bytes(), content_type="application/pdf"
    )
    response = client.post(
        reverse("jobs:upload"),
        {"file": pdf, "template_id": str(template.pk)},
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
def test_upload_impose_barcode_and_jm646_parity_for_templates_26_28(
    client, user, monkeypatch, name, code, cut_w, cut_h
):
    template, profile = _template_26_28(name, code, cut_w, cut_h)
    job = _upload_job(client, user, template, monkeypatch)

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
    assert job.printer_profile_id is None
    assert job.paper_stock_id is None
    spec = resolve_job_spec(template, validate_fiery=False)
    assert spec.print.has_target is False
    assert spec.print.source == "none"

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
    xobjects = page["/Resources"]["/XObject"]
    assert "/Bc0" in xobjects
    content = page.get_contents().get_data()
    assert code == profile.duplo_code
    assert profile_barcode_value(profile) == code
    assert b"57.600 0 0 18.000 14.184 14.184 cm" in content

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
        # Template 26 reproduces the known 13×19 sample geometry.
        assert parsed.longitudinal_cut_units == (95, 1619, 1682, 3206)
        assert parsed.transverse_cut_units == (95, 2381, 2444, 4730)
        assert parsed.crease_units == (1238, 3587)

    # Templates 26/28 remain unsendable until staff pair a PrinterProfile.
    monkeypatch.setattr(
        "apps.routing.services.send_to_fiery",
        lambda *a, **kw: (_ for _ in ()).throw(
            AssertionError("unpaired template must not send")
        ),
    )
    response = client.post(reverse("jobs:resend", args=[job.pk]), follow=True)
    assert response.status_code == 200
    assert (
        "No print preset is paired with this product option or template."
        in response.content.decode()
    )
    job.refresh_from_db()
    assert job.imposed_file


def test_fully_paired_upload_impose_barcode_matches_generated_jm646(
    client, user, monkeypatch
):
    template, profile, stock = _full_paired_template()
    job = _upload_job(client, user, template, monkeypatch)
    assert job.paper_stock_id == stock.pk
    assert job.printer_profile_id == template.printer_profile_id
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
    assert "/Bc0" in page["/Resources"]["/XObject"]
    content = page.get_contents().get_data()
    assert b"57.600 0 0 18.000 14.184 14.184 cm" in content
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
