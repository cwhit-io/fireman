from decimal import Decimal

import pytest
from django.urls import reverse

from apps.impose.models import Product, Size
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
    landscape = Size(name="L", width=Decimal("252"), height=Decimal("144"))
    assert landscape.preview_box == (36, 21)

    portrait = Size(name="P", width=Decimal("144"), height=Decimal("252"))
    assert portrait.preview_box == (21, 36)

    degenerate = Size(name="D", width=Decimal("0"), height=Decimal("0"))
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


@pytest.mark.django_db
def test_public_template_pdf_download_works_for_size(client):
    """Legacy Size-keyed PDF URL keeps working for existing bookmarks."""
    size, _ = Size.objects.get_or_create(
        width=Decimal("288"),
        height=Decimal("432"),
        defaults={
            "name": "4x6 Postcard",
            "size_type": Size.SizeType.CUT,
            "is_published": True,
        },
    )
    response = client.get(
        reverse(
            "impose:template_pdf",
            kwargs={"pk": size.pk, "orientation": "portrait"},
        )
    )
    assert response.status_code == 200
    assert response["Content-Type"] == "application/pdf"
    assert response.content.startswith(b"%PDF")
