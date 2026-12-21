import json
import os
import stat
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from .engine import EmberEngineError, render_svg_to_pdf, render_svg_to_png
from .models import BrandAsset, BrandAssetCategory, BrandColor

pytestmark = pytest.mark.django_db

SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
    b'<rect width="10" height="10" fill="#123456"/></svg>'
)


def _make_asset(name="Ember Logo", category=None, **kwargs):
    return BrandAsset.objects.create(
        name=name,
        category=category,
        svg_file=SimpleUploadedFile(f"{name}.svg", SVG, content_type="image/svg+xml"),
        **kwargs,
    )


class TestPublicAccess:
    def test_page_is_public(self, client):
        assert client.get(reverse("brand_assets:index")).status_code == 200

    def test_download_is_public(self, client):
        asset = _make_asset()
        url = reverse("brand_assets:download", args=[asset.pk])
        response = client.get(url, {"format": "svg", "variant": "color"})
        assert response.status_code == 200
        assert response["Content-Type"] == "image/svg+xml"

    def test_preview_svg_is_public_without_debug_media(self, client, settings):
        settings.DEBUG = False
        asset = _make_asset()
        url = reverse("brand_assets:preview", args=[asset.pk])
        response = client.get(url)
        assert response.status_code == 200
        assert response["Content-Type"] == "image/svg+xml"
        assert "Content-Disposition" not in response
        assert b"<svg" in response.content


class TestBrandAssetsJson:
    def test_returns_json_index(self, client):
        category = BrandAssetCategory.objects.create(name="Logos", order=1)
        asset = _make_asset(category=category, description="Primary mark")
        BrandColor.objects.create(
            name="Ember Red", hex_value="#FF0000", cmyk_label="C:0 M:100 Y:100 K:0"
        )

        response = client.get(reverse("brand_assets:index_json"))

        assert response.status_code == 200
        assert response["Content-Type"] == "application/json"
        payload = json.loads(response.content)
        assert payload["name"] == "Ember Brand Assets"
        assert payload["assets"][0]["name"] == asset.name
        assert payload["assets"][0]["category"] == "Logos"
        assert payload["assets"][0]["svg"] == (
            f"http://testserver{reverse('brand_assets:preview', args=[asset.pk])}"
        )
        assert payload["assets"][0]["downloads"]["svg"]["color"].startswith("http://")
        assert payload["colors"][0]["hex"] == "#FF0000"
        assert payload["colors"][0]["cmyk"] == "C:0 M:100 Y:100 K:0"

    def test_empty_index(self, client):
        response = client.get(reverse("brand_assets:index_json"))
        payload = json.loads(response.content)
        assert payload["assets"] == []
        assert payload["colors"] == []


class TestBrandAssetsLlmsTxt:
    def test_returns_plain_text(self, client):
        category = BrandAssetCategory.objects.create(name="Logos", order=1)
        _make_asset(category=category, description="Primary mark")
        BrandColor.objects.create(name="Ember Red", hex_value="#FF0000")

        response = client.get(reverse("brand_assets:llms_txt"))

        assert response.status_code == 200
        assert response["Content-Type"] == "text/plain; charset=utf-8"
        body = response.content.decode()
        assert body.startswith("# Ember Brand Assets")
        assert "Primary mark" in body
        assert "http://testserver/brand-assets/" in body
        assert "/brand-assets/index.json" in body
        assert "/download/?format=svg&variant=color" in body
        assert "Ember Red: #FF0000" in body

    def test_empty_state(self, client):
        response = client.get(reverse("brand_assets:llms_txt"))
        assert b"No brand assets are currently published." in response.content


class TestColorPalettes:
    def test_page_separates_athletic_colors(self, client):
        BrandColor.objects.create(name="Ember Red", hex_value="#FF0000", order=1)
        BrandColor.objects.create(
            name="Court Teal",
            hex_value="#008080",
            palette=BrandColor.Palette.ATHLETIC,
            order=2,
        )

        body = client.get(reverse("brand_assets:index")).content.decode()

        main_heading = body.index(">Brand Colors<")
        athletic_heading = body.index(">Athletic Colors<")
        assert body.index("Ember Red") < athletic_heading
        assert body.index("Court Teal") > athletic_heading
        assert main_heading < athletic_heading

    def test_no_athletic_section_when_none_defined(self, client):
        BrandColor.objects.create(name="Ember Red", hex_value="#FF0000")

        body = client.get(reverse("brand_assets:index")).content.decode()

        assert ">Athletic Colors<" not in body

    def test_json_includes_palette(self, client):
        BrandColor.objects.create(name="Ember Red", hex_value="#FF0000")
        BrandColor.objects.create(
            name="Court Teal",
            hex_value="#008080",
            palette=BrandColor.Palette.ATHLETIC,
        )

        payload = json.loads(client.get(reverse("brand_assets:index_json")).content)
        palettes = {c["name"]: c["palette"] for c in payload["colors"]}

        assert palettes == {"Ember Red": "main", "Court Teal": "athletic"}

    def test_llms_txt_lists_athletic_colors_separately(self, client):
        BrandColor.objects.create(name="Ember Red", hex_value="#FF0000")
        BrandColor.objects.create(
            name="Court Teal",
            hex_value="#008080",
            palette=BrandColor.Palette.ATHLETIC,
        )

        body = client.get(reverse("brand_assets:llms_txt")).content.decode()

        assert "## Brand Colours" in body
        assert "## Athletic Colours" in body
        assert body.index("Ember Red") < body.index("## Athletic Colours")
        assert body.index("Court Teal") > body.index("## Athletic Colours")


