from decimal import Decimal

import pytest
from django.urls import reverse

from apps.cutter.models import CutterProfile, CutterProgram
from apps.estimates.models import PaperStock
from apps.impose.models import (
    ImpositionTemplate,
    PrintSize,
    ProductCategory,
    Size,
)
from apps.impose.serialization import import_template_entry, template_to_dict
from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db


def _login(client, django_user_model, username="cutter-admin"):
    staff = django_user_model.objects.create_superuser(
        username, f"{username}@example.com", "pw-test-123"
    )
    client.force_login(staff)
    return staff


def _geometry():
    sheet, _ = Size.objects.get_or_create(
        width=Decimal("936.000"),
        height=Decimal("1368.000"),
        defaults={"name": "Admin 13 × 19 in"},
    )
    cut, _ = Size.objects.get_or_create(
        width=Decimal("252.000"),
        height=Decimal("144.000"),
        defaults={"name": "Admin 3.5 × 2 in"},
    )
    return sheet, cut


def _profile_post(**overrides):
    data = {
        "name": "Admin Cutter Profile",
        "duplo_code": "003",
        "active": "on",
        "notes": "",
        "sheet_size": "",
        "cut_size": "",
        "bleed": "0.125",
        "margin_top": "0",
        "margin_right": "0",
        "margin_bottom": "0",
        "margin_left": "0",
        "gutter_horizontal": "0",
        "gutter_vertical": "0",
        "columns": "3",
        "rows": "8",
        "print_barcode": "on",
        "barcode_x": "0.25",
        "barcode_y": "0.25",
        "barcode_width": "1.25",
        "barcode_height": "0.35",
        "crease_lines": "[]",
        "slit_lines": "[]",
        "perforation_lines": "[]",
        "pair_template": "",
    }
    data.update(overrides)
    return data


def test_cutter_profile_admin_add_change_duplicate_and_preview(
    client, django_user_model
):
    _login(client, django_user_model)
    sheet, cut = _geometry()
    template = ImpositionTemplate.objects.create(
        name="Admin Pairing Template",
        cut_width=Decimal("252.000"),
        cut_height=Decimal("144.000"),
        sheet_width=Decimal("936.000"),
        sheet_height=Decimal("1368.000"),
        columns=3,
        rows=8,
        bleed=Decimal("9.000"),
        barcode_x=Decimal("14.184"),
        barcode_y=Decimal("14.184"),
        barcode_width=Decimal("57.600"),
        barcode_height=Decimal("18.000"),
        notes="template notes",
    )

    # Add form renders the cohesive card layout + preview panel.
    response = client.get(reverse("admin:cutter_cutterprofile_add"))
    assert response.status_code == 200
    html = response.content.decode()
    assert "tpl-admin-layout" in html
    assert "cutter-layout-preview" in html
    assert 'data-preview-url="' in html
    assert "Geometry" in html
    assert "Barcode placement" in html
    assert "Crease / slit / perforation lines" in html
    assert "js/cutter/admin_profile.js" in html
    assert "Fit grid to sheet" in html
    assert "Start from a template" in html

    # Create + pair into a template in one save.
    response = client.post(
        reverse("admin:cutter_cutterprofile_add"),
        _profile_post(
            name="Fast Created Cutter",
            sheet_size=str(sheet.pk),
            cut_size=str(cut.pk),
            pair_template=str(template.pk),
        ),
        follow=True,
    )
    assert response.status_code == 200
    profile = CutterProfile.objects.get(name="Fast Created Cutter")
    assert profile.sheet_size_id == sheet.pk
    assert profile.cut_size_id == cut.pk
    assert profile.bleed == Decimal("9.000")
    assert profile.barcode_x == Decimal("18.000")
    assert profile.barcode_y == Decimal("18.000")
    assert profile.barcode_width == Decimal("90.000")
    assert profile.barcode_height == Decimal("25.200")
    template.refresh_from_db()
    assert template.cutter_profile_id == profile.pk

    # Change form round-trips inches and saves edits.
    change_url = reverse("admin:cutter_cutterprofile_change", args=[profile.pk])
    response = client.get(change_url)
    assert response.status_code == 200
    form = response.context["adminform"].form
    assert form.initial["bleed"] == "0.125"
    assert form.initial["barcode_x"] == "0.25"
    assert "cutter-preview-svg" in response.content.decode()
    response = client.post(
        change_url,
        _profile_post(
            name="Fast Created Cutter Edited",
            sheet_size=str(sheet.pk),
            cut_size=str(cut.pk),
            columns="2",
            rows="4",
            pair_template="",
        ),
    )
    assert response.status_code == 302
    profile.refresh_from_db()
    assert profile.name == "Fast Created Cutter Edited"
    assert profile.columns == 2
    assert profile.rows == 4
    # Existing pairing is preserved when pair_template is left blank.
    template.refresh_from_db()
    assert template.cutter_profile_id == profile.pk

    # Duplicate view prefills a unique copy.
    dup_url = reverse("admin:cutter_cutterprofile_duplicate", args=[profile.pk])
    response = client.get(dup_url, follow=True)
    assert response.status_code == 200
    assert response.redirect_chain[-1][0].endswith(f"?duplicate={profile.pk}")
    dup_form = response.context["adminform"].form
    assert dup_form.initial["name"] == "Fast Created Cutter Edited (copy)"
    assert dup_form.initial["sheet_size"] == sheet.pk
    assert dup_form.initial["cut_size"] == cut.pk
    assert dup_form.initial["bleed"] == "0.125"
    assert "Starting from a copy of" in response.content.decode()

    # Changelist duplicate action redirects to the prefilled add form.
    response = client.post(
        reverse("admin:cutter_cutterprofile_changelist"),
        {
            "action": "duplicate_profile_selected",
            "_selected_action": [str(profile.pk)],
        },
    )
    assert response.status_code == 302
    assert response.url.endswith(
        reverse("admin:cutter_cutterprofile_add") + f"?duplicate={profile.pk}"
    )

    # Preview endpoint returns SVG metrics and overflow warnings.
    preview_url = reverse("admin:cutter_cutterprofile_layout_preview")
    payload = client.post(
        preview_url,
        {
            "sheet_size": str(sheet.pk),
            "cut_size": str(cut.pk),
            "bleed": "0.125",
            "columns": "3",
            "rows": "8",
            "barcode_x": "0.25",
            "barcode_y": "0.25",
            "barcode_width": "1.25",
            "barcode_height": "0.35",
            "print_barcode": "1",
        },
    ).json()
    assert "<svg" in payload["svg"]
    assert payload["metrics"]["cut"] == "3.5 × 2 in"
    assert payload["metrics"]["sheet"] == "13 × 19 in"
    assert payload["metrics"]["grid"] == "3 × 8 (24 cells)"
    assert payload["metrics"]["fits"] is True
    overflow = client.post(
        preview_url,
        {
            "sheet_size": str(sheet.pk),
            "cut_size": str(cut.pk),
            "bleed": "0.125",
            "columns": "4",
            "rows": "8",
            "print_barcode": "0",
        },
    ).json()
    assert overflow["metrics"]["fits"] is False
    assert "overflows the sheet width" in overflow["warnings"][0]


