from dataclasses import FrozenInstanceError
from decimal import Decimal
from types import SimpleNamespace

import pytest

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.jobspec import (
    JOB_SPEC_VERSION,
    JobSpec,
    JobSpecError,
    resolve_option_job_spec,
    resolve_profile_geometry,
)
from apps.impose.services import (
    get_template_effective_margins,
    profile_imposition_target,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("legacy_active_stocks")]


LIVE_17_TEMPLATES = [
    {
        "name": "S13_3.5x2_24up_Business_Card",
        "sheet": [936.0, 1368.0],
        "cut": [252.0, 144.0],
        "bleed": 9.0,
        "columns": 3,
        "rows": 8,
        "barcode": [14.184, 14.184, 90.0, 25.2],
        "print_barcode": True,
        "duplo_code": "003",
        "profile_margins": [0.0, 0.0, 0.0, 0.0],
        "profile_gutters": [0.0, 0.0],
        "template_barcode_scalar": [14.184, 14.184, 57.6, 18.0],
        "template_duplo": "003",
    },
    {
        "name": "S12_3.5_2.5_18up_Trading_Cards",
        "sheet": [936.0, 1368.0],
        "cut": [252.0, 180.0],
        "bleed": 9.0,
        "columns": 3,
        "rows": 6,
        "barcode": [14.184, 14.184, 90.0, 25.2],
        "print_barcode": True,
        "duplo_code": "058",
        "profile_margins": [0.0, 0.0, 0.0, 0.0],
        "profile_gutters": [0.0, 0.0],
        "template_barcode_scalar": [14.184, 14.184, 57.6, 18.0],
        "template_duplo": "058",
    },
    {
        "name": "S13_3.5x8.5_6up_Bleed",
        "sheet": [936.0, 1368.0],
        "cut": [252.0, 612.0],
        "bleed": 9.0,
        "columns": 3,
        "rows": 2,
        "barcode": [14.184, 14.184, 90.0, 25.2],
        "print_barcode": True,
        "duplo_code": "055",
        "profile_margins": [0.0, 0.0, 0.0, 0.0],
        "profile_gutters": [0.0, 0.0],
        "template_barcode_scalar": [14.184, 14.184, 57.6, 18.0],
        "template_duplo": "055",
    },
    {
        "name": "S13_4x4_12up_Bleed",
        "sheet": [936.0, 1368.0],
        "cut": [288.0, 288.0],
        "bleed": 9.0,
        "columns": 3,
        "rows": 4,
        "barcode": [14.184, 14.184, 90.0, 25.2],
        "print_barcode": True,
        "duplo_code": "039",
        "profile_margins": [0.0, 0.0, 0.0, 0.0],
        "profile_gutters": [0.0, 0.0],
        "template_barcode_scalar": [14.184, 14.184, 57.6, 18.0],
        "template_duplo": "039",
    },
    {
        "name": "S13_5.5x8.5_4up_Bleed",
        "sheet": [936.0, 1368.0],
        "cut": [396.0, 612.0],
        "bleed": 9.0,
        "columns": 2,
        "rows": 2,
        "barcode": [14.184, 14.184, 90.0, 25.2],
        "print_barcode": True,
        "duplo_code": "043",
        "profile_margins": [0.0, 0.0, 0.0, 0.0],
        "profile_gutters": [0.0, 0.0],
        "template_barcode_scalar": [14.184, 14.184, 57.6, 18.0],
        "template_duplo": "043",
    },
    {
        "name": "S13_6x2.5_12up_Bleed",
        "sheet": [936.0, 1368.0],
        "cut": [432.0, 180.0],
        "bleed": 9.0,
        "columns": 2,
        "rows": 6,
        "barcode": [14.184, 14.184, 90.0, 25.2],
        "print_barcode": True,
        "duplo_code": "052",
        "profile_margins": [0.0, 0.0, 0.0, 0.0],
        "profile_gutters": [0.0, 0.0],
        "template_barcode_scalar": [14.184, 14.184, 57.6, 18.0],
        "template_duplo": "052",
    },
    {
        "name": "S13_12x18_Poster",
        "sheet": [936.0, 1368.0],
        "cut": [828.0, 1242.0],
        "bleed": 9.0,
        "columns": 1,
        "rows": 1,
        "barcode": [14.184, 14.184, 90.0, 25.2],
        "print_barcode": True,
        "duplo_code": "044",
        "profile_margins": [0.0, 0.0, 0.0, 0.0],
        "profile_gutters": [0.0, 0.0],
        "template_barcode_scalar": [14.184, 14.184, 57.6, 18.0],
        "template_duplo": "044",
    },
    {
        "name": "S13_11.5x16.5_Sign",
        "sheet": [936.0, 1368.0],
        "cut": [828.0, 1188.0],
        "bleed": 9.0,
        "columns": 1,
        "rows": 1,
        "barcode": [14.184, 14.184, 90.0, 25.2],
        "print_barcode": True,
        "duplo_code": "045",
        "profile_margins": [0.0, 0.0, 0.0, 0.0],
        "profile_gutters": [0.0, 0.0],
        "template_barcode_scalar": [14.184, 14.184, 57.6, 18.0],
        "template_duplo": "045",
    },
    {
        "name": "S13_4x6_8up_Bleed",
        "sheet": [936.0, 1368.0],
        "cut": [432.0, 288.0],
        "bleed": 9.0,
        "columns": 2,
        "rows": 4,
        "barcode": [14.184, 14.184, 90.0, 25.2],
        "print_barcode": True,
        "duplo_code": "042",
        "profile_margins": [0.0, 0.0, 0.0, 0.0],
        "profile_gutters": [0.0, 0.0],
        "template_barcode_scalar": [14.184, 14.184, 57.6, 18.0],
        "template_duplo": "042",
    },
    {
        "name": "S13_11x17_Bleed_Tri_Fold",
        "sheet": [936.0, 1368.0],
        "cut": [792.0, 1224.0],
        "bleed": 9.0,
        "columns": 1,
        "rows": 1,
        "barcode": [14.184, 14.184, 90.0, 25.2],
        "print_barcode": True,
        "duplo_code": "017",
        "profile_margins": [0.0, 0.0, 0.0, 0.0],
        "profile_gutters": [0.0, 0.0],
        "template_barcode_scalar": [14.184, 14.184, 57.6, 18.0],
        "template_duplo": "017",
    },
    {
        "name": "S13_6x9_4up_Half_Crease_Bleed",
        "sheet": [936.0, 1368.0],
        "cut": [432.0, 648.0],
        "bleed": 9.0,
        "columns": 2,
        "rows": 2,
        "barcode": [14.184, 14.184, 57.6, 18.0],
        "print_barcode": True,
        "duplo_code": "",
        "profile_margins": [0.0, 0.0, 0.0, 0.0],
        "profile_gutters": [0.0, 0.0],
        "template_barcode_scalar": [14.184, 14.184, 57.6, 18.0],
        "template_duplo": "049",
    },
    {
        "name": "S13_4.13x5.83_4up_Crease_A6",
        "sheet": [936.0, 1368.0],
        "cut": [420.0, 595.0],
        "bleed": 9.0,
        "columns": 2,
        "rows": 2,
        "barcode": [14.184, 14.184, 90.0, 25.2],
        "print_barcode": True,
        "duplo_code": "053",
        "profile_margins": [0.0, 0.0, 0.0, 0.0],
        "profile_gutters": [0.0, 0.0],
        "template_barcode_scalar": [14.184, 14.184, 57.6, 18.0],
        "template_duplo": "053",
    },
    {
        "name": "S13_5.5x8.5_Crease_A9_Wide",
        "sheet": [936.0, 1368.0],
        "cut": [396.0, 612.0],
        "bleed": 9.0,
        "columns": 2,
        "rows": 2,
        "barcode": [14.184, 14.184, 57.6, 18.0],
        "print_barcode": True,
        "duplo_code": "",
        "profile_margins": [0.0, 0.0, 0.0, 0.0],
        "profile_gutters": [0.0, 0.0],
        "template_barcode_scalar": [14.184, 14.184, 57.6, 18.0],
        "template_duplo": "056",
    },
    {
        "name": "S13_11x8.5_2up_Bleed",
        "sheet": [936.0, 1368.0],
        "cut": [792.0, 612.0],
        "bleed": 9.0,
        "columns": 1,
        "rows": 2,
        "barcode": [18.0, 18.0, 90.0, 25.2],
        "print_barcode": True,
        "duplo_code": "007",
        "profile_margins": [0.0, 0.0, 0.0, 0.0],
        "profile_gutters": [0.0, 0.0],
        "template_barcode_scalar": [18.0, 18.0, 90.0, 25.2],
        "template_duplo": "007",
    },
    {
        "name": "Program Inserts",
        "sheet": [792.0, 1224.0],
        "cut": [396.0, 612.0],
        "bleed": 0.0,
        "columns": 2,
        "rows": 2,
        "barcode": [None, None, 90.0, 25.2],
        "print_barcode": True,
        "duplo_code": "",
        "profile_margins": [0.0, 0.0, 0.0, 0.0],
        "profile_gutters": [0.0, 0.0],
        "template_barcode_scalar": [None, None, 90.0, 25.2],
        "template_duplo": "",
    },
    {
        "name": "Normal Letter (8.5x11)",
        "sheet": [612.0, 792.0],
        "cut": [612.0, 792.0],
        "bleed": 0.0,
        "columns": 1,
        "rows": 1,
        "barcode": [None, None, 90.0, 25.2],
        "print_barcode": False,
        "duplo_code": "",
        "profile_margins": [0.0, 0.0, 0.0, 0.0],
        "profile_gutters": [0.0, 0.0],
        "template_barcode_scalar": [None, None, 90.0, 25.2],
        "template_duplo": "",
    },
    {
        "name": "Connect Card",
        "sheet": [936.0, 1368.0],
        "cut": [270.0, 630.0],
        "bleed": 9.0,
        "columns": 3,
        "rows": 2,
        "barcode": [None, None, 90.0, 25.2],
        "print_barcode": True,
        "duplo_code": "031",
        "profile_margins": [0.0, 0.0, 0.0, 0.0],
        "profile_gutters": [0.0, 0.0],
        "template_barcode_scalar": [None, None, 90.0, 25.2],
        "template_duplo": "031",
    },
]


