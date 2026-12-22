from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import ProductCategory, Size
from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db


def _size(name, width, height):
    size, _ = Size.objects.get_or_create(
        width=Decimal(width),
        height=Decimal(height),
        defaults={"name": name},
    )
    return size


def test_size_unifies_dimensions_and_carries_presentation_metadata():
    category = ProductCategory.objects.create(name="Postcard")
    sheet = _size("13 × 19 in", "936", "1368")
    assert sheet.label == "13 × 19 in"
    assert sheet.width_in == 13.0
    assert sheet.height_in == 19.0
    assert sheet.preview_box == (25, 36)

    sheet.size_type = Size.SizeType.SHEET
    sheet.category = category
    sheet.canva_template_url = "https://canva.example/template"
    sheet.is_published = True
    sheet.full_clean()
    sheet.save()
    sheet.refresh_from_db()
    assert sheet.size_type == Size.SizeType.SHEET
    assert sheet.category_id == category.pk
    assert sheet.canva_template_url == "https://canva.example/template"
    assert sheet.is_published is True


def test_size_resize_validates_linked_cutter_profile_grid():
    sheet = _size("13 × 19 in", "936", "1368")
    cut = _size("4 × 6 in", "288", "432")
    CutterProfile.objects.create(
        name="Resize Guard", sheet_size=sheet, cut_size=cut, columns=3, rows=4
    )
    sheet.width = Decimal("600")
    sheet.height = Decimal("600")
    with pytest.raises(ValidationError) as exc:
        sheet.full_clean()
    assert "Cannot resize Size" in str(exc.value)


def test_cutter_profile_grid_must_fit_sheet_including_bleed_and_gutters():
    sheet = _size("13 × 19 in", "936", "1368")
    cut = _size("3.5 × 2 in", "252", "144")
    profile = CutterProfile(
        name="Valid Grid",
        duplo_code="003",
        sheet_size=sheet,
        cut_size=cut,
        bleed=Decimal("9"),
        columns=3,
        rows=8,
    )
    profile.full_clean()

    overflow = CutterProfile(
        name="Overflow",
        sheet_size=sheet,
        cut_size=cut,
        bleed=Decimal("9"),
        columns=4,
        rows=8,
    )
    with pytest.raises(ValidationError) as exc:
        overflow.full_clean()
    assert "columns" in exc.value.message_dict

    # Gutters count toward the grid footprint.
    gutter_overflow = CutterProfile(
        name="Gutter Overflow",
        sheet_size=sheet,
        cut_size=cut,
        bleed=Decimal("9"),
        columns=3,
        rows=8,
        gutter_horizontal=Decimal("100"),
    )
    with pytest.raises(ValidationError) as exc:
        gutter_overflow.full_clean()
    assert "columns" in exc.value.message_dict


def test_cutter_profile_validation_rejects_negative_geometry_and_nonlist_lines():
    sheet = _size("Letter", "612", "792")
    cut = _size("Half", "306", "396")
    profile = CutterProfile(
        name="Bad Geometry",
        sheet_size=sheet,
        cut_size=cut,
        bleed=Decimal("-1"),
        crease_lines={"not": "a list"},
    )
    with pytest.raises(ValidationError) as exc:
        profile.full_clean()
    errors = exc.value.message_dict
    assert "bleed" in errors
    assert "crease_lines" in errors


def test_cutter_profile_sheet_matches_paper_stock():
    sheet = _size("13 × 19 in", "936", "1368")
    other = _size("12 × 18 in", "864", "1296")
    cut = _size("4 × 6 in", "288", "432")
    profile = CutterProfile(name="Profile", sheet_size=sheet, cut_size=cut)
    matching_stock = PaperStock(
        key="matching-stock",
        name="13×19 60# Test",
        kind=PaperStock.Kind.SHEET,
        sheet_size=sheet,
    )
    other_stock = PaperStock(
        key="other-stock",
        name="12×18 60# Test",
        kind=PaperStock.Kind.SHEET,
        sheet_size=other,
    )
    assert profile.sheet_matches_paper_stock(matching_stock) is True
    assert profile.sheet_matches_paper_stock(other_stock) is False
    assert profile.sheet_matches_paper_stock(None) is False


def test_printer_profile_defaults_and_paper_stock_link():
    sheet = _size("13 × 19 in", "936", "1368")
    stock = PaperStock.objects.create(
        key="printer-stock", name="13×19 Test", sheet_size=sheet
    )
    profile = PrinterProfile.objects.create(
        name="13x19 Test Profile", paper_stock=stock
    )
    assert profile.active is True
    assert profile.copies == 1
    assert profile.duplex == PrinterProfile.Duplex.AUTO
    assert profile.color_mode == PrinterProfile.ColorMode.AUTO
    assert profile.hold is True
    assert profile.paper_stock_id == stock.pk
    assert str(profile) == "13x19 Test Profile"
    assert stock.printer_profiles.count() == 1
