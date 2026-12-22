"""Crease-line overlays on the shared admin preview SVG.

Covers the line-overlay data path (payload builders -> shared SVG builder)
and the margin-aware grid placement that keeps overlays aligned with cells.
"""

import json

import pytest

from apps.cutter.preview import build_cutter_preview_payload
from apps.impose.preview import (
    build_preview_payload,
    lines_from_duplo_layout,
)

pytestmark = pytest.mark.django_db

SHEET_W_IN = 13.0
SHEET_H_IN = 19.0
CUT_W_IN = 3.5
CUT_H_IN = 2.0
BLEED_IN = 0.125


def _scale():
    return min(560.0 / SHEET_W_IN, 420.0 / SHEET_H_IN)


def _base_values(**overrides):
    values = {
        "sheet_width": str(SHEET_W_IN),
        "sheet_height": str(SHEET_H_IN),
        "cut_width": str(CUT_W_IN),
        "cut_height": str(CUT_H_IN),
        "bleed": str(BLEED_IN),
        "columns": "3",
        "rows": "2",
    }
    values.update(overrides)
    return values


def test_transverse_crease_drawn_from_lead_edge():
    scale = _scale()
    payload = build_preview_payload(
        _base_values(),
        lines=[{"kind": "crease", "orientation": "transverse", "position_in": 4.5}],
    )
    svg = payload["svg"]
    y = 4.5 * scale
    assert f'<line x1="0" y1="{y:.2f}"' in svg
    assert 'stroke-dasharray="6,3"' in svg
    assert "– – crease" in svg  # legend


def test_longitudinal_line_measured_from_right_edge():
    scale = _scale()
    payload = build_preview_payload(
        _base_values(),
        lines=[{"kind": "slit", "orientation": "longitudinal", "position_in": 1.0}],
    )
    x = (SHEET_W_IN - 1.0) * scale
    assert f'<line x1="{x:.2f}" y1="0"' in payload["svg"]


def test_lines_outside_sheet_are_skipped():
    payload = build_preview_payload(
        _base_values(),
        lines=[
            {"kind": "crease", "orientation": "transverse", "position_in": 99.0},
            {"kind": "crease", "orientation": "transverse", "position_in": -1.0},
        ],
    )
    assert "<line" not in payload["svg"]
    assert "– –" not in payload["svg"]


def test_explicit_margins_place_grid_like_engine():
    payload = build_preview_payload(
        _base_values(
            margin_left="1", margin_top="2", margin_right="0", margin_bottom="0"
        )
    )
    scale = _scale()
    # First cell's outer rect starts at the explicit margins.
    assert f'<rect x="{1.0 * scale:.2f}" y="{2.0 * scale:.2f}"' in payload["svg"]
    assert payload["metrics"]["margins"] == "L 1 · R 0.75 · T 2 · B 12.5 in"


def test_zero_margins_still_centre_grid():
    payload = build_preview_payload(_base_values())
    grid_w = 3 * (CUT_W_IN + 2 * BLEED_IN)
    grid_h = 2 * (CUT_H_IN + 2 * BLEED_IN)
    left = (SHEET_W_IN - grid_w) / 2
    top = (SHEET_H_IN - grid_h) / 2
    scale = _scale()
    assert f'<rect x="{left * scale:.2f}" y="{top * scale:.2f}"' in payload["svg"]
    assert payload["metrics"]["margins"] == "L/R 0.875 in · T/B 7.25 in"


def test_lines_from_duplo_layout_flattens_entries():
    layout = {
        "creases": [
            {"orientation": "transverse", "position_in": 2.5},
            {"orientation": "transverse", "position_in": None},
        ]
    }
    assert lines_from_duplo_layout(layout) == [
        {"kind": "crease", "orientation": "transverse", "position_in": 2.5}
    ]
    assert lines_from_duplo_layout(None) == []


def test_cutter_payload_honours_explicit_crease_override():
    values = {
        "name": "Cutter form",
        "sheet_width": "13",
        "sheet_height": "19",
        "cut_width": "3.5",
        "cut_height": "2",
        "bleed": str(BLEED_IN),
        "columns": "3",
        "rows": "2",
        "print_barcode": "0",
        "crease_lines": json.dumps([{"position_in": 5.0}]),
    }
    payload = build_cutter_preview_payload(values)
    scale = _scale()
    assert f'y1="{5.0 * scale:.2f}"' in payload["svg"]
    assert payload["svg"].count('class="cutter-line cutter-line-crease"') == 1
    assert "– – crease" in payload["svg"]


def test_cutter_payload_svg_includes_crease_overlays():
    values = {
        "name": "Cutter form",
        "sheet_width": "13",
        "sheet_height": "19",
        "cut_width": "3.5",
        "cut_height": "2",
        "bleed": str(BLEED_IN),
        "columns": "3",
        "rows": "2",
        "print_barcode": "0",
    }
    payload = build_cutter_preview_payload(values)
    assert payload["duplo"]["layout"] is not None
    # Default midpoint creases: one per row.
    assert payload["svg"].count('class="cutter-line cutter-line-crease"') == 2
    assert "– – crease" in payload["svg"]
    # The derived cutter lines (cuts and slitters) are drawn too.
    assert 'class="cutter-line cutter-line-cut"' in payload["svg"]
    assert 'class="cutter-line cutter-line-slitter"' in payload["svg"]


