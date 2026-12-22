"""Public /templates/ page driven by published Products (Option A refactor).

The page lists Product rows (one per final cut size) grouped by category.
Size rows, cutter profiles, paper stocks, and unpublished/inactive products
must never leak onto it.
"""

from decimal import Decimal

import pytest
from django.core.files.base import ContentFile
from django.urls import reverse

from apps.cutter.models import CutterProfile
from apps.impose.models import Product, ProductCategory, Size

TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _pt(inches):
    return (Decimal(str(inches)) * 72).quantize(Decimal("0.001"))


def make_product(name, width_in, height_in, **kwargs):
    return Product.objects.create(
        name=name,
        final_width=_pt(width_in),
        final_height=_pt(height_in),
        **kwargs,
    )


@pytest.mark.django_db
def test_published_products_grouped_by_category_with_counts_and_icons(client):
    bookmarks = ProductCategory.objects.create(name="Bookmark")
    postcards = ProductCategory.objects.create(name="Postcard")
    make_product(
        "Long Strip",
        2,
        6,
        category=bookmarks,
        canva_template_url="https://canva.example/bookmark",
    )
    make_product("Wide Card", 6, 4, category=postcards)
    make_product("Square Thing", 4, 4, category=postcards)
    make_product("Odd Leftover", 3, 5)  # no category → grouped under "Other"

    response = client.get(reverse("impose:print_templates"))

    assert response.status_code == 200
    body = response.content.decode()
    # Every published product renders with its final-size label.
    for name in ("Long Strip", "Wide Card", "Square Thing", "Odd Leftover"):
        assert name in body
    assert "2 × 6 in" in body
    assert "6 × 4 in" in body
    # Pills carry per-group counts and the grand total.
    assert "All<small>4</small>" in body
    assert "Bookmark<small>1</small>" in body
    assert "Postcard<small>2</small>" in body
    assert "Other<small>1</small>" in body
    # Named categories sort alphabetically; uncategorised products come last.
    assert (
        body.index("Bookmark<small>")
        < body.index("Postcard<small>")
        < body.index("Other<small>")
    )
    # Category headings carry their icons.
    assert 'd="M17.593 3.322c1.1.128' in body  # bookmark icon path
    assert 'd="M21.75 6.75v10.5' in body  # postcard icon path


@pytest.mark.django_db
def test_unpublished_and_inactive_products_are_excluded(client):
    make_product("Visible Product", 4, 6)
    make_product("Hidden Draft", 5, 7, is_published=False)
    make_product("Retired Product", 3, 4, is_active=False)
    make_product("Unpublished Retired", 2, 3, is_published=False, is_active=False)

    response = client.get(reverse("impose:print_templates"))

    assert response.status_code == 200
    body = response.content.decode()
    assert "Visible Product" in body
    assert "Hidden Draft" not in body
    assert "Retired Product" not in body
    assert "Unpublished Retired" not in body
    assert "All<small>1</small>" in body


@pytest.mark.django_db
def test_page_is_driven_by_products_not_size_rows(client):
    # A published cut Size must not render: the page lists Products only.
    Size.objects.create(
        name="Legacy Published Size",
        width=Decimal("288"),
        height=Decimal("432"),
        size_type=Size.SizeType.CUT,
        is_published=True,
    )
    make_product("Real Product", 4, 6)

    body = client.get(reverse("impose:print_templates")).content.decode()

    assert "Real Product" in body
    assert "Legacy Published Size" not in body


@pytest.mark.django_db
def test_thumbnail_image_rendered_when_present(client):
    product = make_product("Pictured Product", 4, 6)
    product.thumbnail.save("thumb.png", ContentFile(TINY_PNG), save=True)

    body = client.get(reverse("impose:print_templates")).content.decode()

    assert f'<img src="{product.thumbnail.url}"' in body
    # No proportional-shape fallback for a product that has a thumbnail.
    assert "width: 24px; height: 36px;" not in body


