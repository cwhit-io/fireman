import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import Client
from django.urls import reverse

from apps.impose.models import ImpositionTemplate, Size
from apps.jobs.models import PrintJob
from core.admin_site import EmberAdminSite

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
    assert html.index(">Print Jobs<") < html.index(">Templates<")
    assert html.index(">Templates<") < html.index(">Cutter Profiles<")
    assert html.index(">Cutter Profiles<") < html.index(">Printer Profiles<")
    assert html.index("Shop") < html.index("Setup") < html.index("Records")
    assert html.index(">People<") < html.index(">Users<")
    assert html.index(">Users<") < html.index(">Groups<")
    assert ">Access<" not in html
    assert "Templates pair a cutter profile (geometry)" in html
    assert "Pairings: cutter geometry + printer settings" in html
    assert "Sheet/cut geometry, barcode, Duplo layout" in html
    assert "Paper identity, local pricing, Fiery pcmid" in html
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
    Size.objects.create(name="Card", width=260, height=144, is_published=True)
    Size.objects.create(name="Draft card", width=260, height=145, is_published=False)
    ImpositionTemplate.objects.create(name="Poster", is_published=True)
    ImpositionTemplate.objects.create(name="Draft poster", is_published=False)

    sizes = client.get(reverse("admin:impose_size_changelist"))
    assert sizes.status_code == 200
    size_html = sizes.content.decode()
    assert "ember-flag-on" in size_html
    assert "ember-flag-off" in size_html

    templates = client.get(reverse("admin:impose_impositiontemplate_changelist"))
    assert templates.status_code == 200
    template_html = templates.content.decode()
    assert "ember-flag-on" in template_html
    assert "ember-flag-off" in template_html


def test_every_admin_page_renders(client: Client):
    """Staff can open each list, add form, and an existing record."""
    _staff(client)
    Size.objects.create(name="Desk Card", width=270, height=144, is_published=True)
    ImpositionTemplate.objects.create(name="Desk Poster", is_published=False)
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
