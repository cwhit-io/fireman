import json
from decimal import Decimal

import pytest
from django.urls import reverse

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import ImpositionTemplate, ProductCategory, Size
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


def _profile(name, sheet, cut, **overrides):
    values = {
        "name": name,
        "duplo_code": "003",
        "sheet_size": sheet,
        "cut_size": cut,
        "bleed": Decimal("9.000"),
        "columns": 3,
        "rows": 8,
        "barcode_x": Decimal("18.000"),
        "barcode_y": Decimal("18.000"),
        "barcode_width": Decimal("90.000"),
        "barcode_height": Decimal("25.200"),
    }
    values.update(overrides)
    return CutterProfile.objects.create(**values)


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
        name="Admin Pairing Template", notes="template notes"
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


def test_cutter_profile_admin_prefills_from_paired_template_and_duplicate_tool(
    client, django_user_model
):
    _login(client, django_user_model)
    sheet, cut = _geometry()
    source_profile = _profile(
        "Template Cutter Profile",
        sheet,
        cut,
        duplo_code="003",
        barcode_x=Decimal("18.000"),
        barcode_y=Decimal("9.000"),
    )
    template = ImpositionTemplate.objects.create(
        name="Prefill Source Template",
        cutter_profile=source_profile,
        notes="prefill notes",
    )

    response = client.get(
        reverse("admin:cutter_cutterprofile_add") + f"?template={template.pk}"
    )
    assert response.status_code == 200
    form = response.context["adminform"].form
    assert form.initial["name"] == "Prefill Source Template"
    assert form.initial["sheet_size"] == sheet.pk
    assert form.initial["cut_size"] == cut.pk
    assert form.initial["bleed"] == "0.125"
    assert form.initial["columns"] == 3
    assert form.initial["rows"] == 8
    assert form.initial["pair_template"] == template.pk
    assert form.initial["duplo_code"] == "003"
    assert form.initial["barcode_x"] == "0.25"
    assert form.initial["barcode_y"] == "0.125"
    assert form.initial["barcode_width"] == "1.25"
    assert form.initial["barcode_height"] == "0.35"
    assert "Prefilled from template" in response.content.decode()

    # Duplicate paired cutter profile opens the add form prefilled + paired.
    response = client.get(
        reverse("admin:cutter_cutterprofile_add")
        + f"?duplicate={source_profile.pk}&template={template.pk}"
    )
    assert response.status_code == 200
    dup_form = response.context["adminform"].form
    assert dup_form.initial["name"] == "Template Cutter Profile (copy)"
    assert dup_form.initial["pair_template"] == template.pk

    # Template edit page exposes the quick "New cutter profile" and duplicate links.
    response = client.get(
        reverse("admin:impose_impositiontemplate_change", args=[template.pk])
    )
    assert response.status_code == 200
    html = response.content.decode()
    assert (
        reverse("admin:cutter_cutterprofile_add") + f"?template={template.pk}" in html
    )
    assert (
        reverse("admin:cutter_cutterprofile_add")
        + f"?duplicate={source_profile.pk}&template={template.pk}"
        in html
    )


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

    response = client.get(reverse("admin:impose_impositiontemplate_add"))
    assert response.status_code == 200
    html = response.content.decode()
    assert "Print engine pairing" in html
    assert "data-cut-width-in=" in html
    assert "data-sheet-width-in=" in html

    post_data = {
        "name": "Pairing Admin Template",
        "product_category": str(category.pk),
        "is_published": "on",
        "notes": "",
        "cutter_profile": str(cutter_profile.pk),
        "printer_profile": str(printer_profile.pk),
        "paper_stock": str(stock.pk),
        "allow_mailmerge": "",
        "jobs-TOTAL_FORMS": "0",
        "jobs-INITIAL_FORMS": "0",
        "jobs-MIN_NUM_FORMS": "0",
        "jobs-MAX_NUM_FORMS": "0",
    }
    response = client.post(reverse("admin:impose_impositiontemplate_add"), post_data)
    assert response.status_code == 302
    template = ImpositionTemplate.objects.get(name="Pairing Admin Template")
    assert template.cutter_profile_id == cutter_profile.pk
    assert template.printer_profile_id == printer_profile.pk
    assert template.paper_stock_id == stock.pk

    # Live preview endpoint resolves the paired cutter profile.
    preview = client.post(
        reverse("admin:impose_impositiontemplate_layout_preview"),
        {"cutter_profile": str(cutter_profile.pk)},
    ).json()
    assert "<svg" in preview["svg"]
    assert preview["metrics"]["cut"] == "3.5 × 2 in"
    assert preview["metrics"]["sheet"] == "13 × 19 in"

    # Duplicate prefill includes the pairing FKs.
    response = client.get(
        reverse("admin:impose_impositiontemplate_duplicate", args=[template.pk]),
        follow=True,
    )
    form = response.context["adminform"].form
    assert form.initial["cutter_profile"] == cutter_profile.pk
    assert form.initial["printer_profile"] == printer_profile.pk
    assert form.initial["paper_stock"] == stock.pk

    # Pairing mismatch (12x18 stock on a 13x19 cutter sheet) is rejected.
    other_sheet, _ = Size.objects.get_or_create(
        width=Decimal("864.000"),
        height=Decimal("1296.000"),
        defaults={"name": "Admin 12 × 18 in"},
    )
    wrong_stock = PaperStock.objects.create(
        key="pairing-12x18-stock",
        name="12×18 Pairing Stock",
        sheet_size=other_sheet,
        price_per_m=Decimal("31.00"),
    )
    response = client.post(
        reverse("admin:impose_impositiontemplate_add"),
        {**post_data, "name": "Mismatch Template", "paper_stock": str(wrong_stock.pk)},
    )
    assert response.status_code == 200
    assert "does not match paper stock sheet size" in response.content.decode()
    assert not ImpositionTemplate.objects.filter(name="Mismatch Template").exists()

    # Export/import round trips the pairing references.
    exported = template_to_dict(template)
    assert exported["cutter_profile"] == cutter_profile.name
    assert exported["printer_profile"] == printer_profile.name
    assert exported["paper_stock"] == stock.key
    assert "cut_width" not in exported
    copy_data = {**exported, "name": "Pairing Admin Template Copy"}
    action, warning = import_template_entry(copy_data, overwrite=False)
    assert (action, warning) == ("created", None)
    copy = ImpositionTemplate.objects.get(name="Pairing Admin Template Copy")
    assert copy.cutter_profile_id == cutter_profile.pk
    assert copy.printer_profile_id == printer_profile.pk
    assert copy.paper_stock_id == stock.pk


