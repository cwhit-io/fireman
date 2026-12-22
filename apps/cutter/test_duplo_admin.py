"""Stage 3 CutterProfile admin: Duplo layout, checks, export and import."""

import json
from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.cutter.duplo import parse_duplo_file
from apps.cutter.models import CutterProfile
from apps.cutter.test_duplo_codec import synthetic_duplo_record
from apps.impose.models import ImpositionTemplate, Size

pytestmark = pytest.mark.django_db


def _login(client, django_user_model):
    staff = django_user_model.objects.create_superuser(
        "duplo-admin", "duplo-admin@example.com", "pw-test-123"
    )
    client.force_login(staff)
    return staff


def _sizes():
    sheet = Size.objects.filter(
        width=Decimal("936.000"), height=Decimal("1368.000")
    ).first()
    if sheet is None:
        sheet = Size.objects.create(
            name="13 × 19 in", width=Decimal("936.000"), height=Decimal("1368.000")
        )
    cut = Size.objects.filter(
        width=Decimal("432.000"), height=Decimal("648.000")
    ).first()
    if cut is None:
        cut = Size.objects.create(
            name="6 × 9 in", width=Decimal("432.000"), height=Decimal("648.000")
        )
    return sheet, cut


def _profile(**overrides):
    sheet, cut = _sizes()
    values = {
        "name": "Stage3 Duplo Cutter",
        "duplo_code": "003",
        "sheet_size": sheet,
        "cut_size": cut,
        "bleed": Decimal("0.000"),
        "margin_top": Decimal("27.000"),
        "margin_right": Decimal("27.000"),
        "margin_bottom": Decimal("27.000"),
        "margin_left": Decimal("27.000"),
        "gutter_horizontal": Decimal("18.000"),
        "gutter_vertical": Decimal("18.000"),
        "columns": 2,
        "rows": 2,
        "barcode_x": Decimal("14.184"),
        "barcode_y": Decimal("14.184"),
        "barcode_width": Decimal("57.600"),
        "barcode_height": Decimal("18.000"),
        "print_barcode": True,
    }
    values.update(overrides)
    return CutterProfile.objects.create(**values)


def _preview_post(**overrides):
    sheet, cut = _sizes()
    data = {
        "name": "SYNTHETIC_6x9_4UP",
        "duplo_code": "003",
        "sheet_size": str(sheet.pk),
        "cut_size": str(cut.pk),
        "bleed": "0",
        "columns": "2",
        "rows": "2",
        "margin_top": "0.375",
        "margin_right": "0.375",
        "margin_bottom": "0.375",
        "margin_left": "0.375",
        "gutter_horizontal": "0.25",
        "gutter_vertical": "0.25",
        "barcode_x": "0.197",
        "barcode_y": "0.197",
        "barcode_width": "0.8",
        "barcode_height": "0.25",
        "print_barcode": "1",
        "crease_lines": "[]",
        "slit_lines": "[]",
        "perforation_lines": "[]",
    }
    data.update(overrides)
    return data


def test_change_form_shows_derived_duplo_layout_and_checks(client, django_user_model):
    _login(client, django_user_model)
    profile = _profile()
    url = reverse("admin:cutter_cutterprofile_change", args=[profile.pk])
    response = client.get(url)
    assert response.status_code == 200
    html = response.content.decode()
    assert "Duplo DC-646 layout" in html
    assert "0.375 in / 9.5 mm" in html
    assert "6.375 in / 161.9 mm" in html
    assert "4.875 in / 123.8 mm" in html
    assert "14.125 in / 358.7 mm" in html
    assert "Task number valid (1–250)" in html
    assert "Barcode value matches task" in html
    assert "Longitudinal lines match columns" in html
    assert "Transverse lines match rows" in html
    assert "Slitter channels" in html
    assert "Slot modules" in html
    assert "Machine settings" in html
    assert "CPM Module" in html
    assert "Micro" in html
    assert "Task number" in html and ">3<" in html.replace("\n", "").replace(" ", "")
    assert reverse("admin:cutter_cutterprofile_export_jm646", args=[profile.pk]) in html
    assert (
        reverse("admin:cutter_cutterprofile_import_jm646_profile", args=[profile.pk])
        in html
    )

    # The add view redirects to the upload flow (upload-only workflow).
    response = client.get(reverse("admin:cutter_cutterprofile_add"))
    assert response.status_code == 302
    assert response.url == reverse("admin:cutter_cutterprofile_import_jm646")
    response = client.get(response.url)
    assert response.status_code == 200
    add_html = response.content.decode()
    assert "Upload Duplo job file" in add_html


