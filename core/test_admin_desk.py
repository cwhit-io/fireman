import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import Client
from django.urls import reverse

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
    assert html.index(">Templates<") < html.index(">Printers<")
    assert html.index("Shop") < html.index("Setup") < html.index("Records")
    assert html.index(">People<") < html.index(">Users<")
    assert html.index(">Users<") < html.index(">Groups<")
    assert ">Access<" not in html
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
