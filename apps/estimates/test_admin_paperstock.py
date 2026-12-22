"""PaperStock admin: print preset editing, sheet dimension columns, duplicate."""

import json
from decimal import Decimal

import pytest
from django.urls import reverse

from apps.estimates.models import PaperStock

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _fiery_catalog(patched_fiery_catalog):
    return patched_fiery_catalog


def _staff(client, django_user_model, username="preset-admin"):
    staff = django_user_model.objects.create_superuser(
        username, f"{username}@example.com", "pw-test-123"
    )
    client.force_login(staff)
    return staff


def _stock_post(**overrides):
    data = {
        "key": "preset-stock",
        "name": "Preset Stock 13×19",
        "kind": "sheet",
        "active": "on",
        "catalog_entry": "123691",
        "sheet_width": "13",
        "sheet_height": "19",
        "core": "",
        "cmp_item": "CMP-1",
        "carton": "4000",
        "price_per_m": "42.00",
        "notes": "",
        "duplex": "duplex_long",
        "color_mode": "color",
        "finishing": "trim",
        "fiery_preset_id": "preset-42",
        "printer_queue": "fiery_hold",
        "hold": "on",
        "fiery_options": json.dumps({"EFDuplex": "TopTop"}),
        "extra_lpr_options": "o Side2=X",
    }
    data.update(overrides)
    return data


def test_paperstock_print_preset_saves_through_admin(client, django_user_model):
    _staff(client, django_user_model)
    response = client.post(reverse("admin:estimates_paperstock_add"), _stock_post())
    assert response.status_code == 302
    stock = PaperStock.objects.get(key="preset-stock")
    assert stock.fiery_pcmid == "123691"
    assert stock.fiery_catalog_name == "13x19_118gsm_Text_080#_Satin"
    assert stock.sheet_width == Decimal("936.000")
    assert stock.sheet_height == Decimal("1368.000")
    assert stock.duplex == PaperStock.Duplex.DUPLEX_LONG
    assert stock.color_mode == PaperStock.ColorMode.COLOR
    assert stock.finishing == "trim"
    assert stock.fiery_preset_id == "preset-42"
    assert stock.printer_queue == "fiery_hold"
    assert stock.hold is True
    assert stock.fiery_options == {"EFDuplex": "TopTop"}
    assert stock.extra_lpr_options == "o Side2=X"

    # The change form renders the preset section with the saved values.
    response = client.get(reverse("admin:estimates_paperstock_change", args=[stock.pk]))
    assert response.status_code == 200
    html = response.content.decode()
    assert "Print preset" in html
    assert 'name="duplex"' in html
    assert 'name="color_mode"' in html
    assert 'name="fiery_preset_id"' in html
    assert 'name="printer_queue"' in html
    assert 'name="hold"' in html
    assert 'name="fiery_options"' in html
    assert 'name="extra_lpr_options"' in html
    assert "preset-42" in html
    # ...and the changelist preset column summarises it.
    response = client.get(reverse("admin:estimates_paperstock_changelist"))
    assert "duplex_long · color · fiery_hold" in response.content.decode()

    # Editing the preset through the change form persists.
    response = client.post(
        reverse("admin:estimates_paperstock_change", args=[stock.pk]),
        _stock_post(
            key=stock.key,
            name=stock.name,
            duplex="simplex",
            color_mode="bw",
            hold="",
            fiery_options="{}",
        ),
    )
    assert response.status_code == 302
    stock.refresh_from_db()
    assert stock.duplex == PaperStock.Duplex.SIMPLEX
    assert stock.color_mode == PaperStock.ColorMode.BW
    assert stock.hold is False
    assert stock.fiery_options == {}


def test_paperstock_admin_sheet_dims_come_from_catalog_and_cannot_be_overtyped(
    client, django_user_model
):
    _staff(client, django_user_model)
    response = client.post(reverse("admin:estimates_paperstock_add"), _stock_post())
    assert response.status_code == 302
    stock = PaperStock.objects.get(key="preset-stock")
    # Catalog dimension populates the authoritative press sheet columns.
    assert stock.sheet_width == Decimal("936.000")
    assert stock.sheet_height == Decimal("1368.000")
    assert stock.fiery_ppd_settings["EFPCMID"] == "123691"

    # Sheet dimensions are read-only; a relink changes them from the catalog.
    response = client.post(
        reverse("admin:estimates_paperstock_change", args=[stock.pk]),
        _stock_post(
            key=stock.key,
            name=stock.name,
            catalog_entry="1005",
            sheet_width="12",
            sheet_height="18",
        ),
    )
    assert response.status_code == 302
    stock.refresh_from_db()
    assert stock.fiery_pcmid == "1005"
    assert stock.sheet_width == Decimal("612.000")
    assert stock.sheet_height == Decimal("792.000")
    assert stock.price_per_m == Decimal("42.00")


def test_paperstock_duplicate_copies_the_print_preset(client, django_user_model):
    _staff(client, django_user_model)
    client.post(reverse("admin:estimates_paperstock_add"), _stock_post())
    stock = PaperStock.objects.get(key="preset-stock")

    response = client.get(
        reverse("admin:estimates_paperstock_duplicate", args=[stock.pk]), follow=True
    )
    assert response.status_code == 200
    form = response.context["adminform"].form
    assert form.initial["key"] == "preset-stock-copy"
    assert form.initial["catalog_entry"] == "123691"
    assert form.initial["duplex"] == PaperStock.Duplex.DUPLEX_LONG
    assert form.initial["color_mode"] == PaperStock.ColorMode.COLOR
    assert form.initial["finishing"] == "trim"
    assert form.initial["fiery_preset_id"] == "preset-42"
    assert form.initial["printer_queue"] == "fiery_hold"
    assert form.initial["hold"] is True
    assert form.initial["fiery_options"] == {"EFDuplex": "TopTop"}
    assert form.initial["extra_lpr_options"] == "o Side2=X"


def test_paperstock_fiery_identity_stays_readonly(client, django_user_model):
    _staff(client, django_user_model)
    client.post(reverse("admin:estimates_paperstock_add"), _stock_post())
    stock = PaperStock.objects.get(key="preset-stock")
    response = client.get(reverse("admin:estimates_paperstock_change", args=[stock.pk]))
    html = response.content.decode()
    assert 'name="fiery_pcmid"' not in html
    assert 'name="fiery_catalog_name"' not in html
    assert 'name="sheet_width"' not in html
    assert "Fiery press identity (read-only)" in html

    # Attempted raw identity POST fields are ignored; preset fields still save.
    response = client.post(
        reverse("admin:estimates_paperstock_change", args=[stock.pk]),
        _stock_post(
            key=stock.key,
            name=stock.name,
            fiery_pcmid="hacked",
            fiery_catalog_name="Hacked",
            duplex="duplex_short",
        ),
    )
    assert response.status_code == 302
    stock.refresh_from_db()
    assert stock.fiery_pcmid == "123691"
    assert stock.fiery_catalog_name == "13x19_118gsm_Text_080#_Satin"
    assert stock.duplex == PaperStock.Duplex.DUPLEX_SHORT


def test_paperstock_sheet_dimensions_display(client, django_user_model):
    _staff(client, django_user_model)
    client.post(reverse("admin:estimates_paperstock_add"), _stock_post())
    stock = PaperStock.objects.get(key="preset-stock")
    response = client.get(reverse("admin:estimates_paperstock_change", args=[stock.pk]))
    html = response.content.decode()
    assert "13 × 19 in" in html
    response = client.get(reverse("admin:estimates_paperstock_changelist"))
    assert "13 × 19 in" in response.content.decode()
