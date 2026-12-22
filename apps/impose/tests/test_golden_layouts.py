"""Golden geometry parity for the 17 live-shaped cutter profiles."""

import json
from decimal import Decimal

import pytest

from apps.cutter.models import CutterProfile
from apps.impose.jobspec import resolve_profile_geometry
from apps.impose.management.commands.print_engine_parity import (
    GOLDEN_PATH,
    _golden_mismatches,
)
from apps.impose.models import Size

pytestmark = pytest.mark.django_db


def _golden_entries():
    payload = json.loads(GOLDEN_PATH.read_text())
    return payload["templates"]


@pytest.mark.parametrize("entry", _golden_entries(), ids=lambda e: e["name"])
def test_golden_profile_geometry_matches_ground_truth_layout(entry):
    profile_data = entry["cutter_profile"]
    sheet, _ = Size.objects.get_or_create(
        width=Decimal(str(profile_data["sheet_width"])),
        height=Decimal(str(profile_data["sheet_height"])),
        defaults={"name": f"Golden Sheet {entry['name']}"},
    )
    cut = None
    if profile_data["cut_width"] is not None:
        cut, _ = Size.objects.get_or_create(
            width=Decimal(str(profile_data["cut_width"])),
            height=Decimal(str(profile_data["cut_height"])),
            defaults={"name": f"Golden Cut {entry['name']}"},
        )
    profile = CutterProfile.objects.create(
        name=f"Golden Cutter {entry['name']}",
        duplo_code=profile_data["duplo_code"],
        sheet_size=sheet,
        cut_size=cut,
        bleed=Decimal(str(profile_data["bleed"])),
        margin_top=Decimal(str(profile_data["margin_top"])),
        margin_right=Decimal(str(profile_data["margin_right"])),
        margin_bottom=Decimal(str(profile_data["margin_bottom"])),
        margin_left=Decimal(str(profile_data["margin_left"])),
        gutter_horizontal=Decimal(str(profile_data["gutter_horizontal"])),
        gutter_vertical=Decimal(str(profile_data["gutter_vertical"])),
        columns=profile_data["columns"],
        rows=profile_data["rows"],
        barcode_x=Decimal(str(profile_data["barcode_x"]))
        if profile_data["barcode_x"] is not None
        else None,
        barcode_y=Decimal(str(profile_data["barcode_y"]))
        if profile_data["barcode_y"] is not None
        else None,
        barcode_width=Decimal(str(profile_data["barcode_width"])),
        barcode_height=Decimal(str(profile_data["barcode_height"])),
        print_barcode=profile_data["print_barcode"],
        crease_lines=profile_data["crease_lines"],
        slit_lines=profile_data["slit_lines"],
        perforation_lines=profile_data["perforation_lines"],
    )
    geometry, _warnings = resolve_profile_geometry(profile)
    mismatches = _golden_mismatches(geometry, entry["resolved_geometry"])
    assert mismatches == []

    # Geometry must also agree with the golden layout summary.
    legacy = entry["legacy_layout"]
    for key in (
        "sheet_width",
        "sheet_height",
        "cut_width",
        "cut_height",
        "bleed",
        "cell_width",
        "cell_height",
        "margin_left",
        "margin_right",
        "margin_top",
        "margin_bottom",
    ):
        assert getattr(geometry, key) == pytest.approx(legacy[key], abs=0.01)
    assert geometry.columns == legacy["columns"]
    assert geometry.rows == legacy["rows"]