def _size(name, width, height):
    size = SimpleNamespace(width=Decimal(str(width)), height=Decimal(str(height)))
    return size


def _make_profile(
    *,
    name="Spec Profile",
    sheet=(936, 1368),
    cut=(252, 144),
    bleed=9,
    columns=2,
    rows=2,
    barcode=(18, 18, 90, 25.2),
    duplo="003",
    print_barcode=True,
    gutters=(0, 0),
    margins=(0, 0, 0, 0),
):
    sheet_size = _size(f"{sheet[0]}x{sheet[1]}", *sheet)
    cut_size = _size(f"{cut[0]}x{cut[1]}", *cut)
    return CutterProfile.objects.create(
        name=name,
        duplo_code=duplo,
        sheet_width=sheet_size.width,
        sheet_height=sheet_size.height,
        cut_width=cut_size.width,
        cut_height=cut_size.height,
        bleed=Decimal(str(bleed)),
        margin_left=Decimal(str(margins[0])),
        margin_right=Decimal(str(margins[1])),
        margin_top=Decimal(str(margins[2])),
        margin_bottom=Decimal(str(margins[3])),
        gutter_horizontal=Decimal(str(gutters[0])),
        gutter_vertical=Decimal(str(gutters[1])),
        columns=columns,
        rows=rows,
        barcode_x=Decimal(str(barcode[0])) if barcode[0] is not None else None,
        barcode_y=Decimal(str(barcode[1])) if barcode[1] is not None else None,
        barcode_width=Decimal(str(barcode[2])),
        barcode_height=Decimal(str(barcode[3])),
        print_barcode=print_barcode,
    )


