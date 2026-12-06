import pytest
from django.urls import reverse

from core.models import ShortLink

pytestmark = pytest.mark.django_db


@pytest.fixture
def signed_in(client, django_user_model):
    user = django_user_model.objects.create_user(
        username="staff", password="pw-test-123"
    )
    client.force_login(user)
    return client


def test_storage_host_is_shown_as_the_public_short_link(
    signed_in, monkeypatch, settings
):
    settings.ZIPLINE_URL = "https://bhm.li"
    monkeypatch.setattr("core.zipline.configured", lambda: False)
    ShortLink.objects.create(
        zipline_id="card1",
        code="card",
        destination="https://example.org/flyer",
        short_url="https://b2-storage.bhm.li/card",
    )

    body = signed_in.get(reverse("short_links")).content.decode()

    assert "https://bhm.li/card" in body
    assert "b2-storage.bhm.li" not in body
    assert "data=https%3A//bhm.li/card" in body


def test_saved_links_show_qr_preview_and_large_modal(signed_in, monkeypatch):
    monkeypatch.setattr("core.zipline.configured", lambda: False)
    ShortLink.objects.create(
        zipline_id="abc123",
        code="abc",
        destination="https://example.org/flyer",
        short_url="https://ember.bhm.li/abc",
    )

    response = signed_in.get(reverse("short_links"))
    body = response.content.decode()

    assert response.status_code == 200
    # Thumbnail preview in the row, sized small, opens the modal on click.
    assert 'aria-label="Open QR code for https://ember.bhm.li/abc"' in body
    assert "size=96" in body
    assert 'loading="lazy"' in body
    # Modal renders the large code and a PNG download.
    assert "size=800&format=png" in body
    assert 'role="dialog"' in body
    # The old text link is gone.
    assert ">QR code</a>" not in body
