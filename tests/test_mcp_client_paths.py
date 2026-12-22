"""Verify the MCP client/server speak the Option A product-option API.

Retired ImpositionTemplate/PrinterProfile names survive only as deprecated
aliases (lane G compat): old list/read paths map onto products/stock presets,
and retired action parameters produce clear guidance errors, never 500s.
"""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_client_module():
    path = ROOT / "mcp" / "fireman_mcp" / "client.py"
    spec = importlib.util.spec_from_file_location("fireman_mcp_client_optiona", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_client_uses_product_option_paths_and_params(monkeypatch):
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

    client.list_products()
    client.get_product(3)
    client.upload_pdf(
        filename="a.pdf",
        content=b"%PDF-1.4\n%%EOF",
        product_id=3,
        cutter_profile_id=7,
        paper_stock_id=9,
    )
    client.impose_job(
        "job-1", product_id=3, cutter_profile_id=7, paper_stock_id=9, duplex="simplex"
    )
    client.send_job("job-1", duplex="simplex")

    get_paths = [path for method, path, _ in calls if method == "GET"]
    assert get_paths == [
        "/api/impose/products",
        "/api/impose/products/3",
    ]
    upload = next(
        params
        for method, path, params in calls
        if method == "POST" and "upload" in path
    )
    assert upload["product_id"] == 3
    assert upload["cutter_profile_id"] == 7
    assert upload["paper_stock_id"] == 9
    assert "printer_profile_id" not in upload
    assert "template_id" not in upload
    impose = next(
        params
        for method, path, params in calls
        if method == "POST" and "/impose" in path
    )
    assert impose["product_id"] == 3
    assert impose["cutter_profile_id"] == 7
    assert impose["paper_stock_id"] == 9
    assert impose["duplex"] == "simplex"
    send = next(
        params for method, path, params in calls if method == "POST" and "/send" in path
    )
    assert send == {"duplex": "simplex"}


def test_client_deprecated_aliases_hit_stock_preset_path(monkeypatch):
    module = _load_client_module()
    client = module.FiremanClient(base_url="http://example.test")
    calls = []

    def fake_get(path, params=None):
        calls.append(path)
        return []

    client.get = fake_get

    client.list_stock_presets()
    client.list_printer_profiles()
    client.list_presets()

    assert calls == [
        "/api/routing/printer-profiles",
        "/api/routing/printer-profiles",
        "/api/routing/printer-profiles",
    ]


def test_server_exposes_product_tools_and_deprecated_aliases():
    server = (ROOT / "mcp" / "fireman_mcp" / "server.py").read_text()
    # Option A tools.
    assert "def fireman_list_products" in server
    assert "product_id" in server
    assert "cutter_profile_id" in server
    assert "paper_stock_id" in server
    # Deprecated aliases kept for old clients (lane G compat).
    assert "def fireman_list_imposition_templates" in server
    assert "def fireman_list_printer_profiles" in server
    assert "def fireman_list_presets" in server
    # Retired action parameters are accepted but refused with guidance.
    assert "_retired_param_error" in server
    assert "template_id: int = 0" in server
    assert "printer_profile_id: int = 0" in server
    assert "impose_template_id: int = 0" in server
    assert '"side_effects": "none"' in server
    # No active code path may still send retired params to the API.
    assert "routing_preset_id" not in server