# ── Duplo cut-file line overlays and gutter-aware cells ─────────────────────

HALF_PAGE_W_IN = 12.0
HALF_PAGE_H_IN = 18.0
HALF_PAGE_CUT_W_IN = 11.0
HALF_PAGE_CUT_H_IN = 8.5
HALF_PAGE_GUTTER_V_IN = 0.25

HALF_PAGE_DUPLO_SETTINGS = {
    "job_name": "Synthetic_2up_Bleed",
    "slitters": [127, 2920, 0, 0, 0, 0, 0, 0],
    "cuts": [63, 2222, 2285, 4444],
    "creases": [0] * 20,
    "fold": {"fold_type": "No fold", "folds": [0, 0, 0]},
}


def _half_page_values(**overrides):
    values = {
        "name": "Synthetic Half Page Bleed",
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
        "print_barcode": "0",
        "crease_lines": [{"enabled": False}],
        "slit_lines": [],
        "perforation_lines": [],
        "duplo_settings": HALF_PAGE_DUPLO_SETTINGS,
    }
    values.update(overrides)
    return values


def _half_page_scale():
    return min(560.0 / HALF_PAGE_W_IN, 420.0 / HALF_PAGE_H_IN)


def test_half_page_bleed_preview_draws_cut_file_lines_and_gutter():
    scale = _half_page_scale()
    payload = build_cutter_preview_payload(_half_page_values())
    metrics = payload["metrics"]
    assert metrics["cut"] == "11 × 8.5 in"
    assert metrics["sheet"] == "12 × 18 in"
    assert metrics["gutters"] == "H 0 · V 0.25 in"
    assert metrics["fits"] is True
    # Grid bounds include the 0.25 in gutter between the two rows.
    assert metrics["utilization"] == "87.8%"

    duplo = payload["duplo"]
    assert duplo["line_source"] == "cut_file"
    assert payload["line_source"] == "cut_file"
    assert duplo["derived_lines_differ"] is False
    assert payload["warnings"] == []

    # Slitter positions come from the Duplo file (0.1 mm units) as 12.7 mm /
    # 292.0 mm from the right edge, and transverse cuts at the file positions.
    assert sorted(
        line["position_mm"] for line in duplo["layout"]["longitudinal_cuts"]
    ) == [12.7, 292.0]
    assert [line["units"] for line in duplo["layout"]["transverse_cuts"]] == [
        63,
        2222,
        2285,
        4444,
    ]

    svg = payload["svg"]
    for position_in in (0.5, 11.497):
        x = (HALF_PAGE_W_IN - position_in) * scale
        assert f'<line x1="{x:.2f}" y1="0"' in svg
    for position_in in (0.25, 8.75, 8.997, 17.497):
        y = position_in * scale
        assert f'<line x1="0" y1="{y:.2f}"' in svg
    assert svg.count('class="cutter-line cutter-line-slitter"') == 2
    assert svg.count('class="cutter-line cutter-line-cut"') == 4
    assert 'data-kind="slitter"' in svg
    assert 'data-kind="cut"' in svg
    assert "– – cut" in svg and "– – slitter" in svg
    assert "#dc2626" in svg and "#0f766e" in svg

    # The second row starts after the 0.25 in gutter, not at the first row's
    # bottom edge (the old preview ignored gutters and drew them touching).
    left_x = 0.503 * scale
    row0_y = 0.25 * scale
    row1_y = 9.0 * scale
    assert f'<rect x="{left_x:.2f}" y="{row0_y:.2f}"' in svg
    assert f'<rect x="{left_x:.2f}" y="{row1_y:.2f}"' in svg
    gap_px = row1_y - (row0_y + HALF_PAGE_CUT_H_IN * scale)
    assert gap_px == pytest.approx(HALF_PAGE_GUTTER_V_IN * scale, abs=0.05)


def test_gutter_pairs_honour_horizontal_and_vertical_gutters():
    scale = min(560.0 / 13.0, 420.0 / 19.0)
    values = {
        "sheet_width": "13",
        "sheet_height": "19",
        "cut_width": "6",
        "cut_height": "9",
        "bleed": "0",
        "columns": "2",
        "rows": "2",
        "gutter_horizontal": "0.25",
        "gutter_vertical": "0.5",
        "print_barcode": "0",
    }
    payload = build_cutter_preview_payload(values)
    metrics = payload["metrics"]
    assert metrics["gutters"] == "H 0.25 · V 0.5 in"
    assert metrics["fits"] is True
    assert metrics["utilization"] == "91.8%"

    svg = payload["svg"]
    left = (13.0 - (2 * 6.0 + 0.25)) / 2
    top = (19.0 - (2 * 9.0 + 0.5)) / 2
    assert f'<rect x="{left * scale:.2f}" y="{top * scale:.2f}"' in svg
    assert f'<rect x="{(left + 6.0 + 0.25) * scale:.2f}" y="{top * scale:.2f}"' in svg
    assert f'<rect x="{left * scale:.2f}" y="{(top + 9.0 + 0.5) * scale:.2f}"' in svg
    long_positions = [
        line["position_in"] for line in payload["duplo"]["layout"]["longitudinal_cuts"]
    ]
    # The 0.25 in horizontal gutter produces a pair of slitter lines.
    assert any(
        abs(left_pos - right_pos - 0.25) < 0.01
        for left_pos in long_positions
        for right_pos in long_positions
    )


