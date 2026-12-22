"""CutterProfile admin: upload-only workflow with read-only geometry."""

from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.cutter.duplo import parse_duplo_file, write_duplo_file
from apps.cutter.models import CutterProfile
from apps.cutter.test_duplo_codec import synthetic_duplo_record
from apps.impose.models import Product

pytestmark = pytest.mark.django_db


def _login(client, django_user_model, username="cutter-admin"):
    staff = django_user_model.objects.create_superuser(
        username, f"{username}@example.com", "pw-test-123"
    )
    client.force_login(staff)
    return staff


def _geometry():
    """Column kwargs for a 13 × 19 in sheet with a 3.5 × 2 in cut cell."""
    return {
        "sheet_width": Decimal("936.000"),
        "sheet_height": Decimal("1368.000"),
        "cut_width": Decimal("252.000"),
        "cut_height": Decimal("144.000"),
    }


def _profile(name="Admin Cutter Profile", **overrides):
    values = {
        "name": name,
        "duplo_code": "003",
        **_geometry(),
        "bleed": Decimal("9.000"),
        "columns": 3,
        "rows": 8,
        "barcode_x": Decimal("18.000"),
        "barcode_y": Decimal("18.000"),
        "barcode_width": Decimal("90.000"),
        "barcode_height": Decimal("25.200"),
        "print_barcode": True,
    }
    values.update(overrides)
    return CutterProfile.objects.create(**values)


def test_cutter_add_redirects_to_upload(client, django_user_model):
    _login(client, django_user_model)
    response = client.get(reverse("admin:cutter_cutterprofile_add"))
    assert response.status_code == 302
    assert response.url == reverse("admin:cutter_cutterprofile_import_jm646")
    # The upload page explains the workflow.
    response = client.get(response.url)
    assert response.status_code == 200
    html = response.content.decode()
    assert "Upload Duplo job file" in html
    assert ".Jm646" in html
    assert ".Am646" in html


def test_cutter_change_form_is_read_only_for_geometry(client, django_user_model):
    _login(client, django_user_model)
    profile = _profile()
    response = client.get(
        reverse("admin:cutter_cutterprofile_change", args=[profile.pk])
    )
    assert response.status_code == 200
    html = response.content.decode()
    # Editable: name, active, notes.
    assert 'name="name"' in html
    assert 'name="active"' in html
    assert 'name="notes"' in html
    # Read-only: every geometry / Duplo input is gone.
    for field in (
        "sheet_width",
        "sheet_height",
        "cut_width",
        "cut_height",
        "bleed",
        "margin_top",
        "margin_right",
        "margin_bottom",
        "margin_left",
        "gutter_horizontal",
        "gutter_vertical",
        "columns",
        "rows",
        "print_barcode",
        "barcode_x",
        "barcode_y",
        "barcode_width",
        "barcode_height",
        "crease_lines",
        "slit_lines",
        "perforation_lines",
        "duplo_settings",
        "duplo_code",
        "pair_template",
    ):
        assert f'name="{field}"' not in html, field
    # Read-only displays render the geometry in inches.
    assert "Geometry (read-only)" in html
    assert "13 × 19 in" in html
    assert "3.5 × 2 in" in html
    assert "3 × 8 (24 cells)" in html
    assert "Crease / fold profile (read-only)" in html
    assert "no crease" in html
    # Server-rendered preview + derived Duplo layout are shown.
    assert "cutter-layout-preview" in html
    assert "cutter-duplo-layout" in html
    assert "Duplo DC-646 layout" in html
    # Object tools offer export / re-import / upload-new.
    assert reverse("admin:cutter_cutterprofile_export_jm646", args=[profile.pk]) in html
    assert (
        reverse("admin:cutter_cutterprofile_import_jm646_profile", args=[profile.pk])
        in html
    )
    assert reverse("admin:cutter_cutterprofile_import_jm646") in html
    # The old live-editing script is no longer loaded.
    assert "admin_profile.js" not in html


def test_cutter_change_form_saves_name_active_notes_only(client, django_user_model):
    _login(client, django_user_model)
    profile = _profile()
    url = reverse("admin:cutter_cutterprofile_change", args=[profile.pk])
    response = client.post(
        url,
        {
            "name": "Renamed Cutter",
            "active": "on",
            "notes": "updated notes",
            # Attempted geometry edits must be ignored.
            "columns": "99",
            "rows": "99",
            "bleed": "5",
            "sheet_size": "",
            "cut_size": "",
        },
    )
    assert response.status_code == 302
    profile.refresh_from_db()
    assert profile.name == "Renamed Cutter"
    assert profile.notes == "updated notes"
    assert profile.active is True
    assert profile.columns == 3
    assert profile.rows == 8
    assert profile.bleed == Decimal("9.000")


