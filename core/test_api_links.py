import pytest
from django.test import override_settings
from django.urls import reverse

from core.models import ShortLink
from core.zipline import ZiplineError

pytestmark = pytest.mark.django_db

TOKEN = "test-printops-token"
AUTH = {"HTTP_AUTHORIZATION": f"Bearer {TOKEN}"}


@pytest.fixture
def zipline(monkeypatch):
    calls = []

    def fake_create(destination, vanity=""):
        calls.append((destination, vanity))
        return {
            "id": "zl-1",
            "code": "abc",
            "vanity": vanity,
            "url": "https://ember.bhm.li/abc",
            "views": 0,
        }

    monkeypatch.setattr("core.api.configured", lambda: True)
    monkeypatch.setattr("core.api.create_short_link", fake_create)
    return calls


@override_settings(PRINTOPS_API_TOKEN=TOKEN)
def test_create_link_saves_it_and_shows_on_links_page(
    client, django_user_model, zipline
):
    response = client.post(
        "/api/links/",
        {"destination": "https://example.org/flyer", "note": "Easter flyer"},
        content_type="application/json",
        **AUTH,
    )

    assert response.status_code == 201
    data = response.json()
    assert data["short_url"] == "https://ember.bhm.li/abc"
    assert zipline == [("https://example.org/flyer", "")]
    link = ShortLink.objects.get(zipline_id="zl-1")
    assert link.note == "Easter flyer"
    assert link.created_by is None

    user = django_user_model.objects.create_user(
        username="staff", password="pw-test-123"
    )
    client.force_login(user)
    page = client.get(reverse("short_links")).content.decode()
    assert "https://ember.bhm.li/abc" in page
    assert "Easter flyer" in page


@override_settings(PRINTOPS_API_TOKEN=TOKEN)
def test_create_link_requires_the_printops_token(client, zipline):
    response = client.post(
        "/api/links/",
        {"destination": "https://example.org"},
        content_type="application/json",
    )

    assert response.status_code == 401
    assert zipline == []


@override_settings(PRINTOPS_API_TOKEN=TOKEN)
def test_create_link_rejects_a_bad_url(client, zipline):
    response = client.post(
        "/api/links/",
        {"destination": "not a url"},
        content_type="application/json",
        **AUTH,
    )

    assert response.status_code == 400
    assert zipline == []


@override_settings(PRINTOPS_API_TOKEN=TOKEN)
def test_create_link_reports_zipline_failure(client, monkeypatch):
    monkeypatch.setattr("core.api.configured", lambda: True)

    def boom(destination, vanity=""):
        raise ZiplineError("Could not reach Zipline.")

    monkeypatch.setattr("core.api.create_short_link", boom)

    response = client.post(
        "/api/links/",
        {"destination": "https://example.org"},
        content_type="application/json",
        **AUTH,
    )

    assert response.status_code == 502
    assert not ShortLink.objects.exists()


@override_settings(PRINTOPS_API_TOKEN=TOKEN)
def test_create_link_when_zipline_not_configured(client, monkeypatch):
    monkeypatch.setattr("core.api.configured", lambda: False)

    response = client.post(
        "/api/links/",
        {"destination": "https://example.org"},
        content_type="application/json",
        **AUTH,
    )

    assert response.status_code == 503