def test_shared_cut_profile_draws_single_cut_and_touching_cells():
    scale = min(560.0 / 12.0, 420.0 / 6.0)
    values = {
        "sheet_width": "12",
        "sheet_height": "6",
        "cut_width": "6",
        "cut_height": "5",
        "bleed": "0",
        "columns": "2",
        "rows": "1",
        "print_barcode": "0",
    }
    payload = build_cutter_preview_payload(values)
    layout = payload["duplo"]["layout"]
    assert [line["position_in"] for line in layout["longitudinal_cuts"]] == [6.0]
    svg = payload["svg"]
    assert svg.count('class="cutter-line cutter-line-slitter"') == 1
    # Shared cut: the second column starts immediately at 6 in.
    assert f'<rect x="0.00" y="{0.5 * scale:.2f}"' in svg
    assert f'<rect x="{6.0 * scale:.2f}" y="{0.5 * scale:.2f}"' in svg
    assert payload["metrics"]["gutters"] == "none"


def test_crease_lines_from_duplo_settings_use_crease_style():
    scale = min(560.0 / 13.0, 420.0 / 19.0)
    values = {
        "sheet_width": "13",
        "sheet_height": "19",
        "cut_width": "6",
        "cut_height": "9",
        "bleed": "0",
        "columns": "1",
        "rows": "1",
        "print_barcode": "0",
        "duplo_settings": {
            "creases": [2413],  # 241.3 mm = 9.5 in, the row midpoint
            "fold": {"fold_type": "No fold", "folds": [0, 0, 0]},
        },
    }
    payload = build_cutter_preview_payload(values)
    assert payload["duplo"]["line_source"] == "cut_file"
    assert payload["duplo"]["derived_lines_differ"] is False
    svg = payload["svg"]
    y = 9.5 * scale
    assert f'<line x1="0" y1="{y:.2f}"' in svg
    assert svg.count('class="cutter-line cutter-line-crease"') == 1
    assert 'stroke-dasharray="6,3"' in svg
    assert "– – crease" in svg


def test_perforation_lines_are_drawn_with_their_own_style():
    scale = min(560.0 / 13.0, 420.0 / 19.0)
    values = _base_values(
        print_barcode="0",
        perforation_lines=json.dumps(
            [
                {"orientation": "longitudinal", "position_in": 2.0},
                {"orientation": "transverse", "position_in": 4.0},
            ]
        ),
    )
    payload = build_cutter_preview_payload(values)
    svg = payload["svg"]
    x = (13.0 - 2.0) * scale
    y = 4.0 * scale
    assert f'<line x1="{x:.2f}" y1="0"' in svg
    assert f'<line x1="0" y1="{y:.2f}"' in svg
    assert svg.count('class="cutter-line cutter-line-perforation"') == 2
    assert 'stroke-dasharray="1.5,2.5"' in svg
    assert "– – perforation" in svg


def test_geometry_changed_rederives_and_warns_about_cut_file():
    values = _half_page_values()
    payload = build_cutter_preview_payload(values, geometry_changed=True)
    assert payload["line_source"] == "derived_geometry"
    assert payload["duplo"]["line_source"] == "derived_geometry"
    assert payload["duplo"]["derived_lines_differ"] is False
    assert any(
        "Geometry changed" in warning and "re-derived" in warning
        for warning in payload["warnings"]
    )
    units = [line["units"] for line in payload["duplo"]["layout"]["transverse_cuts"]]
    assert units != [63, 2222, 2285, 4444]


def test_cut_file_lines_differing_from_geometry_are_flagged():
    settings = {
        **HALF_PAGE_DUPLO_SETTINGS,
        "cuts": [100, 2222, 2285, 4444],
    }
    payload = build_cutter_preview_payload(_half_page_values(duplo_settings=settings))
    assert payload["line_source"] == "cut_file"
    assert payload["duplo"]["derived_lines_differ"] is True
    assert any(
        "cut-file lines differ from geometry-derived lines" in warning
        for warning in payload["warnings"]
    )
    mismatches = payload["duplo"]["derived_mismatches"]
    assert any(
        mismatch["kind"] == "cut" and mismatch["orientation"] == "transverse"
        for mismatch in mismatches
    )
    # The saved cut-file position (100 units = 10.0 mm) is the one drawn.
    assert payload["duplo"]["layout"]["transverse_cuts"][0]["units"] == 100
