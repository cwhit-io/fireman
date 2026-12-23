"""Stage 3 Duplo geometry derivation + consistency checks."""

from decimal import Decimal
from types import SimpleNamespace

import pytest

from apps.cutter.duplo import duplo_job_from_profile
from apps.cutter.duplo_geometry import (
    DuploGeometryError,
    derive_duplo_layout,
    duplo_units_to_clean_points,
    duplo_units_to_inches,
    duplo_units_to_mm,
    points_to_duplo_units,
    profile_barcode_value,
    profile_task_number,
    validate_duplo_profile,
)
from apps.impose.barcode import barcode_block_position_for_edges


def _profile(**overrides):
    values = {
        "name": "SYNTHETIC_6x9_4UP",
        "duplo_code": "049",
        # Template-26 shape: 6×9 cut, 0.125" bleed, 2×2, centred margins.
        "sheet_width": Decimal("936.000"),
        "sheet_height": Decimal("1368.000"),
        "cut_width": Decimal("432.000"),
        "cut_height": Decimal("648.000"),
        "bleed": Decimal("9.000"),
        "margin_top": Decimal("0.000"),
        "margin_right": Decimal("0.000"),
        "margin_bottom": Decimal("0.000"),
        "margin_left": Decimal("0.000"),
        "gutter_horizontal": Decimal("0.000"),
        "gutter_vertical": Decimal("0.000"),
        "columns": 2,
        "rows": 2,
        "barcode_x": Decimal("14.184"),
        "barcode_y": Decimal("14.184"),
        "barcode_width": Decimal("57.600"),
        "barcode_height": Decimal("18.000"),
        "print_barcode": True,
        "crease_lines": [],
        "slit_lines": [],
        "perforation_lines": [],
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _sample_margin_profile(**overrides):
    """Profile whose margins/gutters directly match the sample .Jm646 values."""
    values = {
        "name": "SYNTHETIC_6x9_4UP",
        "duplo_code": "003",
        "bleed": Decimal("0.000"),
        "margin_top": Decimal("27.000"),
        "margin_right": Decimal("27.000"),
        "margin_bottom": Decimal("27.000"),
        "margin_left": Decimal("27.000"),
        "gutter_horizontal": Decimal("18.000"),
        "gutter_vertical": Decimal("18.000"),
    }
    values.update(overrides)
    return _profile(**values)


@pytest.mark.parametrize(
    ("inches", "expected_units"),
    [
        (0.375, 95),
        (6.375, 1619),
        (6.625, 1682),
        (12.625, 3206),
        (9.375, 2381),
        (9.625, 2444),
        (18.625, 4730),
        (4.875, 1238),
        (14.125, 3587),
        (0.25, 63),
        (6.0, 1524),
        (9.0, 2286),
        (13.0, 3302),
        (19.0, 4826),
    ],
)
def test_points_to_duplo_units_truncates_like_sample(inches, expected_units):
    assert points_to_duplo_units(Decimal(str(inches)) * 72) == expected_units
    assert duplo_units_to_mm(expected_units) == pytest.approx(expected_units / 10)
    assert duplo_units_to_inches(expected_units) == pytest.approx(
        expected_units / 254.0
    )


@pytest.mark.parametrize(
    "units",
    [95, 1619, 1682, 3206, 2381, 2444, 4730, 1238, 3587, 63, 1524, 2286, 3302, 4826],
)
def test_clean_points_round_trip_without_losing_a_unit(units):
    points = duplo_units_to_clean_points(units)
    assert points_to_duplo_units(points) == units
    assert round(points, 3) == points


def test_derive_layout_from_template_26_profile_matches_sample_values():
    layout = derive_duplo_layout(_profile())

    assert layout.sheet_width_pt == pytest.approx(936.0)
    assert layout.sheet_height_pt == pytest.approx(1368.0)
    assert (layout.sheet_width_pt / 72, layout.sheet_height_pt / 72) == pytest.approx(
        (13.0, 19.0)
    )
    assert (layout.cut_width_pt, layout.cut_height_pt) == pytest.approx((432.0, 648.0))
    assert (layout.columns, layout.rows) == (2, 2)

    assert layout.longitudinal_cut_units == (95, 1619, 1682, 3206)
    assert layout.transverse_cut_units == (95, 2381, 2444, 4730)
    assert layout.crease_units == (1238, 3587)

    # Inches derived from clean position points reproduce the known sample.
    assert [round(p / 72, 3) for p in layout.longitudinal_cut_positions_pt] == [
        0.375,
        6.375,
        6.625,
        12.625,
    ]
    assert [round(p / 72, 3) for p in layout.transverse_cut_positions_pt] == [
        0.375,
        9.375,
        9.625,
        18.625,
    ]
    assert [round(p / 72, 3) for p in layout.crease_positions_pt] == [
        4.875,
        14.125,
    ]
    assert layout.task_number == 49
    assert layout.barcode_value == "049"
    assert layout.crease_source == "default_midpoints"
    assert layout.longitudinal_source == "grid"


def test_explicit_margin_gutter_profile_derives_same_sample_layout():
    layout = derive_duplo_layout(_sample_margin_profile())
    assert layout.longitudinal_cut_units == (95, 1619, 1682, 3206)
    assert layout.transverse_cut_units == (95, 2381, 2444, 4730)
    assert layout.crease_units == (1238, 3587)
    assert layout.margin_top_pt == pytest.approx(27.0)
    assert layout.gutter_horizontal_pt == pytest.approx(18.0)
    assert layout.barcode_value == "003"
    assert layout.task_number == 3


def test_layout_to_dict_reports_inches_and_mm():
    payload = derive_duplo_layout(_profile()).to_dict()
    assert payload["grid"] == {"columns": 2, "rows": 2}
    assert payload["longitudinal_cuts"][0]["position_in"] == 0.375
    assert payload["longitudinal_cuts"][0]["position_mm"] == 9.5
    assert payload["transverse_cuts"][0]["position_in"] == 0.375
    assert payload["transverse_cuts"][0]["position_mm"] == 9.5
    assert [line["position_in"] for line in payload["creases"]] == [4.875, 14.125]
    assert [line["position_mm"] for line in payload["creases"]] == [123.8, 358.7]
    assert payload["task_number"] == 49
    assert payload["barcode_value"] == "049"
    assert payload["sources"]["creases"] == "default_midpoints"


def test_custom_crease_override_and_disable_marker():
    layout = derive_duplo_layout(
        _profile(
            crease_lines=[
                {"position_in": 7.0},
                {"position_in": 5.0},
                {"position_in": 5.0},
            ]
        )
    )
    assert layout.crease_source == "custom"
    assert layout.crease_units == (1270, 1778)

    disabled = derive_duplo_layout(_profile(crease_lines=[{"enabled": False}]))
    assert disabled.crease_source == "disabled"
    assert disabled.crease_positions_pt == ()
    assert (
        derive_duplo_layout(_profile(crease_lines=["none"])).crease_positions_pt == ()
    )

    row_crease = derive_duplo_layout(
        _profile(crease_lines=[{"row": 0, "fraction": 0.25}])
    )
    assert row_crease.crease_positions_pt == pytest.approx((1368 - (693 + 0.25 * 648),))


def test_slit_override_and_perforation_lines_are_supported_and_validated():
    layout = derive_duplo_layout(
        _profile(
            slit_lines=[{"position_in": 0.375}, {"position_in": 12.625}],
            perforation_lines=[
                {"position_in": 3.0, "orientation": "transverse"},
                {"position_in": 1.0, "orientation": "longitudinal"},
            ],
        )
    )
    assert layout.longitudinal_source == "custom"
    assert layout.longitudinal_cut_units == (95, 3206)
    assert [line.orientation for line in layout.perforation_lines] == [
        "longitudinal",
        "transverse",
    ]

    validation = validate_duplo_profile(
        _profile(perforation_lines=[{"position_in": 3.0}])
    )
    assert validation.ok is True
    assert any("Perforation" in check.name for check in validation.checks)
    assert any("perforation" in warning.lower() for warning in validation.warnings)


def test_custom_slit_override_different_from_grid_warns_but_is_allowed():
    validation = validate_duplo_profile(
        _profile(
            slit_lines=[
                {"position_in": 0.5},
                {"position_in": 6.0},
                {"position_in": 7.0},
                {"position_in": 12.5},
            ]
        )
    )
    assert validation.ok is True
    assert any(
        "differs from the grid-derived" in warning for warning in validation.warnings
    )
    assert any(check.name == "Slit lines override" for check in validation.checks)


def test_validation_checks_document_grid_task_barcode_and_lines():
    validation = validate_duplo_profile(
        _sample_margin_profile(barcode_x=None, barcode_y=None)
    )
    assert validation.ok is True
    by_name = {check.name: check for check in validation.checks}
    for name in (
        "Sheet and cut sizes",
        "Grid fits sheet",
        "Longitudinal lines match columns",
        "Transverse lines match rows",
        "Crease lines",
        "Task number valid (1–250)",
        "Barcode value matches task",
        "Barcode placement",
        ".Jm646 line capacity",
    ):
        assert name in by_name, name
        assert by_name[name].ok is True, name
    assert by_name["Longitudinal lines match columns"].detail.startswith(
        "4 longitudinal cut line"
    )
    assert by_name["Transverse lines match rows"].detail.startswith(
        "4 transverse cut line"
    )
    assert by_name["Crease lines"].detail.startswith("2 midpoint crease")
    assert "auto-placed" in by_name["Barcode placement"].detail


def test_validation_rejects_grid_overflow():
    overflow = _profile(
        sheet_width=Decimal("792.000"),
        sheet_height=Decimal("1224.000"),  # 11x17 sheet
    )
    with pytest.raises(DuploGeometryError, match="does not fit"):
        derive_duplo_layout(overflow)
    validation = validate_duplo_profile(overflow)
    assert validation.ok is False
    assert any("does not fit" in error for error in validation.errors)
    by_name = {check.name: check for check in validation.checks}
    assert by_name["Grid fits sheet"].ok is False


@pytest.mark.parametrize("code", ["", "0", "251", "ABC", "-1", "3.5"])
def test_validation_rejects_invalid_task_codes(code):
    profile = _profile(duplo_code=code)
    assert profile_task_number(profile) is None
    assert profile_barcode_value(profile) is None
    validation = validate_duplo_profile(profile)
    assert validation.ok is False
    by_name = {check.name: check for check in validation.checks}
    assert by_name["Task number valid (1–250)"].ok is False
    assert by_name["Barcode value matches task"].ok is False
    with pytest.raises(
        DuploGeometryError, match="task number|Duplo code|Cannot generate"
    ):
        duplo_job_from_profile(profile)


def test_validation_accepts_zero_padded_task_code_and_checks_barcode_mismatch():
    profile = _profile(duplo_code="003")
    assert profile_task_number(profile) == 3
    assert profile_barcode_value(profile) == "003"
    assert validate_duplo_profile(profile).ok is True
    mismatch = validate_duplo_profile(profile, stamped_barcode_value="004")
    assert mismatch.ok is False
    by_name = {check.name: check for check in mismatch.checks}
    assert by_name["Barcode value matches task"].ok is False
    assert any("does not match" in error for error in mismatch.errors)


def test_validation_auto_places_missing_and_flags_insufficient_lead():
    # Default 049-like layout centers the grid with only 6.35 mm lead
    # clearance, so the Duplo zone cannot fit a 6 mm bar without artwork.
    missing = validate_duplo_profile(
        _profile(barcode_x=None, barcode_y=None, print_barcode=True)
    )
    assert missing.ok is True
    by_name = {check.name: check for check in missing.checks}
    assert by_name["Barcode placement"].ok is False
    assert by_name["Barcode placement"].severity == "warning"
    assert any("insufficient clear lead waste" in w for w in missing.warnings)

    # With enough clear lead waste, NULL coordinates auto-place compliantly.
    auto = validate_duplo_profile(
        _sample_margin_profile(barcode_x=None, barcode_y=None)
    )
    assert auto.ok is True
    by_name = {check.name: check for check in auto.checks}
    assert by_name["Barcode placement"].ok is True
    assert by_name["Barcode placement"].severity == "info"
    assert "auto-placed" in by_name["Barcode placement"].detail


def test_validation_uses_compliant_stored_override_and_flags_legacy_override():
    sheet_w, sheet_h = 936.0, 1368.0
    block_x, block_y = barcode_block_position_for_edges(
        sheet_w, sheet_h, right_edge_mm=27.0, lead_edge_mm=3.5
    )
    stored = validate_duplo_profile(
        _sample_margin_profile(
            barcode_x=Decimal(f"{block_x:.3f}"),
            barcode_y=Decimal(f"{block_y:.3f}"),
        )
    )
    assert stored.ok is True
    by_name = {check.name: check for check in stored.checks}
    assert by_name["Barcode placement"].ok is True
    assert "stored override" in by_name["Barcode placement"].detail
    assert "from lead" in by_name["Barcode placement"].detail
    assert "from right" in by_name["Barcode placement"].detail

    legacy = validate_duplo_profile(_sample_margin_profile())
    by_name = {check.name: check for check in legacy.checks}
    assert by_name["Barcode placement"].ok is True
    assert by_name["Barcode placement"].severity == "warning"
    assert any("Stored barcode position is not usable" in w for w in legacy.warnings)


def test_validation_flags_off_sheet_or_off_zone_stored_position():
    outside = validate_duplo_profile(
        _sample_margin_profile(
            barcode_x=Decimal("930.000"),
            barcode_y=Decimal("10.000"),
        )
    )
    assert outside.ok is True
    by_name = {check.name: check for check in outside.checks}
    assert by_name["Barcode placement"].ok is True
    assert by_name["Barcode placement"].severity == "warning"
    joined = " ".join(outside.warnings)
    assert "Stored barcode position is not usable" in joined
    assert "extends off-sheet" in joined
    assert "outside the Duplo zone" in joined


def test_invalid_structured_line_override_rejected():
    with pytest.raises(DuploGeometryError, match="inside the sheet"):
        derive_duplo_layout(_profile(crease_lines=[{"position_in": 25.0}]))
    with pytest.raises(DuploGeometryError, match="perpendicular|transverse"):
        derive_duplo_layout(
            _profile(crease_lines=[{"position_in": 5.0, "orientation": "longitudinal"}])
        )
    with pytest.raises(DuploGeometryError, match="JSON list"):
        derive_duplo_layout(_profile(slit_lines={"not": "a list"}))
    invalid_json = validate_duplo_profile(
        _profile(crease_lines=[{"position_in": 5.0, "orientation": "longitudinal"}])
    )
    assert invalid_json.ok is False
    assert any("transverse" in e or "crease" in e.lower() for e in invalid_json.errors)


def test_missing_sheet_or_cut_geometry_is_reported_not_crashed():
    profile = _profile(cut_width=None, cut_height=None)
    validation = validate_duplo_profile(profile)
    assert validation.ok is False
    assert validation.layout is None
    assert any("cut size" in e for e in validation.errors)
    with pytest.raises(DuploGeometryError):
        derive_duplo_layout(profile)


def test_confirmed_slitter_channels_trims_and_masks_for_2x2_layout():
    layout = derive_duplo_layout(_sample_margin_profile())
    assert layout.slitter_slot_units == (95, 3206, 1619, 0, 1682, 0, 0, 0)
    assert (layout.trim_margin_lead_units, layout.trim_margin_right_units) == (95, 95)
    assert (layout.column_gutter_mask, layout.row_gutter_mask) == (1, 1)
    payload = layout.to_dict()
    assert [item["channel"] for item in payload["slitters"]] == list(range(1, 9))
    assert payload["slitters"][0]["units"] == 95
    assert payload["slitters"][1]["units"] == 3206
    assert payload["slitters"][2]["units"] == 1619
    assert payload["slitters"][4]["units"] == 1682
    assert payload["gutter_masks"] == {"columns": 1, "rows": 1}
    assert payload["trims"]["lead_units"] == 95


def test_shared_cuts_omit_sheet_edges_and_allow_empty_1x1_layout():
    # 2 columns sharing one cut with zero margins/bleed: only the middle line.
    shared = derive_duplo_layout(
        _profile(
            sheet_width=Decimal("612.000"),
            sheet_height=Decimal("792.000"),
            cut_width=Decimal("306.000"),
            cut_height=Decimal("792.000"),
            bleed=Decimal("0"),
            columns=2,
            rows=1,
            gutter_horizontal=Decimal("0"),
            gutter_vertical=Decimal("0"),
            crease_lines=[{"enabled": False}],
        )
    )
    assert shared.longitudinal_cut_units == (1079,)
    assert shared.transverse_cut_units == ()
    assert shared.slitter_slot_units == (0, 0, 0, 0, 1079, 0, 0, 0)
    assert shared.column_gutter_mask == 0
    assert shared.row_gutter_mask == 0

    # Single cell filling the sheet: no cuts/slits and no midpoint crease.
    empty = derive_duplo_layout(
        _profile(
            sheet_width=Decimal("432.000"),
            sheet_height=Decimal("648.000"),
            cut_width=Decimal("432.000"),
            cut_height=Decimal("648.000"),
            bleed=Decimal("0"),
            columns=1,
            rows=1,
            gutter_horizontal=Decimal("0"),
            gutter_vertical=Decimal("0"),
            crease_lines=[{"enabled": False}],
        )
    )
    assert empty.longitudinal_cut_positions_pt == ()
    assert empty.transverse_cut_positions_pt == ()
    assert empty.slitter_slot_units == (0,) * 8
    validation = validate_duplo_profile(
        _profile(
            sheet_width=Decimal("432.000"),
            sheet_height=Decimal("648.000"),
            cut_width=Decimal("432.000"),
            cut_height=Decimal("648.000"),
            bleed=Decimal("0"),
            columns=1,
            rows=1,
            gutter_horizontal=Decimal("0"),
            gutter_vertical=Decimal("0"),
            crease_lines=[{"enabled": False}],
        )
    )
    assert validation.ok is True


def test_marks_validation_and_job_settings_summary():
    marks = validate_duplo_profile(
        _profile(
            duplo_settings={"side_mark_units": 30, "lead_mark_units": 30},
        )
    )
    assert marks.ok is True
    by_name = {check.name: check for check in marks.checks}
    assert by_name["Duplo job settings"].ok is True

    invalid = validate_duplo_profile(_profile(duplo_settings={"side_mark_units": 300}))
    assert invalid.ok is False
    by_name = {check.name: check for check in invalid.checks}
    assert by_name["Duplo job settings"].ok is False


def test_capacity_limits_use_confirmed_slots():
    # 4 columns with gapped cuts + 2 outer trims fills all 8 slitter channels.
    layout = derive_duplo_layout(
        _profile(
            sheet_width=Decimal("936.000"),
            sheet_height=Decimal("1368.000"),
            cut_width=Decimal("216.000"),
            cut_height=Decimal("648.000"),
            bleed=Decimal("0"),
            columns=4,
            rows=2,
            gutter_horizontal=Decimal("4.500"),
            gutter_vertical=Decimal("18.000"),
        )
    )
    assert len(layout.slitter_slot_units) == 8
    assert sum(1 for value in layout.slitter_slot_units if value) == 8
    assert (
        validate_duplo_profile(
            _profile(
                sheet_width=Decimal("936.000"),
                sheet_height=Decimal("1368.000"),
                cut_width=Decimal("216.000"),
                cut_height=Decimal("648.000"),
                bleed=Decimal("0"),
                columns=4,
                rows=2,
                gutter_horizontal=Decimal("4.500"),
                gutter_vertical=Decimal("18.000"),
            )
        ).ok
        is True
    )
