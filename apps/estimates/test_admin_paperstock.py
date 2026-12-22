"""PaperStock admin: print preset editing, sheet dimension sync, duplicate."""

import json
from decimal import Decimal

import pytest
from django.urls import reverse

from apps.estimates.models import PaperStock
from apps.impose.models import Size

pytestmark = pytest.mark.django_db


def _staff(client, django_user_model, username="preset-admin"):
    staff = django_user_model.objects.create_superuser(
        username, f"{username}@example.com", "pw-test-123"
    )
    client.force_login(staff)
    return staff


def _sheet():
    sheet = Size.objects.filter(
        width=Decimal("936.000"), height=Decimal("1368.000")
    ).first()
    if sheet is None:
        sheet = Size.objects.create(
            name="13 × 19 in", width=Decimal("936.000"), height=Decimal("1368.000")
        )
    return sheet


def _stock_post(sheet, **overrides):
    data = {
        "key": "preset-stock",
        "name": "Preset Stock 13×19",
        "kind": "sheet",
        "active": "on",
        "sheet_size": str(sheet.pk),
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
    sheet = _sheet()
    response = client.post(
        reverse("admin:estimates_paperstock_add"), _stock_post(sheet)
    )
    assert response.status_code == 302
    stock = PaperStock.objects.get(key="preset-stock")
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
            sheet,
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


def test_paperstock_admin_syncs_sheet_dimension_columns(client, django_user_model):
    _staff(client, django_user_model)
    sheet = _sheet()
    other = Size.objects.filter(
        width=Decimal("864.000"), height=Decimal("1296.000")
    ).first()
    if other is None:
        other = Size.objects.create(
            name="12 × 18 in", width=Decimal("864.000"), height=Decimal("1296.000")
        )
    response = client.post(
        reverse("admin:estimates_paperstock_add"), _stock_post(sheet)
    )
    assert response.status_code == 302
    stock = PaperStock.objects.get(key="preset-stock")
    # Columns mirror the FK after an admin save (option pairing reads these).
    assert stock.sheet_width == Decimal("936.000")
    assert stock.sheet_height == Decimal("1368.000")

    response = client.post(
        reverse("admin:estimates_paperstock_change", args=[stock.pk]),
        _stock_post(sheet, key=stock.key, name=stock.name, sheet_size=str(other.pk)),
    )
    assert response.status_code == 302
    stock.refresh_from_db()
    assert stock.sheet_size_id == other.pk
    assert stock.sheet_width == Decimal("864.000")
    assert stock.sheet_height == Decimal("1296.000")

    # Envelopes carry no sheet dimensions.
    response = client.post(
        reverse("admin:estimates_paperstock_change", args=[stock.pk]),
        _stock_post(
            sheet,
            key=stock.key,
            name=stock.name,
            kind="envelope",
            sheet_size="",
        ),
    )
    assert response.status_code == 302
    stock.refresh_from_db()
    assert stock.sheet_size_id is None
    assert stock.sheet_width is None
    assert stock.sheet_height is None


def test_paperstock_duplicate_copies_the_print_preset(client, django_user_model):
    _staff(client, django_user_model)
    sheet = _sheet()
    client.post(reverse("admin:estimates_paperstock_add"), _stock_post(sheet))
    stock = PaperStock.objects.get(key="preset-stock")

    response = client.get(
        reverse("admin:estimates_paperstock_duplicate", args=[stock.pk]), follow=True
    )
    assert response.status_code == 200
    form = response.context["adminform"].form
    assert form.initial["key"] == "preset-stock-copy"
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
    sheet = _sheet()
    client.post(reverse("admin:estimates_paperstock_add"), _stock_post(sheet))
    stock = PaperStock.objects.get(key="preset-stock")
    response = client.get(reverse("admin:estimates_paperstock_change", args=[stock.pk]))
    html = response.content.decode()
    assert 'name="fiery_pcmid"' not in html
    assert 'name="fiery_catalog_name"' not in html
    assert "Fiery press identity (read-only)" in html

    # Attempted identity POST fields are ignored; preset fields still save.
    response = client.post(
        reverse("admin:estimates_paperstock_change", args=[stock.pk]),
        _stock_post(
            sheet,
            key=stock.key,
            name=stock.name,
            fiery_pcmid="hacked",
            duplex="duplex_short",
        ),
    )
    assert response.status_code == 302
    stock.refresh_from_db()
    assert stock.fiery_pcmid == ""
    assert stock.duplex == PaperStock.Duplex.DUPLEX_SHORT


def test_paperstock_sheet_dimensions_display(client, django_user_model):
    _staff(client, django_user_model)
    sheet = _sheet()
    client.post(reverse("admin:estimates_paperstock_add"), _stock_post(sheet))
    stock = PaperStock.objects.get(key="preset-stock")
    response = client.get(reverse("admin:estimates_paperstock_change", args=[stock.pk]))
    html = response.content.decode()
    assert "13 × 19 in" in html
    response = client.get(reverse("admin:estimates_paperstock_changelist"))
    assert "13 × 19 in" in response.content.decode()
