import pytest

from apps.estimates.models import PaperStock
from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db


class TestPrinterProfileModel:
    def test_create_profile(self):
        p = PrinterProfile.objects.create(name="Coated Stock", printer_queue="fiery_q1")
        assert str(p) == "Coated Stock"
        assert p.paper_stock_id is None


class TestBuildLprCommand:
    def test_basic_command(self):
        from apps.routing.services import _build_lpr_command

        profile = PrinterProfile(
            name="Test", printer_queue="test_q", copies=2, fiery_options={}
        )
        cmd = _build_lpr_command(profile, "/tmp/test.pdf")
        assert "lpr" in cmd
        assert "-P" in cmd
        assert "test_q" in cmd
        assert "/tmp/test.pdf" in cmd

    def test_no_scaling(self):
        """Both generic CUPS and Fiery-native scale options must be disabled."""
        from apps.routing.services import _build_lpr_command

        profile = PrinterProfile(
            name="Scale Test", printer_queue="q", copies=1, fiery_options={}
        )
        cmd_str = " ".join(_build_lpr_command(profile, "/tmp/x.pdf"))
        assert "fit-to-page=false" in cmd_str
        assert "EFScaleToFit=OFF" in cmd_str

    def test_duplex_long_edge(self):
        from apps.routing.services import _build_lpr_command

        profile = PrinterProfile(
            name="Duplex Test",
            printer_queue="q",
            copies=1,
            fiery_options={"EFDuplex": "TopTop"},
        )
        cmd = _build_lpr_command(profile, "/tmp/x.pdf")
        assert "EFDuplex=TopTop" in " ".join(cmd)

    def test_duplex_override_fiery_options_uses_efduplex(self):
        from apps.routing.services import _build_lpr_command

        profile = PrinterProfile(
            name="Fiery Duplex",
            printer_queue="q",
            copies=1,
            fiery_options={"EFMediaType": "Coated"},
        )
        cmd_str = " ".join(
            _build_lpr_command(profile, "/tmp/x.pdf", duplex_override="duplex_long")
        )
        assert "EFDuplex=TopTop" in cmd_str
        assert "sides=" not in cmd_str

    def test_duplex_override_simplex_fiery_options(self):
        from apps.routing.services import _build_lpr_command

        profile = PrinterProfile(
            name="Fiery Simplex",
            printer_queue="q",
            copies=1,
            fiery_options={"EFDuplex": "TopTop"},
        )
        cmd_str = " ".join(
            _build_lpr_command(profile, "/tmp/x.pdf", duplex_override="simplex")
        )
        assert "EFDuplex=False" in cmd_str
        assert "sides=" not in cmd_str

    def test_duplex_override_plain_cups_uses_sides(self):
        from apps.routing.services import _build_lpr_command

        profile = PrinterProfile(
            name="Legacy Duplex", printer_queue="q", copies=1, fiery_options={}
        )
        cmd_str = " ".join(
            _build_lpr_command(profile, "/tmp/x.pdf", duplex_override="duplex_long")
        )
        assert "sides=two-sided-long-edge" in cmd_str
        assert "EFDuplex=" not in cmd_str

    def test_grayscale(self):
        from apps.routing.services import _build_lpr_command

        profile = PrinterProfile(
            name="Gray Test",
            printer_queue="q",
            copies=1,
            fiery_options={"EFColorMode": "Grayscale"},
        )
        cmd = _build_lpr_command(profile, "/tmp/x.pdf")
        assert "EFColorMode=Grayscale" in " ".join(cmd)


