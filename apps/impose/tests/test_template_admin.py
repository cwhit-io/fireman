from decimal import Decimal

import pytest
from django.urls import reverse

from apps.cutter.models import CutterProgram
from apps.impose.forms import ImpositionTemplateAdminForm
from apps.impose.models import ImpositionTemplate, PrintSize, ProductCategory
from apps.impose.preview import build_preview_payload
from apps.routing.models import RoutingPreset

pytestmark = pytest.mark.django_db


def _login(client, django_user_model, username="template-admin"):
    staff = django_user_model.objects.create_superuser(
        username, f"{username}@example.com", "pw-test-123"
    )
    client.force_login(staff)
    return staff


def _category(name="Business Card"):
    return ProductCategory.objects.create(name=name)


def _cut_size(name="Test Business Card", width="252.000", height="144.000"):
    return PrintSize.objects.create(
        name=name,
        width=Decimal(width),
        height=Decimal(height),
        size_type=PrintSize.SizeType.CUT,
    )


def _sheet_size(name="Test 13x19 Sheet", width="936.000", height="1368.000"):
    return PrintSize.objects.create(
        name=name,
        width=Decimal(width),
        height=Decimal(height),
        size_type=PrintSize.SizeType.SHEET,
    )


def _post_data(**overrides):
    data = {
        "name": "Admin Created Template",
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
        "allow_mailmerge": "",
        "cut_width": "",
        "cut_height": "",
        "sheet_width": "",
        "sheet_height": "",
        "margin_top": "0",
        "margin_right": "0",
        "margin_bottom": "0",
        "margin_left": "0",
        # Management form for the read-only Recent Jobs inline.
        "jobs-TOTAL_FORMS": "0",
        "jobs-INITIAL_FORMS": "0",
        "jobs-MIN_NUM_FORMS": "0",
        "jobs-MAX_NUM_FORMS": "0",
    }
    data.update(overrides)
    return data


def test_admin_add_form_renders_grouped_layout_and_live_preview(
    client, django_user_model
):
    _login(client, django_user_model)
    _cut_size()
    response = client.get(reverse("admin:impose_impositiontemplate_add"))

    assert response.status_code == 200
    html = response.content.decode()
    assert "tpl-admin-layout" in html
    assert "impose-layout-preview" in html
    assert 'data-preview-url="' in html
    assert "Sizes &amp; bleed" in html
    assert "Barcode &amp; cutter" in html
    assert "Manual cut size (fallback)" in html
    assert "tpl-fit-grid" in html
    assert "js/impose/admin_template.js" in html
    assert "Select sizes to preview." not in html
    assert "position:fixed" not in html
    # PrintSize options carry dimensions for the live script and readable labels.
    assert "data-width-in=" in html
    assert "Test Business Card (3.5 × 2 in)" in html
    # The read-only Recent Jobs inline still submits its management form.
    assert 'name="jobs-TOTAL_FORMS"' in html


def test_admin_add_form_uses_smart_defaults_from_existing_templates(
    client, django_user_model
):
    _login(client, django_user_model)
    sheet_a = _sheet_size("Test 13x19 Sheet A")
    sheet_b = _sheet_size("Test 12x18 Sheet", "864.000", "1296.000")
    preset_a = RoutingPreset.objects.create(name="13x19 Cover")
    preset_b = RoutingPreset.objects.create(name="12x18 Cover")
    _cut_size()
    for index in range(2):
        ImpositionTemplate.objects.create(
            name=f"Existing {index}",
            sheet_size=sheet_a,
            routing_preset=preset_a,
            columns=1,
            rows=1,
        )
    ImpositionTemplate.objects.create(
        name="Existing B",
        sheet_size=sheet_b,
        routing_preset=preset_b,
        columns=1,
        rows=1,
    )

    response = client.get(reverse("admin:impose_impositiontemplate_add"))
    form = response.context["adminform"].form

    assert form.initial["sheet_size"] == sheet_a.pk
    assert form.initial["routing_preset"] == preset_a.pk
    assert form.initial["bleed"] == "0.125"
    assert form.initial["print_barcode"] is True
    assert form.initial["is_published"] is True
    assert response.context["preview_payload"]["metrics"]["cut"] == "—"


