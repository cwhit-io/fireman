"""Code 39 barcode preview geometry, Duplo zone, and warnings on the SVG."""

from __future__ import annotations

import re

import pytest

from apps.cutter.preview import build_cutter_preview_payload
from apps.impose.barcode import (
    BARCODE_BLOCK_HEIGHT_PT,
    BARCODE_BLOCK_WIDTH_PT,
    DUPLO_LEAD_ZONE_MAX_MM,
    DUPLO_LEAD_ZONE_MIN_MM,
    DUPLO_RIGHT_ZONE_MAX_MM,
    DUPLO_RIGHT_ZONE_MIN_MM,
    QUIET_ZONE_PT,
    barcode_block_metrics,
    barcode_block_position_for_edges,
    default_barcode_block_position,
)

pytestmark = pytest.mark.django_db

SHEET_W_IN = 13.0
SHEET_H_IN = 19.0


def _scale():
    return min(560.0 / SHEET_W_IN, 420.0 / SHEET_H_IN)


def _barcode_values(**overrides):
    values = {
        "name": "Barcode Preview Profile",
        "duplo_code": "006",
        "sheet_width": str(SHEET_W_IN),
        "sheet_height": str(SHEET_H_IN),
        "cut_width": "3.5",
        "cut_height": "2",
        "bleed": "0.125",
        "columns": "3",
        "rows": "2",
        "print_barcode": "1",
    }
    values.update(overrides)
    return values


def _half_page_006_values(**overrides):
    """Synthetic 1×2 half-page profile with only 6.35 mm lead clearance."""
    values = {
        "name": "Half Page 006",
        "duplo_code": "006",
        "sheet_width": "12",
        "sheet_height": "18",
        "cut_width": "11",
        "cut_height": "8.5",
        "bleed": "0",
        "columns": "1",
        "rows": "2",
        "gutter_horizontal": "0",
        "gutter_vertical": "0.25",
        "margin_top": "0.25",
        "margin_right": "0.497",
        "margin_bottom": "0.5",
        "margin_left": "0.503",
        "print_barcode": "1",
    }
    values.update(overrides)
    return values


def test_preview_draws_duplo_zone_and_auto_placed_code39_at_spec_dimensions():
    scale = _scale()
    payload = build_cutter_preview_payload(_barcode_values())
    svg = payload["svg"]
    assert 'class="duplo-barcode-zone"' in svg
    assert 'data-barcode="*0066*"' in svg
    assert 'data-placement="auto"' in svg
    assert svg.count('class="barcode-bar"') == 30
    assert "Code 39 *0066* (auto)" in svg
    assert not any("Barcode" in warning for warning in payload["warnings"])

    zone_x = (SHEET_W_IN - DUPLO_RIGHT_ZONE_MAX_MM / 25.4) * scale
    zone_y = (DUPLO_LEAD_ZONE_MIN_MM / 25.4) * scale
    zone_w = (DUPLO_RIGHT_ZONE_MAX_MM - DUPLO_RIGHT_ZONE_MIN_MM) / 25.4 * scale
    zone_h = (DUPLO_LEAD_ZONE_MAX_MM - DUPLO_LEAD_ZONE_MIN_MM) / 25.4 * scale
    assert (
        f'class="duplo-barcode-zone" x="{zone_x:.2f}" y="{zone_y:.2f}" '
        f'width="{zone_w:.2f}" height="{zone_h:.2f}"'
    ) in svg

    sheet_w_pt = SHEET_W_IN * 72.0
    sheet_h_pt = SHEET_H_IN * 72.0
    default_x, default_y = default_barcode_block_position(sheet_w_pt, sheet_h_pt)
    block_x_px = default_x / 72.0 * scale
    block_y_px = (sheet_h_pt - (default_y + BARCODE_BLOCK_HEIGHT_PT)) / 72.0 * scale
    block_w_px = BARCODE_BLOCK_WIDTH_PT / 72.0 * scale
    block_h_px = BARCODE_BLOCK_HEIGHT_PT / 72.0 * scale
    assert (
        f'class="barcode-block" x="{block_x_px:.2f}" y="{block_y_px:.2f}" '
        f'width="{block_w_px:.2f}" height="{block_h_px:.2f}"'
    ) in svg

    first_bar_x_px = (default_x + QUIET_ZONE_PT) / 72.0 * scale
    assert (f'class="barcode-bar" x="{first_bar_x_px:.2f}" y="{block_y_px:.2f}"') in svg


