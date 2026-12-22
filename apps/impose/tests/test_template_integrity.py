import importlib
import json
from decimal import Decimal

import pytest
from django.apps import apps as django_apps
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.cutter.models import CutterProgram
from apps.impose import admin as impose_admin
from apps.impose import views as impose_views
from apps.impose.models import ImpositionTemplate, PrintSize, ProductCategory
from apps.impose.serialization import import_template_entry
from apps.routing.models import RoutingPreset

pytestmark = pytest.mark.django_db


def _linked_template():
    category = ProductCategory.objects.create(name="Round Trip Category")
    cut = PrintSize.objects.create(
        name="Round Trip Cut",
        width=Decimal("100.000"),
        height=Decimal("200.000"),
        size_type=PrintSize.SizeType.CUT,
    )
    sheet = PrintSize.objects.create(
        name="Round Trip Sheet",
        width=Decimal("900.000"),
        height=Decimal("1000.000"),
        size_type=PrintSize.SizeType.SHEET,
    )
    preset = RoutingPreset.objects.create(name="Round Trip Preset")
    cutter = CutterProgram.objects.create(name="Round Trip Cutter", duplo_code="RT-001")
    template = ImpositionTemplate.objects.create(
        name="Round Trip Template",
        product_category=category,
        cut_size=cut,
        sheet_size=sheet,
        routing_preset=preset,
        cutter_program=cutter,
        columns=2,
        rows=2,
        allow_mailmerge=True,
        is_published=False,
        notes="Round trip notes",
    )
    return template, category, cut, sheet, preset, cutter


def test_template_export_includes_links_and_flags():
    template, category, cut, sheet, preset, cutter = _linked_template()

    data = impose_admin._tmpl_to_dict(template)

    assert data["product_category"] == category.name
    assert data["cut_size"] == cut.name
    assert data["sheet_size"] == sheet.name
    assert data["routing_preset"] == preset.name
    assert data["cutter_program"] == cutter.name
    assert data["allow_mailmerge"] is True
    assert data["is_published"] is False
    assert data["cut_width"] == pytest.approx(float(cut.width) / 72, abs=1e-6)
    assert data["sheet_height"] == pytest.approx(float(sheet.height) / 72, abs=1e-6)
    assert impose_views._template_to_dict(template) == data


def test_template_import_round_trip_restores_all_links():
    template, category, cut, sheet, preset, cutter = _linked_template()
    exported = impose_admin._tmpl_to_dict(template)
    copy_data = {**exported, "name": "Round Trip Template Copy"}

    action, warning = import_template_entry(copy_data, overwrite=False)

    assert (action, warning) == ("created", None)
    copy = ImpositionTemplate.objects.get(name="Round Trip Template Copy")
    assert copy.product_category_id == category.pk
    assert copy.cut_size_id == cut.pk
    assert copy.sheet_size_id == sheet.pk
    assert copy.routing_preset_id == preset.pk
    assert copy.cutter_program_id == cutter.pk
    assert copy.allow_mailmerge is True
    assert copy.is_published is False
    assert copy.cut_width == cut.width
    assert copy.cut_height == cut.height
    assert copy.sheet_width == sheet.width
    assert copy.sheet_height == sheet.height


