from decimal import Decimal

import pytest
from django.urls import reverse

from apps.cutter.models import CutterProfile
from apps.impose.models import ImpositionTemplate, Size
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
def test_public_template_pdf_download_works_for_size(client):
    """Legacy Size-keyed PDF URL keeps working for existing bookmarks."""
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
