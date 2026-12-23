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
        cmd = _build_lpr_command(profile, "/tmp/x.pdf", duplex_override="simplex")
        cmd_str = " ".join(cmd)
        assert "EFDuplex=False" in cmd_str
        assert "EFDuplex=TopTop" not in cmd_str
        assert sum(1 for arg in cmd if arg.startswith("EFDuplex=")) == 1
        assert "sides=" not in cmd_str

    def test_send_to_fiery_lpr_surfaces_stderr_on_error(self, monkeypatch):
        import subprocess

        from apps.routing.services import CupsCommandError, send_to_fiery_lpr

        monkeypatch.setattr(
            "apps.routing.services.shutil.which", lambda _: "/usr/bin/lpr"
        )

        def fail_run(cmd, **kwargs):
            raise subprocess.CalledProcessError(
                1,
                cmd,
                output="",
                stderr="lpr: The printer or class does not exist.\n",
            )

        monkeypatch.setattr("apps.routing.services.subprocess.run", fail_run)
        profile = _preset(
            printer_queue="fiery_hold", fiery_options={"EFDuplex": "TopTop"}
        )
        with pytest.raises(subprocess.CalledProcessError) as exc_info:
            send_to_fiery_lpr("/tmp/x.pdf", profile, duplex_override="simplex")
        assert isinstance(exc_info.value, CupsCommandError)
        assert "The printer or class does not exist." in str(exc_info.value)

    def test_send_to_fiery_ipp_deduplicates_duplex_and_surfaces_stderr(
        self, monkeypatch
    ):
        import subprocess

        from apps.routing.services import CupsCommandError, send_to_fiery_ipp

        monkeypatch.setattr(
            "apps.routing.services.shutil.which", lambda _: "/usr/bin/lp"
        )
        seen_cmd = []

        def fail_run(cmd, **kwargs):
            seen_cmd.extend(cmd)
            raise subprocess.CalledProcessError(
                1,
                cmd,
                output="",
                stderr="lp: The printer or class does not exist.\n",
            )

        monkeypatch.setattr("apps.routing.services.subprocess.run", fail_run)
        profile = _preset(
            printer_queue="fiery_hold", fiery_options={"EFDuplex": "TopTop"}
        )
        with pytest.raises(CupsCommandError) as exc_info:
            send_to_fiery_ipp(
                "/tmp/x.pdf", "fiery_hold", profile, duplex_override="simplex"
            )
        assert sum(1 for arg in seen_cmd if arg.startswith("EFDuplex=")) == 1
        assert "EFDuplex=False" in seen_cmd
        assert "EFDuplex=TopTop" not in seen_cmd
        assert "The printer or class does not exist." in str(exc_info.value)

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
