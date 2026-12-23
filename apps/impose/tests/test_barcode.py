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


# ── Duplo DC-646 placement semantics ──────────────────────────────────────


def test_duplo_manual_constants_and_canonical_auto_position():
    assert barcode.DUPLO_LEAD_ZONE_MIN_MM == pytest.approx(3.0)
    assert barcode.DUPLO_LEAD_ZONE_MAX_MM == pytest.approx(20.0)
    assert barcode.DUPLO_RIGHT_ZONE_MIN_MM == pytest.approx(25.0)
    assert barcode.DUPLO_RIGHT_ZONE_MAX_MM == pytest.approx(60.0)
    assert barcode.DUPLO_MIN_BAR_HEIGHT_MM == pytest.approx(4.0)
    assert barcode.DUPLO_MIN_THIN_WIDTH_MM == pytest.approx(0.254)
    assert barcode.MIN_CLEAR_LEAD_WASTE_MM == pytest.approx(9.0)

    block_x, block_y = barcode.default_barcode_block_position(936.0, 1368.0)
    metrics = barcode.barcode_block_metrics(block_x, block_y, 936.0, 1368.0)
    assert metrics["lead_edge_top_mm"] == pytest.approx(5.0)
    assert metrics["lead_edge_bottom_mm"] == pytest.approx(11.0)
    assert metrics["right_edge_right_mm"] == pytest.approx(25.0)
    assert metrics["right_edge_left_mm"] == pytest.approx(55.1)
    assert metrics["block_width"] == pytest.approx(barcode.BARCODE_BLOCK_WIDTH_PT)
    assert metrics["block_height"] == pytest.approx(barcode.BARCODE_BLOCK_HEIGHT_PT)
    assert metrics["block_in_sheet"] is True
    assert metrics["in_duplo_zone"] is True
    # The 3 mm quiet zones sit outside the printed-symbol zone but inside the
    # sheet and remain blank.
    assert metrics["block_x"] == pytest.approx(936.0 - 58.1 * barcode.MM_TO_PT)
    assert metrics["block_y"] == pytest.approx(1368.0 - 11.0 * barcode.MM_TO_PT)
    assert (936.0 - metrics["block_right"]) * 25.4 / 72 == pytest.approx(22.0)


def test_duplo_zone_direction_and_range_checks():
    sheet_w, sheet_h = 936.0, 1368.0
    # Inside the zone (bars right 27 mm from right, top 4 mm from lead).
    inside_x, inside_y = barcode.barcode_block_position_for_edges(
        sheet_w, sheet_h, right_edge_mm=27.0, lead_edge_mm=4.0
    )
    assert barcode.barcode_placement_issues(inside_x, inside_y, sheet_w, sheet_h) == []

    # Bars at 65 mm from right -> outside 25–60 zone.
    far_x, far_y = barcode.barcode_block_position_for_edges(
        sheet_w, sheet_h, right_edge_mm=65.0, lead_edge_mm=4.0
    )
    issues = barcode.barcode_placement_issues(far_x, far_y, sheet_w, sheet_h)
    assert any("from the right edge" in issue for issue in issues)

    # Bars top 2 mm from lead -> outside 3–20 zone.
    low_x, low_y = barcode.barcode_block_position_for_edges(
        sheet_w, sheet_h, right_edge_mm=25.0, lead_edge_mm=2.0
    )
    issues = barcode.barcode_placement_issues(low_x, low_y, sheet_w, sheet_h)
    assert any("from the lead edge" in issue for issue in issues)

    # Bars bottom would be 21 mm from lead -> outside 3–20 zone.
    high_x, high_y = barcode.barcode_block_position_for_edges(
        sheet_w, sheet_h, right_edge_mm=25.0, lead_edge_mm=15.0
    )
    issues = barcode.barcode_placement_issues(high_x, high_y, sheet_w, sheet_h)
    assert any("from the lead edge" in issue for issue in issues)


