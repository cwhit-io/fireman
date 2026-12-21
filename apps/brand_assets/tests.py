import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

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
