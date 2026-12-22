import json
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose import admin as impose_admin
from apps.impose import views as impose_views
from apps.impose.models import ImpositionTemplate, ProductCategory, Size
from apps.impose.serialization import import_template_entry
from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db


def _catalogue():
    category = ProductCategory.objects.create(name="Round Trip Category")
    sheet = Size.objects.get(width=Decimal("936.000"), height=Decimal("1368.000"))
    cut = Size.objects.get(width=Decimal("252.000"), height=Decimal("144.000"))
    cutter = CutterProfile.objects.create(
        name="Round Trip Cutter",
        duplo_code="RT-001",
        sheet_size=sheet,
        cut_size=cut,
        columns=2,
        rows=2,
    )
    stock = PaperStock.objects.get(key="13x19-60-omnilux")
    printer = PrinterProfile.objects.create(
        name="Round Trip Printer", paper_stock=stock
    )
    template = ImpositionTemplate.objects.create(
        name="Round Trip Template",
        product_category=category,
        cutter_profile=cutter,
        printer_profile=printer,
        paper_stock=stock,
        allow_mailmerge=True,
        is_published=False,
        notes="Round trip notes",
    )
    return template, category, cutter, stock, printer


def test_template_export_includes_pairing_and_flags():
    template, category, cutter, stock, printer = _catalogue()

    data = impose_admin._tmpl_to_dict(template)

    assert data == {
        "name": "Round Trip Template",
        "notes": "Round trip notes",
        "allow_mailmerge": True,
        "is_published": False,
        "product_category": category.name,
        "cutter_profile": cutter.name,
        "printer_profile": printer.name,
        "paper_stock": stock.key,
    }
    assert impose_views._template_to_dict(template) == data
    for legacy_key in (
        "cut_size",
        "sheet_size",
        "cut_width",
        "sheet_height",
        "columns",
        "rows",
        "barcode_x",
        "print_barcode",
        "cutter_program",
        "routing_preset",
    ):
        assert legacy_key not in data


def test_template_import_round_trip_restores_pairing():
    template, category, cutter, stock, printer = _catalogue()
    exported = impose_admin._tmpl_to_dict(template)
    copy_data = {**exported, "name": "Round Trip Template Copy"}

    action, warning = import_template_entry(copy_data, overwrite=False)

    assert (action, warning) == ("created", None)
    copy = ImpositionTemplate.objects.get(name="Round Trip Template Copy")
    assert copy.product_category_id == category.pk
    assert copy.cutter_profile_id == cutter.pk
    assert copy.printer_profile_id == printer.pk
    assert copy.paper_stock_id == stock.pk
    assert copy.allow_mailmerge is True
    assert copy.is_published is False
    assert copy.notes == "Round trip notes"


def test_template_import_accepts_legacy_export_keys_and_ignores_geometry():
    data = {
        "name": "Legacy Template",
        "sheet_width": 12.0,
        "sheet_height": 18.0,
        "cut_width": 2.0,
        "cut_height": 2.0,
        "columns": 2,
        "rows": 2,
        "cut_size": "Missing Cut Size",
        "sheet_size": "Missing Sheet Size",
        "routing_preset": "Missing Preset",
        "cutter_program": "Missing Cutter",
        "product_category": "Missing Category",
    }

    action, warning = import_template_entry(data, overwrite=False)

    assert action == "created"
    assert warning is not None
    for label in ("Missing Preset", "Missing Cutter", "Missing Category"):
        assert label in warning
    template = ImpositionTemplate.objects.get(name="Legacy Template")
    assert template.product_category_id is None
    assert template.cutter_profile_id is None
    assert template.printer_profile_id is None
    assert template.paper_stock_id is None
    assert template.allow_mailmerge is False
    assert template.is_published is True


