from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.django_db


def _preset(**fields):
    """A preset-shaped object for _build_lpr_command (PrinterProfile dropped)."""
    defaults = {
        "name": "Test",
        "printer_queue": "q",
        "copies": 1,
        "fiery_options": {},
        "extra_lpr_options": "",
        "hold": True,
    }
    defaults.update(fields)
    return SimpleNamespace(**defaults)


class TestBuildLprCommand:
    def test_basic_command(self):
        from apps.routing.services import _build_lpr_command

        profile = _preset(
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

        profile = _preset(
            name="Scale Test", printer_queue="q", copies=1, fiery_options={}
        )
        cmd_str = " ".join(_build_lpr_command(profile, "/tmp/x.pdf"))
        assert "fit-to-page=false" in cmd_str
        assert "EFScaleToFit=OFF" in cmd_str

    def test_duplex_long_edge(self):
        from apps.routing.services import _build_lpr_command

        profile = _preset(
            name="Duplex Test",
            printer_queue="q",
            copies=1,
            fiery_options={"EFDuplex": "TopTop"},
        )
        cmd = _build_lpr_command(profile, "/tmp/x.pdf")
        assert "EFDuplex=TopTop" in " ".join(cmd)

    def test_duplex_override_fiery_options_uses_efduplex(self):
        from apps.routing.services import _build_lpr_command

        profile = _preset(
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

        profile = _preset(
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

        profile = _preset(
            name="Legacy Duplex", printer_queue="q", copies=1, fiery_options={}
        )
        cmd_str = " ".join(
            _build_lpr_command(profile, "/tmp/x.pdf", duplex_override="duplex_long")
        )
        assert "sides=two-sided-long-edge" in cmd_str
        assert "EFDuplex=" not in cmd_str

    def test_grayscale(self):
        from apps.routing.services import _build_lpr_command

        profile = _preset(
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

    def test_send_queues_task(self, client, api_auth_headers, monkeypatch):
        from apps.jobs.models import PrintJob

        queued = []
        monkeypatch.setattr(
            "apps.routing.tasks.send_job_task.delay",
            lambda job_id, **kw: queued.append((job_id, kw)),
        )
        job = PrintJob.objects.create(name="send.pdf")
        response = client.post(
            f"/api/routing/{job.pk}/send?duplex=simplex",
            **api_auth_headers,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["queued"] is True
        assert body["duplex"] == "simplex"
        assert queued == [(str(job.pk), {"duplex_override": "simplex"})]


class TestRoutingOptionsApi:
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
