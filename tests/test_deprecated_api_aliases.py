"""Deprecated legacy API aliases (lane G compat).

ImpositionTemplate/PrinterProfile are retired, but old endpoint paths must
never 500 or dangle: list/read map onto Product / PaperStock presets, and
create returns 410 with guidance.
"""

from decimal import Decimal

import pytest

pytestmark = pytest.mark.django_db


def _product(**fields):
    from apps.cutter.models import CutterProfile
    from apps.impose.models import Product

    defaults = {
        "name": "5 × 7 in",
        "final_width": Decimal("360.000"),
        "final_height": Decimal("504.000"),
    }
    defaults.update(fields)
    product = Product.objects.create(**defaults)
    # Products with zero derived options are excluded from the API, so give
    # each product a valid cutter profile on the seeded 13×19 stock.
    CutterProfile.objects.create(
        name=f"API Cutter for {product.pk}",
        sheet_width=Decimal("936.000"),
        sheet_height=Decimal("1368.000"),
        cut_width=product.final_width,
        cut_height=product.final_height,
        columns=1,
        rows=1,
    )
    return product


def _stock(**fields):
    from apps.estimates.models import PaperStock

    defaults = {
        "key": "test-stock",
        "name": "Test Stock",
        "fiery_pcmid": "test-stock-pcmid",
    }
    defaults.update(fields)
    return PaperStock.objects.create(**defaults)


class TestImposeTemplateAliases:
    def test_list_requires_auth(self, client):
        assert client.get("/api/impose/templates").status_code == 401

    def test_list_maps_to_products(self, client, api_auth_headers):
        product = _product()
        _product(
            name="Inactive",
            final_width=Decimal("432.000"),
            final_height=Decimal("648.000"),
            is_active=False,
        )
        response = client.get("/api/impose/templates", **api_auth_headers)
        assert response.status_code == 200
        body = response.json()
        assert product.pk in [item["id"] for item in body]
        # Same payload as the canonical product list (active products only).
        products = client.get("/api/impose/products", **api_auth_headers).json()
        assert body == products

    def test_read_maps_to_product(self, client, api_auth_headers):
        product = _product()
        response = client.get(f"/api/impose/templates/{product.pk}", **api_auth_headers)
        assert response.status_code == 200
        assert response.json()["id"] == product.pk

    def test_read_missing_product_is_404_with_guidance(self, client, api_auth_headers):
        response = client.get("/api/impose/templates/9999", **api_auth_headers)
        assert response.status_code == 404
        assert "retired" in response.json()["detail"]

    def test_create_is_410_with_guidance(self, client, api_auth_headers):
        response = client.post("/api/impose/templates", **api_auth_headers)
        assert response.status_code == 410
        assert "retired" in response.json()["detail"]

    def test_zero_option_product_excluded_from_list_and_read(
        self, client, api_auth_headers
    ):
        from apps.impose.models import Product

        zero = Product.objects.create(
            name="Zero Option",
            final_width=Decimal("111.000"),
            final_height=Decimal("111.000"),
        )
        listed = client.get("/api/impose/products", **api_auth_headers)
        assert zero.pk not in [item["id"] for item in listed.json()]
        assert (
            client.get(
                f"/api/impose/products/{zero.pk}", **api_auth_headers
            ).status_code
            == 404
        )
        assert (
            client.get(
                f"/api/impose/templates/{zero.pk}", **api_auth_headers
            ).status_code
            == 404
        )


class TestRoutingPrinterProfileAliases:
    def test_list_requires_auth(self, client):
        assert client.get("/api/routing/printer-profiles").status_code == 401

    def test_list_maps_to_active_stock_presets(self, client, api_auth_headers):
        stock = _stock(printer_queue="fiery_hold", hold=True)
        inactive = _stock(key="inactive-stock", name="Inactive", active=False)
        for path in ("/api/routing/printer-profiles", "/api/routing/presets"):
            response = client.get(path, **api_auth_headers)
            assert response.status_code == 200
            body = response.json()
            ids = [item["id"] for item in body]
            assert stock.pk in ids
            assert inactive.pk not in ids
            preset = next(item for item in body if item["id"] == stock.pk)
            assert preset["key"] == "test-stock"
            assert preset["printer_queue"] == "fiery_hold"
            assert preset["hold"] is True
            assert preset["active"] is True

    def test_create_is_410_with_guidance(self, client, api_auth_headers):
        response = client.post("/api/routing/printer-profiles", **api_auth_headers)
        assert response.status_code == 410
        assert "retired" in response.json()["detail"]
