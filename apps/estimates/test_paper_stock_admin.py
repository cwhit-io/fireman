from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.estimates.models import PaperStock
from apps.impose.models import Size

pytestmark = pytest.mark.django_db


def _login(client, django_user_model, username="stock-admin"):
    staff = django_user_model.objects.create_superuser(
        username, f"{username}@example.com", "pw-test-123"
    )
    client.force_login(staff)
    return staff


def _stock_post(**overrides):
    data = {
        "key": "admin-stock",
        "name": "Admin Stock 13×19",
        "kind": "sheet",
        "active": "on",
        "sheet_size": "",
        "core": "",
        "cmp_item": "CMP-123",
        "carton": "5000",
        "price_per_m": "12.34",
        "notes": "created in admin",
        # Print preset fields (edited on the stock since PrinterProfile retired).
        "duplex": "auto",
        "color_mode": "auto",
        "finishing": "",
        "fiery_preset_id": "",
        "printer_queue": "fiery_hold",
        "hold": "on",
        "fiery_options": "{}",
        "extra_lpr_options": "",
    }
    data.update(overrides)
    return data


def test_paper_stock_admin_add_change_duplicate_and_readonly_identity(
    client, django_user_model
):
    _login(client, django_user_model)
    sheet = Size.objects.get(width=Decimal("936.000"), height=Decimal("1368.000"))

    response = client.get(reverse("admin:estimates_paperstock_add"))
    assert response.status_code == 200
    html = response.content.decode()
    assert "tpl-admin-layout" in html
    assert "Paper stock identity" in html
    form = response.context["adminform"].form
    assert form.initial["sheet_size"] == sheet.pk

    response = client.post(
        reverse("admin:estimates_paperstock_add"),
        _stock_post(
            sheet_size=str(sheet.pk),
            core="on",
        ),
    )
    assert response.status_code == 302
    stock = PaperStock.objects.get(key="admin-stock")
    assert stock.sheet_size_id == sheet.pk
    assert stock.price_per_m == Decimal("12.34")
    assert stock.carton == 5000
    assert stock.core is True
    assert stock.cmp_item == "CMP-123"
    assert stock.notes == "created in admin"

    change_url = reverse("admin:estimates_paperstock_change", args=[stock.pk])
    response = client.get(change_url)
    assert response.status_code == 200
    html = response.content.decode()
    # Fiery identity fields are rendered read-only, not as editable inputs.
    assert 'name="fiery_pcmid"' not in html
    assert 'name="fiery_catalog_name"' not in html
    assert "Fiery press identity (read-only)" in html
    assert "press-sync-not-synced" in html

    # Editing local pricing succeeds; attempted identity POST fields are ignored.
    response = client.post(
        change_url,
        _stock_post(
            key=stock.key,
            name=stock.name,
            sheet_size=str(sheet.pk),
            price_per_m="15.50",
            notes="updated price",
            fiery_pcmid="hacked",
            fiery_catalog_name="Hacked catalog",
        ),
    )
    assert response.status_code == 302
    stock.refresh_from_db()
    assert stock.price_per_m == Decimal("15.50")
    assert stock.notes == "updated price"
    assert stock.fiery_pcmid == ""
    assert stock.fiery_catalog_name == ""

    # Duplicate action/view copies local pricing into a unique key.
    response = client.get(
        reverse("admin:estimates_paperstock_duplicate", args=[stock.pk]),
        follow=True,
    )
    assert response.status_code == 200
    assert response.redirect_chain[-1][0].endswith(f"?duplicate={stock.pk}")
    dup_form = response.context["adminform"].form
    assert dup_form.initial["key"] == "admin-stock-copy"
    assert dup_form.initial["name"] == "Admin Stock 13×19 (copy)"
    assert dup_form.initial["price_per_m"] == Decimal("15.50")
    assert dup_form.initial["sheet_size"] == sheet.pk

    response = client.post(
        reverse("admin:estimates_paperstock_changelist"),
        {
            "action": "duplicate_paper_stock_selected",
            "_selected_action": [str(stock.pk)],
        },
    )
    assert response.status_code == 302
    assert response.url.endswith(
        reverse("admin:estimates_paperstock_add") + f"?duplicate={stock.pk}"
    )


def test_paper_stock_admin_rejects_envelope_with_sheet_size_and_shows_sync_badges(
    client, django_user_model
):
    _login(client, django_user_model)
    sheet = Size.objects.get(width=Decimal("936.000"), height=Decimal("1368.000"))
    response = client.post(
        reverse("admin:estimates_paperstock_add"),
        _stock_post(
            key="bad-envelope",
            name="Bad envelope",
            kind="envelope",
            sheet_size=str(sheet.pk),
        ),
    )
    assert response.status_code == 200
    assert not PaperStock.objects.filter(key="bad-envelope").exists()
    assert (
        "Envelope stocks should not have a press sheet size."
        in response.content.decode()
    )

    synced_stock = PaperStock.objects.get(key="13x19-80-blazer-text")
    synced_stock.fiery_pcmid = "123691"
    synced_stock.fiery_catalog_name = "13x19_118gsm_Text_080#_Satin"
    synced_stock.save(update_fields=["fiery_pcmid", "fiery_catalog_name"])
    unmatched = PaperStock.objects.get(key="13x19-60-omnilux")
    unmatched.fiery_synced_at = timezone.now()
    unmatched.save(update_fields=["fiery_synced_at"])

    response = client.get(
        reverse("admin:estimates_paperstock_change", args=[synced_stock.pk])
    )
    assert response.status_code == 200
    html = response.content.decode()
    assert "press-sync-synced" in html
    assert "pcmid" not in html.lower() or "Synced" in html
    assert "13x19_118gsm_Text_080#_Satin" in html

    response = client.get(
        reverse("admin:estimates_paperstock_change", args=[unmatched.pk])
    )
    assert response.status_code == 200
    assert "press-sync-no-catalog-match" in response.content.decode()

    response = client.get(
        reverse("admin:estimates_paperstock_changelist") + "?sync=synced"
    )
    assert response.status_code == 200
    body = response.content.decode()
    assert "13x19-80-blazer-text" in body
    assert "13x19-60-omnilux" not in body