def test_cutter_profile_admin_validates_template_sheet_and_strips_stale_arrays(
    client, django_user_model
):
    _login(client, django_user_model, "pairing-guard-admin")
    sheet, cut = _geometry()
    stock = PaperStock.objects.get(key="13x19-130-finch-cover")
    printer = PrinterProfile.objects.create(
        name="Pairing Guard Printer", paper_stock=stock
    )
    template = ImpositionTemplate.objects.create(
        name="Pairing Guard Template",
        printer_profile=printer,
        paper_stock=stock,
    )
    other_sheet, _ = Size.objects.get_or_create(
        width=Decimal("864.000"),
        height=Decimal("1296.000"),
        defaults={"name": "Guard 12 × 18 in"},
    )
    add_url = reverse("admin:cutter_cutterprofile_add")

    # Quick-pairing a 12x18 profile into a 13x19 template is rejected.
    response = client.post(
        add_url,
        _profile_post(
            name="Mismatched Guard Profile",
            sheet_size=str(other_sheet.pk),
            cut_size=str(cut.pk),
            columns="2",
            rows="4",
            pair_template=str(template.pk),
        ),
    )
    assert response.status_code == 200
    assert "does not match cutter profile sheet size" in response.content.decode()
    assert not CutterProfile.objects.filter(name="Mismatched Guard Profile").exists()
    template.refresh_from_db()
    assert template.cutter_profile_id is None

    # A matching sheet pairs successfully.
    response = client.post(
        add_url,
        _profile_post(
            name="Matching Guard Profile",
            sheet_size=str(sheet.pk),
            cut_size=str(cut.pk),
            pair_template=str(template.pk),
        ),
    )
    assert response.status_code == 302
    profile = CutterProfile.objects.get(name="Matching Guard Profile")
    template.refresh_from_db()
    assert template.cutter_profile_id == profile.pk

    # Resizing that profile to 12x18 would invalidate the template pairing.
    response = client.post(
        reverse("admin:cutter_cutterprofile_change", args=[profile.pk]),
        _profile_post(
            name=profile.name,
            sheet_size=str(other_sheet.pk),
            cut_size=str(cut.pk),
            columns="2",
            rows="4",
            pair_template="",
        ),
    )
    assert response.status_code == 200
    assert "does not match cutter profile sheet size" in response.content.decode()
    profile.refresh_from_db()
    assert profile.sheet_size_id == sheet.pk

    # Duplicating an imported profile and editing geometry drops stale exact
    # line arrays so the codec re-derives them from the new geometry.
    source = CutterProfile.objects.create(
        name="Imported Duplicate Source",
        duplo_code="003",
        sheet_size=sheet,
        cut_size=cut,
        bleed=Decimal("9.000"),
        columns=3,
        rows=8,
        barcode_x=Decimal("18.000"),
        barcode_y=Decimal("18.000"),
        duplo_settings={
            "job_name": "BINARY_NAME",
            "side_mark_units": 30,
            "slitters": [95, 1619],
            "cuts": [10, 20],
            "creases": [5],
        },
    )
    response = client.post(
        add_url + f"?duplicate={source.pk}",
        _profile_post(
            name="Imported Duplicate Edited",
            duplo_code="003",
            sheet_size=str(sheet.pk),
            cut_size=str(cut.pk),
            columns="2",
            rows="4",
            duplo_settings=json.dumps(source.duplo_settings),
            pair_template="",
        ),
    )
    assert response.status_code == 302
    duplicate = CutterProfile.objects.get(name="Imported Duplicate Edited")
    assert "slitters" not in duplicate.duplo_settings
    assert "cuts" not in duplicate.duplo_settings
    assert "creases" not in duplicate.duplo_settings
    assert duplicate.duplo_settings["job_name"] == "BINARY_NAME"
    assert duplicate.duplo_settings["side_mark_units"] == 30