def test_stored_position_used_only_when_compliant():
    sheet_w, sheet_h = 936.0, 1368.0
    stored_x, stored_y = barcode.barcode_block_position_for_edges(
        sheet_w, sheet_h, right_edge_mm=27.0, lead_edge_mm=4.0
    )
    placement = barcode.resolve_barcode_placement(
        sheet_w, sheet_h, stored_x=stored_x, stored_y=stored_y
    )
    assert placement.available is True
    assert placement.source == "stored"
    assert placement.block_x == pytest.approx(stored_x)
    assert placement.block_y == pytest.approx(stored_y)
    assert placement.warnings == ()

    # Legacy 5 mm-from-left/bottom coordinates are rejected and auto-placed.
    legacy = barcode.resolve_barcode_placement(
        sheet_w, sheet_h, stored_x=14.184, stored_y=14.184
    )
    assert legacy.available is True
    assert legacy.source == "auto"
    assert legacy.block_x == pytest.approx(
        barcode.default_barcode_block_position(sheet_w, sheet_h)[0]
    )
    assert legacy.block_y == pytest.approx(
        barcode.default_barcode_block_position(sheet_w, sheet_h)[1]
    )
    assert legacy.warnings
    assert "Stored barcode position is not usable" in legacy.warnings[0]

    partial = barcode.resolve_barcode_placement(
        sheet_w, sheet_h, stored_x=stored_x, stored_y=None
    )
    assert partial.available is True
    assert partial.source == "auto"
    assert any("Only one of barcode_x/barcode_y" in w for w in partial.warnings)


def test_auto_placement_falls_back_within_zone_and_refuses_insufficient_lead():
    sheet_w, sheet_h = 936.0, 1368.0
    # Artwork top at 10 mm from lead: canonical (bottom 11 mm) overlaps, but
    # a compliant 3 mm-top position (bottom 9 mm) clears the artwork.
    clearance_10mm = 10.0 * barcode.MM_TO_PT
    artwork_10 = [
        (
            0.0,
            sheet_h - clearance_10mm - 300.0,
            sheet_w,
            300.0,
        )
    ]
    placement = barcode.resolve_barcode_placement(
        sheet_w, sheet_h, artwork_rects=artwork_10
    )
    assert placement.available is True
    assert placement.source == "auto"
    metrics = barcode.barcode_block_metrics(
        placement.block_x, placement.block_y, sheet_w, sheet_h
    )
    assert metrics["lead_edge_top_mm"] == pytest.approx(3.0)
    assert metrics["lead_edge_bottom_mm"] == pytest.approx(9.0)
    assert (
        barcode.barcode_block_overlaps_artwork(
            placement.block_x, placement.block_y, artwork_10
        )
        is False
    )

    # 006-style layout: only 6.35 mm clear lead waste -> impossible to fit a
    # 6 mm bar inside the 3–20 mm lead zone without touching artwork.
    clearance_006 = 6.35 * barcode.MM_TO_PT
    artwork_006 = [(0.0, sheet_h - clearance_006 - 300.0, sheet_w, 300.0)]
    refused = barcode.resolve_barcode_placement(
        sheet_w,
        sheet_h,
        artwork_rects=artwork_006,
        stored_x=14.184,
        stored_y=14.184,
    )
    assert refused.available is False
    assert refused.source == "unavailable"
    joined = " ".join(refused.reasons)
    assert "insufficient clear lead waste" in joined
    assert "6.3 mm" in joined
    assert "Stored barcode position rejected" in joined


def test_stored_position_inside_zone_but_overlapping_artwork_is_rejected():
    sheet_w, sheet_h = 936.0, 1368.0
    stored_x, stored_y = barcode.barcode_block_position_for_edges(
        sheet_w, sheet_h, right_edge_mm=27.0, lead_edge_mm=4.0
    )
    # Artwork overlapping the stored block's left edge; the canonical auto
    # placement is 2 mm further right and clears it.
    artwork = [(stored_x - 5.0, stored_y, 7.0, barcode.BARCODE_BLOCK_HEIGHT_PT)]
    placement = barcode.resolve_barcode_placement(
        sheet_w,
        sheet_h,
        artwork_rects=artwork,
        stored_x=stored_x,
        stored_y=stored_y,
    )
    # Auto may find another clear spot (artifact only covers stored x range,
    # not the canonical x range), so stored must be rejected with a warning.
    assert placement.warnings
    assert "overlaps cell trim/artwork" in placement.warnings[0]
    assert placement.available is True
    assert placement.source == "auto"
    assert (
        barcode.barcode_block_overlaps_artwork(
            placement.block_x, placement.block_y, artwork
        )
        is False
    )


def test_artwork_rects_from_cells_expands_trim_by_bleed():
    from types import SimpleNamespace

    cells = [
        SimpleNamespace(
            trim_left=20.0, trim_bottom=30.0, trim_width=100.0, trim_height=50.0
        )
    ]
    assert barcode.artwork_rects_from_cells(cells, bleed=5.0) == [
        (15.0, 25.0, 110.0, 60.0)
    ]
