import json
from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import ImpositionTemplate, ProductCategory, Size
from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db


def _login(client, django_user_model, username="template-admin"):
    staff = django_user_model.objects.create_superuser(
        username, f"{username}@example.com", "pw-test-123"
    )
    client.force_login(staff)
    return staff


def _sizes():
    sheet, _ = Size.objects.get_or_create(
        width=Decimal("936.000"),
        height=Decimal("1368.000"),
        defaults={"name": "Admin 13 × 19 in", "size_type": Size.SizeType.SHEET},
    )
    cut, _ = Size.objects.get_or_create(
        width=Decimal("252.000"),
        height=Decimal("144.000"),
        defaults={"name": "Admin 3.5 × 2 in", "size_type": Size.SizeType.CUT},
    )
    return sheet, cut


def _profiles():
    sheet, cut = _sizes()
    cutter = CutterProfile.objects.create(
        name="Admin Cutter Profile",
        duplo_code="003",
        sheet_size=sheet,
        cut_size=cut,
        bleed=Decimal("9"),
        columns=3,
        rows=8,
        barcode_x=Decimal("18"),
        barcode_y=Decimal("18"),
    )
    stock = PaperStock.objects.get(key="13x19-60-omnilux")
    printer = PrinterProfile.objects.create(
        name="Admin Printer Profile", paper_stock=stock, copies=2
    )
    return cutter, printer, stock


def _post_data(**overrides):
    data = {
        "name": "Admin Created Template",
        "product_category": "",
        "is_published": "on",
        "notes": "",
        "cutter_profile": "",
        "printer_profile": "",
        "paper_stock": "",
        "allow_mailmerge": "",
        # Management form for the read-only Recent Jobs inline.
        "jobs-TOTAL_FORMS": "0",
        "jobs-INITIAL_FORMS": "0",
        "jobs-MIN_NUM_FORMS": "0",
        "jobs-MAX_NUM_FORMS": "0",
    }
    data.update(overrides)
    return data


def test_admin_add_form_renders_pairing_layout_and_live_preview(
    client, django_user_model
):
    _login(client, django_user_model)
    cutter, printer, stock = _profiles()
    response = client.get(reverse("admin:impose_impositiontemplate_add"))

    assert response.status_code == 200
    html = response.content.decode()
    assert "tpl-admin-layout" in html
    assert "impose-layout-preview" in html
    assert 'data-preview-url="' in html
    assert "Print engine pairing" in html
    assert "Cutter profile" in html
    assert "Printer profile" in html
    assert "Default paper stock" in html
    assert "js/impose/admin_template.js" in html
    assert "Start from an existing template" not in html  # no templates yet
    assert "Sizes &amp; bleed" not in html
    assert "Barcode &amp; cutter" not in html
    assert "Manual cut size (fallback)" not in html
    # Cutter profile options carry geometry for the live script.
    assert "data-cut-width-in=" in html
    assert "data-sheet-width-in=" in html
    assert cutter.name in html
    assert printer.name in html
    assert stock.name in html
    # The read-only Recent Jobs inline still submits its management form.
    assert 'name="jobs-TOTAL_FORMS"' in html
    # Legacy geometry fields are gone from the admin form.
    form = response.context["adminform"].form
    assert set(form.fields) == {
        "name",
        "product_category",
        "is_published",
        "notes",
        "cutter_profile",
        "printer_profile",
        "paper_stock",
        "allow_mailmerge",
    }


def test_admin_add_form_starts_from_existing_template(client, django_user_model):
    _login(client, django_user_model)
    cutter, printer, stock = _profiles()
    ImpositionTemplate.objects.create(
        name="Existing Template",
        cutter_profile=cutter,
        printer_profile=printer,
        paper_stock=stock,
    )
    response = client.get(reverse("admin:impose_impositiontemplate_add"))
    assert response.status_code == 200
    assert "Start from an existing template" in response.content.decode()
    assert "Existing Template" in response.content.decode()


