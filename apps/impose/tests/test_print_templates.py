from decimal import Decimal

import pytest
from django.urls import reverse

from apps.impose.models import Product
from apps.impose.views import _category_icon


@pytest.mark.parametrize(
    "name, icon",
    [
        ("Bookmark", "bookmark"),
        ("Postcards", "postcard"),
        ("Postcard", "postcard"),
        ("Poster", "poster"),
        ("Business Card", "card"),
        ("Letter", "document"),
        ("Flyer", "document"),
        ("Stickers", "default"),
        (None, "default"),
    ],
)
def test_category_icon_keyword_match(name, icon):
    assert _category_icon(name) == icon


def test_preview_box_keeps_proportions_within_36px():
    landscape = Product(
        name="L", final_width=Decimal("252"), final_height=Decimal("144")
    )
    assert landscape.preview_box == (36, 21)

    portrait = Product(
        name="P", final_width=Decimal("144"), final_height=Decimal("252")
    )
    assert portrait.preview_box == (21, 36)

    degenerate = Product(name="D", final_width=Decimal("0"), final_height=Decimal("0"))
    assert degenerate.preview_box == (36, 36)


@pytest.mark.django_db
def test_product_preview_box_uses_the_final_size_shape():
    product = Product.objects.create(
        name="Card",
        final_width=Decimal("252"),
        final_height=Decimal("144"),
    )
    assert product.preview_box == (36, 21)


@pytest.mark.django_db
def test_product_preview_box_portrait_shape():
    product, _ = Product.objects.get_or_create(
        final_width=Decimal("396"),
        final_height=Decimal("612"),
        defaults={"name": "Cut"},
    )
    assert product.preview_box == (23, 36)


def test_legacy_size_keyed_pdf_url_redirects_to_products_page(client):
    """Bookmarked Size-keyed PDF URLs redirect instead of 404ing (Size retired)."""
    response = client.get(
        reverse(
            "impose:template_pdf",
            kwargs={"pk": 1, "orientation": "portrait"},
        )
    )
    assert response.status_code == 302
    assert response.url == reverse("impose:print_templates")
