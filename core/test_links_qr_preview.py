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
