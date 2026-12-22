import pytest

pytestmark = pytest.mark.django_db


class TestRoutingPresetModel:
    def test_create_preset(self):
        from apps.routing.models import RoutingPreset

        p = RoutingPreset.objects.create(name="Coated Stock", printer_queue="fiery_q1")
        assert str(p) == "Coated Stock"


class TestBuildLprCommand:
    def test_basic_command(self):
        from apps.routing.models import RoutingPreset
        from apps.routing.services import _build_lpr_command

        preset = RoutingPreset(
            name="Test",
            printer_queue="test_q",
            copies=2,
        )
        cmd = _build_lpr_command(preset, "/tmp/test.pdf")
        assert "lpr" in cmd
        assert "-P" in cmd
        assert "test_q" in cmd
        assert "/tmp/test.pdf" in cmd

    def test_no_scaling(self):
        """Both generic CUPS and Fiery-native scale options must be disabled."""
        from apps.routing.models import RoutingPreset
        from apps.routing.services import _build_lpr_command

        preset = RoutingPreset(
            name="Scale Test",
            printer_queue="q",
            copies=1,
        )
        cmd_str = " ".join(_build_lpr_command(preset, "/tmp/x.pdf"))
        assert "fit-to-page=false" in cmd_str
        assert "EFScaleToFit=OFF" in cmd_str

    def test_duplex_long_edge(self):
        from apps.routing.models import RoutingPreset
        from apps.routing.services import _build_lpr_command

        preset = RoutingPreset(
            name="Duplex Test",
            printer_queue="q",
            copies=1,
            fiery_options={"EFDuplex": "TopTop"},
        )
        cmd = _build_lpr_command(preset, "/tmp/x.pdf")
        assert "EFDuplex=TopTop" in " ".join(cmd)

    def test_duplex_override_fiery_options_uses_efduplex(self):
        """Duplex override must use EFDuplex for presets that use fiery_options."""
        from apps.routing.models import RoutingPreset
        from apps.routing.services import _build_lpr_command

        preset = RoutingPreset(
            name="Fiery Duplex",
            printer_queue="q",
            copies=1,
            fiery_options={"EFMediaType": "Coated"},
        )
        cmd_str = " ".join(
            _build_lpr_command(preset, "/tmp/x.pdf", duplex_override="duplex_long")
        )
        assert "EFDuplex=TopTop" in cmd_str
        assert "sides=" not in cmd_str

    def test_duplex_override_simplex_fiery_options(self):
        """Simplex override must send EFDuplex=False for Fiery presets."""
        from apps.routing.models import RoutingPreset
        from apps.routing.services import _build_lpr_command

        preset = RoutingPreset(
            name="Fiery Simplex",
            printer_queue="q",
            copies=1,
            fiery_options={"EFDuplex": "TopTop"},
        )
        cmd_str = " ".join(
            _build_lpr_command(preset, "/tmp/x.pdf", duplex_override="simplex")
        )
        assert "EFDuplex=False" in cmd_str
        assert "sides=" not in cmd_str

    def test_duplex_override_legacy_uses_sides(self):
        """Duplex override must use sides= for legacy presets (no fiery_options)."""
        from apps.routing.models import RoutingPreset
        from apps.routing.services import _build_lpr_command

        preset = RoutingPreset(
            name="Legacy Duplex",
            printer_queue="q",
            copies=1,
            fiery_options={},
        )
        cmd_str = " ".join(
            _build_lpr_command(preset, "/tmp/x.pdf", duplex_override="duplex_long")
        )
        assert "sides=two-sided-long-edge" in cmd_str
        assert "EFDuplex=" not in cmd_str

    def test_grayscale(self):
        from apps.routing.models import RoutingPreset
        from apps.routing.services import _build_lpr_command

        preset = RoutingPreset(
            name="Gray Test",
            printer_queue="q",
            copies=1,
            fiery_options={"EFColorMode": "Grayscale"},
        )
        cmd = _build_lpr_command(preset, "/tmp/x.pdf")
        assert "EFColorMode=Grayscale" in " ".join(cmd)


