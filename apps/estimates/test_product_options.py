"""Estimates cutover tests: Product + derived-option selection (Option A).

Covers the product/option path in the estimate line form, picker context
rows, and API acceptance. All fixtures are local; no customer data and an
isolated test DB/media (pytest-django + conftest fixtures). Legacy
template-keyed lines are rewritten to product/option keys by migration
estimates/0006 (rehearsed on a dev-1 data copy).
"""

from decimal import Decimal

import pytest
from django.urls import reverse

from apps.cutter.models import CutterProfile
from apps.estimates.models import Estimate
from apps.impose.models import Product, ProductCategory, Size

pytestmark = pytest.mark.django_db

SHEET_W, SHEET_H = Decimal("936"), Decimal("1368")  # 13×19 in
CUT_W, CUT_H = Decimal("288"), Decimal("432")  # 4×6 in
STOCK_KEY = "13x19-60-omnilux"


@pytest.fixture
def product_setup(db):
    """A Product with two derived layout options on 13×19 stock."""
    category, _ = ProductCategory.objects.get_or_create(name="Postcard")
    sheet, _ = Size.objects.get_or_create(
        width=SHEET_W,
        height=SHEET_H,
        defaults={"name": "13 × 19 in", "size_type": Size.SizeType.SHEET},
    )
    cut, _ = Size.objects.get_or_create(
        width=CUT_W,
        height=CUT_H,
        defaults={"name": "4 × 6 in", "size_type": Size.SizeType.CUT},
    )
    profile_a = CutterProfile.objects.create(
        name="S13_4x6_6up_A",
        sheet_size=sheet,
        cut_size=cut,
        bleed=Decimal("0"),
        columns=3,
        rows=2,
    )
    profile_b = CutterProfile.objects.create(
        name="S13_4x6_4up_B",
        sheet_size=sheet,
        cut_size=cut,
        bleed=Decimal("0"),
        columns=2,
        rows=2,
    )
    product = Product.objects.create(
        name="4 × 6 in",
        final_width=CUT_W,
        final_height=CUT_H,
        category=category,
    )
    return {
        "category": category,
        "sheet": sheet,
        "cut": cut,
        "profile_a": profile_a,
        "profile_b": profile_b,
        "product": product,
    }


def _post(**overrides):
    data = {
        "title": "Postcards",
        "form-TOTAL_FORMS": "1",
        "form-INITIAL_FORMS": "0",
        "form-MIN_NUM_FORMS": "0",
        "form-MAX_NUM_FORMS": "1",
        "form-0-label": "",
        "form-0-finished_size": "",
        "form-0-job_type": "sheet",
        "form-0-quantity": "200",
        "form-0-stock_key": STOCK_KEY,
        "form-0-cut_stock_key": STOCK_KEY,
        "form-0-custom_stock_name": "",
        "form-0-custom_price_per_m": "",
        "form-0-sides": "1",
        "form-0-side1": "color",
        "form-0-side2": "color",
        "form-0-sheets_per_piece": "1",
        "form-0-product": "",
        "form-0-option": "",
        "form-0-pieces_per_sheet": "1",
        "form-0-spoilage_pct": "0",
        "form-0-staples_each": "0",
        "form-0-inside_pages": "8",
        "form-0-inside_stock_key": STOCK_KEY,
        "form-0-inside_side1": "color",
        "form-0-inside_side2": "color",
        "form-0-cover_pages": "0",
        "form-0-cover_stock_key": STOCK_KEY,
        "form-0-cover_side1": "color",
        "form-0-cover_side2": "color",
        "form-0-cover_custom_name": "",
        "form-0-cover_custom_price_per_m": "",
        "action": "save",
    }
    data.update(overrides)
    return data