def test_admin_create_saves_pairing_and_live_preview(client, django_user_model):
    _login(client, django_user_model)
    category = ProductCategory.objects.create(name="Business Card")
    cutter, printer, stock = _profiles()

    response = client.post(
        reverse("admin:impose_impositiontemplate_add"),
        _post_data(
            name="Created Pairing Template",
            product_category=str(category.pk),
            cutter_profile=str(cutter.pk),
            printer_profile=str(printer.pk),
            paper_stock=str(stock.pk),
            notes="business card 24 up",
        ),
    )

    assert response.status_code == 302
    template = ImpositionTemplate.objects.get(name="Created Pairing Template")
    assert template.product_category_id == category.pk
    assert template.cutter_profile_id == cutter.pk
    assert template.printer_profile_id == printer.pk
    assert template.paper_stock_id == stock.pk
    assert template.notes == "business card 24 up"
    assert template.columns == 3
    assert template.rows == 8
    assert template.cut_size_label == "3.5 × 2 in"
    assert template.sheet_size_label == "13 × 19 in"

    preview = client.post(
        reverse("admin:impose_impositiontemplate_layout_preview"),
        {"cutter_profile": str(cutter.pk)},
    ).json()
    assert "<svg" in preview["svg"]
    assert preview["metrics"]["cut"] == "3.5 × 2 in"
    assert preview["metrics"]["sheet"] == "13 × 19 in"
    assert preview["metrics"]["grid"] == "3 × 8 (24 cells)"
    assert preview["metrics"]["fits"] is True


def test_admin_change_form_updates_pairing_and_preview(client, django_user_model):
    _login(client, django_user_model)
    cutter, printer, stock = _profiles()
    template = ImpositionTemplate.objects.create(
        name="Editable Template",
        cutter_profile=cutter,
        printer_profile=printer,
        paper_stock=stock,
        notes="old notes",
    )
    sheet_12x18 = Size.objects.get(width=Decimal("864.000"), height=Decimal("1296.000"))
    cut_4x6 = Size.objects.get(width=Decimal("432.000"), height=Decimal("288.000"))
    cutter_b = CutterProfile.objects.create(
        name="Admin 12x18 Cutter",
        duplo_code="042",
        sheet_size=sheet_12x18,
        cut_size=cut_4x6,
        bleed=Decimal("9"),
        columns=2,
        rows=4,
    )
    stock_12x18 = PaperStock.objects.get(key="12x18-80-blazer-text")
    printer_b = PrinterProfile.objects.create(
        name="Admin 12x18 Printer", paper_stock=stock_12x18
    )

    response = client.get(
        reverse("admin:impose_impositiontemplate_change", args=[template.pk])
    )
    assert response.status_code == 200
    body = response.content.decode()
    assert "impose-preview-svg" in body
    assert "Duplicate cutter profile" in body
    assert (
        reverse("admin:cutter_cutterprofile_add")
        + f"?duplicate={cutter.pk}&template={template.pk}"
        in body
    )

    response = client.post(
        reverse("admin:impose_impositiontemplate_change", args=[template.pk]),
        _post_data(
            name=template.name,
            cutter_profile=str(cutter_b.pk),
            printer_profile=str(printer_b.pk),
            paper_stock=str(stock_12x18.pk),
            notes="new notes",
        ),
    )
    assert response.status_code == 302
    template.refresh_from_db()
    assert template.cutter_profile_id == cutter_b.pk
    assert template.printer_profile_id == printer_b.pk
    assert template.paper_stock_id == stock_12x18.pk
    assert template.notes == "new notes"
    assert template.columns == 2
    assert template.rows == 4


def test_admin_validation_rejects_pairing_sheet_mismatch(client, django_user_model):
    _login(client, django_user_model)
    cutter, _printer, _stock = _profiles()
    wrong_stock = PaperStock.objects.get(key="8.5x11-60-omnilux")

    response = client.post(
        reverse("admin:impose_impositiontemplate_add"),
        _post_data(
            name="Mismatch Admin",
            cutter_profile=str(cutter.pk),
            paper_stock=str(wrong_stock.pk),
        ),
    )
    assert response.status_code == 200
    assert not ImpositionTemplate.objects.filter(name="Mismatch Admin").exists()
    assert "does not match paper stock sheet size" in response.content.decode()
    assert response.context["preview_warnings"] is not None