class TestRoutingSendApi:
    def test_send_requires_auth(self, client):
        response = client.post("/api/routing/00000000-0000-0000-0000-000000000001/send")
        assert response.status_code == 401

    def test_send_sets_routing_preset_before_queue(
        self, client, api_auth_headers, monkeypatch
    ):
        from apps.jobs.models import PrintJob
        from apps.routing.models import RoutingPreset

        queued = []
        monkeypatch.setattr(
            "apps.routing.tasks.send_job_task.delay",
            lambda job_id: queued.append(job_id),
        )
        preset = RoutingPreset.objects.create(
            name="Send Preset", printer_queue="fiery_hold"
        )
        job = PrintJob.objects.create(name="send.pdf")
        assert job.routing_preset_id is None

        response = client.post(
            f"/api/routing/{job.pk}/send?routing_preset_id={preset.pk}",
            **api_auth_headers,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["queued"] is True
        assert body["routing_preset_id"] == preset.pk
        job.refresh_from_db()
        assert job.routing_preset_id == preset.pk
        assert queued == [str(job.pk)]


class TestRoutingPresetApi:
    def test_create_preset_with_fiery_options(self, client, api_auth_headers):
        from apps.routing.models import RoutingPreset

        payload = {
            "name": "13x19 Text API",
            "printer_queue": "fiery_hold",
            "copies": 2,
            "fiery_options": {
                "EFMediaType": "CoatedMatteOffset",
                "InputSlot": "Tray3",
            },
            "extra_lpr_options": "",
            "active": True,
        }
        response = client.post(
            "/api/routing/presets",
            payload,
            content_type="application/json",
            **api_auth_headers,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["fiery_options"] == payload["fiery_options"]
        assert body["copies"] == 2
        assert body["active"] is True
        for dead_field in ("duplex", "color_mode", "media_type", "media_size", "tray"):
            assert dead_field not in body
        preset = RoutingPreset.objects.get(pk=body["id"])
        assert preset.fiery_options == payload["fiery_options"]

    def test_list_presets_returns_fiery_options(self, client, api_auth_headers):
        from apps.routing.models import RoutingPreset

        RoutingPreset.objects.create(
            name="Listed Preset",
            printer_queue="fiery_hold",
            copies=3,
            fiery_options={"EFDuplex": "TopTop", "InputSlot": "Tray1"},
            extra_lpr_options="sides=two-sided-long-edge",
        )
        response = client.get("/api/routing/presets", **api_auth_headers)
        assert response.status_code == 200
        body = next(
            preset for preset in response.json() if preset["name"] == "Listed Preset"
        )
        assert body["fiery_options"] == {
            "EFDuplex": "TopTop",
            "InputSlot": "Tray1",
        }
        assert body["extra_lpr_options"] == "sides=two-sided-long-edge"
        assert "duplex" not in body
        assert "color_mode" not in body

    def test_preset_options_metadata(self, client, api_auth_headers):
        response = client.get("/api/routing/presets/options", **api_auth_headers)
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


class TestRoutingPresetAdminAndDuplicate:
    def test_duplicate_preset_copies_used_fields(self, client):
        from apps.routing.models import RoutingPreset

        preset = RoutingPreset.objects.create(
            name="Duplicate Me",
            printer_queue="fiery_hold",
            copies=3,
            fiery_options={"EFMediaType": "Plain", "InputSlot": "Tray2"},
            extra_lpr_options="sides=two-sided-long-edge",
            active=False,
        )
        response = client.post(f"/presets/{preset.pk}/duplicate/")
        assert response.status_code == 302
        copy = RoutingPreset.objects.get(name="Duplicate Me (copy)")
        assert copy.printer_queue == preset.printer_queue
        assert copy.copies == 3
        assert copy.fiery_options == preset.fiery_options
        assert copy.fiery_options is not preset.fiery_options
        assert copy.extra_lpr_options == preset.extra_lpr_options
        assert copy.active is False

    def test_import_export_omits_dead_fields(self):
        from apps.routing.admin import RoutingPresetAdmin
        from apps.routing.models import RoutingPreset

        preset = RoutingPreset.objects.create(
            name="Export Me", fiery_options={"EFMediaType": "Plain"}
        )
        exported = RoutingPresetAdmin.obj_to_dict(None, preset)
        assert set(exported) == {
            "name",
            "printer_queue",
            "copies",
            "fiery_options",
            "extra_lpr_options",
            "active",
        }
        action, message = RoutingPresetAdmin.dict_to_obj(
            None,
            {
                "name": "Imported Preset",
                "duplex": "duplex_long",
                "color_mode": "grayscale",
                "media_type": "Coated",
                "media_size": "13x19",
                "tray": "Tray4",
                "fiery_options": {"EFDuplex": "TopTop"},
            },
            False,
        )
        assert action == "created"
        assert message is None
        imported = RoutingPreset.objects.get(name="Imported Preset")
        assert imported.fiery_options == {"EFDuplex": "TopTop"}