class TestProductOptionFormPath:
    def test_product_and_option_set_copies_per_sheet(self, client, user, product_setup):
        client.force_login(user)
        response = client.post(
            reverse("estimates:new"),
            _post(
                **{
                    "form-0-category": str(product_setup["category"].pk),
                    "form-0-product": str(product_setup["product"].pk),
                    "form-0-option": str(product_setup["profile_a"].pk),
                }
            ),
        )
        assert response.status_code == 302
        line = Estimate.objects.get().lines[0]
        assert line["pieces_per_sheet"] == 6  # 3 columns × 2 rows
        assert line["product"] == str(product_setup["product"].pk)
        assert line["option"] == str(product_setup["profile_a"].pk)
        assert "template" not in line

    def test_option_is_validated_against_the_product(self, client, user, product_setup):
        # A cutter profile whose cut dims do not match the product.
        other_cut, _ = Size.objects.get_or_create(
            width=Decimal("252"),
            height=Decimal("144"),
            defaults={"name": "3.5 × 2 in", "size_type": Size.SizeType.CUT},
        )
        other = CutterProfile.objects.create(
            name="Other Product Cutter",
            sheet_size=product_setup["sheet"],
            cut_size=other_cut,
            bleed=Decimal("0"),
            columns=1,
            rows=1,
        )
        client.force_login(user)
        response = client.post(
            reverse("estimates:new"),
            _post(
                **{
                    "form-0-category": str(product_setup["category"].pk),
                    "form-0-product": str(product_setup["product"].pk),
                    "form-0-option": str(other.pk),
                }
            ),
        )
        assert response.status_code == 200
        assert b"not available for this size" in response.content
        assert Estimate.objects.count() == 0

    def test_product_with_several_groups_requires_an_option(
        self, client, user, product_setup
    ):
        client.force_login(user)
        response = client.post(
            reverse("estimates:new"),
            _post(
                **{
                    "form-0-category": str(product_setup["category"].pk),
                    "form-0-product": str(product_setup["product"].pk),
                    "form-0-option": "",
                }
            ),
        )
        assert response.status_code == 200
        assert b"Pick a layout" in response.content
        assert Estimate.objects.count() == 0

    def test_single_group_product_auto_picks_the_option(
        self, client, user, product_setup
    ):
        product_setup["profile_b"].delete()
        client.force_login(user)
        response = client.post(
            reverse("estimates:new"),
            _post(
                **{
                    "form-0-category": str(product_setup["category"].pk),
                    "form-0-product": str(product_setup["product"].pk),
                    "form-0-option": "",
                }
            ),
        )
        assert response.status_code == 302
        line = Estimate.objects.get().lines[0]
        assert line["pieces_per_sheet"] == 6
        assert line["option"] == str(product_setup["profile_a"].pk)

    def test_stock_must_fit_the_option_sheet(self, client, user, product_setup):
        client.force_login(user)
        response = client.post(
            reverse("estimates:new"),
            _post(
                **{
                    "form-0-category": str(product_setup["category"].pk),
                    "form-0-product": str(product_setup["product"].pk),
                    "form-0-option": str(product_setup["profile_a"].pk),
                    "form-0-stock_key": "8.5x11-60-omnilux",
                }
            ),
        )
        assert response.status_code == 200
        assert "prints on 13×19 stock" in response.content.decode()
        assert Estimate.objects.count() == 0

    def test_product_without_options_is_rejected(self, client, user, product_setup):
        # A product whose cutter profiles share no sheet with any active stock.
        lonely_sheet, _ = Size.objects.get_or_create(
            width=Decimal("648"),
            height=Decimal("864"),
            defaults={"name": "9 × 12 in", "size_type": Size.SizeType.SHEET},
        )
        lonely_cut, _ = Size.objects.get_or_create(
            width=Decimal("200"),
            height=Decimal("300"),
            defaults={"name": "Lonely cut", "size_type": Size.SizeType.CUT},
        )
        CutterProfile.objects.create(
            name="Lonely Cutter",
            sheet_size=lonely_sheet,
            cut_size=lonely_cut,
            bleed=Decimal("0"),
            columns=1,
            rows=1,
        )
        lonely = Product.objects.create(
            name="Lonely",
            final_width=Decimal("200"),
            final_height=Decimal("300"),
        )
        client.force_login(user)
        response = client.post(
            reverse("estimates:new"),
            _post(
                **{
                    "form-0-category": str(product_setup["category"].pk),
                    "form-0-product": str(lonely.pk),
                    "form-0-option": "",
                }
            ),
        )
        assert response.status_code == 200
        assert b"no press layout" in response.content
        assert Estimate.objects.count() == 0


class TestPickerContext:
    def test_new_page_lists_products_and_option_rows(self, client, user, product_setup):
        client.force_login(user)
        body = client.get(reverse("estimates:new")).content.decode()
        assert f'value="{product_setup["product"].pk}"' in body
        assert f'data-product="{product_setup["product"].pk}"' in body
        assert 'data-stock-size="13x19"' in body
        assert 'data-up="6"' in body
        assert "S13_4x6_6up_A" in body

    def test_products_without_options_are_not_listed(self, client, user, product_setup):
        Product.objects.create(
            name="No Options",
            final_width=Decimal("100"),
            final_height=Decimal("100"),
        )
        client.force_login(user)
        body = client.get(reverse("estimates:new")).content.decode()
        assert "No Options" not in body


class TestApiProductPath:
    def test_create_estimate_accepts_product_and_option(
        self, client, product_setup, api_auth_headers
    ):
        response = client.post(
            "/api/estimates/",
            data={
                "title": "API postcards",
                "lines": [
                    {
                        "job_type": "sheet",
                        "category": str(product_setup["category"].pk),
                        "quantity": 200,
                        "stock_key": STOCK_KEY,
                        "sides": 1,
                        "side1": "color",
                        "product": str(product_setup["product"].pk),
                        "option": str(product_setup["profile_a"].pk),
                    }
                ],
            },
            content_type="application/json",
            **api_auth_headers,
        )
        assert response.status_code == 201, response.content
        estimate = Estimate.objects.get()
        line = estimate.lines[0]
        assert line["pieces_per_sheet"] == 6
        assert line["product"] == str(product_setup["product"].pk)

    def test_options_endpoint_lists_products(
        self, client, product_setup, api_auth_headers
    ):
        response = client.get("/api/estimates/options", **api_auth_headers)
        assert response.status_code == 200
        data = response.json()
        ids = {p["id"] for p in data["products"]}
        assert product_setup["product"].pk in ids