@pytest.mark.django_db
def test_shape_fallback_when_no_thumbnail(client):
    make_product("Plain Product", 4, 6)  # 4x6 portrait → 24x36 preview box

    body = client.get(reverse("impose:print_templates")).content.decode()

    assert "Plain Product" in body
    assert "width: 24px; height: 36px;" in body


@pytest.mark.django_db
def test_canva_link_only_when_url_present(client):
    make_product(
        "With Canva", 4, 6, canva_template_url="https://canva.example/design/abc"
    )
    make_product("No Canva", 5, 7)

    body = client.get(reverse("impose:print_templates")).content.decode()

    assert 'href="https://canva.example/design/abc"' in body
    # Exactly one Canva button; the header copy mentions Canva as plain text.
    assert body.count("noopener noreferrer") == 1


@pytest.mark.django_db
def test_pdf_dropdown_links_use_product_urls(client):
    product = make_product("Linked Product", 4, 6)

    body = client.get(reverse("impose:print_templates")).content.decode()

    for orientation in ("portrait", "landscape"):
        url = reverse(
            "impose:product_template_pdf",
            kwargs={"pk": product.pk, "orientation": orientation},
        )
        assert f'href="{url}"' in body
    # No legacy Size-keyed download links on the page anymore.
    assert f'href="/templates/{product.pk}/download/' not in body


@pytest.mark.django_db
@pytest.mark.parametrize("orientation", ["portrait", "landscape"])
def test_product_pdf_download(client, orientation):
    product = make_product("Downloadable Product", 4, 6)

    response = client.get(
        reverse(
            "impose:product_template_pdf",
            kwargs={"pk": product.pk, "orientation": orientation},
        )
    )

    assert response.status_code == 200
    assert response["Content-Type"] == "application/pdf"
    assert response.content.startswith(b"%PDF")
    assert (
        f"Downloadable_Product_{orientation}_template.pdf"
        in response["Content-Disposition"]
    )


@pytest.mark.django_db
def test_product_pdf_rejects_unpublished_inactive_and_bad_orientation(client):
    published = make_product("Pub Product", 4, 6)
    draft = make_product("Draft Product", 5, 7, is_published=False)
    retired = make_product("Retired Product", 3, 4, is_active=False)

    def get(pk, orientation="portrait"):
        return client.get(
            reverse(
                "impose:product_template_pdf",
                kwargs={"pk": pk, "orientation": orientation},
            )
        )

    assert get(published.pk).status_code == 200
    assert get(draft.pk).status_code == 404
    assert get(retired.pk).status_code == 404
    assert get(published.pk, "sideways").status_code == 404
    assert get(999999).status_code == 404


@pytest.mark.django_db
def test_empty_state_when_no_products_published(client):
    make_product("Draft Only", 4, 6, is_published=False)

    response = client.get(reverse("impose:print_templates"))

    assert response.status_code == 200
    assert "No products published yet." in response.content.decode()


@pytest.mark.django_db
def test_search_and_filter_attributes(client):
    category = ProductCategory.objects.create(name="Square Card")
    make_product("NameTag", 4, 4, category=category)

    body = client.get(reverse("impose:print_templates")).content.decode()

    assert 'data-search="nametag square card 4 × 4 in"' in body
    assert 'data-cat="Square Card"' in body
    assert 'id="template-search"' in body
    assert "data-row" in body


@pytest.mark.django_db
def test_no_cutter_duplo_or_internal_notes_exposed(client):
    profile = CutterProfile.objects.create(
        name="S13_SECRET_24up_Duplo", duplo_code="ZZ999XX"
    )
    make_product(
        "Public Product",
        4,
        6,
        default_cutter_profile=profile,
        notes="internal note text",
    )

    body = client.get(reverse("impose:print_templates")).content.decode()

    assert "Public Product" in body
    assert "S13_SECRET_24up_Duplo" not in body
    assert "ZZ999XX" not in body
    assert "internal note text" not in body
