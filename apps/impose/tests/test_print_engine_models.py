from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import ImpositionTemplate, PrintSize, Size
from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db


def _size(name, width, height):
    size, _ = Size.objects.get_or_create(
        width=Decimal(width),
        height=Decimal(height),
        defaults={"name": name},
    )
    return size


def test_size_unifies_dimensions_and_validates_uniqueness():
    sheet = _size("13 × 19 in", "936", "1368")
    assert sheet.label == "13 × 19 in"
    assert sheet.width_in == 13.0
    assert sheet.height_in == 19.0
    assert sheet.preview_box == (25, 36)

    ps = PrintSize.objects.create(
        name="Mapped Sheet",
        width=Decimal("936.000"),
        height=Decimal("1368.000"),
        size_type=PrintSize.SizeType.SHEET,
        size=sheet,
    )
    assert ps.size_id == sheet.pk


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


def test_paper_stock_validation_kind_rules_and_negative_price():
    sheet = _size("13 × 19 in", "936", "1368")
    sheet_stock = PaperStock(
        key="sheet-stock",
        name="13×19 Test",
        kind=PaperStock.Kind.SHEET,
        sheet_size=sheet,
        price_per_m=Decimal("10.00"),
    )
    sheet_stock.full_clean()

    missing_size = PaperStock(
        key="missing-size", name="Sheet without size", kind=PaperStock.Kind.SHEET
    )
    with pytest.raises(ValidationError) as exc:
        missing_size.full_clean()
    assert "sheet_size" in exc.value.message_dict

    envelope = PaperStock(
        key="env-test",
        name="A-9 Test envelope",
        kind=PaperStock.Kind.ENVELOPE,
        sheet_size=None,
    )
    envelope.full_clean()

    envelope_with_size = PaperStock(
        key="env-bad",
        name="A-9 Test envelope",
        kind=PaperStock.Kind.ENVELOPE,
        sheet_size=sheet,
    )
    with pytest.raises(ValidationError) as exc:
        envelope_with_size.full_clean()
    assert "sheet_size" in exc.value.message_dict

    negative = PaperStock(
        key="negative",
        name="13×19 Test",
        kind=PaperStock.Kind.SHEET,
        sheet_size=sheet,
        price_per_m=Decimal("-0.01"),
    )
    with pytest.raises(ValidationError) as exc:
        negative.full_clean()
    assert "price_per_m" in exc.value.message_dict


def test_template_pairing_rejects_cutter_profile_paper_stock_sheet_mismatch():
    sheet_13x19 = _size("13 × 19 in", "936", "1368")
    sheet_12x18 = _size("12 × 18 in", "864", "1296")
    cut = _size("4 × 6 in", "288", "432")
    profile = CutterProfile.objects.create(
        name="Pairing Profile", sheet_size=sheet_13x19, cut_size=cut
    )
    matching_stock = PaperStock.objects.create(
        key="pair-match", name="13×19 Test", sheet_size=sheet_13x19
    )
    other_stock = PaperStock.objects.create(
        key="pair-other", name="12×18 Test", sheet_size=sheet_12x18
    )

    template = ImpositionTemplate(
        name="Mismatched Pairing",
        sheet_width=Decimal("936"),
        sheet_height=Decimal("1368"),
        columns=1,
        rows=1,
        cutter_profile=profile,
        paper_stock=other_stock,
    )
    with pytest.raises(ValidationError) as exc:
        template.full_clean()
    assert "paper_stock" in exc.value.message_dict

    template.paper_stock = matching_stock
    template.full_clean()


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
