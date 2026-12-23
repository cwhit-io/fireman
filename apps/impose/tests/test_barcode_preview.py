"""Code 39 barcode preview geometry and warnings on the admin preview SVG."""

from __future__ import annotations

import pytest

from apps.cutter.preview import build_cutter_preview_payload
from apps.impose.barcode import (
    BARCODE_BLOCK_HEIGHT_PT,
    BARCODE_BLOCK_WIDTH_PT,
    QUIET_ZONE_PT,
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
        "barcode_x": "0.5",
        "barcode_y": "0.5",
    }
    values.update(overrides)
    return values


def test_preview_draws_real_code39_pattern_at_spec_dimensions():
    scale = _scale()
    payload = build_cutter_preview_payload(
        _barcode_values(barcode_width="0.5", barcode_height="0.5")
    )
    svg = payload["svg"]
    assert 'data-barcode="*0066*"' in svg
    assert svg.count('class="barcode-bar"') == 30
    assert "Code 39 *0066*" in svg
    assert not any("Barcode" in warning for warning in payload["warnings"])

    block_x_px = 0.5 * scale
    block_y_px = (SHEET_H_IN - 0.5 - BARCODE_BLOCK_HEIGHT_PT / 72.0) * scale
    block_w_px = BARCODE_BLOCK_WIDTH_PT / 72.0 * scale
    block_h_px = BARCODE_BLOCK_HEIGHT_PT / 72.0 * scale
    assert (
        f'class="barcode-block" x="{block_x_px:.2f}" y="{block_y_px:.2f}" '
        f'width="{block_w_px:.2f}" height="{block_h_px:.2f}"'
    ) in svg

    # Bars start after the 3 mm quiet zone and are 6 mm tall.
    first_bar_x_px = (0.5 + QUIET_ZONE_PT / 72.0) * scale
    assert (f'class="barcode-bar" x="{first_bar_x_px:.2f}" y="{block_y_px:.2f}"') in svg


def test_preview_ignores_stale_barcode_width_and_height_values():
    small = build_cutter_preview_payload(
        _barcode_values(barcode_width="0.5", barcode_height="0.5")
    )
    huge = build_cutter_preview_payload(
        _barcode_values(barcode_width="4", barcode_height="2")
    )
    assert small["svg"] == huge["svg"]


def test_preview_warns_when_barcode_block_extends_off_sheet():
    payload = build_cutter_preview_payload(
        _barcode_values(barcode_x="12.8", barcode_y="0.5")
    )
    warnings = " ".join(payload["warnings"])
    assert "extends off the sheet" in warnings
    assert "extends off the sheet" in payload["svg"]


def test_preview_warns_when_barcode_block_overlaps_cell_trim():
    payload = build_cutter_preview_payload(
        _barcode_values(barcode_x="1.0", barcode_y="9.0")
    )
    warnings = " ".join(payload["warnings"])
    assert "overlaps the trim area" in warnings
    assert "overlaps the trim area" in payload["svg"]


def test_preview_skips_bars_for_invalid_job_number_and_warns():
    payload = build_cutter_preview_payload(
        _barcode_values(duplo_code="ABC", barcode_x="0.5", barcode_y="0.5")
    )
    svg = payload["svg"]
    assert 'class="barcode-bar"' not in svg
    assert "not a valid job number" in " ".join(payload["warnings"])
    assert "not a valid job number" in svg


def test_preview_omits_barcode_when_print_barcode_off():
    payload = build_cutter_preview_payload(
        _barcode_values(print_barcode="0", barcode_x="0.5", barcode_y="0.5")
    )
    assert 'class="barcode"' not in payload["svg"]
    assert not any("Barcode" in warning for warning in payload["warnings"])
