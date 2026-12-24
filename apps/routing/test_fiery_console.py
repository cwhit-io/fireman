"""Unit tests for the experimental Fiery Console views, helpers, and actions.

All Fiery HTTP calls are strictly mocked — no network requests are made.
"""

from __future__ import annotations

from unittest import mock

import pytest
import requests
from django.core.cache import cache
from django.urls import reverse

from apps.routing import fiery_console as fc
from apps.routing.fiery_api import FieryApiError, FieryClient
from apps.routing.fiery_readback import LoadedTray


def _mock_response(status_code: int = 200, json_body=None) -> mock.MagicMock:
    resp = mock.MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.headers = {}
    if json_body is not None:
        resp.json.return_value = json_body
        resp.content = b"{}"
    else:
        resp.json.side_effect = ValueError("No JSON")
        resp.content = b""
    return resp


class TestSetJobQueue:
    @pytest.mark.parametrize(
        ("action_in", "expected_suffix"),
        [
            ("print", "print"),
            ("reprint", "print"),
            ("restart", "print"),
            ("direct", "print"),
            ("hold", "hold"),
            ("rip", "rip"),
            ("process", "rip"),
            ("print_and_hold", "print_and_hold"),
            ("proof", "print_and_hold"),
            ("cancel", "cancel"),
        ],
    )
    def test_maps_actions_to_verified_v5_endpoints(self, action_in, expected_suffix):
        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()
        session.request.return_value = _mock_response(
            200,
            {"data": {"item": {"id": "A00244361.6B296E32.1272", "method": True}}},
        )
        client = FieryClient("10.10.96.103", session=session)

        client.set_job_queue("A00244361.6B296E32.1272", action_in)

        method, url = session.request.call_args.args[:2]
        assert method == "PUT"
        assert (
            url
            == f"https://10.10.96.103/live/api/v5/jobs/A00244361.6B296E32.1272/{expected_suffix}"
        )

    def test_raises_when_fiery_returns_method_false(self):
        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()
        session.request.return_value = _mock_response(
            200,
            {"data": {"item": {"id": "A00244361.6B296E32.1272", "method": False}}},
        )
        client = FieryClient("10.10.96.103", session=session)

        with pytest.raises(FieryApiError, match="rejected 'print'"):
            client.set_job_queue("A00244361.6B296E32.1272", "print")

    def test_raises_on_http_400(self):
        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()
        session.request.return_value = _mock_response(
            400, {"error": {"code": 400, "message": "Bad Request"}}
        )
        client = FieryClient("10.10.96.103", session=session)

        with pytest.raises(FieryApiError, match="HTTP 400"):
            client.set_job_queue("A00244361.6B296E32.1272", "print")


class TestNormalizeJobRow:
    @pytest.mark.parametrize(
        ("row", "expected_state", "expected_active"),
        [
            (
                {"status": "printing", "state": "printing", "pqm queue": "print"},
                "printing",
                True,
            ),
            (
                {"status": "done ripping", "is printing?": "yes", "pqm queue": "hold"},
                "printing",
                True,
            ),
            (
                {"status": "waiting to print", "pqm queue": "print"},
                "waiting",
                True,
            ),
            (
                {"status": "ripping", "pqm queue": "hold"},
                "ripping",
                True,
            ),
            (
                {
                    "status": "done printing",
                    "state": "completed",
                    "pqm queue": "printed",
                },
                "printed",
                False,
            ),
            (
                {
                    "status": "done printing",
                    "state": "canceled",
                    "pqm queue": "printed",
                },
                "canceled",
                False,
            ),
            (
                {"status": "done printing", "state": "errored", "pqm queue": "printed"},
                "errored",
                False,
            ),
            (
                {
                    "status": "freeform master",
                    "state": "master",
                    "pqm queue": "freeform master",
                },
                "master",
                False,
            ),
            (
                {"status": "done ripping", "state": "processed", "pqm queue": "hold"},
                "processed",
                False,
            ),
            (
                {
                    "status": "done spooling",
                    "state": "done spooling",
                    "pqm queue": "hold",
                },
                "spooled",
                False,
            ),
        ],
    )
    def test_state_classification(self, row, expected_state, expected_active):
        norm = fc._normalize_job_row({"id": "J1", "title": "Test.pdf", **row})
        assert norm["simplified_state"] == expected_state
        assert norm["is_active"] is expected_active

    def test_formats_duplex_and_copies_fallback(self):
        norm = fc._normalize_job_row(
            {
                "id": "J2",
                "title": "Flyer.pdf",
                "status": "done spooling",
                "NumCopies": "25",
                "EFDuplex": "TopTop",
                "EFPCMID": "82442",
            }
        )
        assert norm["copies"] == "25"
        assert norm["duplex"] == "2-sided (long)"
        assert norm["duplex_key"] == "duplex_long"
        assert norm["pcmid"] == "82442"


