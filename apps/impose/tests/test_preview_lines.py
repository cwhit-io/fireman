"""Crease-line overlays on the shared admin preview SVG.

Covers the line-overlay data path (payload builders -> shared SVG builder)
and the margin-aware grid placement that keeps overlays aligned with cells.
"""

import pytest

from apps.cutter.models import CutterProfile
from apps.cutter.preview import build_cutter_preview_payload
from apps.impose.models import Size
from apps.impose.preview import (
    build_preview_payload,
    build_template_preview_payload,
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


def _make_sizes():
    # Dimensions are unique-constrained and standard sizes are seeded by
    # migrations, so reuse whatever row already exists for these dimensions.
    sheet, _ = Size.objects.get_or_create(
        width=936,
        height=1368,
        defaults={"name": "13x19 sheet", "size_type": Size.SizeType.SHEET},
    )
    cut, _ = Size.objects.get_or_create(
        width=252,
        height=144,
        defaults={"name": "3.5x2 cut", "size_type": Size.SizeType.CUT},
    )
    return sheet, cut


def _make_profile(**overrides):
    sheet, cut = _make_sizes()
    fields = {
        "name": "Test profile",
        "sheet_size": sheet,
        "cut_size": cut,
        "bleed": 9,  # 0.125 in, in points
        "columns": 3,
        "rows": 2,
        "print_barcode": False,
    }
    fields.update(overrides)
    return CutterProfile.objects.create(**fields)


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


def test_template_payload_draws_default_midpoint_creases():
    profile = _make_profile()  # rows=2, no explicit crease_lines
    payload = build_template_preview_payload({"cutter_profile": str(profile.pk)})
    svg = payload["svg"]
    cell_h = CUT_H_IN + 2 * BLEED_IN
    offset_y = (SHEET_H_IN - 2 * cell_h) / 2  # zero margins -> centred
    scale = _scale()
    for row in range(2):
        y_in = offset_y + row * cell_h + cell_h / 2
        assert f'y1="{y_in * scale:.2f}"' in svg
    assert svg.count("<line") == 2


def test_template_payload_honours_explicit_crease_override():
    profile = _make_profile(crease_lines=[{"position_in": 5.0}])
    payload = build_template_preview_payload({"cutter_profile": profile.pk})
    scale = _scale()
    assert f'y1="{5.0 * scale:.2f}"' in payload["svg"]
    assert payload["svg"].count("<line") == 1


def test_template_payload_without_profile_shows_placeholder():
    payload = build_template_preview_payload({})
    assert "Choose a cutter profile" in payload["svg"]
    assert "<line" not in payload["svg"]


def test_cutter_payload_svg_includes_crease_overlays():
    sheet, cut = _make_sizes()
    values = {
        "name": "Cutter form",
        "sheet_size": str(sheet.pk),
        "cut_size": str(cut.pk),
        "bleed": str(BLEED_IN),
        "columns": "3",
        "rows": "2",
        "print_barcode": "0",
    }
    payload = build_cutter_preview_payload(values)
    assert payload["duplo"]["layout"] is not None
    # Default midpoint creases: one per row.
    assert payload["svg"].count("<line") == 2
    assert "– – crease" in payload["svg"]