def test_preview_ignores_stale_barcode_width_and_height_values():
    small = build_cutter_preview_payload(
        _barcode_values(barcode_width="0.5", barcode_height="0.5")
    )
    huge = build_cutter_preview_payload(
        _barcode_values(barcode_width="4", barcode_height="2")
    )
    assert small["svg"] == huge["svg"]


def test_preview_uses_compliant_stored_position_without_warning():
    scale = _scale()
    sheet_w_pt = SHEET_W_IN * 72.0
    sheet_h_pt = SHEET_H_IN * 72.0
    block_x, block_y = barcode_block_position_for_edges(
        sheet_w_pt,
        sheet_h_pt,
        right_edge_mm=27.0,
        lead_edge_mm=4.0,
    )
    metrics = barcode_block_metrics(block_x, block_y, sheet_w_pt, sheet_h_pt)
    assert metrics["in_duplo_zone"] is True
    payload = build_cutter_preview_payload(
        _barcode_values(
            barcode_x=f"{block_x / 72.0:.6f}",
            barcode_y=f"{block_y / 72.0:.6f}",
        )
    )
    svg = payload["svg"]
    assert 'data-placement="stored"' in svg
    assert svg.count('class="barcode-bar"') == 30
    assert not any("Barcode" in warning for warning in payload["warnings"])
    match = re.search(r'class="barcode-block" x="([0-9.]+)" y="([0-9.]+)"', svg)
    assert match is not None
    assert float(match.group(1)) == pytest.approx(block_x / 72.0 * scale, abs=0.02)
    assert float(match.group(2)) == pytest.approx(
        (sheet_h_pt - (block_y + BARCODE_BLOCK_HEIGHT_PT)) / 72.0 * scale,
        abs=0.02,
    )


def test_preview_warns_stored_legacy_off_zone_and_uses_auto_placement():
    payload = build_cutter_preview_payload(
        _barcode_values(barcode_x="0.5", barcode_y="0.5")
    )
    svg = payload["svg"]
    warnings = " ".join(payload["warnings"])
    assert "Stored barcode position is not usable" in warnings
    assert "outside the Duplo zone" in warnings
    assert 'data-placement="auto"' in svg
    assert svg.count('class="barcode-bar"') == 30


def test_preview_warns_off_sheet_stored_position():
    payload = build_cutter_preview_payload(
        _barcode_values(barcode_x="12.8", barcode_y="0.5")
    )
    warnings = " ".join(payload["warnings"])
    assert "extends off-sheet" in warnings
    # The layout still has clear lead waste, so the effective preview is auto.
    assert 'data-placement="auto"' in payload["svg"]


def test_preview_warns_overlap_trim_for_stored_position():
    payload = build_cutter_preview_payload(
        _barcode_values(barcode_x="1.0", barcode_y="9.0")
    )
    warnings = " ".join(payload["warnings"])
    assert "overlaps cell trim/artwork" in warnings
    assert 'data-placement="auto"' in payload["svg"]


def test_preview_refuses_barcode_when_lead_waste_is_insufficient():
    payload = build_cutter_preview_payload(_half_page_006_values())
    svg = payload["svg"]
    warnings = " ".join(payload["warnings"])
    assert "insufficient clear lead waste" in warnings
    assert "6.3 mm" in warnings or "6.4 mm" in warnings
    assert "Barcode placement refused" in svg
    assert 'data-placement="refused"' in svg
    assert 'class="barcode-bar"' not in svg
    assert 'class="barcode-block"' in svg


def test_preview_can_still_show_compliant_auto_for_half_page_when_lead_allows():
    # Give the 006 sheet enough lead waste (>= 11 mm) -> canonical auto works.
    payload = build_cutter_preview_payload(
        _half_page_006_values(rows="1", margin_top="0.5", margin_bottom="0.5")
    )
    svg = payload["svg"]
    assert 'data-placement="auto"' in svg
    assert svg.count('class="barcode-bar"') == 30
    assert not any("Barcode" in warning for warning in payload["warnings"])


def test_preview_skips_bars_for_invalid_job_number_and_warns():
    payload = build_cutter_preview_payload(_barcode_values(duplo_code="ABC"))
    svg = payload["svg"]
    assert 'class="barcode-bar"' not in svg
    assert "not a valid job number" in " ".join(payload["warnings"])
    assert "not a valid job number" in svg


def test_preview_omits_barcode_when_print_barcode_off():
    payload = build_cutter_preview_payload(_barcode_values(print_barcode="0"))
    assert 'class="barcode"' not in payload["svg"]
    assert not any("Barcode" in warning for warning in payload["warnings"])