def test_cutter_profile_admin_inch_roundtrip_preserves_exact_fit_geometry(
    client, django_user_model
):
    _login(client, django_user_model, "inch-precision-admin")
    sheet, _ = _geometry()
    cut, _ = Size.objects.get_or_create(
        width=Decimal("432.000"),
        height=Decimal("648.000"),
        defaults={"name": "Precision 6 × 9 in"},
    )
    profile = CutterProfile.objects.create(
        name="Exact Fit Margins Profile",
        duplo_code="003",
        sheet_size=sheet,
        cut_size=cut,
        bleed=Decimal("0.000"),
        margin_left=Decimal("30.006"),
        margin_right=Decimal("23.994"),
        margin_top=Decimal("30.006"),
        margin_bottom=Decimal("23.994"),
        gutter_horizontal=Decimal("18.000"),
        gutter_vertical=Decimal("18.000"),
        columns=2,
        rows=2,
    )
    change_url = reverse("admin:cutter_cutterprofile_change", args=[profile.pk])
    response = client.get(change_url)
    form = response.context["adminform"].form
    assert form.initial["margin_right"] == "0.33325"
    payload = response.context["preview_payload"]
    assert not any("centring" in warning for warning in payload["duplo"]["warnings"])

    # Saving the rendered inch strings must preserve the exact 3-decimal point
    # geometry instead of drifting and tripping the centring fallback.
    response = client.post(
        change_url,
        {
            "name": profile.name,
            "duplo_code": profile.duplo_code,
            "active": "on",
            "notes": "",
            "sheet_size": str(sheet.pk),
            "cut_size": str(cut.pk),
            "bleed": form.initial["bleed"],
            "margin_top": form.initial["margin_top"],
            "margin_right": form.initial["margin_right"],
            "margin_bottom": form.initial["margin_bottom"],
            "margin_left": form.initial["margin_left"],
            "gutter_horizontal": form.initial["gutter_horizontal"],
            "gutter_vertical": form.initial["gutter_vertical"],
            "columns": "2",
            "rows": "2",
            "print_barcode": "on",
            "barcode_x": "",
            "barcode_y": "",
            "barcode_width": "1.25",
            "barcode_height": "0.35",
            "crease_lines": "[]",
            "slit_lines": "[]",
            "perforation_lines": "[]",
            "duplo_settings": "{}",
            "pair_template": "",
        },
    )
    assert response.status_code == 302
    profile.refresh_from_db()
    assert profile.margin_left == Decimal("30.006")
    assert profile.margin_right == Decimal("23.994")
    assert profile.margin_top == Decimal("30.006")
    assert profile.margin_bottom == Decimal("23.994")
    assert profile.gutter_horizontal == Decimal("18.000")
    assert profile.gutter_vertical == Decimal("18.000")