def test_template_import_is_tolerant_of_missing_and_unknown_links():
    data = {
        "name": "Legacy Template",
        "sheet_width": 12.0,
        "sheet_height": 18.0,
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
    assert "Missing Cut Size" in warning
    assert "Missing Preset" in warning
    template = ImpositionTemplate.objects.get(name="Legacy Template")
    assert template.cut_size_id is None
    assert template.sheet_size_id is None
    assert template.routing_preset_id is None
    assert template.cutter_program_id is None
    assert template.product_category_id is None
    assert template.allow_mailmerge is False
    assert template.is_published is True
    assert template.print_barcode is True
    assert template.sheet_width == Decimal("864.000")
    assert template.sheet_height == Decimal("1296.000")


def test_template_import_overwrite_prefers_fk_geometry_over_stale_scalars():
    cut = PrintSize.objects.create(
        name="Overwrite Cut",
        width=Decimal("216.000"),
        height=Decimal("288.000"),
        size_type=PrintSize.SizeType.CUT,
    )
    sheet = PrintSize.objects.create(
        name="Overwrite Sheet",
        width=Decimal("1008.000"),
        height=Decimal("1008.000"),
        size_type=PrintSize.SizeType.SHEET,
    )
    ImpositionTemplate.objects.create(
        name="Overwrite Template",
        sheet_width=1008,
        sheet_height=1008,
        columns=1,
        rows=1,
    )
    data = {
        "name": "Overwrite Template",
        "cut_size": cut.name,
        "sheet_size": sheet.name,
        "cut_width": 1.0,
        "cut_height": 1.0,
        "sheet_width": 1.0,
        "sheet_height": 1.0,
        "columns": 3,
        "rows": 3,
    }

    action, warning = import_template_entry(data, overwrite=True)

    assert (action, warning) == ("updated", None)
    template = ImpositionTemplate.objects.get(name="Overwrite Template")
    assert template.cut_size_id == cut.pk
    assert template.sheet_size_id == sheet.pk
    assert template.cut_width == cut.width
    assert template.cut_height == cut.height
    assert template.sheet_width == sheet.width
    assert template.sheet_height == sheet.height


def test_template_import_overwrite_legacy_export_preserves_existing_links():
    template, category, cut, sheet, preset, cutter = _linked_template()
    legacy = {
        "name": template.name,
        "notes": "Updated from legacy export",
        "sheet_width": float(sheet.width) / 72,
        "sheet_height": float(sheet.height) / 72,
        "columns": 2,
        "rows": 2,
    }

    action, warning = import_template_entry(legacy, overwrite=True)

    assert (action, warning) == ("updated", None)
    template.refresh_from_db()
    assert template.notes == "Updated from legacy export"
    assert template.product_category_id == category.pk
    assert template.cut_size_id == cut.pk
    assert template.sheet_size_id == sheet.pk
    assert template.routing_preset_id == preset.pk
    assert template.cutter_program_id == cutter.pk
    assert template.allow_mailmerge is True
    assert template.is_published is False


def test_template_import_rejects_grid_overflow_before_saving():
    data = {
        "name": "Overflow Import",
        "cut_width": 4.0,
        "cut_height": 6.0,
        "sheet_width": 10.0,
        "sheet_height": 10.0,
        "columns": 3,
        "rows": 2,
    }

    action, warning = import_template_entry(data, overwrite=False)

    assert action == "error"
    assert warning is not None
    assert "columns" in warning
    assert "rows" in warning
    assert not ImpositionTemplate.objects.filter(name="Overflow Import").exists()


def test_admin_changelist_json_import_restores_links(client, django_user_model):
    template, category, cut, sheet, preset, cutter = _linked_template()
    exported = impose_admin._tmpl_to_dict(template)
    exported["name"] = "Admin Import Copy"
    upload = SimpleUploadedFile(
        "templates.json",
        json.dumps({"version": 1, "templates": [exported]}).encode(),
        content_type="application/json",
    )
    staff = django_user_model.objects.create_superuser(
        "template-admin", "template-admin@example.com", "pw-test-123"
    )
    client.force_login(staff)

    response = client.post(
        reverse("admin:impose_impositiontemplate_changelist"),
        {"import_json": "1", "import_file": upload},
        follow=True,
    )

    assert response.status_code == 200
    copy = ImpositionTemplate.objects.get(name="Admin Import Copy")
    assert copy.cut_size_id == cut.pk
    assert copy.sheet_size_id == sheet.pk
    assert copy.routing_preset_id == preset.pk
    assert copy.cutter_program_id == cutter.pk
    assert copy.product_category_id == category.pk
    assert copy.allow_mailmerge is True
    assert copy.is_published is False


def test_api_template_creation_runs_full_clean(client, api_auth_headers):
    invalid = {
        "name": "API Overflow",
        "sheet_width": 720,
        "sheet_height": 720,
        "cut_width": 288,
        "cut_height": 432,
        "columns": 3,
        "rows": 2,
    }
    response = client.post(
        "/api/impose/templates",
        json.dumps(invalid),
        content_type="application/json",
        **api_auth_headers,
    )
    assert response.status_code == 400
    assert "columns" in response.json()["detail"]
    assert not ImpositionTemplate.objects.filter(name="API Overflow").exists()

    valid = {
        "name": "API Valid",
        "sheet_width": 936,
        "sheet_height": 1368,
        "cut_width": 288,
        "cut_height": 432,
        "columns": 2,
        "rows": 2,
    }
    response = client.post(
        "/api/impose/templates",
        json.dumps(valid),
        content_type="application/json",
        **api_auth_headers,
    )
    assert response.status_code == 200
    template = ImpositionTemplate.objects.get(name="API Valid")
    assert template.cut_width == Decimal("288.000")
    assert template.sheet_width == Decimal("936.000")


def test_template_save_syncs_scalars_from_fk():
    cut = PrintSize.objects.create(
        name="Sync Cut",
        width=Decimal("144.000"),
        height=Decimal("216.000"),
        size_type=PrintSize.SizeType.CUT,
    )
    sheet = PrintSize.objects.create(
        name="Sync Sheet",
        width=Decimal("720.000"),
        height=Decimal("720.000"),
        size_type=PrintSize.SizeType.SHEET,
    )
    template = ImpositionTemplate.objects.create(
        name="Sync Template",
        cut_size=cut,
        sheet_size=sheet,
        cut_width=1,
        cut_height=1,
        sheet_width=1,
        sheet_height=1,
        columns=1,
        rows=1,
    )
    template.refresh_from_db()

    assert template.cut_width == cut.width
    assert template.cut_height == cut.height
    assert template.sheet_width == sheet.width
    assert template.sheet_height == sheet.height
    assert template.effective_cut_dims == (cut.width, cut.height)
    assert template.effective_sheet_dims == (sheet.width, sheet.height)


def test_printsize_update_propagates_to_template_scalars():
    sheet = PrintSize.objects.create(
        name="Propagate Sheet",
        width=Decimal("720.000"),
        height=Decimal("720.000"),
        size_type=PrintSize.SizeType.SHEET,
    )
    template = ImpositionTemplate.objects.create(
        name="Propagate Template",
        sheet_size=sheet,
        columns=1,
        rows=1,
    )
    before = template.updated_at
    sheet.width = Decimal("744.000")
    sheet.height = Decimal("768.000")
    sheet.save()

    template.refresh_from_db()
    assert template.sheet_width == Decimal("744.000")
    assert template.sheet_height == Decimal("768.000")
    assert template.updated_at > before


def test_printsize_shrink_that_invalidates_template_is_refused():
    cut = PrintSize.objects.create(
        name="Shrink Cut",
        width=Decimal("396.000"),
        height=Decimal("612.000"),
        size_type=PrintSize.SizeType.CUT,
    )
    sheet = PrintSize.objects.create(
        name="Shrink Sheet",
        width=Decimal("936.000"),
        height=Decimal("1368.000"),
        size_type=PrintSize.SizeType.SHEET,
    )
    template = ImpositionTemplate.objects.create(
        name="Shrink Template",
        cut_size=cut,
        sheet_size=sheet,
        columns=2,
        rows=2,
    )
    sheet.width = Decimal("500.000")
    with pytest.raises(ValidationError) as excinfo:
        sheet.save()
    assert "Shrink Sheet" in str(excinfo.value)
    assert "Shrink Template" in str(excinfo.value)

    sheet.refresh_from_db()
    template.refresh_from_db()
    assert sheet.width == Decimal("936.000")
    assert template.sheet_width == Decimal("936.000")
    template.full_clean()


def test_printsize_valid_resize_syncs_multiple_templates_via_save():
    sheet = PrintSize.objects.create(
        name="Multi Sheet",
        width=Decimal("936.000"),
        height=Decimal("1368.000"),
        size_type=PrintSize.SizeType.SHEET,
    )
    first = ImpositionTemplate.objects.create(
        name="Multi First", sheet_size=sheet, columns=2, rows=2
    )
    second = ImpositionTemplate.objects.create(
        name="Multi Second", sheet_size=sheet, columns=1, rows=1
    )
    before = {t.pk: t.updated_at for t in (first, second)}
    sheet.width = Decimal("1008.000")
    sheet.height = Decimal("1440.000")
    sheet.save()
    for template in (first, second):
        template.refresh_from_db()
        assert template.sheet_width == Decimal("1008.000")
        assert template.sheet_height == Decimal("1440.000")
        assert template.updated_at > before[template.pk]


def test_effective_margins_read_fk_geometry_over_stale_scalars():
    from apps.impose.services import get_template_effective_margins

    cut = PrintSize.objects.create(
        name="Margins Cut",
        width=Decimal("288.000"),
        height=Decimal("432.000"),
        size_type=PrintSize.SizeType.CUT,
    )
    sheet = PrintSize.objects.create(
        name="Margins Sheet",
        width=Decimal("936.000"),
        height=Decimal("720.000"),
        size_type=PrintSize.SizeType.SHEET,
    )
    template = ImpositionTemplate.objects.create(
        name="Margins Template",
        cut_size=cut,
        sheet_size=sheet,
        bleed=9,
        columns=2,
        rows=1,
    )
    ImpositionTemplate.objects.filter(pk=template.pk).update(
        cut_width=1,
        cut_height=1,
        sheet_width=1,
        sheet_height=1,
    )
    template = ImpositionTemplate.objects.get(pk=template.pk)

    layout = get_template_effective_margins(template)

    assert layout["sheet_w"] == pytest.approx(936.0)
    assert layout["sheet_h"] == pytest.approx(720.0)
    assert layout["cell_w"] == pytest.approx(306.0)
    assert layout["cell_h"] == pytest.approx(450.0)
    assert layout["margin_left"] == pytest.approx((936.0 - 612.0) / 2)


def test_null_cut_fk_falls_back_to_scalars_with_linked_sheet_fk():
    """Template 26 shape: sheet FK linked, cut FK missing, cut scalars present."""
    from apps.impose.services import get_template_effective_margins

    sheet = PrintSize.objects.create(
        name="Mixed Sheet",
        width=Decimal("936.000"),
        height=Decimal("1368.000"),
        size_type=PrintSize.SizeType.SHEET,
    )
    template = ImpositionTemplate.objects.create(
        name="Mixed FK Template",
        cut_width=432,
        cut_height=648,
        sheet_size=sheet,
        bleed=9,
        columns=2,
        rows=2,
    )
    template.refresh_from_db()

    assert template.cut_size_id is None
    assert template.effective_cut_dims == (Decimal("432.000"), Decimal("648.000"))
    assert template.effective_sheet_dims == (Decimal("936.000"), Decimal("1368.000"))
    template.full_clean()
    layout = get_template_effective_margins(template)
    assert layout["sheet_w"] == pytest.approx(936.0)
    assert layout["sheet_h"] == pytest.approx(1368.0)
    assert layout["cell_w"] == pytest.approx(432.0 + 18.0)
    assert layout["cell_h"] == pytest.approx(648.0 + 18.0)


def test_migration_backfills_unambiguous_fks_and_syncs_drift():
    migration = importlib.import_module(
        "apps.impose.migrations.0016_backfill_template_geometry"
    )
    cut = PrintSize.objects.create(
        name="Migration Cut",
        width=Decimal("111.000"),
        height=Decimal("222.000"),
        size_type=PrintSize.SizeType.CUT,
    )
    sheet = PrintSize.objects.create(
        name="Migration Sheet",
        width=Decimal("333.000"),
        height=Decimal("444.000"),
        size_type=PrintSize.SizeType.SHEET,
    )
    template = ImpositionTemplate.objects.create(
        name="Migration Template",
        cut_width=111,
        cut_height=222,
        sheet_width=333,
        sheet_height=444,
        columns=1,
        rows=1,
    )
    assert template.cut_size_id is None
    assert template.sheet_size_id is None

    drift_sheet = PrintSize.objects.create(
        name="Migration Drift Sheet",
        width=Decimal("777.000"),
        height=Decimal("888.000"),
        size_type=PrintSize.SizeType.SHEET,
    )
    drift = ImpositionTemplate.objects.create(
        name="Migration Drift Template",
        sheet_size=drift_sheet,
        columns=1,
        rows=1,
    )
    ImpositionTemplate.objects.filter(pk=drift.pk).update(sheet_width=1, sheet_height=1)

    migration.forwards(django_apps, None)

    template.refresh_from_db()
    assert template.cut_size_id == cut.pk
    assert template.sheet_size_id == sheet.pk
    drift.refresh_from_db()
    assert drift.sheet_size_id == drift_sheet.pk
    assert drift.sheet_width == drift_sheet.width
    assert drift.sheet_height == drift_sheet.height


def test_migration_skips_ambiguous_dimension_matches():
    migration = importlib.import_module(
        "apps.impose.migrations.0016_backfill_template_geometry"
    )
    for name in ("Ambiguous Cut A", "Ambiguous Cut B"):
        PrintSize.objects.create(
            name=name,
            width=Decimal("555.000"),
            height=Decimal("666.000"),
            size_type=PrintSize.SizeType.CUT,
        )
    template = ImpositionTemplate.objects.create(
        name="Ambiguous Template",
        cut_width=555,
        cut_height=666,
        sheet_width=999,
        sheet_height=999,
        columns=1,
        rows=1,
    )

    migration.forwards(django_apps, None)

    template.refresh_from_db()
    assert template.cut_size_id is None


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


def test_template_import_coerces_numeric_string_columns_and_rows():
    data = {
        "name": "String Counts",
        "sheet_width": 10.0,
        "sheet_height": 10.0,
        "cut_width": 2.0,
        "cut_height": 2.0,
        "columns": "2",
        "rows": " 3 ",
    }

    action, warning = import_template_entry(data, overwrite=False)

    assert action == "created"
    assert warning is None
    template = ImpositionTemplate.objects.get(name="String Counts")
    assert template.columns == 2
    assert template.rows == 3


@pytest.mark.parametrize(
    "columns,rows",
    [("abc", 1), (1, "abc"), ("2.5", 1), (True, 1), ([], 1)],
)
def test_template_import_rejects_non_integer_counts(columns, rows):
    data = {
        "name": "Bad Counts",
        "sheet_width": 10.0,
        "sheet_height": 10.0,
        "columns": columns,
        "rows": rows,
    }

    action, warning = import_template_entry(data, overwrite=False)

    assert action == "error"
    assert warning is not None
    assert "Bad Counts" in warning
    assert not ImpositionTemplate.objects.filter(name="Bad Counts").exists()


def test_admin_changelist_import_skips_bad_entry_and_keeps_going(
    client, django_user_model
):
    upload = SimpleUploadedFile(
        "templates.json",
        json.dumps(
            {
                "version": 1,
                "templates": [
                    {
                        "name": "Bad Columns",
                        "sheet_width": 10.0,
                        "sheet_height": 10.0,
                        "columns": "abc",
                        "rows": 1,
                    },
                    {
                        "name": "Good After Bad",
                        "sheet_width": 10.0,
                        "sheet_height": 10.0,
                        "cut_width": 2.0,
                        "cut_height": 2.0,
                        "columns": "2",
                        "rows": 2,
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
    assert not ImpositionTemplate.objects.filter(name="Bad Columns").exists()
    good = ImpositionTemplate.objects.get(name="Good After Bad")
    assert good.columns == 2
    assert good.rows == 2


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
                    {
                        "name": "Survives",
                        "sheet_width": 10.0,
                        "sheet_height": 10.0,
                        "columns": 1,
                        "rows": 1,
                    },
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


def test_template_import_overwrite_preserves_unresolved_links_and_warns():
    template, category, cut, sheet, preset, cutter = _linked_template()
    data = {
        "name": template.name,
        "notes": "Overwrite with missing refs",
        "cut_size": cut.name,
        "sheet_size": sheet.name,
        "routing_preset": "Missing Preset",
        "cutter_program": "Missing Cutter",
        "columns": 2,
        "rows": 2,
    }

    action, warning = import_template_entry(data, overwrite=True)

    assert action == "updated"
    assert warning is not None
    assert "Missing Preset" in warning
    assert "Missing Cutter" in warning
    assert "preserved" in warning
    template.refresh_from_db()
    assert template.notes == "Overwrite with missing refs"
    assert template.routing_preset_id == preset.pk
    assert template.cutter_program_id == cutter.pk
    assert template.cut_size_id == cut.pk
    assert template.sheet_size_id == sheet.pk
    assert template.product_category_id == category.pk


def test_template_import_overwrite_warns_on_unresolved_reference_without_existing():
    template, category, cut, sheet, preset, cutter = _linked_template()
    data = {
        "name": template.name,
        "product_category": "No Such Category",
        "columns": 2,
        "rows": 2,
    }

    action, warning = import_template_entry(data, overwrite=True)

    assert action == "updated"
    assert warning is not None
    assert "No Such Category" in warning
    assert "preserved" in warning
    template.refresh_from_db()
    assert template.product_category_id == category.pk