def test_admin_create_derives_geometry_from_print_sizes_and_ignores_stale_scalars(
    client, django_user_model
):
    _login(client, django_user_model)
    category = _category()
    cut = _cut_size()
    sheet = _sheet_size()
    preset = RoutingPreset.objects.create(name="13x19 Cover")
    cutter = CutterProgram.objects.create(name="S13 Business Card", duplo_code="003")

    response = client.post(
        reverse("admin:impose_impositiontemplate_add"),
        _post_data(
            product_category=str(category.pk),
            cut_size=str(cut.pk),
            sheet_size=str(sheet.pk),
            routing_preset=str(preset.pk),
            cutter_program=str(cutter.pk),
            columns="3",
            rows="8",
            barcode_x="0.25",
            barcode_y="0.25",
            # Stale/manual values must be ignored while the FKs are linked.
            cut_width="99",
            cut_height="99",
            sheet_width="99",
            sheet_height="99",
            notes="business card 24 up",
        ),
    )

    assert response.status_code == 302
    template = ImpositionTemplate.objects.get(name="Admin Created Template")
    assert template.cut_size_id == cut.pk
    assert template.sheet_size_id == sheet.pk
    assert template.product_category_id == category.pk
    assert template.routing_preset_id == preset.pk
    assert template.cutter_program_id == cutter.pk
    assert template.columns == 3
    assert template.rows == 8
    assert template.cut_width == cut.width
    assert template.cut_height == cut.height
    assert template.sheet_width == sheet.width
    assert template.sheet_height == sheet.height
    assert template.bleed == Decimal("9.000")
    assert template.barcode_x == Decimal("18.000")
    assert template.barcode_y == Decimal("18.000")
    assert template.barcode_width == Decimal("90.000")
    assert template.barcode_height == Decimal("25.200")
    assert template.notes == "business card 24 up"


def test_admin_change_form_round_trips_inch_values_and_tracks_fk_changes(
    client, django_user_model
):
    _login(client, django_user_model)
    cut = _cut_size()
    sheet = _sheet_size()
    sheet_b = _sheet_size("Test 12x18 Sheet", "864.000", "1296.000")
    template = ImpositionTemplate.objects.create(
        name="Editable Template",
        cut_size=cut,
        sheet_size=sheet,
        bleed=9,
        columns=2,
        rows=2,
        barcode_x=18,
        barcode_y=18,
        barcode_width=90,
        barcode_height=Decimal("25.2"),
    )

    response = client.get(
        reverse("admin:impose_impositiontemplate_change", args=[template.pk])
    )
    assert response.status_code == 200
    form = response.context["adminform"].form
    assert form.initial["bleed"] == "0.125"
    assert form.initial["barcode_x"] == "0.25"
    assert form.initial["barcode_y"] == "0.25"
    assert form.initial["barcode_width"] == "1.25"
    assert form.initial["barcode_height"] == "0.35"
    assert "impose-preview-svg" in response.content.decode()

    response = client.post(
        reverse("admin:impose_impositiontemplate_change", args=[template.pk]),
        _post_data(
            name=template.name,
            cut_size=str(cut.pk),
            sheet_size=str(sheet_b.pk),
            bleed="0.125",
            columns="2",
            rows="4",
            barcode_x="0.25",
            barcode_y="1.5",
            barcode_width="1.25",
            barcode_height="0.35",
            cut_width="1",
            cut_height="1",
            sheet_width="1",
            sheet_height="1",
        ),
    )

    assert response.status_code == 302
    template.refresh_from_db()
    assert template.sheet_size_id == sheet_b.pk
    assert template.sheet_width == sheet_b.width
    assert template.sheet_height == sheet_b.height
    assert template.columns == 2
    assert template.rows == 4
    assert template.bleed == Decimal("9.000")
    assert template.barcode_y == Decimal("108.000")
    assert template.barcode_width == Decimal("90.000")


