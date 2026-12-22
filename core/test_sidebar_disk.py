from types import SimpleNamespace

import pytest
from django.test import Client
from django.urls import reverse

from . import context_processors


def _usage(total=100 * 1024**3, used=25 * 1024**3, free=75 * 1024**3):
    return SimpleNamespace(total=total, used=used, free=free)


@pytest.fixture(autouse=True)
def clear_disk_cache(monkeypatch):
    monkeypatch.setattr(context_processors, "_disk_cache", (0.0, {}))
    yield
    monkeypatch.setattr(context_processors, "_disk_cache", (0.0, {}))


def test_disk_usage_context_processor_uses_media_mount_point(settings, monkeypatch):
    settings.MEDIA_ROOT = "/tmp/media-root"
    settings.MEDIA_MOUNT_POINT = "/mnt/media-disk"
    paths = []

    def fake_disk_usage(path):
        paths.append(path)
        return _usage()

    monkeypatch.setattr(context_processors.shutil, "disk_usage", fake_disk_usage)

    data = context_processors.disk_usage(None)

    assert paths == ["/mnt/media-disk"]
    assert data["disk_total"] == 100 * 1024**3
    assert data["disk_used"] == 25 * 1024**3
    assert data["disk_pct"] == 25.0
    assert data["disk_used_human"] == "25.0\u00a0GB"
    assert data["disk_total_human"] == "100.0\u00a0GB"


def test_disk_usage_context_processor_returns_empty_on_error(monkeypatch):
    def fail(path):
        raise OSError("no media disk")

    monkeypatch.setattr(context_processors.shutil, "disk_usage", fail)

    assert context_processors.disk_usage(None) == {}


def test_sidebar_renders_disk_meter_with_icon_and_details(client: Client, monkeypatch):
    monkeypatch.setattr(context_processors.shutil, "disk_usage", lambda path: _usage())

    response = client.get(reverse("homepage"))

    assert response.status_code == 200
    html = response.content.decode()
    assert 'aria-label="Storage usage"' in html
    assert 'aria-label="Disk storage used"' in html
    assert 'aria-valuemin="0"' in html
    assert 'aria-valuemax="100"' in html
    assert 'aria-valuenow="25"' in html
    assert 'aria-valuetext="25 percent, 25.0\u00a0GB of 100.0\u00a0GB used"' in html
    assert 'title="Disk storage: 25.0\u00a0GB of 100.0\u00a0GB used (25%)"' in html
    assert 'style="width: 25.0%; background-color: var(--color-primary);"' in html
    storage_section = html[
        html.index('aria-label="Storage usage"') : html.index(
            'aria-label="Switch to dark theme"'
        )
    ]
    assert "<svg" in storage_section
    assert "<path" in storage_section


def test_sidebar_omits_disk_meter_when_unavailable(client: Client, monkeypatch):
    def fail(path):
        raise OSError("no media disk")

    monkeypatch.setattr(context_processors.shutil, "disk_usage", fail)

    response = client.get(reverse("homepage"))

    assert response.status_code == 200
    html = response.content.decode()
    assert 'aria-label="Storage usage"' not in html
    assert 'aria-label="Disk storage used"' not in html
