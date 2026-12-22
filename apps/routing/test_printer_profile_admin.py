"""PrinterProfile admin is retired: URLs redirect to the Paper Stocks screen.

Print settings now live on each PaperStock's own print preset (edited in
apps/estimates admin); the PrinterProfile model remains for the runtime
cutover/retirement lane.
"""

import pytest
from django.contrib import admin
from django.urls import reverse

from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db


def _login(client, django_user_model, username="printer-admin"):
    staff = django_user_model.objects.create_superuser(
        username, f"{username}@example.com", "pw-test-123"
    )
    client.force_login(staff)
    return staff


def test_printer_profile_is_unregistered_from_the_admin():
    assert PrinterProfile not in admin.site._registry


def test_printer_profile_admin_urls_redirect_to_paper_stocks(client, django_user_model):
    _login(client, django_user_model)
    stock_list = reverse("admin:estimates_paperstock_changelist")
    stock_add = reverse("admin:estimates_paperstock_add")
    cases = [
        (reverse("admin:routing_printerprofile_changelist"), stock_list),
        (reverse("admin:routing_printerprofile_add"), stock_add),
        (reverse("admin:routing_printerprofile_change", args=[12]), stock_list),
        ("/admin/routing/printerprofile/12/delete/", stock_list),
        ("/admin/routing/printerprofile/12/history/", stock_list),
        ("/admin/routing/", stock_list),
    ]
    for url, expected in cases:
        response = client.get(url)
        assert response.status_code == 302, url
        assert response.url == expected, url
        assert client.get(response.url).status_code == 200, url


def test_printer_profile_url_names_still_reverse_for_legacy_callers():
    # apps/routing/views.py and config/urls.py still reference these names.
    assert reverse("admin:routing_printerprofile_changelist") == (
        "/admin/routing/printerprofile/"
    )
    assert reverse("admin:routing_printerprofile_add") == (
        "/admin/routing/printerprofile/add/"
    )
    assert reverse("admin:routing_printerprofile_change", args=[5]) == (
        "/admin/routing/printerprofile/5/change/"
    )


def test_paper_stock_admin_carries_the_print_preset_fields(client, django_user_model):
    """The preset fields former PrinterProfile admins edited live here now."""
    _login(client, django_user_model)
    response = client.get(reverse("admin:estimates_paperstock_add"))
    assert response.status_code == 200
    html = response.content.decode()
    assert "Print preset" in html
    for field in (
        "duplex",
        "color_mode",
        "finishing",
        "fiery_preset_id",
        "printer_queue",
        "hold",
        "fiery_options",
        "extra_lpr_options",
    ):
        assert f'name="{field}"' in html, field