def test_job_spec_is_immutable_and_round_trips_dict():
    stock = PaperStock.objects.get(key="13x19-60-omnilux")
    stock.fiery_pcmid = "123"
    stock.fiery_media_type = "Plain"
    stock.fiery_media_weight = "81_91"
    stock.fiery_media_color = "White"
    stock.fiery_print_size = "13x19"
    stock.duplex = "duplex_long"
    stock.save()
    profile = _make_profile(name="Roundtrip Cutter Profile")
    spec = resolve_option_job_spec(cutter_profile=profile, paper_stock=stock)
    assert isinstance(spec, JobSpec)
    assert spec.version == JOB_SPEC_VERSION
    assert spec.media.pcmid == "123"
    assert spec.media.paper_stock_key == "13x19-60-omnilux"
    assert spec.print.source == "paper_stock"
    assert spec.print.duplex == "duplex_long"
    assert spec.geometry.duplo_code == "003"
    with pytest.raises(FrozenInstanceError):
        spec.geometry.sheet_width = 1
    restored = JobSpec.from_dict(spec.to_dict())
    assert restored.to_dict() == spec.to_dict()


def test_resolver_uses_stock_override_and_validates_sheet_match():
    profile = _make_profile(name="Override Profile")
    matching = PaperStock.objects.get(key="13x19-60-omnilux")
    wrong = PaperStock.objects.get(key="8.5x11-60-omnilux")
    spec = resolve_option_job_spec(cutter_profile=profile, paper_stock=matching)
    assert spec.media.paper_stock_key == matching.key
    with pytest.raises(JobSpecError, match="does not match cutter profile sheet"):
        resolve_option_job_spec(cutter_profile=profile, paper_stock=wrong)
    envelope = PaperStock.objects.get(key="env-a9-24-wove")
    # Catalog-populated envelope dimensions are authoritative too, so an
    # envelope no longer matches a 13x19 cutter sheet.
    with pytest.raises(JobSpecError, match="does not match cutter profile sheet"):
        resolve_option_job_spec(cutter_profile=profile, paper_stock=envelope)