class TestColorPreviewInDarkMode:
    def test_color_preview_is_marked_for_dark_theme_override(self, client):
        category = BrandAssetCategory.objects.create(name="Logos", order=1)
        asset = _make_asset(category=category)

        body = client.get(reverse("brand_assets:index")).content.decode()

        assert 'class="ba-preview' in body
        assert f'id="ba-box-{asset.pk}"' in body
        assert 'data-variant="color"' in body


def _write_fake_ember_engine(tmp_path: Path) -> Path:
    """Create a tiny executable script speaking the ember-engine CLI contract."""
    script = tmp_path / "fake-ember-engine"
    script.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        "cmd = sys.argv[1]\n"
        "args = sys.argv[2:]\n"
        "in_path = pathlib.Path(args[args.index('--input') + 1])\n"
        "out_path = pathlib.Path(args[args.index('--output') + 1])\n"
        "raw = in_path.read_bytes()\n"
        "if b'FAIL_ME' in raw:\n"
        "    print(json.dumps({'ok': False, 'error': {'code': 'SVG_PARSE_ERROR', 'message': 'forced failure'}}), file=sys.stderr)\n"
        "    sys.exit(1)\n"
        "if cmd == 'svg2png':\n"
        "    scale = args[args.index('--scale') + 1]\n"
        "    out_path.write_bytes(b'\\x89PNG\\r\\n\\x1a\\nSCALE=' + scale.encode() + b':' + raw[:20])\n"
        "    print(json.dumps({'ok': True, 'command': 'svg2png'}))\n"
        "elif cmd == 'svg2pdf':\n"
        "    out_path.write_bytes(b'%PDF-1.7\\n' + raw[:20])\n"
        "    print(json.dumps({'ok': True, 'command': 'svg2pdf'}))\n"
        "else:\n"
        "    sys.exit(2)\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


def _compiled_rust_engine_bin() -> Path | None:
    repo_root = Path(__file__).resolve().parent.parent.parent
    for profile in ("release", "debug"):
        candidate = (
            repo_root / "crates" / "ember-engine" / "target" / profile / "ember-engine"
        )
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


