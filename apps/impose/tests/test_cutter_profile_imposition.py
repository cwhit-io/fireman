import io
import logging
from decimal import Decimal

import pytest
from django.urls import reverse
from pypdf import PageObject, PdfReader, PdfWriter

from apps.cutter.models import CutterProfile, CutterProgram
from apps.impose.jobspec import resolve_geometry
from apps.impose.models import ImpositionTemplate, Size
from apps.impose.services import get_template_effective_margins, impose_from_template

pytestmark = pytest.mark.django_db


def _pdf(width=100, height=100):
    buf = io.BytesIO()
    writer = PdfWriter()
    writer.add_page(PageObject.create_blank_page(width=width, height=height))
    writer.write(buf)
    return buf.getvalue()


def _size(name, width, height):
    size, _ = Size.objects.get_or_create(
        width=Decimal(str(width)),
        height=Decimal(str(height)),
        defaults={"name": name},
    )
    return size


def _template_with_profile(**profile_overrides):
    profile_values = {
        "name": "Impos Profile",
        "duplo_code": "001",
        "sheet_size": _size("Impos Sheet", 936, 1368),
        "cut_size": _size("Impos Cut", 432, 648),
        "bleed": Decimal("9"),
        "columns": 2,
        "rows": 2,
        "barcode_x": Decimal("14.184"),
        "barcode_y": Decimal("14.184"),
        "barcode_width": Decimal("57.6"),
        "barcode_height": Decimal("18"),
        "print_barcode": True,
    }
    profile_values.update(profile_overrides)
    profile = CutterProfile.objects.create(**profile_values)
    template = ImpositionTemplate.objects.create(
        name=f"Template {profile.name}",
        cutter_profile=profile,
        sheet_width=Decimal("900"),
        sheet_height=Decimal("900"),
        cut_width=Decimal("100"),
        cut_height=Decimal("100"),
        bleed=Decimal("0"),
        columns=1,
        rows=1,
        barcode_x=Decimal("1"),
        barcode_y=Decimal("1"),
    )
    return template, profile


def test_layout_and_resolver_read_profile_over_drifted_legacy_scalars():
    template, profile = _template_with_profile(
        margin_left=Decimal("10"),
        margin_right=Decimal("20"),
        margin_top=Decimal("10"),
        margin_bottom=Decimal("18"),
        gutter_horizontal=Decimal("6"),
        gutter_vertical=Decimal("8"),
        columns=2,
        rows=2,
    )
    layout = get_template_effective_margins(template)
    assert layout["source"] == "cutter_profile"
    assert layout["sheet_w"] == 936.0
    assert layout["sheet_h"] == 1368.0
    assert layout["cell_w"] == 450.0
    assert layout["cell_h"] == 666.0
    assert layout["gutter_horizontal"] == 6.0
    assert layout["gutter_vertical"] == 8.0
    assert layout["margin_left"] == 10.0
    assert layout["margin_right"] == 20.0
    assert layout["margin_top"] == 10.0
    assert layout["margin_bottom"] == 18.0

    geometry, warnings = resolve_geometry(template)
    assert warnings == []
    assert geometry.source == "cutter_profile"
    assert geometry.columns == 2
    assert geometry.rows == 2
    assert geometry.cells[1].trim_left == pytest.approx(10 + 450 + 6 + 9)
    assert geometry.cells[2].trim_bottom == pytest.approx(1368 - 10 - 2 * 666 - 8 + 9)


def test_impose_uses_profile_geometry_grid_and_gutter_placement():
    template, _profile = _template_with_profile(
        name="Gutter Impos Profile",
        sheet_size=_size("Gutter Sheet", 300, 100),
        cut_size=_size("Gutter Cut", 100, 100),
        bleed=Decimal("0"),
        columns=2,
        rows=1,
        gutter_horizontal=Decimal("100"),
        gutter_vertical=Decimal("0"),
        barcode_x=None,
        barcode_y=None,
        print_barcode=False,
        duplo_code="",
    )
    out = io.BytesIO()
    impose_from_template(
        template, io.BytesIO(_pdf(100, 100)), out, pages_are_unique=False
    )
    content = PdfReader(io.BytesIO(out.getvalue())).pages[0].get_contents().get_data()
    # First cell starts at x=0, second cell is shifted right by cell_w + gutter = 200 pt.
    assert b"1.000000 0 0 1.000000 0.0000 0.0000 cm" in content
    assert b"1.000000 0 0 1.000000 200.0000 0.0000 cm" in content