class TestRoutingSendApi:
    def test_send_requires_auth(self, client):
        response = client.post("/api/routing/00000000-0000-0000-0000-000000000001/send")
        assert response.status_code == 401

    def test_send_sets_printer_profile_before_queue(
        self, client, api_auth_headers, monkeypatch
    ):
        from apps.jobs.models import PrintJob

        queued = []
        monkeypatch.setattr(
            "apps.routing.tasks.send_job_task.delay",
            lambda job_id: queued.append(job_id),
        )
        profile = PrinterProfile.objects.create(
            name="Send Profile", printer_queue="fiery_hold"
        )
        job = PrintJob.objects.create(name="send.pdf", job_spec={"geometry": {"x": 1}})
        assert job.printer_profile_id is None

        response = client.post(
            f"/api/routing/{job.pk}/send?printer_profile_id={profile.pk}",
            **api_auth_headers,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["queued"] is True
        assert body["printer_profile_id"] == profile.pk
        job.refresh_from_db()
        assert job.printer_profile_id == profile.pk
        assert job.job_spec == {}
        assert queued == [str(job.pk)]

    def test_send_profile_override_refreshes_jobspec_snapshot(
        self, client, api_auth_headers, monkeypatch
    ):
        from apps.jobs.models import PrintJob

        queued = []
        monkeypatch.setattr(
            "apps.routing.tasks.send_job_task.delay",
            lambda job_id: queued.append(job_id),
        )
        profile = PrinterProfile.objects.create(name="Override Profile")
        job = PrintJob.objects.create(name="override.pdf")
        response = client.post(
            f"/api/routing/{job.pk}/send?printer_profile_id={profile.pk}",
            **api_auth_headers,
        )
        assert response.status_code == 200
        assert queued == [str(job.pk)]


class TestPrinterProfileApi:
    def test_create_profile_with_paper_stock_key(self, client, api_auth_headers):
        payload = {
            "name": "13x19 Text API",
            "paper_stock_key": "13x19-60-omnilux",
            "printer_queue": "fiery_hold",
            "copies": 2,
            "duplex": "duplex_long",
            "color_mode": "bw",
            "fiery_options": {
                "EFMediaType": "CoatedMatteOffset",
                "InputSlot": "Tray3",
            },
            "extra_lpr_options": "",
            "active": True,
        }
        response = client.post(
            "/api/routing/printer-profiles",
            payload,
            content_type="application/json",
            **api_auth_headers,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["fiery_options"] == payload["fiery_options"]
        assert body["copies"] == 2
        assert body["duplex"] == "duplex_long"
        assert body["color_mode"] == "bw"
        assert body["paper_stock_key"] == "13x19-60-omnilux"
        profile = PrinterProfile.objects.get(pk=body["id"])
        assert profile.paper_stock.key == "13x19-60-omnilux"

    def test_create_profile_without_stock_allows_debug_profile(
        self, client, api_auth_headers
    ):
        response = client.post(
            "/api/routing/printer-profiles",
            {
                "name": "Debug Queue API",
                "printer_queue": "PDF",
                "hold": False,
                "needs_review": True,
            },
            content_type="application/json",
            **api_auth_headers,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["paper_stock_key"] is None
        assert body["hold"] is False
        assert body["needs_review"] is True

    def test_create_profile_rejects_unknown_stock(self, client, api_auth_headers):
        response = client.post(
            "/api/routing/printer-profiles",
            {"name": "Bad Stock", "paper_stock_key": "nope"},
            content_type="application/json",
            **api_auth_headers,
        )
        assert response.status_code == 400

    def test_list_profiles_and_legacy_presets_alias(self, client, api_auth_headers):
        stock = PaperStock.objects.get(key="13x19-60-omnilux")
        PrinterProfile.objects.create(
            name="Listed Profile",
            printer_queue="fiery_hold",
            copies=3,
            paper_stock=stock,
            fiery_options={"EFDuplex": "TopTop", "InputSlot": "Tray1"},
            extra_lpr_options="sides=two-sided-long-edge",
        )
        response = client.get("/api/routing/printer-profiles", **api_auth_headers)
        assert response.status_code == 200
        body = next(
            profile
            for profile in response.json()
            if profile["name"] == "Listed Profile"
        )
        assert body["fiery_options"] == {
            "EFDuplex": "TopTop",
            "InputSlot": "Tray1",
        }
        assert body["extra_lpr_options"] == "sides=two-sided-long-edge"
        assert body["paper_stock_key"] == "13x19-60-omnilux"
        alias = client.get("/api/routing/presets", **api_auth_headers)
        assert alias.status_code == 200
        assert any(p["name"] == "Listed Profile" for p in alias.json())

    def test_options_metadata(self, client, api_auth_headers):
        response = client.get(
            "/api/routing/printer-profiles/options", **api_auth_headers
        )
        assert response.status_code == 200
        body = response.json()
        sections = {section["title"]: section for section in body["sections"]}
        assert "Media" in sections
        options = {option["key"]: option for option in sections["Media"]["options"]}
        assert "EFMediaType" in options
        assert any(
            choice["value"] == "Plain" for choice in options["EFMediaType"]["choices"]
        )
        assert any("Hold" in note for note in body["notes"])
        alias = client.get("/api/routing/presets/options", **api_auth_headers)
        assert alias.status_code == 200


class TestPrinterProfileDuplicateView:
    def test_duplicate_copies_fields(self, client, django_user_model):
        staff = django_user_model.objects.create_superuser(
            "dup-admin", "dup-admin@example.com", "pw-test-123"
        )
        client.force_login(staff)
        stock = PaperStock.objects.get(key="13x19-60-omnilux")
        source = PrinterProfile.objects.create(
            name="Duplicate Me",
            printer_queue="fiery_hold",
            copies=3,
            paper_stock=stock,
            duplex="duplex_long",
            color_mode="bw",
            finishing="trim",
            fiery_options={"EFMediaType": "Plain", "InputSlot": "Tray2"},
            extra_lpr_options="sides=two-sided-long-edge",
            fiery_preset_id="42",
            active=False,
            notes="source notes",
        )
        response = client.post(f"/presets/{source.pk}/duplicate/")
        assert response.status_code == 302
        copy = PrinterProfile.objects.get(name="Duplicate Me (copy)")
        assert copy.paper_stock_id == stock.pk
        assert copy.printer_queue == source.printer_queue
        assert copy.copies == 3
        assert copy.duplex == "duplex_long"
        assert copy.color_mode == "bw"
        assert copy.finishing == "trim"
        assert copy.fiery_options == source.fiery_options
        assert copy.fiery_options is not source.fiery_options
        assert copy.extra_lpr_options == source.extra_lpr_options
        assert copy.fiery_preset_id == "42"
        assert copy.active is False
        assert copy.notes == "source notes"