class TestEmberEngineShim:
    def test_defaults_to_cairosvg_when_flag_unset(self, client, settings):
        settings.EMBER_ENGINE_BIN = ""
        calls: list[tuple[str, bytes, float | None]] = []

        fake_cairo = types.ModuleType("cairosvg")

        def fake_svg2png(*, bytestring, scale=1.0):
            calls.append(("png", bytestring, scale))
            return b"\x89PNG\r\n\x1a\nCAIRO"

        def fake_svg2pdf(*, bytestring):
            calls.append(("pdf", bytestring, None))
            return b"%PDF-1.4\nCAIRO"

        fake_cairo.svg2png = fake_svg2png
        fake_cairo.svg2pdf = fake_svg2pdf

        asset = _make_asset()
        url = reverse("brand_assets:download", args=[asset.pk])

        with patch.dict(sys.modules, {"cairosvg": fake_cairo}):
            png_resp = client.get(url, {"format": "png", "variant": "color"})
            pdf_resp = client.get(url, {"format": "pdf", "variant": "black"})

        assert png_resp.status_code == 200
        assert png_resp["Content-Type"] == "image/png"
        assert png_resp.content == b"\x89PNG\r\n\x1a\nCAIRO"

        assert pdf_resp.status_code == 200
        assert pdf_resp["Content-Type"] == "application/pdf"
        assert pdf_resp.content == b"%PDF-1.4\nCAIRO"

        assert calls[0][0] == "png"
        assert calls[0][2] == pytest.approx(3.125)
        assert calls[1][0] == "pdf"
        assert b"#000000" in calls[1][1]

    def test_uses_ember_engine_subprocess_when_enabled(
        self, client, settings, tmp_path
    ):
        fake_bin = _write_fake_ember_engine(tmp_path)
        settings.EMBER_ENGINE_BIN = str(fake_bin)

        asset = _make_asset()
        url = reverse("brand_assets:download", args=[asset.pk])

        png_resp = client.get(url, {"format": "png", "variant": "white"})
        assert png_resp.status_code == 200
        assert png_resp["Content-Type"] == "image/png"
        assert png_resp.content.startswith(b"\x89PNG\r\n\x1a\nSCALE=3.125:")

        pdf_resp = client.get(url, {"format": "pdf", "variant": "color"})
        assert pdf_resp.status_code == 200
        assert pdf_resp["Content-Type"] == "application/pdf"
        assert pdf_resp.content.startswith(b"%PDF-1.7\n")

    def test_parses_structured_json_error_from_engine(self, settings, tmp_path):
        fake_bin = _write_fake_ember_engine(tmp_path)
        settings.EMBER_ENGINE_BIN = str(fake_bin)

        with pytest.raises(EmberEngineError) as exc_info:
            render_svg_to_png(b"<svg>FAIL_ME</svg>", scale=2.0)

        assert exc_info.value.code == "SVG_PARSE_ERROR"
        assert "forced failure" in str(exc_info.value)

    def test_missing_engine_binary_raises_clear_error(self, settings):
        settings.EMBER_ENGINE_BIN = "/nonexistent/path/to/ember-engine"

        with pytest.raises(EmberEngineError) as exc_info:
            render_svg_to_pdf(SVG)

        assert exc_info.value.code == "ENGINE_NOT_FOUND"

    def test_real_compiled_rust_engine_if_present(self, client, settings):
        engine_bin = _compiled_rust_engine_bin()
        if engine_bin is None:
            pytest.skip("compiled crates/ember-engine binary not present")

        settings.EMBER_ENGINE_BIN = str(engine_bin)
        asset = _make_asset()
        url = reverse("brand_assets:download", args=[asset.pk])

        png_resp = client.get(url, {"format": "png", "variant": "color"})
        assert png_resp.status_code == 200
        assert png_resp["Content-Type"] == "image/png"
        assert png_resp.content.startswith(b"\x89PNG\r\n\x1a\n")

        pdf_resp = client.get(url, {"format": "pdf", "variant": "black"})
        assert pdf_resp.status_code == 200
        assert pdf_resp["Content-Type"] == "application/pdf"
        assert pdf_resp.content.startswith(b"%PDF-")

    def test_download_catches_ember_engine_error_without_500(
        self, client, settings, tmp_path
    ):
        fake_bin = _write_fake_ember_engine(tmp_path)
        settings.EMBER_ENGINE_BIN = str(fake_bin)
        asset = BrandAsset.objects.create(
            name="Broken Logo",
            svg_file=SimpleUploadedFile(
                "broken.svg", b"<svg>FAIL_ME</svg>", content_type="image/svg+xml"
            ),
        )
        url = reverse("brand_assets:download", args=[asset.pk])

        for fmt in ("png", "pdf"):
            resp = client.get(url, {"format": fmt, "variant": "color"})
            assert resp.status_code == 502
            assert resp["Content-Type"] == "application/json"
            payload = json.loads(resp.content)
            assert payload["code"] == "SVG_PARSE_ERROR"
            assert "error" in payload

    def test_download_closes_svg_file_handle(self, client):
        asset = _make_asset()
        url = reverse("brand_assets:download", args=[asset.pk])
        opened_handles = []
        orig_open = asset.svg_file.__class__.open

        def tracking_open(self, mode="r"):
            fh = orig_open(self, mode)
            opened_handles.append(fh)
            return fh

        with patch.object(asset.svg_file.__class__, "open", tracking_open):
            resp = client.get(url, {"format": "svg", "variant": "color"})

        assert resp.status_code == 200
        assert len(opened_handles) == 1
        assert opened_handles[0].closed


class TestOrderedAssetsQueryCount:
    def test_json_and_llms_txt_avoid_n_plus_1_queries(
        self, client, django_assert_num_queries
    ):
        for i in range(4):
            cat = BrandAssetCategory.objects.create(name=f"Category {i}", order=i)
            for j in range(3):
                _make_asset(name=f"Asset {i}-{j}", category=cat, order=j)
        _make_asset(name="Uncategorised", category=None, order=1)

        # 4 fixed queries: categories, prefetched assets (with category JOIN),
        # uncategorised assets, brand colors — independent of asset count.
        with django_assert_num_queries(4):
            json_resp = client.get(reverse("brand_assets:index_json"))
        assert json_resp.status_code == 200
        assert len(json.loads(json_resp.content)["assets"]) == 13

        with django_assert_num_queries(4):
            llms_resp = client.get(reverse("brand_assets:llms_txt"))
        assert llms_resp.status_code == 200
        assert b"Category 3" in llms_resp.content