def test_resolver_accepts_flipped_sheet_orientation():
    """A stock stored as 19×13 still matches a 13×19 cutter sheet."""
    profile = _make_profile(name="Flipped Sheet Profile")
    flipped = PaperStock.objects.create(
        key="test-flipped-19x13",
        name="13×19 Flipped Stock",
        kind=PaperStock.Kind.SHEET,
        fiery_pcmid="test-flipped",
        sheet_width=Decimal("1368"),
        sheet_height=Decimal("936"),
        duplex="duplex_long",
        printer_queue="fiery_hold",
        hold=True,
    )
    spec = resolve_option_job_spec(cutter_profile=profile, paper_stock=flipped)
    assert spec.media.paper_stock_key == flipped.key
    assert spec.geometry.sheet_width == 936.0
    assert spec.geometry.sheet_height == 1368.0
    assert profile.sheet_matches_paper_stock(flipped) is True


def test_resolver_rejects_grid_overflow_from_cutter_profile():
    profile = _make_profile(
        name="Overflow Profile", cut=(432, 432), columns=3, rows=1, bleed=0
    )
    with pytest.raises(JobSpecError, match="does not fit"):
        resolve_profile_geometry(profile)
    assert profile.grid_fits_sheet is False


def test_resolver_validates_live_fiery_v4_property_constraints():
    stock = PaperStock.objects.get(key="13x19-60-omnilux")
    # Exercise the raw print preset options as the media-attribute source;
    # a catalog-linked stock's fiery_media_type overrides them in send.
    stock.fiery_media_type = ""
    stock.fiery_options = {"EFMediaType": "Plain", "EFPrintSize": "13x19"}
    stock.save()
    profile = _make_profile(name="Property Validation Profile", duplo="003")
    properties = [
        {"id": "EFMediaType", "values": ["Plain", "CoatedMatteOffset"]},
        {"id": "EFPrintSize", "values": ["13x19"]},
    ]
    spec = resolve_option_job_spec(
        cutter_profile=profile,
        paper_stock=stock,
        fiery_properties=properties,
    )
    assert spec.print.attributes["EFMediaType"] == "Plain"

    stock.fiery_options = {"EFMediaType": "BogusMedia"}
    stock.save()
    profile2 = _make_profile(name="Bad Property Cutter Profile")
    with pytest.raises(JobSpecError, match="EFMediaType"):
        resolve_option_job_spec(
            cutter_profile=profile2,
            paper_stock=stock,
            fiery_properties=properties,
        )


