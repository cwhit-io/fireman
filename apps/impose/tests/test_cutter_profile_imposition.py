import io
from decimal import Decimal

import pytest
from django.urls import reverse
from pypdf import PageObject, PdfReader, PdfWriter

from apps.cutter.models import CutterProfile
from apps.impose.barcode import (
    BAR_HEIGHT_PT,
    NARROW_PT,
    QUIET_ZONE_PT,
    default_barcode_block_position,
)
from apps.impose.jobspec import resolve_geometry
from apps.impose.services import (
    get_template_effective_margins,
    impose_from_template,
    profile_imposition_target,
)

pytestmark = pytest.mark.django_db


def _pdf(width=100, height=100):
    buf = io.BytesIO()
    writer = PdfWriter()
    writer.add_page(PageObject.create_blank_page(width=width, height=height))
    writer.write(buf)
    return buf.getvalue()


def _template_with_profile(**profile_overrides):
    profile_values = {
        "name": "Impos Profile",
        "duplo_code": "001",
        "sheet_width": Decimal("936"),
        "sheet_height": Decimal("1368"),
        "cut_width": Decimal("432"),
        "cut_height": Decimal("648"),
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
    target = profile_imposition_target(profile)
    return target, profile


def test_layout_and_resolver_read_profile_geometry():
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
        sheet_width=Decimal("300"),
        sheet_height=Decimal("100"),
        cut_width=Decimal("100"),
        cut_height=Decimal("100"),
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


def test_impose_stamps_profile_duplo_code_and_barcode_rect():
    template, profile = _template_with_profile(
        name="Barcode Authority Profile",
        rows=1,
        margin_top=Decimal("40"),
        margin_right=Decimal("36"),
        margin_bottom=Decimal("662"),
    )
    out = io.BytesIO()
    impose_from_template(template, io.BytesIO(_pdf(252, 144)), out)
    page = PdfReader(io.BytesIO(out.getvalue())).pages[0]
    resources = page.get("/Resources") or {}
    assert "/Bc0" not in (resources.get("/XObject") or {})
    assert profile.duplo_code == "001"
    content = page.get_contents().get_data()
    assert b"% Code 39 *0011*" in content
    assert b"57.600 0 0 18.000 14.184 14.184 cm" not in content
    block_x, block_y = default_barcode_block_position(936.0, 1368.0)
    expected_first_bar = (
        f"{block_x + QUIET_ZONE_PT:.4f} {block_y:.4f} "
        f"{NARROW_PT:.4f} {BAR_HEIGHT_PT:.4f} re f"
    ).encode()
    assert expected_first_bar in content
    assert content.count(b" re f") == 30


def test_impose_profile_skips_barcode_when_print_barcode_off():
    template, _profile = _template_with_profile(
        name="No Barcode Profile", print_barcode=False
    )
    out = io.BytesIO()
    impose_from_template(template, io.BytesIO(_pdf(252, 144)), out)
    page = PdfReader(io.BytesIO(out.getvalue())).pages[0]
    resources = page.get("/Resources") or {}
    assert "/Bc0" not in (resources.get("/XObject") or {})
    content = page.get_contents().get_data()
    assert b"Code 39" not in content
    assert b" re f" not in content


def test_retired_template_admin_post_redirects(client, django_user_model):
    """The template admin screen is retired; old POSTs redirect, never save."""
    staff = django_user_model.objects.create_superuser(
        "sync-admin", "sync-admin@example.com", "pw-test-123"
    )
    client.force_login(staff)
    response = client.post(
        reverse("admin:impose_impositiontemplate_change", args=[1]),
        {"name": "Gone", "cutter_profile": "1"},
    )
    assert response.status_code == 302
    assert response.url == reverse("admin:impose_product_changelist")
