"""Ember Code 39 barcode encoder and vector PDF stream tests."""

from __future__ import annotations

import re

import pytest

from apps.impose import barcode


def test_spec_dimensions_and_points_conversion():
    assert barcode.BAR_HEIGHT_MM == pytest.approx(6.0)
    assert barcode.NARROW_MM == pytest.approx(0.35)
    assert barcode.WIDE_MM == pytest.approx(0.875)
    assert barcode.INTER_CHARACTER_GAP_MM == pytest.approx(0.35)
    assert barcode.QUIET_ZONE_MM == pytest.approx(3.0)
    assert barcode.SYMBOL_WIDTH_MM == pytest.approx(30.1)
    assert barcode.BARCODE_BLOCK_WIDTH_MM == pytest.approx(36.1)
    assert barcode.BARCODE_BLOCK_HEIGHT_MM == pytest.approx(6.0)

    assert barcode.BAR_HEIGHT_PT == pytest.approx(17.0079, abs=1e-4)
    assert barcode.NARROW_PT == pytest.approx(0.9921, abs=1e-4)
    assert barcode.WIDE_PT == pytest.approx(2.4803, abs=1e-4)
    assert barcode.QUIET_ZONE_PT == pytest.approx(8.5039, abs=1e-4)
    assert barcode.SYMBOL_WIDTH_PT == pytest.approx(85.3228, abs=1e-3)
    assert barcode.BARCODE_BLOCK_WIDTH_PT == pytest.approx(102.3307, abs=1e-3)
    assert barcode.BARCODE_BLOCK_HEIGHT_PT == pytest.approx(17.0079, abs=1e-4)


def test_code39_table_is_complete_and_self_consistent():
    expected_chars = set(barcode.CODE39_CHARS) | {"*"}
    assert len(barcode.CODE39_CHARS) == 43
    assert set(barcode.CODE39_PATTERNS) == expected_chars
    assert len(barcode.CODE39_PATTERNS) == 44
    patterns = list(barcode.CODE39_PATTERNS.values())
    assert len(set(patterns)) == len(patterns)
    for char, pattern in barcode.CODE39_PATTERNS.items():
        assert len(pattern) == 9, char
        assert set(pattern) <= {"0", "1"}, char
        # Every Code 39 character has exactly three wide elements.
        assert pattern.count("1") == 3, char


def test_check_character_is_modulo_43():
    assert barcode.code39_check_character("006") == "6"
    assert barcode.code39_check_character("001") == "1"
    assert barcode.code39_check_character("250") == "7"
    # Standard modulo-43 maps values 10+ to letters (0+4+9=13 -> 'D').
    assert barcode.code39_check_character("049") == "D"
    assert barcode.code39_check_character("099") == "I"


@pytest.mark.parametrize("value", [6, "6", "006", " 006 "])
def test_encode_job_number_006_includes_start_check_and_stop(value):
    assert barcode.encode_job_number(value) == "*0066*"


@pytest.mark.parametrize(
    "value", [None, "", "   ", "0", "251", "ABC", "3.5", "-1", "006x", True]
)
def test_encode_job_number_rejects_invalid_values(value):
    assert barcode.parse_job_number(value) is None
    assert barcode.normalize_job_number(value) is None
    assert barcode.encode_job_number(value) is None


def test_encode_job_number_zero_pads_job_number():
    assert barcode.encode_job_number(1) == "*0011*"
    assert barcode.encode_job_number("250") == "*2507*"


def test_symbol_elements_widths_and_inter_character_gaps():
    elements = barcode.symbol_elements("*0066*")
    # 6 characters × 9 elements + 5 narrow inter-character gaps.
    assert len(elements) == 6 * 9 + 5
    bars = [(is_bar, width) for is_bar, width in elements if is_bar]
    spaces = [(is_bar, width) for is_bar, width in elements if not is_bar]
    assert len(bars) == 6 * 5
    assert len(spaces) == 6 * 4 + 5
    total = sum(width for _, width in elements)
    assert total == pytest.approx(barcode.SYMBOL_WIDTH_PT)
    narrow = sum(
        1 for _, width in elements if width == pytest.approx(barcode.NARROW_PT)
    )
    wide = sum(1 for _, width in elements if width == pytest.approx(barcode.WIDE_PT))
    # 6 chars × 6 narrow + 5 inter-character narrow gaps; 6 × 3 wide elements.
    assert narrow == 6 * 6 + 5
    assert wide == 6 * 3


def test_bar_rects_place_bars_inside_quiet_zones_at_six_mm_height():
    block_x = 14.184
    block_y = 14.184
    rects = barcode.barcode_bar_rects("006", block_x, block_y)
    assert len(rects) == 30
    assert rects[0].x == pytest.approx(block_x + barcode.QUIET_ZONE_PT)
    assert all(rect.y == pytest.approx(block_y) for rect in rects)
    assert all(rect.height == pytest.approx(barcode.BAR_HEIGHT_PT) for rect in rects)
    assert all(
        abs(rect.width - barcode.NARROW_PT) < 1e-9
        or abs(rect.width - barcode.WIDE_PT) < 1e-9
        for rect in rects
    )
    last = rects[-1]
    block_right = block_x + barcode.BARCODE_BLOCK_WIDTH_PT
    assert last.x + last.width == pytest.approx(block_right - barcode.QUIET_ZONE_PT)
    # Right quiet zone remains blank: no bar extends into the final 3 mm.
    assert all(
        rect.x + rect.width <= block_right - barcode.QUIET_ZONE_PT + 1e-9
        for rect in rects
    )
    assert barcode.barcode_bar_rects("999", block_x, block_y) == []


def test_pdf_stream_draws_black_vector_rects_for_006():
    stream = barcode.barcode_pdf_stream("006", 18.0, 18.0)
    assert stream.startswith(b"q\n")
    assert stream.endswith(b"Q")
    assert b"0 g" in stream
    assert b"% Code 39 *0066*" in stream
    rects = re.findall(rb"([0-9.]+) ([0-9.]+) ([0-9.]+) ([0-9.]+) re f", stream)
    assert len(rects) == 30
    x0, y0, w0, h0 = (float(value) for value in rects[0])
    assert x0 == pytest.approx(18.0 + barcode.QUIET_ZONE_PT, abs=1e-4)
    assert y0 == pytest.approx(18.0, abs=1e-4)
    assert w0 == pytest.approx(barcode.NARROW_PT, abs=1e-4)
    assert h0 == pytest.approx(barcode.BAR_HEIGHT_PT, abs=1e-4)
    # No TIFF/image XObject dependency in the stream itself.
    assert b"/Bc0" not in stream
    assert b"Do" not in stream
    assert barcode.barcode_pdf_stream("ABC", 18.0, 18.0) == b""
    assert barcode.barcode_pdf_stream(None, 18.0, 18.0) == b""