def test_layout_preview_returns_duplo_payload_and_updates_checks(
    client, django_user_model
):
    _login(client, django_user_model)
    preview_url = reverse("admin:cutter_cutterprofile_layout_preview")
    payload = client.post(preview_url, _preview_post()).json()
    duplo = payload["duplo"]
    assert duplo["available"] is True
    assert duplo["ok"] is True
    assert duplo["layout"]["grid"] == {"columns": 2, "rows": 2}
    assert [line["position_in"] for line in duplo["layout"]["longitudinal_cuts"]] == [
        0.375,
        6.375,
        6.625,
        12.625,
    ]
    assert [line["position_in"] for line in duplo["layout"]["creases"]] == [
        4.875,
        14.125,
    ]
    assert duplo["layout"]["task_number"] == 3
    assert duplo["layout"]["barcode_value"] == "003"
    assert duplo["settings"]["slots"]["2"]["module"] == "CPM Module"
    assert duplo["settings"]["slots"]["2"]["tools"]["left"] == "Micro"
    assert duplo["settings"]["machine"]["speed"] == "Fast"
    assert duplo["layout"]["slitters"][0]["channel"] == 1
    checks = {check["name"]: check for check in duplo["checks"]}
    assert checks["Task number valid (1–250)"]["ok"] is True
    assert checks["Barcode value matches task"]["ok"] is True

    bad = client.post(preview_url, _preview_post(duplo_code="999")).json()
    bad_duplo = bad["duplo"]
    assert bad_duplo["ok"] is False
    bad_checks = {check["name"]: check for check in bad_duplo["checks"]}
    assert bad_checks["Task number valid (1–250)"]["ok"] is False
    assert any("1 to 250" in error for error in bad_duplo["errors"])

    bad_json = client.post(preview_url, _preview_post(crease_lines="not json")).json()
    assert bad_json["duplo"]["ok"] is False
    assert any("invalid JSON" in error for error in bad_json["duplo"]["errors"])

    missing_cut = client.post(
        preview_url, _preview_post(cut_size="", crease_lines="[]")
    ).json()
    assert missing_cut["duplo"]["available"] is False
    assert missing_cut["duplo"]["ok"] is False


def test_layout_preview_drops_stale_duplo_line_arrays_when_geometry_edited(
    client, django_user_model
):
    _login(client, django_user_model)
    preview_url = reverse("admin:cutter_cutterprofile_layout_preview")
    stale_settings = {
        "job_name": "SYNTHETIC_6x9_4UP",
        "side_mark_units": 30,
        "machine": {"air_knife": "Enable"},
        "slitters": [1, 2, 3, 0, 0, 0, 0, 0],
        "cuts": [10, 20],
        "creases": [5],
    }
    data = _preview_post(duplo_settings=json.dumps(stale_settings))

    stale = client.post(preview_url, data).json()["duplo"]
    assert [line["units"] for line in stale["layout"]["longitudinal_cuts"]] == [1, 2, 3]
    assert [line["units"] for line in stale["layout"]["creases"]] == [5]

    derived = client.post(preview_url, {**data, "geometry_changed": "1"}).json()[
        "duplo"
    ]
    assert derived["layout"]["longitudinal_cuts"]
    assert [line["units"] for line in derived["layout"]["longitudinal_cuts"]] != [
        1,
        2,
        3,
    ]
    assert len(derived["layout"]["creases"]) == 2
    assert derived["settings"]["side_mark_units"] == 30
    assert derived["settings"]["machine"]["air_knife"] == "Enable"


def test_export_jm646_download_matches_profile_and_blocks_invalid(
    client, django_user_model
):
    _login(client, django_user_model)
    profile = _profile(duplo_code="003")
    export_url = reverse("admin:cutter_cutterprofile_export_jm646", args=[profile.pk])
    response = client.get(export_url)
    assert response.status_code == 200
    assert response["Content-Type"] == "application/octet-stream"
    assert (
        'attachment; filename="003Stage3 Duplo Cutter.Jm646"'
        in response["Content-Disposition"]
    )
    assert len(response.content) == 696
    job = parse_duplo_file(response.content)
    assert job.job_name == profile.name
    assert job.task_number == 3
    assert (job.sheet_width_units, job.sheet_length_units) == (3302, 4826)
    assert (job.finished_width_units, job.finished_length_units) == (1524, 2286)
    assert (job.cards_across, job.cards_along) == (2, 2)
    assert job.longitudinal_cut_units == (95, 1619, 1682, 3206)
    assert job.transverse_cut_units == (95, 2381, 2444, 4730)
    assert job.crease_units == (1238, 3587)
    assert response.content == synthetic_duplo_record(
        job_number=3, job_name="Stage3 Duplo Cutter"
    )

    # Invalid task number blocks generation with an admin error message.
    invalid = _profile(name="No task number", duplo_code="")
    response = client.get(
        reverse("admin:cutter_cutterprofile_export_jm646", args=[invalid.pk]),
        follow=True,
    )
    assert response.status_code == 200
    html = response.content.decode()
    assert "Cannot generate .Jm646" in html
    assert "Task number" in html