def test_admin_duplicate_view_prefills_pairing_and_saves(client, django_user_model):
    _login(client, django_user_model)
    category = ProductCategory.objects.create(name="Business Card")
    cutter, printer, stock = _profiles()
    source = ImpositionTemplate.objects.create(
        name="Source Template",
        product_category=category,
        cutter_profile=cutter,
        printer_profile=printer,
        paper_stock=stock,
        allow_mailmerge=True,
        is_published=False,
        notes="source notes",
    )
    ImpositionTemplate.objects.create(
        name="Source Template (copy)", cutter_profile=cutter
    )

    duplicate_url = reverse(
        "admin:impose_impositiontemplate_duplicate", args=[source.pk]
    )
    response = client.get(duplicate_url, follow=True)
    assert response.status_code == 200
    assert response.redirect_chain[-1][0].endswith(f"?duplicate={source.pk}")
    form = response.context["adminform"].form
    assert form.initial["name"] == "Source Template (copy 2)"
    assert form.initial["cutter_profile"] == cutter.pk
    assert form.initial["printer_profile"] == printer.pk
    assert form.initial["paper_stock"] == stock.pk
    assert form.initial["allow_mailmerge"] is True
    assert form.initial["is_published"] is False
    assert response.context["duplicate_source"].pk == source.pk
    assert "Starting from a copy of" in response.content.decode()

    post_data = _post_data(
        name="Source Template Clone",
        product_category=str(category.pk),
        cutter_profile=str(cutter.pk),
        printer_profile=str(printer.pk),
        paper_stock=str(stock.pk),
        allow_mailmerge="on",
        notes="source notes",
    )
    post_data.pop("is_published", None)
    response = client.post(reverse("admin:impose_impositiontemplate_add"), post_data)
    assert response.status_code == 302
    clone = ImpositionTemplate.objects.get(name="Source Template Clone")
    assert clone.cutter_profile_id == cutter.pk
    assert clone.printer_profile_id == printer.pk
    assert clone.paper_stock_id == stock.pk
    assert clone.allow_mailmerge is True
    assert clone.is_published is False
    source.refresh_from_db()
    assert source.name == "Source Template"


def test_admin_changelist_export_import_and_validation(client, django_user_model):
    _login(client, django_user_model)
    cutter, printer, stock = _profiles()
    template = ImpositionTemplate.objects.create(
        name="Export Pairing",
        cutter_profile=cutter,
        printer_profile=printer,
        paper_stock=stock,
    )
    _login(client, django_user_model, "export-admin")

    response = client.get(
        reverse("admin:impose_impositiontemplate_changelist") + "?export_all_json=1"
    )
    assert response.status_code == 200
    payload = json.loads(response.content)
    assert payload["version"] == 2
    entry = next(t for t in payload["templates"] if t["name"] == "Export Pairing")
    assert entry["cutter_profile"] == cutter.name
    assert entry["printer_profile"] == printer.name
    assert entry["paper_stock"] == stock.key
    assert "cut_width" not in entry
    assert "sheet_width" not in entry

    imported = {**entry, "name": "Admin Import Copy"}
    upload = SimpleUploadedFile(
        "templates.json",
        json.dumps({"version": 2, "templates": [imported]}).encode(),
        content_type="application/json",
    )
    response = client.post(
        reverse("admin:impose_impositiontemplate_changelist"),
        {"import_json": "1", "import_file": upload},
        follow=True,
    )
    assert response.status_code == 200
    copy = ImpositionTemplate.objects.get(name="Admin Import Copy")
    assert copy.cutter_profile_id == cutter.pk
    assert copy.printer_profile_id == printer.pk
    assert copy.paper_stock_id == stock.pk

    # Invalid pairing mismatch in import is rejected before saving.
    bad = {**entry, "name": "Bad Import", "paper_stock": "8.5x11-60-omnilux"}
    upload = SimpleUploadedFile(
        "bad.json",
        json.dumps({"templates": [bad]}).encode(),
        content_type="application/json",
    )
    response = client.post(
        reverse("admin:impose_impositiontemplate_changelist"),
        {"import_json": "1", "import_file": upload},
        follow=True,
    )
    assert response.status_code == 200
    assert not ImpositionTemplate.objects.filter(name="Bad Import").exists()
    assert (
        str(template.pk)
        in client.get(
            reverse("admin:impose_impositiontemplate_changelist")
        ).content.decode()
    )


def test_retired_admin_urls_redirect_to_new_screens(client, django_user_model):
    _login(client, django_user_model)
    response = client.get("/admin/impose/printsize/")
    assert response.status_code == 302
    assert response.url.startswith(reverse("admin:impose_size_changelist"))
    response = client.get("/admin/cutter/cutterprogram/")
    assert response.status_code == 302
    assert response.url.startswith(reverse("admin:cutter_cutterprofile_changelist"))
    response = client.get("/admin/routing/routingpreset/")
    assert response.status_code == 302
    assert response.url.startswith(reverse("admin:routing_printerprofile_changelist"))