def test_admin_edit_legacy_template_with_scalar_fallback_preserves_cut_dims(
    client, django_user_model
):
    _login(client, django_user_model)
    sheet = _sheet_size()
    template = ImpositionTemplate.objects.create(
        name="Legacy Mixed Template",
        cut_width=432,
        cut_height=648,
        sheet_size=sheet,
        bleed=9,
        columns=2,
        rows=2,
        notes="legacy row",
        routing_preset=None,
    )

    response = client.get(
        reverse("admin:impose_impositiontemplate_change", args=[template.pk])
    )
    assert response.status_code == 200
    form = response.context["adminform"].form
    assert form.initial["cut_width"] == "6"
    assert form.initial["cut_height"] == "9"
    assert response.context["preview_payload"]["metrics"]["cut"] == "6 × 9 in"
    assert response.context["preview_payload"]["metrics"]["cell"] == "6.25 × 9.25 in"
    assert '13" wide' in response.context["preview_svg"]
    assert '19" tall' in response.context["preview_svg"]

    response = client.post(
        reverse("admin:impose_impositiontemplate_change", args=[template.pk]),
        _post_data(
            name=template.name,
            cut_size="",
            sheet_size=str(sheet.pk),
            cut_width="6",
            cut_height="9",
            sheet_width="1",
            sheet_height="1",
            bleed="0.125",
            columns="2",
            rows="2",
            notes="updated legacy row",
        ),
    )

    assert response.status_code == 302
    template.refresh_from_db()
    assert template.cut_size_id is None
    assert template.cut_width == Decimal("432.000")
    assert template.cut_height == Decimal("648.000")
    assert template.sheet_size_id == sheet.pk
    assert template.sheet_width == sheet.width
    assert template.sheet_height == sheet.height
    assert template.notes == "updated legacy row"
    template.full_clean()


def test_admin_validation_rejects_overflow_and_missing_sheet(client, django_user_model):
    _login(client, django_user_model)
    cut = _cut_size("Big Cut", "432.000", "432.000")
    sheet = _sheet_size("Test 10x10 Sheet", "720.000", "720.000")

    response = client.post(
        reverse("admin:impose_impositiontemplate_add"),
        _post_data(
            name="Overflow Admin",
            cut_size=str(cut.pk),
            sheet_size=str(sheet.pk),
            columns="2",
            rows="1",
            bleed="0",
        ),
    )
    assert response.status_code == 200
    assert not ImpositionTemplate.objects.filter(name="Overflow Admin").exists()
    html = response.content.decode()
    assert "exceeds sheet width" in html
    assert response.context["preview_warnings"]

    response = client.post(
        reverse("admin:impose_impositiontemplate_add"),
        _post_data(
            name="No Sheet Admin",
            cut_size=str(cut.pk),
            sheet_size="",
            sheet_width="",
            sheet_height="",
        ),
    )
    assert response.status_code == 200
    assert not ImpositionTemplate.objects.filter(name="No Sheet Admin").exists()
    assert (
        "Choose a Sheet Size, or enter manual sheet dimensions below."
        in response.content.decode()
    )


def test_admin_form_accepts_manual_sheet_fallback(client, django_user_model):
    _login(client, django_user_model)
    cut = _cut_size()

    response = client.post(
        reverse("admin:impose_impositiontemplate_add"),
        _post_data(
            name="Manual Sheet Template",
            cut_size=str(cut.pk),
            sheet_size="",
            sheet_width="10",
            sheet_height="12",
            columns="1",
            rows="1",
        ),
    )

    assert response.status_code == 302
    template = ImpositionTemplate.objects.get(name="Manual Sheet Template")
    assert template.sheet_size_id is None
    assert template.sheet_width == Decimal("720.000")
    assert template.sheet_height == Decimal("864.000")
    assert template.cut_width == cut.width
    template.full_clean()