def test_resolver_carries_cutter_line_lists_and_profile_duplo():
    profile = _make_profile(name="Lines Profile", duplo="049", print_barcode=False)
    profile.crease_lines = [{"x": 100, "y1": 0, "y2": 100}]
    profile.slit_lines = [{"x": 50}]
    profile.perforation_lines = [{"y": 200}]
    profile.save()
    spec = resolve_option_job_spec(cutter_profile=profile)
    assert spec.geometry.duplo_code == "049"
    assert spec.geometry.print_barcode is False
    assert spec.geometry.crease_lines == ({"x": 100, "y1": 0, "y2": 100},)
    assert spec.geometry.slit_lines == ({"x": 50},)
    assert spec.geometry.perforation_lines == ({"y": 200},)


def test_profile_cut_dimensions_drive_job_spec_geometry():
    sheet_size = _size("13x19", 936, 1368)
    cut_size = _size("6x9", 432, 648)
    profile = CutterProfile.objects.create(
        name="S13_6x9_4up_Half_Crease_Bleed Profile",
        duplo_code="049",
        sheet_width=sheet_size.width,
        sheet_height=sheet_size.height,
        cut_width=cut_size.width,
        cut_height=cut_size.height,
        bleed=Decimal("9"),
        columns=2,
        rows=2,
        barcode_x=Decimal("14.184"),
        barcode_y=Decimal("14.184"),
        barcode_width=Decimal("57.6"),
        barcode_height=Decimal("18"),
    )
    assert profile.cut_width == Decimal("432")
    assert profile.cut_height == Decimal("648")
    spec = resolve_option_job_spec(cutter_profile=profile)
    assert spec.geometry.cut_width == 432.0
    assert spec.geometry.cut_height == 648.0
    assert spec.geometry.duplo_code == "049"
    target = profile_imposition_target(profile, name="S13_6x9_4up_Half_Crease_Bleed")
    layout = get_template_effective_margins(target)
    assert layout["cell_w"] == pytest.approx(450.0)
    assert layout["cell_h"] == pytest.approx(666.0)


@pytest.mark.parametrize("row", LIVE_17_TEMPLATES, ids=lambda r: r["name"])
def test_17_live_shaped_profiles_resolved_geometry_matches_legacy(row):
    sheet_size = _size(f"{row['sheet'][0]}x{row['sheet'][1]}", *row["sheet"])
    cut_size = _size(f"{row['cut'][0]}x{row['cut'][1]}", *row["cut"])
    profile = CutterProfile.objects.create(
        name=f"Live Profile {row['name']}",
        duplo_code=row["template_duplo"],
        sheet_width=sheet_size.width,
        sheet_height=sheet_size.height,
        cut_width=cut_size.width,
        cut_height=cut_size.height,
        bleed=Decimal(str(row["bleed"])),
        margin_left=Decimal(str(row["profile_margins"][0])),
        margin_right=Decimal(str(row["profile_margins"][1])),
        margin_top=Decimal(str(row["profile_margins"][2])),
        margin_bottom=Decimal(str(row["profile_margins"][3])),
        gutter_horizontal=Decimal(str(row["profile_gutters"][0])),
        gutter_vertical=Decimal(str(row["profile_gutters"][1])),
        columns=row["columns"],
        rows=row["rows"],
        barcode_x=Decimal(str(row["barcode"][0]))
        if row["barcode"][0] is not None
        else None,
        barcode_y=Decimal(str(row["barcode"][1]))
        if row["barcode"][1] is not None
        else None,
        barcode_width=Decimal(str(row["barcode"][2])),
        barcode_height=Decimal(str(row["barcode"][3])),
        print_barcode=row["print_barcode"],
    )

    geometry, warnings = resolve_profile_geometry(profile)
    assert warnings == []
    assert geometry.source == "cutter_profile"
    assert geometry.sheet_width == pytest.approx(row["sheet"][0])
    assert geometry.sheet_height == pytest.approx(row["sheet"][1])
    assert geometry.cut_width == pytest.approx(row["cut"][0])
    assert geometry.cut_height == pytest.approx(row["cut"][1])
    assert geometry.bleed == pytest.approx(row["bleed"])
    assert (geometry.columns, geometry.rows) == (row["columns"], row["rows"])

    # Independent legacy layout math (old template scalar behaviour).
    cell_w = row["cut"][0] + 2 * row["bleed"]
    cell_h = row["cut"][1] + 2 * row["bleed"]
    grid_w = (
        row["columns"] * cell_w + max(0, row["columns"] - 1) * row["profile_gutters"][0]
    )
    grid_h = row["rows"] * cell_h + max(0, row["rows"] - 1) * row["profile_gutters"][1]
    assert geometry.cell_width == pytest.approx(cell_w)
    assert geometry.cell_height == pytest.approx(cell_h)
    assert geometry.margin_left == pytest.approx((row["sheet"][0] - grid_w) / 2)
    assert geometry.margin_top == pytest.approx((row["sheet"][1] - grid_h) / 2)
    assert geometry.margin_right == geometry.margin_left
    assert geometry.margin_bottom == geometry.margin_top
    assert geometry.barcode_x == pytest.approx(row["barcode"][0])
    assert geometry.barcode_y == pytest.approx(row["barcode"][1])
    assert geometry.barcode_width == pytest.approx(row["barcode"][2])
    assert geometry.barcode_height == pytest.approx(row["barcode"][3])
    assert geometry.duplo_code == row["template_duplo"]


