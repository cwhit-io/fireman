import re
from decimal import Decimal

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import Client
from django.urls import reverse

from apps.impose.models import Product
from apps.jobs.models import PrintJob
from core.admin_site import EmberAdminSite
from core.models import AskEmberConversation

pytestmark = pytest.mark.django_db


def test_admin_site_is_ember():
    assert isinstance(admin.site, EmberAdminSite)


def test_login_page_matches_the_shop(client: Client):
    response = client.get(reverse("admin:login"))
    html = response.content.decode()
    assert response.status_code == 200
    assert "Sign in" in html
    assert "Staff tools for the print shop." in html
    assert "ember-logo.png" in html
    assert "Admin Login" not in html


def test_desk_requires_staff(client: Client, user):
    client.force_login(user)
    response = client.get(reverse("admin:index"))
    assert response.status_code == 302
    assert "/admin/login/" in response.url


def test_desk_lists_the_shop(client: Client):
    staff = get_user_model().objects.create_superuser(
        "desk-admin", "desk-admin@example.com", "pass"
    )
    job = PrintJob.objects.create(name="Advent poster", status=PrintJob.Status.ERROR)
    job.file.save("advent.pdf", ContentFile(b"%PDF-1.4"), save=True)

    client.force_login(staff)
    response = client.get(reverse("admin:index"))
    html = response.content.decode()
    assert response.status_code == 200
    assert "Welcome to Ember Admin" not in html
    assert "📃" not in html
    assert "fa-person-military-pointing" not in html
    # Sidebar: the 5 owner-approved groups, in order.
    nav = html[html.index('<nav aria-label="Admin navigation">') :]
    assert re.findall(r'sb-section">([^<]+)<', nav) == [
        "Catalog",
        "Jobs",
        "Tools",
        "Setup",
        "Admin",
    ]
    catalog_at = nav.index('sb-section">Catalog<')
    jobs_at = nav.index('sb-section">Jobs<')
    tools_at = nav.index('sb-section">Tools<')
    setup_at = nav.index('sb-section">Setup<')
    admin_at = nav.index('sb-section">Admin<')
    assert catalog_at < nav.index('sb-label">Products<') < jobs_at
    assert catalog_at < nav.index('sb-label">Categories<') < jobs_at
    assert catalog_at < nav.index('sb-label">Paper stocks<') < jobs_at
    assert nav.index('sb-label">Products<') < nav.index('sb-label">Categories<')
    assert nav.index('sb-label">Categories<') < nav.index('sb-label">Paper stocks<')
    assert jobs_at < nav.index('sb-label">Print jobs<') < tools_at
    assert jobs_at < nav.index('sb-label">Mail merge<') < tools_at
    assert jobs_at < nav.index('sb-label">Print log<') < tools_at
    assert tools_at < nav.index('sb-label">Estimates<') < setup_at
    assert tools_at < nav.index('sb-label">Brand<') < setup_at
    assert tools_at < nav.index('sb-label">Short links<') < setup_at
    assert setup_at < nav.index('sb-label">Cutter profiles<') < admin_at
    assert setup_at < nav.index('sb-label">Address block config<') < admin_at
    assert admin_at < nav.index('sb-label">People<')
    assert admin_at < nav.index('sb-label">Cost rates<')
    assert admin_at < nav.index('sb-label">Ask Ember<')
    assert admin_at < nav.index('sb-label">Log entries<')
    assert admin_at < nav.index('sb-label">Groups<')
    # Retired screens and stale dividers are gone.
    assert 'sb-label">Templates<' not in html
    assert 'sb-label">Sizes<' not in html
    assert 'sb-label">Printer Profiles<' not in html
    assert 'sb-section">Shop<' not in html
    assert 'sb-section">Settings<' not in html
    assert 'sb-section">Records<' not in html
    assert 'sb-section">Technical<' not in html
    # Desk shortcuts point at the Option A screens, in order. Scoped to the
    # shortcuts panel: the desk header copy also uses <strong> labels.
    shortcuts = html[html.index("desk-shortcuts") : html.index("desk-history")]
    assert shortcuts.index("<strong>Print jobs</strong>") < shortcuts.index(
        "<strong>Products</strong>"
    )
    assert shortcuts.index("<strong>Products</strong>") < shortcuts.index(
        "<strong>Paper stocks</strong>"
    )
    assert shortcuts.index("<strong>Paper stocks</strong>") < shortcuts.index(
        "<strong>Categories</strong>"
    )
    assert shortcuts.index("<strong>Categories</strong>") < shortcuts.index(
        "<strong>Cutter profiles</strong>"
    )
    assert "Final cut sizes and their derived options" in html
    assert "Paper, pricing, Fiery identity, print preset" in html
    assert "Uploaded Duplo geometry" in html
    assert "Uploaded Duplo geometry (technical)" not in html
    assert "Pairings: cutter geometry + printer settings" not in html
    assert "Advent poster" in html
    assert "Needs a look" in html
    error_card = html[
        html.index("desk-stat-error") : html.index("desk-stat-error") + 400
    ]
    assert ">1<" in error_card

    changelist = client.get(reverse("admin:jobs_printjob_changelist"))
    assert "ember-status-error" in changelist.content.decode()

    change = client.get(reverse("admin:jobs_printjob_change", args=[job.pk]))
    body = change.content.decode()
    assert change.status_code == 200
    assert "ember-copy" in body
    assert "ember-preview" in body
    assert "document.currentScript" not in body


def _staff(client):
    staff = get_user_model().objects.create_superuser(
        "page-admin", "page-admin@example.com", "pass"
    )
    client.force_login(staff)
    return staff


def test_published_flags_render_on_the_lists(client: Client):
    _staff(client)
    Product.objects.create(
        name="Card",
        final_width=Decimal("260"),
        final_height=Decimal("144"),
        is_published=True,
    )
    Product.objects.create(
        name="Draft card",
        final_width=Decimal("260"),
        final_height=Decimal("145"),
        is_published=False,
    )

    products = client.get(reverse("admin:impose_product_changelist"))
    assert products.status_code == 200
    product_html = products.content.decode()
    assert "ember-flag-on" in product_html
    assert "ember-flag-off" in product_html


def test_every_admin_page_renders(client: Client):
    """Staff can open each list, add form, and an existing record."""
    staff = _staff(client)
    AskEmberConversation.objects.create(user=staff)
    Product.objects.create(
        name="Desk Card",
        final_width=Decimal("270"),
        final_height=Decimal("144"),
        is_published=True,
    )
    job = PrintJob.objects.create(name="Poster.pdf", status=PrintJob.Status.PENDING)
    job.file.save("poster.pdf", ContentFile(b"%PDF-1.4"), save=True)

    failures = []
    seen = set()

    def check(url):
        if url in seen:
            return
        seen.add(url)
        try:
            response = client.get(url, follow=True)
        except Exception as exc:
            failures.append(f"{url} {type(exc).__name__}: {exc}")
            return
        if response.status_code != 200:
            failures.append(f"{url} {response.status_code}")

    index = client.get(reverse("admin:index"))
    assert index.status_code == 200
    request = index.wsgi_request
    for model, model_admin in admin.site._registry.items():
        opts = model._meta
        prefix = f"admin:{opts.app_label}_{opts.model_name}"
        check(reverse(f"{prefix}_changelist"))
        if model_admin.has_add_permission(request):
            check(reverse(f"{prefix}_add"))
        obj = model.objects.first()
        if obj is not None:
            check(reverse(f"{prefix}_change", args=[obj.pk]))

    assert not failures, "\n".join(failures)
