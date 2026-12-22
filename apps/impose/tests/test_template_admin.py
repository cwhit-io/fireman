"""ImpositionTemplate admin is retired under the Option A refactor.

The template admin screen is gone: bookmarked URLs redirect to the Products
screen (see core/test_admin_optiona.py). The ImpositionTemplate model and its
JSON serialization helpers remain for the runtime cutover/retirement lane, so
the serialization round-trip is still covered here.
"""

from decimal import Decimal

import pytest
from django.contrib import admin
from django.urls import reverse

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import ImpositionTemplate, Size
from apps.impose.serialization import import_template_entry, template_to_dict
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


def test_imposition_template_is_unregistered_from_the_admin():
    assert ImpositionTemplate not in admin.site._registry


def test_template_admin_urls_redirect_to_products(client, django_user_model):
    _login(client, django_user_model)
    product_list = reverse("admin:impose_product_changelist")
    product_add = reverse("admin:impose_product_add")
    cases = [
        (reverse("admin:impose_impositiontemplate_changelist"), product_list),
        (reverse("admin:impose_impositiontemplate_add"), product_add),
        (reverse("admin:impose_impositiontemplate_change", args=[12]), product_list),
        ("/admin/impose/impositiontemplate/12/delete/", product_list),
        ("/admin/impose/impositiontemplate/12/history/", product_list),
        ("/admin/impose/impositiontemplate/12/duplicate/", product_list),
        ("/admin/impose/impositiontemplate/layout-preview/", product_list),
    ]
    for url, expected in cases:
        response = client.get(url)
        assert response.status_code == 302, url
        assert response.url == expected, url
        assert client.get(response.url).status_code == 200, url


def test_template_serialization_round_trip_still_works():
    """The runtime cutover lane still relies on these helpers."""
    cutter, printer, stock = _profiles()
    template = ImpositionTemplate.objects.create(
        name="Export Pairing",
        cutter_profile=cutter,
        printer_profile=printer,
        paper_stock=stock,
    )
    exported = template_to_dict(template)
    assert exported["cutter_profile"] == cutter.name
    assert exported["printer_profile"] == printer.name
    assert exported["paper_stock"] == stock.key
    assert "cut_width" not in exported

    copy_data = {**exported, "name": "Export Pairing Copy"}
    action, warning = import_template_entry(copy_data, overwrite=False)
    assert (action, warning) == ("created", None)
    copy = ImpositionTemplate.objects.get(name="Export Pairing Copy")
    assert copy.cutter_profile_id == cutter.pk
    assert copy.printer_profile_id == printer.pk
    assert copy.paper_stock_id == stock.pk

    # Re-import without overwrite skips; with overwrite updates.
    action, _ = import_template_entry(copy_data, overwrite=False)
    assert action == "skipped"
    action, _ = import_template_entry({**copy_data, "notes": "updated"}, overwrite=True)
    assert action == "updated"
    copy.refresh_from_db()
    assert copy.notes == "updated"


def test_legacy_config_redirects_still_chain_to_live_screens(client, django_user_model):
    """config/urls.py legacy redirects land on live screens via the chain."""
    _login(client, django_user_model)
    for legacy in (
        "/admin/impose/printsize/",
        "/admin/cutter/cutterprogram/",
        "/admin/routing/routingpreset/",
    ):
        response = client.get(legacy, follow=True)
        assert response.status_code == 200, legacy
        assert response.redirect_chain, legacy