def test_cutter_profile_admin_prefills_from_template_with_barcode_precedence(
    client, django_user_model
):
    _login(client, django_user_model)
    sheet, cut = _geometry()
    cutter_program = CutterProgram.objects.create(
        name="Template Cutter Program",
        duplo_code="003",
        barcode_x=Decimal("18.000"),
        barcode_y=Decimal("9.000"),
        barcode_width=Decimal("90.000"),
        barcode_height=Decimal("25.200"),
    )
    template = ImpositionTemplate.objects.create(
        name="Prefill Source Template",
        cut_width=Decimal("252.000"),
        cut_height=Decimal("144.000"),
        sheet_width=Decimal("936.000"),
        sheet_height=Decimal("1368.000"),
        bleed=Decimal("9.000"),
        columns=3,
        rows=8,
        barcode_x=Decimal("14.184"),
        barcode_y=Decimal("14.184"),
        barcode_width=Decimal("57.600"),
        barcode_height=Decimal("18.000"),
        cutter_program=cutter_program,
        notes="prefill notes",
    )

    response = client.get(
        reverse("admin:cutter_cutterprofile_add") + f"?template={template.pk}"
    )
    assert response.status_code == 200
    form = response.context["adminform"].form
    assert form.initial["sheet_size"] == sheet.pk
    assert form.initial["cut_size"] == cut.pk
    assert form.initial["bleed"] == "0.125"
    assert form.initial["columns"] == 3
    assert form.initial["rows"] == 8
    assert form.initial["pair_template"] == template.pk
    assert form.initial["duplo_code"] == "003"
    # Legacy cutter program wins barcode placement.
    assert form.initial["barcode_x"] == "0.25"
    assert form.initial["barcode_y"] == "0.125"
    assert form.initial["barcode_width"] == "1.25"
    assert form.initial["barcode_height"] == "0.35"
    assert "Prefilled from template" in response.content.decode()

    # Template edit page exposes the quick "New cutter profile" link.
    response = client.get(
        reverse("admin:impose_impositiontemplate_change", args=[template.pk])
    )
    assert response.status_code == 200
    assert (
        reverse("admin:cutter_cutterprofile_add") + f"?template={template.pk}"
        in response.content.decode()
    )


