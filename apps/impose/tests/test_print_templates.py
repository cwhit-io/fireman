from decimal import Decimal

import pytest
from django.urls import reverse

from apps.impose.models import PrintSize, ProductCategory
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


def test_preview_box_keeps_proportions_within_56px():
    landscape = PrintSize(name="L", width=Decimal("252"), height=Decimal("144"))
    assert landscape.preview_box == (56, 32)

    portrait = PrintSize(name="P", width=Decimal("144"), height=Decimal("252"))
    assert portrait.preview_box == (32, 56)

    degenerate = PrintSize(name="D", width=Decimal("0"), height=Decimal("0"))
    assert degenerate.preview_box == (56, 56)


@pytest.mark.django_db
def test_print_templates_page_shows_category_icons_and_counts(client):
    postcards = ProductCategory.objects.create(name="Postcard")
    bookmarks = ProductCategory.objects.create(name="Bookmark")
    PrintSize.objects.create(
        name="4x6 Postcard",
        width=Decimal("288"),
        height=Decimal("432"),
        size_type=PrintSize.SizeType.CUT,
        category=postcards,
    )
    PrintSize.objects.create(
        name="2x6 Bookmark",
        width=Decimal("144"),
        height=Decimal("432"),
        size_type=PrintSize.SizeType.CUT,
        category=bookmarks,
    )

    response = client.get(reverse("impose:print_templates"))

    assert response.status_code == 200
    body = response.content.decode()
    # Both categories get their icon in the sidebar and in the card headers.
    assert body.count('d="M21.75 6.75v10.5') >= 2  # postcard icon path
    assert body.count('d="M17.593 3.322c1.1.128') >= 2  # bookmark icon path
    # Total count shown on the "All" button (migrations seed sizes too, so ask the DB).
    total = PrintSize.objects.filter(
        size_type__in=[PrintSize.SizeType.CUT, PrintSize.SizeType.BOTH],
        is_published=True,
    ).count()
    assert f'<span class="text-xs tabular-nums opacity-70">{total}</span>' in body
    # Shape preview is sized to the real proportions (4x6 portrait -> 37x56).
    assert "width: 37px; height: 56px;" in body
