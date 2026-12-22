from decimal import Decimal

import pytest
from django.urls import reverse

from apps.estimates.models import PaperStock
from apps.impose.models import Size
from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db


def _login(client, django_user_model, username="printer-admin"):
    staff = django_user_model.objects.create_superuser(
        username, f"{username}@example.com", "pw-test-123"
    )
    client.force_login(staff)
    return staff


def _profile_post(**overrides):
    data = {
        "name": "Admin Printer Profile",
        "active": "on",
        "paper_stock": "",
        "copies": "2",
        "duplex": "duplex_long",
        "color_mode": "bw",
        "finishing": "trim",
        "fiery_preset_id": "preset-42",
        "printer_queue": "fiery_hold",
        "hold": "on",
        "needs_review": "",
        "notes": "printer notes",
        "extra_lpr_options": "",
        "fiery_opt_EFDuplex": "TopTop",
        "fiery_opt_EFColorMode": "Grayscale",
    }
    data.update(overrides)
    return data


def test_printer_profile_admin_add_change_duplicate_and_identity_badge(
    client, django_user_model
):
    _login(client, django_user_model)
    sheet = Size.objects.get(width=Decimal("936.000"), height=Decimal("1368.000"))
    stock = PaperStock.objects.create(
        key="printer-admin-stock",
        name="13×19 Printer Admin Stock",
        sheet_size=sheet,
        price_per_m=Decimal("55.00"),
    )
    stock.fiery_pcmid = "123691"
    stock.fiery_catalog_name = "13x19_118gsm_Text_080#_Satin"
    stock.save(update_fields=["fiery_pcmid", "fiery_catalog_name"])

    response = client.get(reverse("admin:routing_printerprofile_add"))
    assert response.status_code == 200
    html = response.content.decode()
    assert "tpl-admin-layout" in html
    assert "Printer profile" in html
    assert "Print settings" in html
    assert "Fiery options" in html
    assert "fiery_opt_EFDuplex" in html

    response = client.post(
        reverse("admin:routing_printerprofile_add"),
        _profile_post(paper_stock=str(stock.pk)),
    )
    assert response.status_code == 302
    profile = PrinterProfile.objects.get(name="Admin Printer Profile")
    assert profile.paper_stock_id == stock.pk
    assert profile.copies == 2
    assert profile.duplex == PrinterProfile.Duplex.DUPLEX_LONG
    assert profile.color_mode == PrinterProfile.ColorMode.BW
    assert profile.finishing == "trim"
    assert profile.fiery_preset_id == "preset-42"
    assert profile.printer_queue == "fiery_hold"
    assert profile.hold is True
    assert profile.fiery_options["EFDuplex"] == "TopTop"
    assert profile.fiery_options["EFColorMode"] == "Grayscale"

    change_url = reverse("admin:routing_printerprofile_change", args=[profile.pk])
    response = client.get(change_url)
    assert response.status_code == 200
    html = response.content.decode()
    assert "press-sync-synced" in html
    assert "pcmid 123691" in html
    assert "13×19 Printer Admin Stock" in html

    response = client.post(
        change_url,
        _profile_post(
            paper_stock=str(stock.pk),
            name="Admin Printer Profile Edited",
            copies="3",
            duplex="simplex",
            color_mode="color",
        ),
    )
    assert response.status_code == 302
    profile.refresh_from_db()
    assert profile.name == "Admin Printer Profile Edited"
    assert profile.copies == 3
    assert profile.duplex == PrinterProfile.Duplex.SIMPLEX
    assert profile.color_mode == PrinterProfile.ColorMode.COLOR

    response = client.get(
        reverse("admin:routing_printerprofile_duplicate", args=[profile.pk]),
        follow=True,
    )
    assert response.status_code == 200
    assert response.redirect_chain[-1][0].endswith(f"?duplicate={profile.pk}")
    form = response.context["adminform"].form
    assert form.initial["name"] == "Admin Printer Profile Edited (copy)"
    assert form.initial["paper_stock"] == stock.pk
    assert form.initial["copies"] == 3
    assert form.initial["fiery_options"]["EFDuplex"] == "TopTop"

    response = client.post(
        reverse("admin:routing_printerprofile_changelist"),
        {
            "action": "duplicate_printer_profile_selected",
            "_selected_action": [str(profile.pk)],
        },
    )
    assert response.status_code == 302
    assert response.url.endswith(
        reverse("admin:routing_printerprofile_add") + f"?duplicate={profile.pk}"
    )

    # needs_review + nullable paper stock render in the admin list and form.
    profile.needs_review = True
    profile.paper_stock = None
    profile.save(update_fields=["needs_review", "paper_stock"])
    response = client.get(
        reverse("admin:routing_printerprofile_changelist") + "?needs_review__exact=1"
    )
    assert response.status_code == 200
    assert "Admin Printer Profile Edited" in response.content.decode()
    response = client.get(
        reverse("admin:routing_printerprofile_change", args=[profile.pk])
    )
    assert response.status_code == 200
    assert "No paper stock linked" in response.content.decode()