def _template_post_data(**overrides):
    data = {
        "name": "Pairing Admin Template",
        "product_category": "",
        "is_published": "on",
        "notes": "",
        "cut_size": "",
        "sheet_size": "",
        "bleed": "0.125",
        "columns": "1",
        "rows": "1",
        "cutter_program": "",
        "print_barcode": "on",
        "barcode_x": "",
        "barcode_y": "",
        "barcode_width": "1.25",
        "barcode_height": "0.35",
        "routing_preset": "",
        "cutter_profile": "",
        "printer_profile": "",
        "paper_stock": "",
        "allow_mailmerge": "",
        "cut_width": "3.5",
        "cut_height": "2",
        "sheet_width": "13",
        "sheet_height": "19",
        "margin_top": "0",
        "margin_right": "0",
        "margin_bottom": "0",
        "margin_left": "0",
        "jobs-TOTAL_FORMS": "0",
        "jobs-INITIAL_FORMS": "0",
        "jobs-MIN_NUM_FORMS": "0",
        "jobs-MAX_NUM_FORMS": "0",
    }
    data.update(overrides)
    return data


def test_template_admin_pairs_profiles_and_duplicate_copies_pairing(
    client, django_user_model
):
    _login(client, django_user_model)
    sheet, cut = _geometry()
    category = ProductCategory.objects.create(name="Pairing Category")
    cutter_profile = CutterProfile.objects.create(
        name="Pairing Cutter Profile", sheet_size=sheet, cut_size=cut
    )
    stock = PaperStock.objects.create(
        key="pairing-stock",
        name="13×19 Pairing Stock",
        sheet_size=sheet,
        price_per_m=Decimal("42.00"),
    )
    printer_profile = PrinterProfile.objects.create(
        name="Pairing Printer Profile", paper_stock=stock
    )
    print_size_cut = PrintSize.objects.create(
        name="Pairing Cut",
        width=Decimal("252"),
        height=Decimal("144"),
        size_type=PrintSize.SizeType.CUT,
        size=cut,
    )
    print_size_sheet = PrintSize.objects.create(
        name="Pairing Sheet",
        width=Decimal("936"),
        height=Decimal("1368"),
        size_type=PrintSize.SizeType.SHEET,
        size=sheet,
    )

    response = client.get(reverse("admin:impose_impositiontemplate_add"))
    assert response.status_code == 200
    html = response.content.decode()
    assert "Print engine pairing" in html
    assert "Print engine pairing" in html

    response = client.post(
        reverse("admin:impose_impositiontemplate_add"),
        _template_post_data(
            product_category=str(category.pk),
            cut_size=str(print_size_cut.pk),
            sheet_size=str(print_size_sheet.pk),
            cutter_profile=str(cutter_profile.pk),
            printer_profile=str(printer_profile.pk),
            paper_stock=str(stock.pk),
        ),
    )
    assert response.status_code == 302
    template = ImpositionTemplate.objects.get(name="Pairing Admin Template")
    assert template.cutter_profile_id == cutter_profile.pk
    assert template.printer_profile_id == printer_profile.pk
    assert template.paper_stock_id == stock.pk

    # Duplicate prefill includes the new pairing FKs.
    response = client.get(
        reverse("admin:impose_impositiontemplate_duplicate", args=[template.pk]),
        follow=True,
    )
    form = response.context["adminform"].form
    assert form.initial["cutter_profile"] == cutter_profile.pk
    assert form.initial["printer_profile"] == printer_profile.pk
    assert form.initial["paper_stock"] == stock.pk

    # Export/import round trips the new pairing references.
    exported = template_to_dict(template)
    assert exported["cutter_profile"] == cutter_profile.name
    assert exported["printer_profile"] == printer_profile.name
    assert exported["paper_stock"] == stock.key
    copy_data = {**exported, "name": "Pairing Admin Template Copy"}
    action, warning = import_template_entry(copy_data, overwrite=False)
    assert (action, warning) == ("created", None)
    copy = ImpositionTemplate.objects.get(name="Pairing Admin Template Copy")
    assert copy.cutter_profile_id == cutter_profile.pk
    assert copy.printer_profile_id == printer_profile.pk
    assert copy.paper_stock_id == stock.pk
