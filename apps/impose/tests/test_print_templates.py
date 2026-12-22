from decimal import Decimal

import pytest
from django.urls import reverse

from apps.cutter.models import CutterProfile
from apps.impose.models import ImpositionTemplate, ProductCategory, Size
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
def test_template_preview_box_uses_the_cut_size_shape():
    cut, _ = Size.objects.get_or_create(
        width=Decimal("252"), height=Decimal("144"), defaults={"name": "Card"}
    )
    sheet, _ = Size.objects.get_or_create(
        width=Decimal("936"), height=Decimal("1368"), defaults={"name": "Sheet"}
    )
    profile = CutterProfile.objects.create(
        name="Preview Profile", sheet_size=sheet, cut_size=cut, columns=1, rows=1
    )
    template = ImpositionTemplate.objects.create(
        name="Preview Template", cutter_profile=profile
    )
    assert template.preview_box == (36, 21)


@pytest.mark.django_db
def test_template_preview_box_uses_cut_dimensions_without_a_named_size():
    sheet, _ = Size.objects.get_or_create(
        width=Decimal("936"), height=Decimal("1368"), defaults={"name": "Sheet"}
    )
    cut, _ = Size.objects.get_or_create(
        width=Decimal("396"), height=Decimal("612"), defaults={"name": "Cut"}
    )
    profile = CutterProfile.objects.create(
        name="Preview Profile 2", sheet_size=sheet, cut_size=cut, columns=1, rows=1
    )
    template = ImpositionTemplate.objects.create(
        name="Preview Template 2", cutter_profile=profile
    )
    assert template.preview_box == (23, 36)


@pytest.mark.django_db
def test_print_templates_page_is_a_grouped_list_with_icons_and_counts(client):
    postcards = ProductCategory.objects.create(name="Postcard")
    bookmarks = ProductCategory.objects.create(name="Bookmark")
    Size.objects.create(
        name="4x6 Postcard",
        width=Decimal("288"),
        height=Decimal("432"),
        size_type=Size.SizeType.CUT,
        category=postcards,
    )
    Size.objects.create(
        name="2x6 Bookmark",
        width=Decimal("144"),
        height=Decimal("432"),
        size_type=Size.SizeType.CUT,
        category=bookmarks,
    )

    response = client.get(reverse("impose:print_templates"))

    assert response.status_code == 200
    body = response.content.decode()
    # Each category heading carries its icon.
    assert body.count('d="M21.75 6.75v10.5') >= 1  # postcard icon path
    assert body.count('d="M17.593 3.322c1.1.128') >= 1  # bookmark icon path
    # Total count shown on the "All" pill (migrations seed sizes too, so ask the DB).
    total = Size.objects.filter(
        size_type__in=[Size.SizeType.CUT, Size.SizeType.BOTH],
        is_published=True,
    ).count()
    assert f"All<small>{total}</small>" in body
    assert "Postcard<small>1</small>" in body
    # Shape preview is sized to the real proportions (4x6 portrait -> 24x36).
    assert "width: 24px; height: 36px;" in body
    # Search text covers name, category, and size so the box can filter rows.
    assert 'data-search="4x6 postcard postcard 4 × 6 in"' in body
    assert 'id="template-search"' in body


@pytest.mark.django_db
def test_print_templates_page_skips_unpublished_sheet_and_fallback_sizes(client):
    Size.objects.create(
        name="Unpublished Cut",
        width=Decimal("999"),
        height=Decimal("999"),
        size_type=Size.SizeType.CUT,
        is_published=False,
    )
    Size.objects.create(
        name="Published Sheet Only",
        width=Decimal("998"),
        height=Decimal("998"),
        size_type=Size.SizeType.SHEET,
        is_published=True,
    )
    response = client.get(reverse("impose:print_templates"))
    body = response.content.decode()
    assert "Unpublished Cut" not in body
    assert "Published Sheet Only" not in body


@pytest.mark.django_db
def test_public_template_pdf_download_works_for_size(client):
    size = Size.objects.create(
        name="4x6 Postcard",
        width=Decimal("288"),
        height=Decimal("432"),
        size_type=Size.SizeType.CUT,
        is_published=True,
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
