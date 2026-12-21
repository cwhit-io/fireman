from unittest.mock import MagicMock, patch

import pytest
import requests
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from core.context_processors import toner_levels

from . import toner
from .fiery_api import FieryApiError, FieryClient
from .test_fiery_api import _mock_response

SAMPLE_CONSUMABLES = {
    "colorants": [
        {"name": "Cyan", "i18n": "Cyan", "color": "#00ADE9", "level": 12},
        {"name": "Magenta", "i18n": "Magenta", "color": "#E3008E", "level": 68},
        {"name": "Yellow", "i18n": "Yellow", "color": "#FFE100", "level": 71},
        {"name": "Black", "i18n": "Black", "color": "#212123", "level": 4},
    ],
    "trays": [{"name": "Tray1", "level": 100}],
}


@pytest.fixture(autouse=True)
def clear_toner_cache():
    cache.delete(toner.CACHE_KEY)
    yield
    cache.delete(toner.CACHE_KEY)


@pytest.fixture
def fiery_settings(settings):
    settings.FIERY_IP = "10.10.96.103"
    settings.FIERY_API_USER = "admin"
    settings.FIERY_API_PASS = "test-pass"
    settings.FIERY_API_KEY = "test-key"
    return settings


def _fake_fiery_client(*, payload=None, error=None):
    client = MagicMock()
    client.__enter__.return_value = client
    client.__exit__.return_value = None
    if error is not None:
        client.list_consumables.side_effect = error
    else:
        client.list_consumables.return_value = payload
    return client


def test_parse_v1_consumables_payload():
    levels = toner.parse_consumables(SAMPLE_CONSUMABLES)

    assert [(entry["name"], entry["short"], entry["level"]) for entry in levels] == [
        ("Cyan", "C", 12),
        ("Magenta", "M", 68),
        ("Yellow", "Y", 71),
        ("Black", "K", 4),
    ]
    assert levels[0]["color"] == "#00ADE9"
    assert levels[3]["color"] == "var(--color-base-content)"


@pytest.mark.parametrize(
    "payload",
    [
        {"kind": "FieryCutSheetConsumables", "item": SAMPLE_CONSUMABLES},
        {"data": {"kind": "FieryCutSheetConsumables", "item": SAMPLE_CONSUMABLES}},
        {"data": {"colorants": SAMPLE_CONSUMABLES["colorants"]}},
        {"data": {"items": SAMPLE_CONSUMABLES["colorants"]}},
        SAMPLE_CONSUMABLES["colorants"],
    ],
)
def test_parse_consumables_v5_and_wrapped_shapes(payload):
    levels = toner.parse_consumables(payload)

    assert [entry["level"] for entry in levels] == [12, 68, 71, 4]


def test_parse_handles_aliases_strings_and_skips_bad_entries():
    payload = {
        "colorants": [
            {"name": "black toner", "level": "4%"},
            {"name": "Magenta", "level": 68.4},
            {"i18n": "Yellow Ink", "level": "71"},
            {"name": "Cyan", "level": -1},
            {"name": "Cyan", "level": "n/a"},
            {"name": "Cyan", "level": 101},
            {"name": "Waste Toner", "level": 50},
            {"name": "Cyan", "level": 12},
            {"name": "Cyan", "level": 99},
        ]
    }

    levels = toner.parse_consumables(payload)

    assert [entry["level"] for entry in levels] == [12, 68, 71, 4]


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {},
        [],
        {"colorants": []},
        {"colorants": "nope"},
        {"colorants": [{"name": "Waste Toner", "level": 100}]},
        {"colorants": [{"name": "Cyan", "level": "n/a"}]},
        {"colorants": [{"name": "Cyan", "level": 101}]},
        {"colorants": [{"name": "Cyan"}]},
        {"data": {"item": {"trays": [{"name": "Tray1", "level": 100}]}}},
    ],
)
def test_unreadable_payloads_return_empty(payload):
    assert toner.parse_consumables(payload) == []