def test_admin_duplicate_view_prefills_unique_copy_and_saves(client, django_user_model):
    _login(client, django_user_model)
    category = _category()
    cut = _cut_size()
    sheet = _sheet_size()
    preset = RoutingPreset.objects.create(name="13x19 Cover")
    cutter = CutterProgram.objects.create(
        name="S13 Business Card", duplo_code="003", barcode_x=18, barcode_y=9
    )
    source = ImpositionTemplate.objects.create(
        name="Source Template",
        product_category=category,
        cut_size=cut,
        sheet_size=sheet,
        routing_preset=preset,
        cutter_program=cutter,
        columns=3,
        rows=8,
        bleed=9,
        barcode_x=18,
        barcode_y=18,
        allow_mailmerge=True,
        is_published=False,
        notes="source notes",
    )
    ImpositionTemplate.objects.create(
        name="Source Template (copy)",
        sheet_size=sheet,
        columns=1,
        rows=1,
    )

    duplicate_url = reverse(
        "admin:impose_impositiontemplate_duplicate", args=[source.pk]
    )
    response = client.get(duplicate_url, follow=True)
    assert response.status_code == 200
    assert response.redirect_chain[-1][0].endswith(f"?duplicate={source.pk}")
    form = response.context["adminform"].form
    assert form.initial["name"] == "Source Template (copy 2)"
    assert form.initial["cut_size"] == cut.pk
    assert form.initial["sheet_size"] == sheet.pk
    assert form.initial["routing_preset"] == preset.pk
    assert form.initial["cutter_program"] == cutter.pk
    assert form.initial["cut_width"] == "3.5"
    assert form.initial["cut_height"] == "2"
    assert form.initial["bleed"] == "0.125"
    assert form.initial["columns"] == 3
    assert form.initial["rows"] == 8
    assert form.initial["allow_mailmerge"] is True
    assert form.initial["is_published"] is False
    assert response.context["duplicate_source"].pk == source.pk
    assert "Starting from a copy of" in response.content.decode()
    assert 'data-barcode-x-in="0.25"' in response.content.decode()

    post_data = _post_data(
        name="Source Template Clone",
        product_category=str(category.pk),
        cut_size=str(cut.pk),
        sheet_size=str(sheet.pk),
        routing_preset=str(preset.pk),
        cutter_program=str(cutter.pk),
        columns="3",
        rows="8",
        bleed="0.125",
        barcode_x="0.25",
        barcode_y="0.25",
        allow_mailmerge="on",
        notes="source notes",
    )
    post_data.pop("is_published", None)
    response = client.post(
        reverse("admin:impose_impositiontemplate_add"),
        post_data,
    )
    assert response.status_code == 302
    clone = ImpositionTemplate.objects.get(name="Source Template Clone")
    assert clone.cut_size_id == cut.pk
    assert clone.sheet_size_id == sheet.pk
    assert clone.routing_preset_id == preset.pk
    assert clone.cutter_program_id == cutter.pk
    assert clone.columns == 3
    assert clone.rows == 8
    assert clone.allow_mailmerge is True
    assert clone.is_published is False
    assert clone.cut_width == cut.width
    source.refresh_from_db()
    assert source.name == "Source Template"


def test_admin_duplicate_preserves_legacy_scalar_fallback(client, django_user_model):
    _login(client, django_user_model)
    sheet = _sheet_size()
    source = ImpositionTemplate.objects.create(
        name="Legacy Source",
        cut_width=432,
        cut_height=648,
        sheet_size=sheet,
        columns=2,
        rows=2,
    )

    response = client.get(
        reverse("admin:impose_impositiontemplate_duplicate", args=[source.pk]),
        follow=True,
    )
    form = response.context["adminform"].form
    assert form.initial["cut_size"] is None
    assert form.initial["sheet_size"] == sheet.pk
    assert form.initial["cut_width"] == "6"
    assert form.initial["cut_height"] == "9"
    assert form.initial["sheet_width"] == "13"
    assert form.initial["sheet_height"] == "19"

    response = client.post(
        reverse("admin:impose_impositiontemplate_add"),
        _post_data(
            name="Legacy Clone",
            cut_size="",
            sheet_size=str(sheet.pk),
            cut_width="6",
            cut_height="9",
            sheet_width="1",
            sheet_height="1",
            columns="2",
            rows="2",
        ),
    )
    assert response.status_code == 302
    clone = ImpositionTemplate.objects.get(name="Legacy Clone")
    assert clone.cut_size_id is None
    assert clone.cut_width == Decimal("432.000")
    assert clone.cut_height == Decimal("648.000")
    assert clone.sheet_width == sheet.width
    assert clone.sheet_height == sheet.height
    clone.full_clean()


def test_admin_duplicate_action_requires_one_selection_and_redirects(
    client, django_user_model
):
    _login(client, django_user_model)
    sheet = _sheet_size()
    source = ImpositionTemplate.objects.create(
        name="Action Source", sheet_size=sheet, columns=1, rows=1
    )
    url = reverse("admin:impose_impositiontemplate_changelist")

    response = client.post(
        url,
        {
            "action": "duplicate_selected",
            "_selected_action": [str(source.pk)],
        },
    )
    assert response.status_code == 302
    assert response.url.endswith(
        reverse("admin:impose_impositiontemplate_add") + f"?duplicate={source.pk}"
    )

    response = client.post(
        url,
        {
            "action": "duplicate_selected",
            "_selected_action": ["999999"],
        },
        follow=True,
    )
    assert response.status_code == 200
    assert "Select exactly one template to duplicate." in response.content.decode()


