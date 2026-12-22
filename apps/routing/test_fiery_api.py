"""Mocked unit tests for the Fiery REST API v5 client and transport routing.

All HTTP calls are strictly mocked — no network requests are made to any live Fiery.
"""

from __future__ import annotations

import io
import logging
from types import SimpleNamespace
from unittest import mock

import pytest
import requests

from apps.routing import services as routing_services
from apps.routing.fiery_api import (
    FieryApiError,
    FieryClient,
    FierySubmitResult,
    FieryValidationError,
    map_preset_to_fiery_attributes,
    validate_job_id,
)
from apps.routing.services import (
    check_fiery_health,
    get_fiery_transport,
    send_to_fiery,
    send_to_fiery_api,
)


def _mock_response(
    status_code: int = 200,
    json_body: dict | list | None = None,
    *,
    content: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> mock.MagicMock:
    resp = mock.MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.headers = headers or {}
    if json_body is not None:
        resp.json.return_value = json_body
        resp.content = b"{}" if content is None else content
    else:
        resp.json.side_effect = ValueError("No JSON")
        resp.content = b"" if content is None else content
    return resp


def _sample_pdf(tmp_path, name: str = "sample.pdf"):
    pdf = tmp_path / name
    pdf.write_bytes(b"%PDF-1.4\n%mock pdf content\n%%EOF\n")
    return pdf


# ── Authentication & secret hygiene ──────────────────────────────────────────


class TestFieryClientAuth:
    def test_login_v5_and_logout_on_context_exit(self):
        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()
        session.request.return_value = _mock_response(
            200, {"data": {"item": {"access": "ok"}}}
        )
        session.post.return_value = _mock_response(201, content=b"")

        with FieryClient(
            "10.10.96.103",
            "admin",
            "super-secret-pass",
            "top-secret-api-key",
            session=session,
        ) as client:
            assert client._authenticated is True
            assert client._login_api_version == "v5"

        # Login used v5 JSON with username/password/accessrights
        session.request.assert_called_once()
        method, url = session.request.call_args.args[:2]
        kwargs = session.request.call_args.kwargs
        assert method == "POST"
        assert url == "https://10.10.96.103/live/api/v5/login"
        assert kwargs["json"] == {
            "username": "admin",
            "password": "super-secret-pass",
            "accessrights": "top-secret-api-key",
        }
        assert kwargs["verify"] is False
        assert kwargs["timeout"] > 0

        # Context exit logged out via POST /live/logout
        session.post.assert_called_once()
        assert session.post.call_args.args[0] == "https://10.10.96.103/live/logout"
        assert client._authenticated is False

    def test_login_falls_back_to_v4_when_v5_fails(self):
        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()
        session.request.side_effect = [
            _mock_response(404, {"error": "v5 unavailable"}),
            _mock_response(200, {"data": {"item": {"access": "ok"}}}),
        ]
        session.post.return_value = _mock_response(201, content=b"")

        with FieryClient(
            "10.10.96.103",
            "admin",
            "pw-value",
            "key-value",
            session=session,
        ) as client:
            assert client._login_api_version == "v4"

        assert session.request.call_count == 2
        assert (
            session.request.call_args_list[0].args[1]
            == "https://10.10.96.103/live/api/v5/login"
        )
        assert (
            session.request.call_args_list[1].args[1]
            == "https://10.10.96.103/live/api/v4/login"
        )

    def test_errors_repr_and_logs_never_leak_secrets_or_cookies(self, caplog):
        secret_pw = "MyUltraSecretPassword123!"
        secret_key = "MyUltraSecretApiKey987!"
        secret_cookie = "SESSIONID_XYZ_999888"

        session = mock.MagicMock(spec=requests.Session)
        jar = requests.cookies.RequestsCookieJar()
        jar.set("fiery_sid", secret_cookie)
        session.cookies = jar
        # Simulate a hostile error response echoing back secrets/cookies
        session.request.return_value = _mock_response(
            401,
            {
                "error": (
                    f"Bad login for {secret_pw} key={secret_key} "
                    f"Set-Cookie: fiery_sid={secret_cookie}"
                )
            },
        )

        client = FieryClient(
            "10.10.96.103",
            "admin",
            secret_pw,
            secret_key,
            allow_v4_login_fallback=False,
            session=session,
        )

        # __repr__ must not expose credentials
        rep = repr(client)
        assert secret_pw not in rep
        assert secret_key not in rep
        assert secret_cookie not in rep

        with caplog.at_level(logging.DEBUG, logger="apps.routing.fiery_api"):
            with pytest.raises(FieryApiError) as exc_info:
                client.login()

        err_text = str(exc_info.value)
        assert secret_pw not in err_text
        assert secret_key not in err_text
        assert secret_cookie not in err_text
        for record in caplog.records:
            msg = record.getMessage()
            assert secret_pw not in msg
            assert secret_key not in msg
            assert secret_cookie not in msg


# ── Hold-only submission ─────────────────────────────────────────────────────


class TestSubmitPdfToHold:
    def test_enforces_hold_streams_file_and_parses_job_id(self, tmp_path):
        pdf = _sample_pdf(tmp_path, "card.pdf")
        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()

        captured = {}

        def fake_request(method, url, **kwargs):
            captured["method"] = method
            captured["url"] = url
            captured["data"] = kwargs["data"]
            file_tuple = kwargs["files"]["file"]
            captured["filename"] = file_tuple[0]
            captured["file_obj"] = file_tuple[1]
            captured["is_stream"] = isinstance(file_tuple[1], io.BufferedIOBase)
            captured["content"] = file_tuple[1].read()
            captured["content_type"] = file_tuple[2]
            return _mock_response(
                200,
                {
                    "data": {
                        "item": {
                            "id": "A00244361.6B2993A6.1289",
                            "status": "spooling",
                            "queue": "hold",
                        }
                    }
                },
            )

        session.request.side_effect = fake_request
        client = FieryClient("10.10.96.103", session=session)

        preset = SimpleNamespace(
            copies=3,
            fiery_options={"InputSlot": "Tray5", "EFMediaType": "Plain"},
            extra_lpr_options="",
        )
        result = client.submit_pdf_to_hold(
            pdf,
            title="Ruth Card Front",
            preset=preset,
            sheet_size_pt=(864, 1296),
            copies=2,
        )

        assert isinstance(result, FierySubmitResult)
        assert result.job_id == "A00244361.6B2993A6.1289"
        assert result.status == "spooling"
        assert result.queue == "hold"
        assert result.elapsed_ms >= 0.0
        assert result.warnings == []

        assert captured["method"] == "POST"
        assert captured["url"] == "https://10.10.96.103/live/api/v5/jobs"
        assert captured["filename"] == "Ruth Card Front.pdf"
        assert captured["is_stream"] is True
        assert captured["content"].startswith(b"%PDF-1.4")
        assert captured["content_type"] == "application/pdf"

        # Hold attributes unconditionally forced
        assert captured["data"]["attributes[action]"] == "hold"
        assert captured["data"]["attributes[queue]"] == "hold"
        assert captured["data"]["attributes[job action]"] == "hold"
        # Preset & page size attributes forwarded
        assert captured["data"]["attributes[InputSlot]"] == "Tray5"
        assert captured["data"]["attributes[EFMediaType]"] == "Plain"
        assert captured["data"]["attributes[PageSize]"] == "TabloidExtra"
        assert captured["data"]["attributes[num copies]"] == "2"

    @pytest.mark.parametrize(
        "bad_attrs",
        [
            {"queue": "print"},
            {"queue": "direct"},
            {"action": "print"},
            {"action": "direct"},
            {"job action": "print"},
            {"job action": "direct"},
            {"attributes[action]": "print"},
            {"EFRaster": "False"},
            {"EFRaster": "PrintNDelete"},
        ],
    )
    def test_rejects_print_or_direct_overrides_in_extra_attributes(
        self, tmp_path, bad_attrs
    ):
        pdf = _sample_pdf(tmp_path)
        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()
        client = FieryClient("10.10.96.103", session=session)

        with pytest.raises(FieryValidationError):
            client.submit_pdf_to_hold(
                pdf,
                title="blocked",
                extra_attributes=bad_attrs,
            )
        session.request.assert_not_called()


# ── Single-job CRUD & exact-ID validation ────────────────────────────────────


class TestJobCrudAndValidation:
    def test_get_job_returns_job_item(self):
        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()
        session.request.return_value = _mock_response(
            200,
            {
                "data": {
                    "item": {
                        "id": "A00244361.6B2993A6.1289",
                        "status": "done spooling",
                        "queue": "hold",
                        "InputSlot": "Tray5",
                        "num copies": "2",
                    }
                }
            },
        )
        client = FieryClient("10.10.96.103", session=session)
        job = client.get_job("A00244361.6B2993A6.1289")

        assert job["status"] == "done spooling"
        assert job["InputSlot"] == "Tray5"
        assert job["num copies"] == "2"
        assert session.request.call_args.args[:2] == (
            "GET",
            "https://10.10.96.103/live/api/v5/jobs/A00244361.6B2993A6.1289",
        )

    def test_update_job_attributes_sends_put_json(self):
        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()
        session.request.return_value = _mock_response(
            200, {"data": {"item": {"attributes": True}}}
        )
        client = FieryClient("10.10.96.103", session=session)
        resp = client.update_job_attributes(
            "A00244361.6B2993A6.1289",
            {"InputSlot": "Tray5", "num copies": "2"},
        )

        assert resp["data"]["item"]["attributes"] is True
        method, url = session.request.call_args.args[:2]
        assert method == "PUT"
        assert url == "https://10.10.96.103/live/api/v5/jobs/A00244361.6B2993A6.1289"
        assert session.request.call_args.kwargs["json"] == {
            "attributes": {"InputSlot": "Tray5", "num copies": "2"}
        }

    def test_update_job_attributes_rejects_empty_or_invalid_id(self):
        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()
        client = FieryClient("10.10.96.103", session=session)

        with pytest.raises(FieryValidationError):
            client.update_job_attributes("A00244361.6B2993A6.1289", {})
        with pytest.raises(FieryValidationError):
            client.update_job_attributes("../bad", {"InputSlot": "Tray1"})
        session.request.assert_not_called()

    def test_delete_job_accepts_exact_id_and_returns_true_on_204(self):
        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()
        session.request.return_value = _mock_response(204, content=b"")
        client = FieryClient("10.10.96.103", session=session)

        assert client.delete_job("A00244361.6B2993A6.1289") is True
        assert session.request.call_args.args[:2] == (
            "DELETE",
            "https://10.10.96.103/live/api/v5/jobs/A00244361.6B2993A6.1289",
        )

    @pytest.mark.parametrize(
        "bad_id",
        ["", "   ", "a/b", "foo bar", "*", "../x", "job?all=true", "job#1", "a..b"],
    )
    def test_delete_job_and_validate_reject_unsafe_ids(self, bad_id):
        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()
        client = FieryClient("10.10.96.103", session=session)

        with pytest.raises(FieryValidationError):
            validate_job_id(bad_id)
        with pytest.raises(FieryValidationError):
            client.delete_job(bad_id)
        session.request.assert_not_called()


# ── Discovery endpoints & v4/properties rule ─────────────────────────────────


class TestDiscoveryEndpoints:
    def test_list_properties_uses_v4_not_v5(self):
        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()
        session.request.return_value = _mock_response(
            200, {"data": {"items": [{"name": "InputSlot"}]}}
        )
        client = FieryClient("10.10.96.103", session=session)

        props = client.list_properties()
        assert props == [{"name": "InputSlot"}]
        method, url = session.request.call_args.args[:2]
        assert method == "GET"
        assert url == "https://10.10.96.103/live/api/v4/properties"
        assert "/v5/properties" not in url

    @pytest.mark.parametrize(
        ("method_name", "expected_path"),
        [
            ("list_queues", "/live/api/v5/queues"),
            ("list_paper_catalog", "/live/api/v5/papercatalog"),
            ("list_presets", "/live/api/v5/presets"),
            ("list_consumables", "/live/api/v5/consumables"),
        ],
    )
    def test_v5_discovery_endpoints(self, method_name, expected_path):
        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()
        session.request.return_value = _mock_response(
            200, {"data": {"items": [{"name": "sample"}]}}
        )
        client = FieryClient("10.10.96.103", session=session)

        result = getattr(client, method_name)()
        assert result == [{"name": "sample"}]
        assert session.request.call_args.args[:2] == (
            "GET",
            f"https://10.10.96.103{expected_path}",
        )


# ── Preset attribute mapping ─────────────────────────────────────────────────


class TestMapPresetToFieryAttributes:
    def test_maps_ppd_options_pagesize_copies_and_extra_lpr_options(self):
        preset = SimpleNamespace(
            copies=1,
            fiery_options={
                "InputSlot": "Tray5",
                "EFMediaType": "CoatedGlossOffset",
                "EFDuplex": "TopTop",
                "EFColorMode": "CMYK",
            },
            extra_lpr_options=(
                "-o EFMediaWeight=257_300\nEFSort=Sort\n-o sides=two-sided-short-edge\n"
            ),
        )
        attrs, warnings = map_preset_to_fiery_attributes(
            preset,
            sheet_size_pt=(936, 1368),
            copies=4,
        )

        assert warnings == []
        assert attrs["PageSize"] == "13x19"
        assert attrs["InputSlot"] == "Tray5"
        assert attrs["EFMediaType"] == "CoatedGlossOffset"
        assert attrs["EFMediaWeight"] == "257_300"
        assert attrs["EFSort"] == "Sort"
        assert attrs["EFDuplex"] == "TopBottom"
        assert attrs["EFScaleToFit"] == "OFF"
        assert attrs["num copies"] == "4"

    def test_warns_on_unmapped_options_and_blocks_hold_override(self):
        preset = SimpleNamespace(
            copies=2,
            fiery_options={
                "InputSlot": "Tray2",
                "EFRaster": "False",
                "UnknownMagicOption": "Yes",
            },
            extra_lpr_options=(
                "-o queue=print\njob action=direct\n-o MysteryFlag=42\nbare-token\n"
            ),
        )
        attrs, warnings = map_preset_to_fiery_attributes(preset)

        assert attrs["InputSlot"] == "Tray2"
        assert attrs["num copies"] == "2"
        assert "queue" not in attrs
        assert "action" not in attrs
        assert "job action" not in attrs
        assert "EFRaster" not in attrs
        assert "UnknownMagicOption" not in attrs
        assert "MysteryFlag" not in attrs

        warning_blob = "\n".join(warnings)
        assert "EFRaster=False" in warning_blob
        assert "queue=print" in warning_blob
        assert "job action=direct" in warning_blob
        assert "UnknownMagicOption" in warning_blob
        assert "MysteryFlag" in warning_blob
        assert "bare-token" in warning_blob


# ── Feature flag wiring & health check ───────────────────────────────────────


class TestTransportFeatureFlagAndHealth:
    def test_default_transport_is_cups(self, settings):
        assert get_fiery_transport() == "cups"

    def test_cups_transport_keeps_lp_and_lpr_paths_untouched(self, settings, tmp_path):
        settings.FIERY_TRANSPORT = "cups"
        pdf = _sample_pdf(tmp_path)
        preset = SimpleNamespace(
            name="Standard",
            printer_queue="fiery_hold",
            copies=1,
            fiery_options={},
            extra_lpr_options="",
        )

        with (
            mock.patch("apps.routing.services.send_to_fiery_ipp") as mock_ipp,
            mock.patch("apps.routing.services.send_to_fiery_lpr") as mock_lpr,
            mock.patch("apps.routing.services.send_to_fiery_api") as mock_api,
        ):
            send_to_fiery(str(pdf), preset, title="job1", via="ipp")
            mock_ipp.assert_called_once()
            mock_api.assert_not_called()

            send_to_fiery(str(pdf), preset, title="job2", via="lpr")
            mock_lpr.assert_called_once()
            mock_api.assert_not_called()

    def test_api_transport_dispatches_to_fiery_client_and_returns_job_id(
        self, settings, tmp_path
    ):
        settings.FIERY_TRANSPORT = "api"
        settings.FIERY_IP = "10.10.96.103"
        settings.FIERY_API_USER = "admin"
        settings.FIERY_API_PASS = "test-pass"
        settings.FIERY_API_KEY = "test-key"

        pdf = _sample_pdf(tmp_path)
        preset = SimpleNamespace(
            name="Coated",
            printer_queue="fiery_hold",
            copies=2,
            fiery_options={"InputSlot": "Tray5"},
            extra_lpr_options="",
        )

        fake_result = FierySubmitResult(
            job_id="A00244361.6B2993A6.9999",
            status="spooling",
            queue="hold",
            elapsed_ms=172.4,
            warnings=[],
        )
        fake_client = mock.MagicMock(spec=FieryClient)
        fake_client.__enter__.return_value = fake_client
        fake_client.__exit__.return_value = None
        fake_client.submit_pdf_to_hold.return_value = fake_result

        with (
            mock.patch(
                "apps.routing.fiery_api.get_pooled_fiery_client",
                return_value=fake_client,
            ),
            mock.patch("apps.routing.services.send_to_fiery_ipp") as mock_ipp,
        ):
            res = send_to_fiery(
                str(pdf),
                preset,
                title="Coated_flyer",
                sheet_size_pt=(864, 1296),
                via="ipp",
            )

        mock_ipp.assert_not_called()
        fake_client.submit_pdf_to_hold.assert_called_once()
        assert res["transport"] == "api"
        assert res["fiery_job_id"] == "A00244361.6B2993A6.9999"
        assert res["queue"] == "hold"
        assert res["elapsed_ms"] == 172.4

    def test_send_to_fiery_api_dry_run_skips_network(self, tmp_path):
        pdf = _sample_pdf(tmp_path)
        preset = SimpleNamespace(
            copies=1,
            fiery_options={"InputSlot": "Tray1"},
            extra_lpr_options="",
        )
        with mock.patch("apps.routing.fiery_api.get_pooled_fiery_client") as factory:
            res = send_to_fiery_api(str(pdf), preset, dry_run=True, title="dry")
        factory.assert_not_called()
        assert res["dry_run"] is True
        assert res["queue"] == "hold"
        assert res["fiery_job_id"] is None

    @pytest.mark.django_db
    def test_send_job_task_api_transport_surfaces_fiery_job_id(
        self, settings, tmp_path
    ):
        from apps.cutter.models import CutterProfile
        from apps.estimates.models import PaperStock
        from apps.impose.models import Product
        from apps.jobs.models import PrintJob
        from apps.routing.models import PrinterProfile
        from apps.routing.tasks import send_job_task

        settings.FIERY_TRANSPORT = "api"
        pdf = _sample_pdf(tmp_path, "brochure.pdf")
        stock = PaperStock.objects.get(key="13x19-60-omnilux")
        cutter = CutterProfile.objects.create(
            name="Brochure Cutter",
            sheet_width=stock.sheet_width,
            sheet_height=stock.sheet_height,
            cut_width=stock.sheet_width,
            cut_height=stock.sheet_height,
            columns=1,
            rows=1,
        )
        profile = PrinterProfile.objects.create(
            name="Gloss", printer_queue="fiery_hold", copies=1
        )
        product, _ = Product.objects.get_or_create(
            final_width=stock.sheet_width,
            final_height=stock.sheet_height,
            defaults={"name": "Brochure Product"},
        )
        job = PrintJob.objects.create(
            name="brochure.pdf",
            product=product,
            cutter_profile=cutter,
            paper_stock=stock,
            printer_profile=profile,
            uses_product_option=True,
        )
        job.file.name = str(pdf)
        job.save(update_fields=["file"])

        with mock.patch(
            "apps.routing.services.send_to_fiery_api",
            return_value={
                "transport": "api",
                "fiery_job_id": "A00244361.6B2993A6.7777",
                "status": "spooling",
                "queue": "hold",
                "elapsed_ms": 180.0,
                "warnings": [],
            },
        ) as mock_api_send:
            result = send_job_task(str(job.pk))

        mock_api_send.assert_called_once()
        job.refresh_from_db()
        assert job.status == PrintJob.Status.SENT
        assert job.printer_job_name == "Gloss_brochure"
        assert result["transport"] == "api"
        assert result["fiery_job_id"] == "A00244361.6B2993A6.7777"
        assert job.fiery_job_id == result["fiery_job_id"]

    def test_status_health_check_unauthenticated_v5_status(self, settings):
        settings.FIERY_TRANSPORT = "api"
        settings.FIERY_IP = "10.10.96.103"

        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()
        session.request.return_value = _mock_response(
            200,
            {"data": {"item": {"fiery": "running", "server": "Fiery-C4070"}}},
        )
        client = FieryClient("10.10.96.103", session=session)

        with mock.patch(
            "apps.routing.fiery_api.get_pooled_fiery_client",
            return_value=client,
        ):
            health = check_fiery_health()
            preset = SimpleNamespace(printer_queue="fiery_hold")
            conn = routing_services.test_printer_connection(preset)

        assert health["ok"] is True
        assert health["transport"] == "api"
        assert health["fiery"] == "running"
        assert conn["ok"] is True

        # Only GET /live/api/v5/status was called — never login!
        for call in session.request.call_args_list:
            assert call.args[:2] == ("GET", "https://10.10.96.103/live/api/v5/status")

    def test_status_health_check_handles_down_and_error(self, settings):
        settings.FIERY_TRANSPORT = "api"
        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()
        session.request.return_value = _mock_response(
            200,
            {"data": {"item": {"fiery": "offline"}}},
        )
        client = FieryClient("10.10.96.103", session=session)
        with mock.patch(
            "apps.routing.fiery_api.get_pooled_fiery_client",
            return_value=client,
        ):
            health = check_fiery_health()
        assert health["ok"] is False
        assert health["fiery"] == "offline"

        session.request.side_effect = requests.ConnectionError("unreachable")
        with mock.patch(
            "apps.routing.fiery_api.get_pooled_fiery_client",
            return_value=client,
        ):
            health_err = check_fiery_health()
        assert health_err["ok"] is False
        assert health_err["transport"] == "api"

    def test_invalid_transport_raises(self, settings):
        settings.FIERY_TRANSPORT = "ftp"
        with pytest.raises(ValueError, match="Unsupported FIERY_TRANSPORT"):
            get_fiery_transport()

    def test_fiery_host_alias_shared_with_tracking(self, settings):
        from apps.tracking.services import get_pooled_fiery_client

        settings.FIERY_IP = ""
        settings.FIERY_HOST = "10.10.96.200"
        settings.FIERY_API_USER = "operator"
        settings.FIERY_API_PASS = "pw"
        settings.FIERY_API_KEY = "key"

        client = FieryClient.from_settings()
        try:
            assert client.base_origin == "https://10.10.96.200"
            assert client.username == "operator"
        finally:
            client.close()

        with mock.patch("apps.routing.fiery_api._pool_client", None):
            assert get_pooled_fiery_client().base_origin == client.base_origin

    @pytest.mark.django_db
    def test_send_job_task_cups_default_keeps_ipp_path(self, settings, tmp_path):
        from apps.cutter.models import CutterProfile
        from apps.estimates.models import PaperStock
        from apps.impose.models import Product
        from apps.jobs.models import PrintJob
        from apps.routing.models import PrinterProfile
        from apps.routing.tasks import send_job_task

        settings.FIERY_TRANSPORT = "cups"
        pdf = _sample_pdf(tmp_path, "flyer.pdf")
        stock = PaperStock.objects.get(key="13x19-60-omnilux")
        cutter = CutterProfile.objects.create(
            name="Flyer Cutter",
            sheet_width=stock.sheet_width,
            sheet_height=stock.sheet_height,
            cut_width=stock.sheet_width,
            cut_height=stock.sheet_height,
            columns=1,
            rows=1,
        )
        profile = PrinterProfile.objects.create(
            name="Plain", printer_queue="fiery_hold", copies=1
        )
        product, _ = Product.objects.get_or_create(
            final_width=stock.sheet_width,
            final_height=stock.sheet_height,
            defaults={"name": "Flyer Product"},
        )
        job = PrintJob.objects.create(
            name="flyer.pdf",
            product=product,
            cutter_profile=cutter,
            paper_stock=stock,
            printer_profile=profile,
            uses_product_option=True,
        )
        job.file.name = str(pdf)
        job.save(update_fields=["file"])

        with (
            mock.patch("apps.routing.services.send_to_fiery_ipp") as mock_ipp,
            mock.patch("apps.routing.services.send_to_fiery_api") as mock_api,
        ):
            result = send_job_task(str(job.pk))

        mock_ipp.assert_called_once()
        mock_api.assert_not_called()
        job.refresh_from_db()
        assert job.status == PrintJob.Status.SENT
        assert result["transport"] == "cups"
        assert result["fiery_job_id"] is None