def test_get_sidebar_toners_fetches_once_and_caches(fiery_settings):
    fake = _fake_fiery_client(payload=SAMPLE_CONSUMABLES)
    with (
        patch.object(toner.FieryClient, "from_settings", return_value=fake) as factory,
        patch.object(toner.cache, "set", wraps=toner.cache.set) as save,
    ):
        first = toner.get_sidebar_toners()
        second = toner.get_sidebar_toners()

    assert first == second
    assert [entry["level"] for entry in first] == [12, 68, 71, 4]
    factory.assert_called_once_with(
        timeout=toner.FETCH_TIMEOUT, allow_v4_login_fallback=False
    )
    assert toner.FETCH_TIMEOUT <= 2.0
    fake.list_consumables.assert_called_once_with()
    assert save.call_count == 1
    assert save.call_args.args[0] == toner.CACHE_KEY
    assert save.call_args.args[2] == toner.CACHE_TTL == 60


def test_failure_returns_empty_and_is_cached(fiery_settings):
    fake = _fake_fiery_client(error=FieryApiError("Fiery offline"))
    with patch.object(toner.FieryClient, "from_settings", return_value=fake) as factory:
        assert toner.get_sidebar_toners() == []
        assert toner.get_sidebar_toners() == []

    factory.assert_called_once()
    fake.list_consumables.assert_called_once_with()


def test_unconfigured_fiery_skips_network(settings):
    settings.FIERY_API_PASS = ""
    settings.FIERY_API_KEY = ""
    with patch.object(toner.FieryClient, "from_settings") as factory:
        assert toner.get_sidebar_toners() == []
    factory.assert_not_called()


def test_list_consumables_forwards_timeout():
    session = MagicMock(spec=requests.Session)
    session.cookies = requests.cookies.RequestsCookieJar()
    session.request.return_value = _mock_response(200, SAMPLE_CONSUMABLES)
    client = FieryClient("10.10.96.103", session=session)

    result = client.list_consumables(timeout=2.0)

    assert result == SAMPLE_CONSUMABLES
    assert session.request.call_args.kwargs["timeout"] == 2.0


def test_sidebar_renders_toner_meters_when_data_present(client: Client, fiery_settings):
    fake = _fake_fiery_client(payload=SAMPLE_CONSUMABLES)
    with patch.object(toner.FieryClient, "from_settings", return_value=fake):
        response = client.get(reverse("homepage"))

    assert response.status_code == 200
    html = response.content.decode()
    assert 'aria-label="Press toner levels"' in html
    for name, short, level in (
        ("Cyan", "C", 12),
        ("Magenta", "M", 68),
        ("Yellow", "Y", 71),
        ("Black", "K", 4),
    ):
        assert f'aria-label="{name} toner level"' in html
        assert f'aria-valuenow="{level}"' in html
        assert f'aria-valuetext="{level} percent"' in html
        assert f'title="{name} toner: {level}%"' in html
        assert f">{short}</span>" in html
    assert 'style="width: 12%; background-color: #00ADE9;"' in html
    assert "test-pass" not in html
    assert "test-key" not in html


def test_sidebar_omits_toner_meters_when_unavailable(client: Client, settings):
    settings.FIERY_API_PASS = ""
    settings.FIERY_API_KEY = ""
    with patch.object(toner.FieryClient, "from_settings") as factory:
        response = client.get(reverse("homepage"))

    assert response.status_code == 200
    html = response.content.decode()
    assert 'aria-label="Press toner levels"' not in html
    assert 'role="meter"' not in html
    factory.assert_not_called()


def test_page_still_renders_when_fiery_fails(client: Client, fiery_settings):
    fake = _fake_fiery_client(error=FieryApiError("Fiery offline"))
    with patch.object(toner.FieryClient, "from_settings", return_value=fake):
        response = client.get(reverse("homepage"))

    assert response.status_code == 200
    assert 'aria-label="Press toner levels"' not in response.content.decode()


def test_context_processor_never_raises(rf, monkeypatch):
    def boom():
        raise RuntimeError("boom")

    monkeypatch.setattr("apps.routing.toner.get_sidebar_toners", boom)
    assert toner_levels(rf.get("/")) == {"toner_levels": []}
