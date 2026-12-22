"""Verify the MCP client/server speak the Stage 2b PrinterProfile API."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_client_module():
    path = ROOT / "mcp" / "fireman_mcp" / "client.py"
    spec = importlib.util.spec_from_file_location("fireman_mcp_client_stage2b", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_client_uses_printer_profile_paths_and_params(monkeypatch):
    module = _load_client_module()
    client = module.FiremanClient(base_url="http://example.test")
    calls = []

    def fake_get(path, params=None):
        calls.append(("GET", path, params))
        return []

    def fake_post(path, *, json=None, data=None, files=None, params=None):
        calls.append(("POST", path, params))
        return {"ok": True}

    client.get = fake_get
    client.post = fake_post

    client.list_printer_profiles()
    client.list_presets()
    client.upload_pdf(
        filename="a.pdf",
        content=b"%PDF-1.4\n%%EOF",
        printer_profile_id=4,
        template_id=7,
        paper_stock_id=9,
    )
    client.send_job("job-1", printer_profile_id=4, duplex="simplex")

    get_paths = [path for method, path, _ in calls if method == "GET"]
    assert get_paths == [
        "/api/routing/printer-profiles",
        "/api/routing/printer-profiles",
    ]
    upload = next(
        params
        for method, path, params in calls
        if method == "POST" and "upload" in path
    )
    assert upload["printer_profile_id"] == 4
    assert upload["template_id"] == 7
    assert upload["paper_stock_id"] == 9
    assert "routing_preset_id" not in upload
    send = next(
        params for method, path, params in calls if method == "POST" and "/send" in path
    )
    assert send["printer_profile_id"] == 4
    assert send["duplex"] == "simplex"
    assert "routing_preset_id" not in send


def test_server_exposes_printer_profile_tools_not_legacy_model_fields():
    server = (ROOT / "mcp" / "fireman_mcp" / "server.py").read_text()
    assert "def fireman_list_printer_profiles" in server
    assert "def fireman_list_presets" in server  # deprecated alias
    assert "routing_preset_id" not in server
    assert "printer_profile_id" in server
    assert "job.routing_preset" not in server