def test_gutters_are_reflected_in_cell_rects():
    profile = _make_profile(
        name="Gutter Profile",
        sheet=(1000, 1000),
        cut=(300, 300),
        bleed=0,
        columns=2,
        rows=2,
        gutters=(100, 50),
    )
    geometry, _warnings = resolve_profile_geometry(profile)
    assert geometry.cell_width == pytest.approx(300)
    first = geometry.cells[0]
    second_col = geometry.cells[1]
    next_row = geometry.cells[2]
    assert pytest.approx(first.trim_left) == geometry.margin_left
    assert pytest.approx(second_col.trim_left) == geometry.margin_left + 400
    assert pytest.approx(next_row.trim_bottom) == first.trim_bottom - 350


def test_job_spec_barcode_override_optional_and_duplo_auto_placement():
    from apps.impose.barcode import (
        default_barcode_block_position,
        resolve_geometry_barcode_placement,
    )
    from apps.impose.jobspec import MediaSpec, PrintSpec

    # NULL barcode_x/barcode_y are optional overrides: JobSpec preserves them
    # and placement resolves to the canonical Duplo auto position.
    profile = _make_profile(
        name="Auto Barcode Profile",
        barcode=(None, None, 90, 25.2),
        margins=(36, 36, 36, 36),
    )
    geometry, warnings = resolve_profile_geometry(profile)
    assert warnings == []
    assert geometry.barcode_x is None
    assert geometry.barcode_y is None
    assert (geometry.barcode_width, geometry.barcode_height) == (
        pytest.approx(90.0),
        pytest.approx(25.2),
    )
    placement = resolve_geometry_barcode_placement(
        geometry, geometry.barcode_x, geometry.barcode_y
    )
    assert placement.available is True
    assert placement.source == "auto"
    default_x, default_y = default_barcode_block_position(
        geometry.sheet_width, geometry.sheet_height
    )
    assert placement.block_x == pytest.approx(default_x)
    assert placement.block_y == pytest.approx(default_y)

    spec = JobSpec(
        geometry=geometry,
        media=MediaSpec(),
        print=PrintSpec(source="none"),
    )
    assert JobSpec.from_dict(spec.to_dict()).to_dict() == spec.to_dict()

    # Legacy stored overrides remain in the snapshot (not silently migrated)
    # but placement rejects them and falls back to compliant auto placement.
    legacy = _make_profile(
        name="Legacy Barcode Profile",
        barcode=(14.184, 14.184, 57.6, 18.0),
        margins=(36, 36, 36, 36),
    )
    legacy_geometry, _warnings = resolve_profile_geometry(legacy)
    assert legacy_geometry.barcode_x == pytest.approx(14.184)
    assert legacy_geometry.barcode_y == pytest.approx(14.184)
    legacy_placement = resolve_geometry_barcode_placement(
        legacy_geometry,
        legacy_geometry.barcode_x,
        legacy_geometry.barcode_y,
    )
    assert legacy_placement.available is True
    assert legacy_placement.source == "auto"
    assert legacy_placement.warnings