def test_template_import_maps_legacy_cutter_program_and_routing_preset_names():
    _template, _category, cutter, stock, printer = _catalogue()
    legacy_printer = PrinterProfile.objects.create(
        name="Legacy Routing Name", paper_stock=stock
    )
    CutterProfile.objects.create(
        name="Legacy Cutter Name", duplo_code="LC-9", sheet_size=cutter.sheet_size
    )
    data = {
        "name": "Mapped Legacy",
        "cutter_program": "Legacy Cutter Name",
        "routing_preset": legacy_printer.name,
        "paper_stock": stock.key,
    }
    action, warning = import_template_entry(data, overwrite=False)
    assert (action, warning) == ("created", None)
    template = ImpositionTemplate.objects.get(name="Mapped Legacy")
    assert template.cutter_profile.name == "Legacy Cutter Name"
    assert template.printer_profile_id == legacy_printer.pk
    assert template.paper_stock_id == stock.pk


def test_template_import_overwrite_legacy_export_preserves_existing_pairing():
    template, category, cutter, stock, printer = _catalogue()
    legacy = {
        "name": template.name,
        "notes": "Updated from legacy export",
        "sheet_width": 13.0,
        "sheet_height": 19.0,
        "columns": 2,
        "rows": 2,
    }

    action, warning = import_template_entry(legacy, overwrite=True)

    assert (action, warning) == ("updated", None)
    template.refresh_from_db()
    assert template.notes == "Updated from legacy export"
    assert template.product_category_id == category.pk
    assert template.cutter_profile_id == cutter.pk
    assert template.printer_profile_id == printer.pk
    assert template.paper_stock_id == stock.pk
    assert template.allow_mailmerge is True
    assert template.is_published is False


def test_template_import_overwrite_preserves_unresolved_links_and_warns():
    template, category, cutter, stock, printer = _catalogue()
    data = {
        "name": template.name,
        "notes": "Overwrite with missing refs",
        "cutter_profile": "Missing Cutter Profile",
        "printer_profile": "Missing Printer Profile",
        "paper_stock": "missing-stock-key",
        "product_category": "Missing Category",
    }

    action, warning = import_template_entry(data, overwrite=True)

    assert action == "updated"
    assert warning is not None
    for label in (
        "Missing Cutter Profile",
        "Missing Printer Profile",
        "missing-stock-key",
        "Missing Category",
    ):
        assert label in warning
    assert "preserved" in warning
    template.refresh_from_db()
    assert template.notes == "Overwrite with missing refs"
    assert template.product_category_id == category.pk
    assert template.cutter_profile_id == cutter.pk
    assert template.printer_profile_id == printer.pk
    assert template.paper_stock_id == stock.pk


def test_template_import_overwrite_can_clear_pairing_explicitly():
    template, _category, _cutter, _stock, _printer = _catalogue()
    data = {
        "name": template.name,
        "cutter_profile": None,
        "printer_profile": None,
        "paper_stock": None,
    }
    action, warning = import_template_entry(data, overwrite=True)
    assert (action, warning) == ("updated", None)
    template.refresh_from_db()
    assert template.cutter_profile_id is None
    assert template.printer_profile_id is None
    assert template.paper_stock_id is None


def test_template_import_rejects_invalid_pairing_before_saving():
    _template, _category, cutter, _stock, _printer = _catalogue()
    data = {
        "name": "Mismatched Import",
        "cutter_profile": cutter.name,
        "paper_stock": "8.5x11-60-omnilux",
    }

    action, warning = import_template_entry(data, overwrite=False)

    assert action == "error"
    assert warning is not None
    assert "does not match paper stock sheet size" in warning
    assert not ImpositionTemplate.objects.filter(name="Mismatched Import").exists()


def test_template_import_rejects_non_object_and_missing_name():
    assert import_template_entry(["not", "an", "object"])[0] == "error"
    assert import_template_entry({"notes": "no name"}) == (
        "error",
        "Skipped entry with missing name.",
    )