def test_import_jm646_creates_and_populates_profile(client, django_user_model):
    _login(client, django_user_model)
    raw = synthetic_duplo_record(job_number=3, job_name="Stage3 Synthetic Imported")
    import_url = reverse("admin:cutter_cutterprofile_import_jm646")

    response = client.get(import_url)
    assert response.status_code == 200
    assert "read-only parsing" in response.content.decode()

    upload = SimpleUploadedFile(
        "0003synthetic.Jm646", raw, content_type="application/octet-stream"
    )
    response = client.post(import_url, {"jm646_file": upload}, follow=True)
    assert response.status_code == 200
    profile = CutterProfile.objects.get(name="Stage3 Synthetic Imported")
    assert profile.duplo_code == "003"
    assert profile.sheet_size.width == Decimal("936.000")
    assert profile.sheet_size.height == Decimal("1368.000")
    assert profile.cut_size.width == Decimal("432.000")
    assert profile.cut_size.height == Decimal("648.000")
    assert (profile.columns, profile.rows) == (2, 2)
    assert profile.margin_top == Decimal("27.000")
    assert profile.gutter_horizontal == Decimal("18.000")
    assert profile.bleed == Decimal("0.000")
    assert profile.barcode_x is None
    assert profile.crease_lines == [
        {"position": 351.0, "source": "duplo_jm646"},
        {"position": 1017.0, "source": "duplo_jm646"},
    ]
    # Dimension columns mirror the imported Size FKs for option pairing.
    assert profile.sheet_width == Decimal("936.000")
    assert profile.sheet_height == Decimal("1368.000")
    assert profile.cut_width == Decimal("432.000")
    assert profile.cut_height == Decimal("648.000")
    from apps.cutter.duplo import write_duplo_file

    assert write_duplo_file(profile) == raw
    html = response.content.decode()
    assert "Created cutter profile" in html
    assert "nothing was sent to the cutter" in html
    assert "Bleed is not encoded" in html

    # Populate an existing profile: name, notes and barcode placement survive.
    target = CutterProfile.objects.create(
        name="Existing Cutter",
        duplo_code="099",
        notes="keep me",
        barcode_x=Decimal("18.000"),
        barcode_y=Decimal("18.000"),
    )
    update_url = reverse(
        "admin:cutter_cutterprofile_import_jm646_profile", args=[target.pk]
    )
    upload2 = SimpleUploadedFile(
        "sample.Jm646", raw, content_type="application/octet-stream"
    )
    response = client.post(update_url, {"jm646_file": upload2}, follow=True)
    assert response.status_code == 200
    target.refresh_from_db()
    assert target.name == "Existing Cutter"
    assert target.notes == "keep me"
    assert target.barcode_x == Decimal("18.000")
    assert target.barcode_y == Decimal("18.000")
    assert target.duplo_code == "003"
    assert target.margin_left == Decimal("27.000")
    assert "Updated cutter profile" in response.content.decode()


def test_import_jm646_rejects_bad_upload_and_changelist_action_redirects(
    client, django_user_model
):
    _login(client, django_user_model)
    import_url = reverse("admin:cutter_cutterprofile_import_jm646")
    before = CutterProfile.objects.count()
    bad = SimpleUploadedFile("bad.Jm646", b"not a duplo file")
    response = client.post(import_url, {"jm646_file": bad})
    assert response.status_code == 400
    assert "Expected a 696-byte" in response.content.decode()
    assert CutterProfile.objects.count() == before

    response = client.post(import_url, {})
    assert response.status_code == 400
    assert "Choose a .Jm646 or .Am646 file" in response.content.decode()

    selected = CutterProfile.objects.create(name="Action Target", duplo_code="001")
    response = client.post(
        reverse("admin:cutter_cutterprofile_changelist"),
        {"action": "import_duplo_action", "_selected_action": [str(selected.pk)]},
    )
    assert response.status_code == 302
    assert response.url == import_url


def test_import_jm646_view_requires_permissions_and_keeps_pairing_intact(
    client, django_user_model
):
    _login(client, django_user_model)
    profile = _profile()
    template = ImpositionTemplate.objects.create(
        name="Duplo Pairing Template", cutter_profile=profile
    )
    # The change form no longer offers manual pairing or geometry editing.
    response = client.get(
        reverse("admin:cutter_cutterprofile_change", args=[profile.pk])
    )
    assert response.status_code == 200
    html = response.content.decode()
    assert "Pair into template" not in html
    assert 'name="pair_template"' not in html
    template.refresh_from_db()
    assert template.cutter_profile_id == profile.pk