class TestCheckJobPaper:
    def _trays(self):
        return [
            LoadedTray(
                name="Tray1",
                label="Tray 1",
                level=100,
                pcmid="",
                dimensions=(684.0, 936.0),
                media_type="CoatedMatteOffset",
                media_weight="136_176",
                media_color="White",
                page_size="custom",
            ),
            LoadedTray(
                name="Tray2",
                label="Tray 2",
                level=100,
                pcmid="55386",
                dimensions=(612.0, 792.0),
                media_type="Plain",
                media_weight="81_91",
                media_color="White",
                page_size="Letter",
            ),
            LoadedTray(
                name="Tray4",
                label="Tray 4",
                level=56,
                pcmid="82442",
                dimensions=(936.0, 1368.0),
                media_type="CoatedMatteOffset",
                media_weight="257_300",
                media_color="Any",
                page_size="13x19",
            ),
            LoadedTray(
                name="Tray5",
                label="Tray 5",
                level=23,
                pcmid="11",
                dimensions=(936.0, 1368.0),
                media_type="CoatedMatteOffset",
                media_weight="136_176",
                media_color="Any",
                page_size="13x19",
            ),
        ]

    def test_matches_by_pcmid(self):
        assert fc._check_job_paper({"EFPCMID": "11"}, self._trays()) == "T5"

    def test_disambiguates_weight_without_pcmid(self):
        row = {
            "PageSize": "13x19",
            "EFMediaType": "CoatedMatteOffset",
            "EFMediaWeight": "136_176",
        }
        assert fc._check_job_paper(row, self._trays()) == "T5"

    def test_matches_custom_mm_dimensions_to_tray(self):
        # 241.3mm x 330.2mm == 9.5in x 13in == 684pt x 936pt (Tray 1)
        row = {
            "media size": "Custom PageSize (241.3x330.2 mm)",
            "media type": "Any",
        }
        assert fc._check_job_paper(row, self._trays()) == "T1"

    def test_unloaded_custom_size_reports_missing(self):
        row = {
            "media size": "Custom PageSize (288.925x219.075 mm)",
            "media type": "Any",
        }
        assert fc._check_job_paper(row, self._trays()) == "missing"