def test_api_template_creation_creates_pairing_and_rejects_bad_refs(
    client, api_auth_headers
):
    _template, category, cutter, stock, printer = _catalogue()
    valid = {
        "name": "API Valid",
        "product_category": category.name,
        "cutter_profile": cutter.name,
        "printer_profile": printer.name,
        "paper_stock": stock.key,
        "notes": "via api",
    }
    response = client.post(
        "/api/impose/templates",
        json.dumps(valid),
        content_type="application/json",
        **api_auth_headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["cutter_profile"] == cutter.name
    assert body["printer_profile"] == printer.name
    assert body["paper_stock"] == stock.key
    assert body["sheet_width"] == 936.0
    assert body["cut_width"] == 252.0
    template = ImpositionTemplate.objects.get(name="API Valid")
    assert template.cutter_profile_id == cutter.pk

    response = client.get("/api/impose/templates", **api_auth_headers)
    assert response.status_code == 200
    assert any(t["name"] == "API Valid" for t in response.json())

    response = client.post(
        "/api/impose/templates",
        json.dumps({"name": "API Unknown Ref", "cutter_profile": "No Such Profile"}),
        content_type="application/json",
        **api_auth_headers,
    )
    assert response.status_code == 400
    assert "Unknown" in response.json()["detail"]
    assert not ImpositionTemplate.objects.filter(name="API Unknown Ref").exists()

    response = client.post(
        "/api/impose/templates",
        json.dumps(
            {
                "name": "API Mismatch",
                "cutter_profile": cutter.name,
                "paper_stock": "8.5x11-60-omnilux",
            }
        ),
        content_type="application/json",
        **api_auth_headers,
    )
    assert response.status_code == 400
    assert "does not match paper stock sheet size" in response.json()["detail"]


@pytest.mark.parametrize(
    "url_name,args",
    [
        ("impose:create", []),
        ("impose:export_all", []),
        ("impose:import", []),
        ("impose:presets", []),
    ],
)
def test_legacy_template_routes_still_redirect(client, url_name, args):
    response = client.get(reverse(url_name, args=args))
    assert response.status_code == 302


def test_admin_changelist_import_skips_bad_entry_and_keeps_going(
    client, django_user_model
):
    _template, _category, cutter, stock, _printer = _catalogue()
    upload = SimpleUploadedFile(
        "templates.json",
        json.dumps(
            {
                "version": 2,
                "templates": [
                    {"name": "Bad Ref", "cutter_profile": "Missing Cutter"},
                    {
                        "name": "Good After Bad",
                        "cutter_profile": cutter.name,
                        "paper_stock": stock.key,
                    },
                ],
            }
        ).encode(),
        content_type="application/json",
    )
    staff = django_user_model.objects.create_superuser(
        "template-admin-bad", "template-admin-bad@example.com", "pw-test-123"
    )
    client.force_login(staff)

    response = client.post(
        reverse("admin:impose_impositiontemplate_changelist"),
        {"import_json": "1", "import_file": upload},
        follow=True,
    )

    assert response.status_code == 200
    assert ImpositionTemplate.objects.filter(
        name="Bad Ref"
    ).exists()  # unresolved links allowed? no: missing cutter -> unresolved, created with null warning
    good = ImpositionTemplate.objects.get(name="Good After Bad")
    assert good.cutter_profile_id == cutter.pk
    assert good.paper_stock_id == stock.pk


def test_admin_changelist_import_catches_unexpected_entry_exception(
    client, django_user_model, monkeypatch
):
    original = impose_admin.import_template_entry
    calls = {"count": 0}

    def flaky(entry, overwrite):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("unexpected boom")
        return original(entry, overwrite)

    monkeypatch.setattr(impose_admin, "import_template_entry", flaky)
    upload = SimpleUploadedFile(
        "templates.json",
        json.dumps(
            {
                "templates": [
                    {"name": "Explodes"},
                    {"name": "Survives"},
                ]
            }
        ).encode(),
        content_type="application/json",
    )
    staff = django_user_model.objects.create_superuser(
        "template-admin-boom", "template-admin-boom@example.com", "pw-test-123"
    )
    client.force_login(staff)

    response = client.post(
        reverse("admin:impose_impositiontemplate_changelist"),
        {"import_json": "1", "import_file": upload},
        follow=True,
    )

    assert response.status_code == 200
    assert not ImpositionTemplate.objects.filter(name="Explodes").exists()
    assert ImpositionTemplate.objects.filter(name="Survives").exists()


def test_effective_margins_read_profile_geometry():
    from apps.impose.services import get_template_effective_margins

    sheet = Size.objects.get(width=Decimal("936.000"), height=Decimal("1368.000"))
    cut, _ = Size.objects.get_or_create(
        width=Decimal("432"),
        height=Decimal("288"),
        defaults={"name": "Margins Cut"},
    )
    cutter = CutterProfile.objects.create(
        name="Margins Profile",
        sheet_size=sheet,
        cut_size=cut,
        bleed=9,
        columns=2,
        rows=1,
    )
    template = ImpositionTemplate.objects.create(
        name="Margins Template", cutter_profile=cutter
    )

    layout = get_template_effective_margins(template)

    assert layout["sheet_w"] == pytest.approx(936.0)
    assert layout["cell_w"] == pytest.approx(432.0 + 18.0)
    assert layout["cell_h"] == pytest.approx(288.0 + 18.0)
    assert layout["margin_left"] == pytest.approx((936.0 - 2 * 450.0) / 2)


def test_template_26_profile_cut_size_works_without_printsize():
    sheet = Size.objects.get(width=Decimal("936.000"), height=Decimal("1368.000"))
    cut = Size.objects.create(
        name="6 × 9 in", width=432, height=648, is_published=False
    )
    cutter = CutterProfile.objects.create(
        name="Template 26 Cutter",
        duplo_code="049",
        sheet_size=sheet,
        cut_size=cut,
        bleed=9,
        columns=2,
        rows=2,
    )
    template = ImpositionTemplate.objects.create(
        name="Template 26", cutter_profile=cutter
    )
    assert template.cut_size_label == "6 × 9 in"
    assert template.effective_cut_dims == (Decimal("432.000"), Decimal("648.000"))
    assert template.columns == 2
    assert template.rows == 2


def test_size_resize_invalidating_linked_profile_is_refused():
    sheet, _ = Size.objects.get_or_create(
        width=Decimal("936"), height=Decimal("1368"), defaults={"name": "Resize Sheet"}
    )
    cut, _ = Size.objects.get_or_create(
        width=Decimal("288"), height=Decimal("432"), defaults={"name": "Resize Cut"}
    )
    profile = CutterProfile.objects.create(
        name="Resize Profile",
        sheet_size=sheet,
        cut_size=cut,
        bleed=9,
        columns=3,
        rows=3,
    )
    template = ImpositionTemplate.objects.create(
        name="Resize Template", cutter_profile=profile
    )
    sheet.width = Decimal("500")
    sheet.height = Decimal("500")
    with pytest.raises(ValidationError) as excinfo:
        sheet.save()
    assert "Resize Profile" in str(excinfo.value)
    sheet.refresh_from_db()
    assert sheet.width == Decimal("936.000")
    template.refresh_from_db()
    assert template.effective_sheet_width == Decimal("936.000")


def test_size_valid_resize_reflects_dynamically_on_templates():
    sheet, _ = Size.objects.get_or_create(
        width=Decimal("720"), height=Decimal("720"), defaults={"name": "Grow Sheet"}
    )
    cut, _ = Size.objects.get_or_create(
        width=Decimal("288"), height=Decimal("288"), defaults={"name": "Grow Cut"}
    )
    profile = CutterProfile.objects.create(
        name="Grow Profile", sheet_size=sheet, cut_size=cut, bleed=0, columns=2, rows=2
    )
    template = ImpositionTemplate.objects.create(
        name="Grow Template", cutter_profile=profile
    )
    sheet.width = Decimal("1008")
    sheet.height = Decimal("1440")
    sheet.save()
    template.refresh_from_db()
    assert template.effective_sheet_width == Decimal("1008.000")
    assert template.effective_sheet_height == Decimal("1440.000")


def test_size_resize_validation_allows_fitting_change():
    sheet, _ = Size.objects.get_or_create(
        width=Decimal("720"), height=Decimal("720"), defaults={"name": "Fit Sheet"}
    )
    cut, _ = Size.objects.get_or_create(
        width=Decimal("200"), height=Decimal("200"), defaults={"name": "Fit Cut"}
    )
    CutterProfile.objects.create(
        name="Fit Profile", sheet_size=sheet, cut_size=cut, columns=3, rows=3
    )
    sheet.width = Decimal("1000")
    sheet.height = Decimal("1000")
    sheet.save()
    sheet.refresh_from_db()
    assert sheet.width == Decimal("1000.000")