def test_impose_stamps_profile_duplo_code_not_legacy_cutter_program():
    old_program = CutterProgram.objects.create(
        name="Legacy Program",
        duplo_code="002",
        barcode_x=Decimal("1"),
        barcode_y=Decimal("1"),
    )
    template, profile = _template_with_profile(name="Barcode Authority Profile")
    # Legacy template / cutter program point at a different code and rect.
    ImpositionTemplate.objects.filter(pk=template.pk).update(
        cutter_program=old_program,
        barcode_x=Decimal("1"),
        barcode_y=Decimal("1"),
        barcode_width=Decimal("10"),
        barcode_height=Decimal("10"),
    )
    template.refresh_from_db()
    out = io.BytesIO()
    impose_from_template(template, io.BytesIO(_pdf(252, 144)), out)
    page = PdfReader(io.BytesIO(out.getvalue())).pages[0]
    xobjects = page["/Resources"]["/XObject"]
    assert "/Bc0" in xobjects
    assert profile.duplo_code == "001"


def test_impose_profile_skips_barcode_when_print_barcode_off():
    template, _profile = _template_with_profile(
        name="No Barcode Profile", print_barcode=False
    )
    out = io.BytesIO()
    impose_from_template(template, io.BytesIO(_pdf(252, 144)), out)
    page = PdfReader(io.BytesIO(out.getvalue())).pages[0]
    resources = page.get("/Resources") or {}
    assert "/Bc0" not in (resources.get("/XObject") or {})


def test_legacy_fallback_logs_warning_when_no_cutter_profile(caplog):
    template = ImpositionTemplate.objects.create(
        name="Legacy No Profile",
        sheet_width=Decimal("576"),
        sheet_height=Decimal("432"),
        cut_width=Decimal("288"),
        cut_height=Decimal("432"),
        bleed=Decimal("0"),
        columns=2,
        rows=1,
        barcode_x=Decimal("18"),
        barcode_y=Decimal("18"),
    )
    with caplog.at_level(logging.WARNING, logger="apps.impose.jobspec"):
        geometry, warnings = resolve_geometry(template)
        layout = get_template_effective_margins(template)
    assert geometry.source == "legacy_template"
    assert warnings
    assert any("no paired CutterProfile" in r.getMessage() for r in caplog.records)
    assert layout["cols"] == 2
    assert layout["cell_w"] == 288.0


def test_admin_form_keeps_legacy_fields_in_sync_with_paired_cutter_profile(
    client, django_user_model
):
    template, profile = _template_with_profile(name="Admin Sync Profile")
    staff = django_user_model.objects.create_superuser(
        "sync-admin", "sync-admin@example.com", "pw-test-123"
    )
    client.force_login(staff)
    response = client.post(
        reverse("admin:impose_impositiontemplate_change", args=[template.pk]),
        {
            "name": template.name,
            "product_category": "",
            "is_published": "on",
            "notes": "",
            "cut_size": "",
            "sheet_size": "",
            "bleed": "0.5",
            "columns": "1",
            "rows": "1",
            "cutter_program": "",
            "print_barcode": "",
            "barcode_x": "0.5",
            "barcode_y": "0.5",
            "barcode_width": "0.5",
            "barcode_height": "0.5",
            "routing_preset": "",
            "cutter_profile": str(profile.pk),
            "printer_profile": "",
            "paper_stock": "",
            "allow_mailmerge": "",
            "cut_width": "1",
            "cut_height": "1",
            "sheet_width": "1",
            "sheet_height": "1",
            "margin_top": "0",
            "margin_right": "0",
            "margin_bottom": "0",
            "margin_left": "0",
            "jobs-TOTAL_FORMS": "0",
            "jobs-INITIAL_FORMS": "0",
            "jobs-MIN_NUM_FORMS": "0",
            "jobs-MAX_NUM_FORMS": "0",
        },
    )
    assert response.status_code == 302
    template.refresh_from_db()
    assert template.sheet_width == Decimal("936.000")
    assert template.sheet_height == Decimal("1368.000")
    assert template.cut_width == Decimal("432.000")
    assert template.cut_height == Decimal("648.000")
    assert template.columns == 2
    assert template.rows == 2
    assert template.bleed == profile.bleed
    assert template.barcode_width == profile.barcode_width
    assert template.barcode_height == profile.barcode_height
    assert template.print_barcode is profile.print_barcode


def test_model_save_syncs_legacy_fields_from_profile():
    profile = CutterProfile.objects.create(
        name="Model Sync Profile",
        duplo_code="007",
        sheet_size=_size("Model Sync Sheet", 792, 1224),
        cut_size=_size("Model Sync Cut", 396, 612),
        bleed=Decimal("9"),
        columns=2,
        rows=2,
        barcode_x=Decimal("18"),
        barcode_y=Decimal("9"),
        barcode_width=Decimal("90"),
        barcode_height=Decimal("25.2"),
        print_barcode=False,
    )
    template = ImpositionTemplate.objects.create(
        name="Model Sync Template",
        cutter_profile=profile,
        sheet_width=Decimal("1"),
        sheet_height=Decimal("1"),
    )
    template.refresh_from_db()
    assert template.sheet_width == Decimal("792.000")
    assert template.cut_width == Decimal("396.000")
    assert template.columns == 2
    assert template.barcode_x == Decimal("18.000")
    assert template.barcode_y == Decimal("9.000")
    assert template.print_barcode is False