def test_preview_endpoint_returns_svg_metrics_and_overflow_warning(
    client, django_user_model
):
    _login(client, django_user_model)
    cut = _cut_size()
    sheet = _sheet_size()
    preview_url = reverse("admin:impose_impositiontemplate_layout_preview")

    response = client.post(
        preview_url,
        {
            "cut_size": str(cut.pk),
            "sheet_size": str(sheet.pk),
            "bleed": "0.125",
            "columns": "3",
            "rows": "8",
            "barcode_x": "0.25",
            "barcode_y": "0.25",
            "barcode_width": "1.25",
            "barcode_height": "0.35",
            "print_barcode": "1",
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert "<svg" in payload["svg"]
    assert '13" wide' in payload["svg"]
    assert '19" tall' in payload["svg"]
    assert "Code 39 (DC-646)" in payload["svg"]
    metrics = payload["metrics"]
    assert metrics["cut"] == "3.5 × 2 in"
    assert metrics["sheet"] == "13 × 19 in"
    assert metrics["cell"] == "3.75 × 2.25 in"
    assert metrics["grid"] == "3 × 8 (24 cells)"
    assert metrics["margins"] == "L/R 0.875 in · T/B 0.5 in"
    assert metrics["utilization"] == "82.0%"
    assert metrics["fits"] is True
    assert payload["warnings"] == []

    overflow = client.post(
        preview_url,
        {
            "cut_size": str(cut.pk),
            "sheet_size": str(sheet.pk),
            "bleed": "0.125",
            "columns": "4",
            "rows": "8",
        },
    ).json()
    assert overflow["metrics"]["fits"] is False
    assert "overflows the sheet width" in overflow["warnings"][0]


def test_preview_endpoint_supports_manual_dimensions_and_placeholder(
    client, django_user_model
):
    _login(client, django_user_model)
    preview_url = reverse("admin:impose_impositiontemplate_layout_preview")

    manual = client.post(
        preview_url,
        {
            "cut_size": "",
            "sheet_size": "",
            "cut_width": "6",
            "cut_height": "9",
            "sheet_width": "13",
            "sheet_height": "19",
            "bleed": "0.125",
            "columns": "2",
            "rows": "2",
            "print_barcode": "0",
        },
    ).json()
    assert manual["metrics"]["cut"] == "6 × 9 in"
    assert manual["metrics"]["sheet"] == "13 × 19 in"
    assert manual["metrics"]["cell"] == "6.25 × 9.25 in"
    assert manual["metrics"]["grid"] == "2 × 2 (4 cells)"
    assert "Code 39 (DC-646)" not in manual["svg"]

    placeholder = client.post(preview_url, {}).json()
    assert placeholder["metrics"]["cut"] == "—"
    assert placeholder["metrics"]["fits"] is True
    assert "Choose a sheet size to preview." in placeholder["svg"]
    assert placeholder["warnings"] == []


def test_preview_payload_warns_when_barcode_overlaps_trim():
    cut = _cut_size()
    sheet = _sheet_size()
    payload = build_preview_payload(
        {
            "cut_size": cut.pk,
            "sheet_size": sheet.pk,
            "bleed": "0.125",
            "columns": "3",
            "rows": "8",
            "barcode_x": "1.5",
            "barcode_y": "1",
            "barcode_width": "1.25",
            "barcode_height": "0.35",
            "print_barcode": "1",
        }
    )
    assert "Barcode overlaps the trim area" in payload["svg"]


def test_admin_form_classes_derive_and_validate_geometry_once():
    cut = _cut_size()
    sheet = _sheet_size()
    form = ImpositionTemplateAdminForm(
        data=_post_data(
            name="Direct Form",
            cut_size=str(cut.pk),
            sheet_size=str(sheet.pk),
            bleed="0.125",
            columns="3",
            rows="8",
            cut_width="99",
            sheet_width="99",
        )
    )
    assert form.is_valid(), form.errors
    instance = form.save(commit=False)
    assert instance.cut_width == cut.width
    assert instance.sheet_width == sheet.width
    assert instance.bleed == Decimal("9.000")