def test_cutter_change_form_shows_products_using_the_profile(client, django_user_model):
    _login(client, django_user_model)
    profile = _profile()
    product = Product.objects.create(
        name="Matching Product",
        final_width=Decimal("252.000"),
        final_height=Decimal("144.000"),
    )
    flipped = Product.objects.create(
        name="Flipped Matching Product",
        final_width=Decimal("144.000"),
        final_height=Decimal("252.000"),
        is_active=False,
    )
    response = client.get(
        reverse("admin:cutter_cutterprofile_change", args=[profile.pk])
    )
    html = response.content.decode()
    assert "Used by products" in html
    assert "Matching Product" in html
    # Orientation-normalized matching also lists the flipped Product.
    assert "Flipped Matching Product" in html
    assert "Flipped Matching Product (inactive)" in html
    assert reverse("admin:impose_product_change", args=[product.pk]) in html
    assert reverse("admin:impose_product_change", args=[flipped.pk]) in html


def test_cutter_import_creates_profile_with_dimension_columns(
    client, django_user_model
):
    _login(client, django_user_model)
    raw = synthetic_duplo_record(job_number=3, job_name="Upload Only Imported")
    import_url = reverse("admin:cutter_cutterprofile_import_jm646")
    upload = SimpleUploadedFile(
        "0003synthetic.Jm646", raw, content_type="application/octet-stream"
    )
    response = client.post(import_url, {"jm646_file": upload}, follow=True)
    assert response.status_code == 200
    profile = CutterProfile.objects.get(name="Upload Only Imported")
    assert profile.duplo_code == "003"
    # The dimension columns are written straight from the decoded record
    # (13 × 19 in sheet, 6 × 9 in finished cell; 0.01pt tolerance).
    assert abs(profile.sheet_width - Decimal("936")) < Decimal("0.01")
    assert abs(profile.sheet_height - Decimal("1368")) < Decimal("0.01")
    assert abs(profile.cut_width - Decimal("432")) < Decimal("0.01")
    assert abs(profile.cut_height - Decimal("648")) < Decimal("0.01")
    assert write_duplo_file(profile) == raw


def test_cutter_reimport_updates_geometry_but_keeps_identity(client, django_user_model):
    _login(client, django_user_model)
    target = _profile(name="Existing Cutter", notes="keep me")
    raw = synthetic_duplo_record(job_number=7, job_name="Reimport Source")
    update_url = reverse(
        "admin:cutter_cutterprofile_import_jm646_profile", args=[target.pk]
    )
    upload = SimpleUploadedFile(
        "sample.Jm646", raw, content_type="application/octet-stream"
    )
    response = client.post(update_url, {"jm646_file": upload}, follow=True)
    assert response.status_code == 200
    target.refresh_from_db()
    assert target.name == "Existing Cutter"
    assert target.notes == "keep me"
    assert target.duplo_code == "007"
    assert abs(target.cut_width - Decimal("432")) < Decimal("0.01")
    assert abs(target.cut_height - Decimal("648")) < Decimal("0.01")
    assert "Updated cutter profile" in response.content.decode()


def test_cutter_export_still_downloads_jm646(client, django_user_model):
    _login(client, django_user_model)
    profile = _profile()
    response = client.get(
        reverse("admin:cutter_cutterprofile_export_jm646", args=[profile.pk])
    )
    assert response.status_code == 200
    assert len(response.content) == 696
    assert parse_duplo_file(response.content).task_number == 3


def test_cutter_changelist_upload_action_and_copy(client, django_user_model):
    _login(client, django_user_model)
    profile = _profile()
    response = client.get(reverse("admin:cutter_cutterprofile_changelist"))
    assert response.status_code == 200
    html = response.content.decode()
    assert "Upload .Jm646/.Am646" in html
    assert reverse("admin:cutter_cutterprofile_import_jm646") in html
    # List columns use the dimension readers (inches) and crease labels.
    assert "13 × 19 in" in html
    assert "3.5 × 2 in" in html

    response = client.post(
        reverse("admin:cutter_cutterprofile_changelist"),
        {"action": "import_duplo_action", "_selected_action": [str(profile.pk)]},
    )
    assert response.status_code == 302
    assert response.url == reverse("admin:cutter_cutterprofile_import_jm646")


def test_cutter_layout_preview_endpoint_still_serves_payload(client, django_user_model):
    _login(client, django_user_model)
    preview_url = reverse("admin:cutter_cutterprofile_layout_preview")
    payload = client.post(
        preview_url,
        {
            "sheet_width": "13",
            "sheet_height": "19",
            "cut_width": "3.5",
            "cut_height": "2",
            "bleed": "0.125",
            "columns": "3",
            "rows": "8",
            "print_barcode": "1",
        },
    ).json()
    assert "<svg" in payload["svg"]
    assert payload["metrics"]["cut"] == "3.5 × 2 in"
    assert payload["metrics"]["sheet"] == "13 × 19 in"
    assert "duplo" in payload