@pytest.mark.django_db
class TestConsoleViews:
    @pytest.fixture(autouse=True)
    def _clear_cache(self):
        cache.clear()
        yield
        cache.clear()

    @pytest.fixture
    def staff_client(self, client, django_user_model):
        user = django_user_model.objects.create_user(
            username="staff_console_test",
            password="test-password-123",
            is_staff=True,
        )
        client.force_login(user)
        return client

    def test_reprint_action_calls_print_and_invalidates_cache(self, staff_client):
        cache.set(
            fc.CONSOLE_JOBS_CACHE_KEY, {"rows": [{"id": "old"}], "available": True}, 60
        )
        cache.set(fc.CONSOLE_DEVICES_CACHE_KEY, {"items": [], "ok": True}, 60)
        fake_client = mock.MagicMock()

        with mock.patch.object(fc, "get_pooled_fiery_client", return_value=fake_client):
            resp = staff_client.post(
                reverse("routing:fiery_job_action", args=["A00244361.6B296E32.1272"]),
                {"action": "reprint"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )

        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert "Reprint" in body["message"]
        fake_client.set_job_queue.assert_called_once_with(
            "A00244361.6B296E32.1272", "print"
        )
        assert cache.get(fc.CONSOLE_JOBS_CACHE_KEY) is None
        assert cache.get(fc.CONSOLE_DEVICES_CACHE_KEY) is None

    def test_legacy_restart_action_alias_maps_to_print(self, staff_client):
        fake_client = mock.MagicMock()
        with mock.patch.object(fc, "get_pooled_fiery_client", return_value=fake_client):
            resp = staff_client.post(
                reverse("routing:fiery_job_action", args=["A00244361.6B296E32.1272"]),
                {"action": "restart"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        assert resp.status_code == 200
        fake_client.set_job_queue.assert_called_once_with(
            "A00244361.6B296E32.1272", "print"
        )

    def test_action_surfaces_fiery_error_detail(self, staff_client):
        fake_client = mock.MagicMock()
        fake_client.set_job_queue.side_effect = FieryApiError(
            "Fiery rejected 'print' for job A00244361.6B296E32.1272."
        )
        with mock.patch.object(fc, "get_pooled_fiery_client", return_value=fake_client):
            resp = staff_client.post(
                reverse("routing:fiery_job_action", args=["A00244361.6B296E32.1272"]),
                {"action": "print"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        assert resp.status_code == 400
        body = resp.json()
        assert body["ok"] is False
        assert "rejected 'print'" in body["error"]

    def test_press_status_card_preserves_htmx_polling_when_fiery_unavailable(
        self, staff_client
    ):
        with (
            mock.patch.object(fc, "fiery_api_configured", return_value=True),
            mock.patch.object(fc, "get_fiery_trays_cached", return_value=([], False)),
            mock.patch.object(fc, "_fetch_console_jobs", return_value=([], False)),
            mock.patch.object(fc, "_fetch_devices_cached", return_value=([], False)),
            mock.patch.object(fc, "get_toner_levels", return_value=[]),
        ):
            resp = staff_client.get(reverse("routing:fiery_console_status"))

        assert resp.status_code == 200
        html = resp.content.decode()
        assert 'id="press-status"' in html
        assert "hx-get=" in html
        assert "Fiery unreachable" in html

    def test_press_status_fragment_renders_state_queue_and_toner_meters(
        self, staff_client
    ):
        """The polled fragment carries the status info + sidebar-format meters."""
        toners = [
            {
                "key": "cyan",
                "name": "Cyan",
                "short": "C",
                "level": 42,
                "color": "#00ADE9",
            },
            {
                "key": "magenta",
                "name": "Magenta",
                "short": "M",
                "level": 68,
                "color": "#E3008E",
            },
            {
                "key": "yellow",
                "name": "Yellow",
                "short": "Y",
                "level": 71,
                "color": "#FFE100",
            },
            {
                "key": "black",
                "name": "Black",
                "short": "K",
                "level": 4,
                "color": "#212123",
            },
        ]
        rows = [
            {
                "id": "A00244361.1.9",
                "title": "Active Job.pdf",
                "status": "printing",
                "state": "printing",
                "pqm queue": "print",
                "creation time": "1797973766",
                "is printing?": "yes",
            },
        ]
        with (
            mock.patch.object(fc, "fiery_api_configured", return_value=True),
            mock.patch.object(fc, "get_fiery_trays_cached", return_value=([], False)),
            mock.patch.object(fc, "_fetch_console_jobs", return_value=(rows, True)),
            mock.patch.object(fc, "_fetch_devices_cached", return_value=([], True)),
            mock.patch.object(fc, "get_toner_levels", return_value=toners),
        ):
            resp = staff_client.get(reverse("routing:fiery_console_status"))

        assert resp.status_code == 200
        html = resp.content.decode()
        assert 'id="press-status"' in html
        # Printer state + queue from the old status strip now live in the card.
        assert "Printing" in html
        assert "Queue" in html
        assert "Active Job.pdf" in html
        # Toner meters in the sidebar format: letter + role="meter" bar + percent.
        assert html.count('role="meter"') == 4
        assert 'aria-label="Cyan toner level"' in html
        assert 'aria-valuenow="42"' in html
        assert ">C</span>" in html
        assert "42%" in html
        # Low toner highlighted + warning line.
        assert "Low K" in html

    def test_console_page_renders_reprint_and_print_buttons(self, staff_client):
        sample_rows = [
            {
                "id": "A00244361.1.1",
                "title": "Printed Job.pdf",
                "status": "done printing",
                "state": "completed",
                "pqm queue": "printed",
                "creation time": "1797973764",
                "num copies": "2",
                "num pages": "1",
                "PageSize": "Letter",
                "EFMediaType": "Any",
            },
            {
                "id": "A00244361.1.2",
                "title": "Held Job.pdf",
                "status": "done spooling",
                "state": "done spooling",
                "pqm queue": "hold",
                "creation time": "1797973765",
                "num copies": "1",
                "num pages": "4",
                "PageSize": "Letter",
                "EFMediaType": "Any",
            },
        ]
        with (
            mock.patch.object(fc, "fiery_api_configured", return_value=True),
            mock.patch.object(fc, "get_fiery_trays_cached", return_value=([], False)),
            mock.patch.object(
                fc, "_fetch_console_jobs", return_value=(sample_rows, True)
            ),
            mock.patch.object(fc, "_fetch_devices_cached", return_value=([], True)),
            mock.patch.object(fc, "get_toner_levels", return_value=[]),
        ):
            resp = staff_client.get(reverse("routing:fiery_console_jobs"))

        assert resp.status_code == 200
        html = resp.content.decode()
        assert 'value="reprint"' in html
        assert 'value="print"' in html
        assert 'value="restart"' not in html
        assert 'value="print_and_hold"' in html

    def test_empty_id_active_row_does_not_crash_url_reverse(self, staff_client):
        fake_client = mock.MagicMock()
        fake_client.list_jobs.return_value = [
            {
                "id": "",
                "title": "Transient Spooling Job",
                "status": "spooling",
                "pqm queue": "print",
            },
            {
                "id": "A00244361.1.9",
                "title": "Valid Job.pdf",
                "status": "done spooling",
                "pqm queue": "hold",
            },
        ]
        with (
            mock.patch.object(fc, "fiery_api_configured", return_value=True),
            mock.patch.object(fc, "get_pooled_fiery_client", return_value=fake_client),
            mock.patch.object(fc, "get_fiery_trays_cached", return_value=([], False)),
            mock.patch.object(fc, "_fetch_devices_cached", return_value=([], True)),
            mock.patch.object(fc, "get_toner_levels", return_value=[]),
        ):
            resp = staff_client.get(reverse("routing:fiery_console_jobs"))

        assert resp.status_code == 200
        assert "Valid Job.pdf" in resp.content.decode()


class TestUpdateJobAttributesPcmid:
    def test_pcmid_only_adds_autoselect_inputslot_for_fiery_v5(self):
        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()
        session.request.return_value = _mock_response(
            200,
            {
                "data": {
                    "item": {"id": "A00244361.1.1", "attributes": True, "pcmid": True}
                }
            },
        )
        client = FieryClient("10.10.96.103", session=session)
        client.update_job_attributes("A00244361.1.1", {}, pcmid="82442")

        kwargs = session.request.call_args.kwargs
        assert kwargs["params"] == {"pcmid": "82442"}
        assert kwargs["json"] == {"attributes": {"InputSlot": "AutoSelect"}}

    def test_raises_when_fiery_rejects_pcmid_update(self):
        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()
        session.request.return_value = _mock_response(
            200,
            {
                "data": {
                    "item": {"id": "A00244361.1.1", "attributes": False, "pcmid": False}
                }
            },
        )
        client = FieryClient("10.10.96.103", session=session)

        with pytest.raises(FieryApiError, match="pcmid=82442"):
            client.update_job_attributes("A00244361.1.1", {}, pcmid="82442")


@pytest.mark.django_db
class TestMatchPaperTrayView:
    @pytest.fixture(autouse=True)
    def _clear_cache(self):
        cache.clear()
        yield
        cache.clear()

    @pytest.fixture
    def staff_client(self, client, django_user_model):
        user = django_user_model.objects.create_user(
            username="staff_tray_test",
            password="test-password-123",
            is_staff=True,
        )
        client.force_login(user)
        return client

    def _trays(self):
        return [
            LoadedTray(
                name="Tray2",
                label="Tray 2",
                level=100,
                pcmid="55386",
                dimensions=(612.0, 792.0),
                media_type="Plain",
                media_weight="81_91",
                media_color="White",
                page_size="Letter",
                stock_name="8.5×11 Plain",
            ),
            LoadedTray(
                name="Tray3",
                label="Tray 3",
                level=34,
                pcmid="",
                dimensions=(792.0, 1224.0),
                media_type="CoatedMatteOffset",
                media_weight="136_176",
                media_color="Any",
                page_size="Tabloid",
            ),
            LoadedTray(
                name="Tray4",
                label="Tray 4",
                level=56,
                pcmid="82442",
                dimensions=(936.0, 1368.0),
                media_type="CoatedMatteOffset",
                media_weight="257_300",
                media_color="Any",
                page_size="13x19",
                stock_name="13×19 100# Blazer Digital Satin Cover",
            ),
            LoadedTray(
                name="Tray5",
                label="Tray 5",
                level=0,
                pcmid="11",
                dimensions=(936.0, 1368.0),
                media_type="CoatedMatteOffset",
                media_weight="136_176",
                media_color="Any",
                page_size="13x19",
                stock_name="13×19 100# Blazer Digital Satin Text",
            ),
        ]

    def test_matches_same_size_tray_with_pcmid(self, staff_client):
        cache.set(fc.CONSOLE_JOBS_CACHE_KEY, {"rows": [], "available": True}, 60)
        fake_client = mock.MagicMock()
        fake_client.get_job.return_value = {
            "id": "A00244361.1.1",
            "status": "done spooling",
            "pqm queue": "hold",
            "PageSize": "13x19",
            "EFMediaType": "Plain",
            "EFPCMID": "114569",
        }

        with (
            mock.patch.object(
                fc, "get_fiery_trays_cached", return_value=(self._trays(), True)
            ),
            mock.patch.object(fc, "get_pooled_fiery_client", return_value=fake_client),
        ):
            resp = staff_client.post(
                reverse("routing:fiery_job_match_tray", args=["A00244361.1.1"]),
                {"tray": "Tray4"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )

        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["tray_code"] == "T4"
        fake_client.update_job_attributes.assert_called_once_with(
            "A00244361.1.1",
            {"InputSlot": "AutoSelect"},
            pcmid="82442",
        )
        assert cache.get(fc.CONSOLE_JOBS_CACHE_KEY) is None

    def test_matches_tray_without_pcmid_clears_efpcmid(self, staff_client):
        fake_client = mock.MagicMock()
        fake_client.get_job.return_value = {
            "id": "A00244361.1.2",
            "status": "done spooling",
            "pqm queue": "hold",
            "PageSize": "Tabloid",
            "EFMediaType": "Plain",
            "EFPCMID": "99999",
        }

        with (
            mock.patch.object(
                fc, "get_fiery_trays_cached", return_value=(self._trays(), True)
            ),
            mock.patch.object(fc, "get_pooled_fiery_client", return_value=fake_client),
        ):
            resp = staff_client.post(
                reverse("routing:fiery_job_match_tray", args=["A00244361.1.2"]),
                {"tray": "Tray3"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )

        assert resp.status_code == 200
        fake_client.update_job_attributes.assert_called_once_with(
            "A00244361.1.2",
            {
                "EFPCMID": "",
                "InputSlot": "Tray3",
                "EFMediaType": "CoatedMatteOffset",
                "EFMediaWeight": "136_176",
                "EFMediaColor": "Any",
                "PageSize": "Tabloid",
            },
        )

    def test_rejects_empty_tray(self, staff_client):
        fake_client = mock.MagicMock()
        with (
            mock.patch.object(
                fc, "get_fiery_trays_cached", return_value=(self._trays(), True)
            ),
            mock.patch.object(fc, "get_pooled_fiery_client", return_value=fake_client),
        ):
            resp = staff_client.post(
                reverse("routing:fiery_job_match_tray", args=["A00244361.1.1"]),
                {"tray": "Tray5"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )

        assert resp.status_code == 400
        assert "empty" in resp.json()["error"].lower()
        fake_client.update_job_attributes.assert_not_called()

    def test_rejects_active_printing_job(self, staff_client):
        fake_client = mock.MagicMock()
        fake_client.get_job.return_value = {
            "id": "A00244361.1.1",
            "status": "printing",
            "pqm queue": "print",
            "PageSize": "13x19",
        }
        with (
            mock.patch.object(
                fc, "get_fiery_trays_cached", return_value=(self._trays(), True)
            ),
            mock.patch.object(fc, "get_pooled_fiery_client", return_value=fake_client),
        ):
            resp = staff_client.post(
                reverse("routing:fiery_job_match_tray", args=["A00244361.1.1"]),
                {"tray": "Tray4"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )

        assert resp.status_code == 400
        assert "actively" in resp.json()["error"].lower()
        fake_client.update_job_attributes.assert_not_called()

    def test_blocks_size_mismatch_without_confirmation_and_allows_with_flag(
        self, staff_client
    ):
        fake_client = mock.MagicMock()
        fake_client.get_job.return_value = {
            "id": "A00244361.1.1",
            "status": "done spooling",
            "pqm queue": "hold",
            "PageSize": "13x19",
            "EFMediaType": "Plain",
        }
        with (
            mock.patch.object(
                fc, "get_fiery_trays_cached", return_value=(self._trays(), True)
            ),
            mock.patch.object(fc, "get_pooled_fiery_client", return_value=fake_client),
        ):
            blocked = staff_client.post(
                reverse("routing:fiery_job_match_tray", args=["A00244361.1.1"]),
                {"tray": "Tray2"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
            assert blocked.status_code == 400
            assert blocked.json()["size_mismatch"] is True
            fake_client.update_job_attributes.assert_not_called()

            allowed = staff_client.post(
                reverse("routing:fiery_job_match_tray", args=["A00244361.1.1"]),
                {"tray": "Tray2", "allow_size_mismatch": "1"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
            assert allowed.status_code == 200
            fake_client.update_job_attributes.assert_called_once_with(
                "A00244361.1.1",
                {"InputSlot": "AutoSelect"},
                pcmid="55386",
            )

    def test_console_renders_match_button_and_clickable_tray_badge(self, staff_client):
        sample_rows = [
            {
                "id": "A00244361.1.1",
                "title": "Needs Paper.pdf",
                "status": "done spooling",
                "pqm queue": "hold",
                "PageSize": "13x19",
                "EFMediaType": "Plain",
            },
            {
                "id": "A00244361.1.2",
                "title": "Has Paper.pdf",
                "status": "done spooling",
                "pqm queue": "hold",
                "PageSize": "Letter",
                "EFMediaType": "Plain",
            },
        ]
        with (
            mock.patch.object(fc, "fiery_api_configured", return_value=True),
            mock.patch.object(
                fc, "get_fiery_trays_cached", return_value=(self._trays(), True)
            ),
            mock.patch.object(
                fc, "_fetch_console_jobs", return_value=(sample_rows, True)
            ),
            mock.patch.object(fc, "_fetch_devices_cached", return_value=([], True)),
            mock.patch.object(fc, "get_toner_levels", return_value=[]),
        ):
            resp = staff_client.get(reverse("routing:fiery_console_jobs"))

        assert resp.status_code == 200
        html = resp.content.decode()
        assert "console-trays-data" in html
        assert "⚠️ Match" in html
        assert "openMatchTray(" in html
        assert "/match-tray/" in html

    def test_send_to_printer_redirects_staff_to_console_and_clears_cache(
        self, client, django_user_model, tmp_path, monkeypatch
    ):
        from django.core.files.base import ContentFile

        from apps.jobs.models import PrintJob

        staff = django_user_model.objects.create_user(
            username="staff_resend_test", password="pw", is_staff=True
        )
        regular = django_user_model.objects.create_user(
            username="regular_resend_test", password="pw", is_staff=False
        )
        spec_dict = {
            "geometry": {
                "sheet_width_pt": 612.0,
                "sheet_height_pt": 792.0,
                "cut_width": 612.0,
                "cut_height": 792.0,
            },
            "print": {"source": "paper_stock", "has_target": True, "copies": 1},
            "media": {"pcmid": "55386"},
        }
        job = PrintJob.objects.create(
            owner=regular,
            name="Flyer.pdf",
            status=PrintJob.Status.SENT,
            job_spec=spec_dict,
        )
        job.imposed_file.save("imposed.pdf", ContentFile(b"%PDF-1.4\n%%EOF\n"))

        monkeypatch.setattr(
            "apps.routing.services.send_to_fiery",
            lambda *a, **kw: {"fiery_job_id": "A00244361.NEW.1"},
        )
        monkeypatch.setattr(
            "apps.routing.fiery_readback.fiery_api_configured", lambda: False
        )

        # Staff user -> redirected to Fiery Console and console cache cleared.
        cache.set(fc.CONSOLE_JOBS_CACHE_KEY, {"rows": [], "available": True}, 60)
        client.force_login(staff)
        resp_staff = client.post(reverse("jobs:resend", kwargs={"pk": job.pk}))
        assert resp_staff.status_code == 302
        assert resp_staff["Location"] == reverse("routing:fiery_console")
        assert cache.get(fc.CONSOLE_JOBS_CACHE_KEY) is None

        # Non-staff user -> stays on job detail (console is staff-only).
        client.force_login(regular)
        resp_user = client.post(reverse("jobs:resend", kwargs={"pk": job.pk}))
        assert resp_user.status_code == 302
        assert resp_user["Location"] == reverse("jobs:detail", kwargs={"pk": job.pk})


def _console_sample_rows():
    return [
        {
            "id": "A00244361.1.1",
            "title": "Ember Job.pdf",
            "status": "done spooling",
            "state": "done spooling",
            "pqm queue": "hold",
            "creation time": "1797973764",
            "num copies": "1",
            "num pages": "4",
            "PageSize": "Letter",
            "EFMediaType": "Any",
        },
        {
            "id": "A00244361.1.2",
            "title": "Outside Job.pdf",
            "status": "done spooling",
            "state": "done spooling",
            "pqm queue": "hold",
            "creation time": "1797973765",
            "num copies": "1",
            "num pages": "2",
            "PageSize": "Letter",
            "EFMediaType": "Any",
        },
    ]


@pytest.mark.django_db
class TestConsoleMenuAndTrayDots:
    """Render tests for the more-actions menu, tray dots, and debug panel."""

    @pytest.fixture(autouse=True)
    def _clear_cache(self):
        cache.clear()
        yield
        cache.clear()

    @pytest.fixture
    def staff_client(self, client, django_user_model):
        user = django_user_model.objects.create_user(
            username="staff_menu_test",
            password="test-password-123",
            is_staff=True,
        )
        client.force_login(user)
        return client

    def _get_console(
        self,
        staff_client,
        rows=None,
        trays=None,
        query="",
        route="routing:fiery_console_jobs",
    ):
        with (
            mock.patch.object(fc, "fiery_api_configured", return_value=True),
            mock.patch.object(
                fc, "get_fiery_trays_cached", return_value=(trays or [], bool(trays))
            ),
            mock.patch.object(
                fc, "_fetch_console_jobs", return_value=(rows or [], True)
            ),
            mock.patch.object(fc, "_fetch_devices_cached", return_value=([], True)),
            mock.patch.object(fc, "get_toner_levels", return_value=[]),
        ):
            return staff_client.get(reverse(route) + query)

    def test_menu_popup_uses_object_style_binding(self, staff_client):
        """Regression: string :style wiped x-show's display:none (stale popups)."""
        resp = self._get_console(staff_client, rows=_console_sample_rows())
        assert resp.status_code == 200
        html = resp.content.decode()
        assert (
            ":style=\"{ top: menuPos.top + 'px', right: menuPos.right + 'px' }\""
            in html
        )
        # The old string binding that replaced the whole style attribute is gone.
        assert "'top: ' + menuPos.top" not in html

    def test_edit_attributes_removed_from_more_actions(self, staff_client):
        resp = self._get_console(staff_client, rows=_console_sample_rows())
        assert resp.status_code == 200
        html = resp.content.decode()
        assert "Edit Attributes" not in html
        assert "openEdit" not in html
        assert "editingJob" not in html

    def test_reimpose_shown_only_for_ember_originating_jobs(self, staff_client):
        from apps.jobs.models import PrintJob

        PrintJob.objects.create(
            name="Ember Job.pdf",
            file="jobs/originals/ember-job.pdf",
            fiery_job_id="A00244361.1.1",
            status=PrintJob.Status.SENT,
        )
        resp = self._get_console(staff_client, rows=_console_sample_rows())
        assert resp.status_code == 200
        html = resp.content.decode()
        # One Reimpose form (for the matched Ember job), pointing at its Fiery id.
        assert html.count("♻️ Reimpose") == 1
        assert reverse("routing:fiery_job_reimpose", args=["A00244361.1.1"]) in html
        assert reverse("routing:fiery_job_reimpose", args=["A00244361.1.2"]) not in html

    def test_no_reimpose_when_no_ember_job_matches(self, staff_client):
        resp = self._get_console(staff_client, rows=_console_sample_rows())
        assert resp.status_code == 200
        assert "♻️ Reimpose" not in resp.content.decode()

    def test_tray_dots_render_with_hover_pills(self, staff_client):
        trays = [
            LoadedTray(
                name="Tray1",
                label="Tray 1",
                level=100,
                pcmid="",
                dimensions=(612.0, 792.0),
                media_type="Plain",
                media_weight="81_91",
                media_color="White",
                page_size="Letter",
            ),
            LoadedTray(
                name="Tray4",
                label="Tray 4",
                level=0,
                pcmid="82442",
                dimensions=(936.0, 1368.0),
                media_type="CoatedMatteOffset",
                media_weight="257_300",
                media_color="Any",
                page_size="13x19",
            ),
        ]
        resp = self._get_console(
            staff_client, rows=[], trays=trays, route="routing:fiery_console_status"
        )
        assert resp.status_code == 200
        html = resp.content.decode()
        assert "tray-diagram" in html
        assert html.count('class="tray-dot ') == 2
        assert "tray-dot-loaded" in html
        assert "tray-dot-empty" in html
        assert html.count('class="tray-pill') >= 2
        assert "T1:" in html
        assert "T4:" in html
        # The old full-width badge overlay markup is gone.
        assert "max-w-4xl" not in html
        assert "badge-lg" not in html
        # Trays are also shown directly at a glance in the Paper Trays list.
        assert "Paper Trays" in html
        assert "1/2 loaded" in html
        assert "100%" in html
        assert "Empty" in html

    def test_press_status_shows_lcd_note_and_queue_breakdown(self, staff_client):
        rows = [
            {
                "id": "A00244361.1.10",
                "title": "Bulletin.pdf",
                "status": "printing",
                "state": "printing",
                "pqm queue": "print",
                "creation time": "1797973766",
                "is printing?": "yes",
            },
            {
                "id": "A00244361.1.11",
                "title": "Postcards.pdf",
                "status": "done ripping",
                "state": "processed",
                "pqm queue": "hold",
                "creation time": "1797973765",
            },
            {
                "id": "A00244361.1.12",
                "title": "Brochure.pdf",
                "status": "held",
                "state": "spooled",
                "pqm queue": "hold",
                "creation time": "1797973764",
            },
        ]
        trays = [
            LoadedTray(
                name="Tray3",
                label="Tray 3",
                level=15,
                pcmid="82441",
                dimensions=(864.0, 1296.0),
                media_type="CoatedSatin",
                media_weight="136_176",
                media_color="White",
                page_size="12x18",
                stock_name="12x18 Satin 100lb Text",
            ),
        ]
        devices = [
            {
                "jobs": [{"id": "A00244361.1.10"}],
                "status": {
                    "lcd status": "STR_BUSY",
                    "status message": "Toner 30% or less Black",
                },
            }
        ]
        with (
            mock.patch.object(fc, "fiery_api_configured", return_value=True),
            mock.patch.object(fc, "get_fiery_trays_cached", return_value=(trays, True)),
            mock.patch.object(fc, "_fetch_console_jobs", return_value=(rows, True)),
            mock.patch.object(
                fc, "_fetch_devices_cached", return_value=(devices, True)
            ),
            mock.patch.object(fc, "get_toner_levels", return_value=[]),
        ):
            resp = staff_client.get(reverse("routing:fiery_console_status"))

        assert resp.status_code == 200
        html = resp.content.decode()
        assert "Toner 30% or less Black" in html
        assert "12x18 Satin 100lb Text" in html
        assert "136–176 gsm" in html
        assert "tray-dot-low" in html
        assert "ps-tray-code-low" in html
        assert "15%" in html
        assert "ready" in html
        assert "held" in html
        assert "active" in html

    def test_debug_panel_only_with_query_flag(self, staff_client):
        resp = self._get_console(staff_client, rows=_console_sample_rows())
        assert "load debug" not in resp.content.decode()

        resp = self._get_console(
            staff_client, rows=_console_sample_rows(), query="?debug=1"
        )
        html = resp.content.decode()
        assert "load debug" in html
        assert "total" in html


@pytest.mark.django_db
class TestReimposeView:
    @pytest.fixture(autouse=True)
    def _clear_cache(self):
        cache.clear()
        yield
        cache.clear()

    @pytest.fixture
    def staff_client(self, client, django_user_model):
        user = django_user_model.objects.create_user(
            username="staff_reimpose_test",
            password="test-password-123",
            is_staff=True,
        )
        client.force_login(user)
        return client

    def _make_ember_job(self, **overrides):
        from apps.jobs.models import PrintJob

        fields = {
            "name": "Flyer.pdf",
            "file": "jobs/originals/flyer.pdf",
            "fiery_job_id": "A00244361.9.9",
            "status": PrintJob.Status.SENT,
        }
        fields.update(overrides)
        return PrintJob.objects.create(**fields)

    def test_reimpose_queues_processing_pipeline(self, staff_client):
        from apps.jobs.models import PrintJob

        job = self._make_ember_job()
        with (
            mock.patch.object(
                PrintJob, "has_imposition_source", new_callable=mock.PropertyMock
            ) as prop,
            mock.patch("apps.jobs.tasks.process_job_task") as task,
        ):
            prop.return_value = True
            resp = staff_client.post(
                reverse("routing:fiery_job_reimpose", args=["A00244361.9.9"]),
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )

        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert "Reimposing" in body["message"]
        task.delay.assert_called_once_with(str(job.pk))
        job.refresh_from_db()
        assert job.status == PrintJob.Status.PENDING
        assert job.error_message == ""

    def test_reimpose_rejects_non_ember_job(self, staff_client):
        with mock.patch("apps.jobs.tasks.process_job_task") as task:
            resp = staff_client.post(
                reverse("routing:fiery_job_reimpose", args=["A00244361.7.7"]),
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        assert resp.status_code == 400
        assert "not sent from Ember" in resp.json()["error"]
        task.delay.assert_not_called()

    def test_reimpose_rejects_job_without_original_file(self, staff_client):
        from apps.jobs.models import PrintJob

        self._make_ember_job(file="")
        with (
            mock.patch.object(
                PrintJob, "has_imposition_source", new_callable=mock.PropertyMock
            ) as prop,
            mock.patch("apps.jobs.tasks.process_job_task") as task,
        ):
            prop.return_value = True
            resp = staff_client.post(
                reverse("routing:fiery_job_reimpose", args=["A00244361.9.9"]),
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        assert resp.status_code == 400
        assert "original file" in resp.json()["error"]
        task.delay.assert_not_called()

    def test_reimpose_rejects_job_without_imposition_source(self, staff_client):
        from apps.jobs.models import PrintJob

        self._make_ember_job()
        with (
            mock.patch.object(
                PrintJob, "has_imposition_source", new_callable=mock.PropertyMock
            ) as prop,
            mock.patch("apps.jobs.tasks.process_job_task") as task,
        ):
            prop.return_value = False
            resp = staff_client.post(
                reverse("routing:fiery_job_reimpose", args=["A00244361.9.9"]),
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )
        assert resp.status_code == 400
        assert "product option" in resp.json()["error"]
        task.delay.assert_not_called()

    def test_reimpose_rejects_invalid_job_id(self, staff_client):
        resp = staff_client.post(
            reverse("routing:fiery_job_reimpose", args=["bad id with spaces"]),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        assert resp.status_code == 400

    def test_reimpose_requires_staff(self, client, django_user_model):
        user = django_user_model.objects.create_user(
            username="regular_reimpose_test", password="pw", is_staff=False
        )
        client.force_login(user)
        resp = client.post(
            reverse("routing:fiery_job_reimpose", args=["A00244361.9.9"]),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        # staff_member_required redirects non-staff to the admin login.
        assert resp.status_code == 302

    def test_reimpose_requires_post(self, staff_client):
        resp = staff_client.get(
            reverse("routing:fiery_job_reimpose", args=["A00244361.9.9"])
        )
        assert resp.status_code == 405
