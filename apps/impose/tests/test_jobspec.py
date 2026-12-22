from dataclasses import FrozenInstanceError
from decimal import Decimal

import pytest

from apps.cutter.models import CutterProfile, CutterProgram
from apps.estimates.models import PaperStock
from apps.impose.jobspec import (
    JOB_SPEC_VERSION,
    JobSpec,
    JobSpecError,
    resolve_geometry,
    resolve_job_spec,
)
from apps.impose.models import ImpositionTemplate, PrintSize, Size
from apps.impose.services import get_template_effective_margins
from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db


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
        "name": "S13_3.5_2.5_18up_Trading_Cards",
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
    size, _ = Size.objects.get_or_create(
        width=Decimal(str(width)),
        height=Decimal(str(height)),
        defaults={"name": name},
    )
    return size


def _make_template(
    *,
    name="Spec Template",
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
    stock=None,
    printer_profile=None,
    profile_name=None,
):
    sheet_size = _size(f"{sheet[0]}x{sheet[1]}", *sheet)
    cut_size = _size(f"{cut[0]}x{cut[1]}", *cut)
    profile = CutterProfile.objects.create(
        name=profile_name or f"Profile {name}",
        duplo_code=duplo,
        sheet_size=sheet_size,
        cut_size=cut_size,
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
    template = ImpositionTemplate.objects.create(
        name=name,
        cutter_profile=profile,
        printer_profile=printer_profile,
        paper_stock=stock,
        sheet_width=Decimal(str(sheet[0])),
        sheet_height=Decimal(str(sheet[1])),
        cut_width=Decimal(str(cut[0])),
        cut_height=Decimal(str(cut[1])),
        bleed=Decimal(str(bleed)),
        columns=columns,
        rows=rows,
    )
    return template, profile


def test_job_spec_is_immutable_and_round_trips_dict():
    stock = PaperStock.objects.get(key="13x19-60-omnilux")
    stock.fiery_pcmid = "123"
    stock.fiery_media_type = "Plain"
    stock.fiery_media_weight = "81_91"
    stock.fiery_media_color = "White"
    stock.fiery_print_size = "13x19"
    stock.save()
    printer = PrinterProfile.objects.create(
        name="Roundtrip Profile", paper_stock=stock, copies=2, duplex="duplex_long"
    )
    template, _profile = _make_template(
        name="Roundtrip Template", stock=stock, printer_profile=printer
    )
    spec = resolve_job_spec(template)
    assert isinstance(spec, JobSpec)
    assert spec.version == JOB_SPEC_VERSION
    assert spec.media.pcmid == "123"
    assert spec.media.paper_stock_key == "13x19-60-omnilux"
    assert spec.print.source == "printer_profile"
    assert spec.geometry.duplo_code == "003"
    with pytest.raises(FrozenInstanceError):
        spec.geometry.sheet_width = 1
    restored = JobSpec.from_dict(spec.to_dict())
    assert restored.to_dict() == spec.to_dict()


def test_resolver_uses_stock_override_and_validates_sheet_match():
    template, _profile = _make_template(name="Override Template")
    matching = PaperStock.objects.get(key="13x19-60-omnilux")
    wrong = PaperStock.objects.get(key="8.5x11-60-omnilux")
    spec = resolve_job_spec(template, paper_stock_override=matching)
    assert spec.media.paper_stock_key == matching.key
    with pytest.raises(JobSpecError, match="does not match cutter profile sheet"):
        resolve_job_spec(template, paper_stock_override=wrong)
    envelope = PaperStock.objects.get(key="env-a9-24-wove")
    with pytest.raises(JobSpecError, match="no press sheet size"):
        resolve_job_spec(template, paper_stock_override=envelope)


def test_resolver_rejects_grid_overflow_from_cutter_profile():
    template, profile = _make_template(
        name="Overflow Profile", cut=(432, 432), columns=3, rows=1, bleed=0
    )
    with pytest.raises(JobSpecError, match="does not fit"):
        resolve_job_spec(template)
    assert profile.grid_fits_sheet is False


def test_resolver_validates_live_fiery_v4_property_constraints():
    valid_profile = PrinterProfile.objects.create(
        name="Valid Property Profile",
        fiery_options={"EFMediaType": "Plain", "EFPrintSize": "13x19"},
    )
    template, _profile = _make_template(
        name="Property Validation Profile", duplo="003", printer_profile=valid_profile
    )
    properties = [
        {"id": "EFMediaType", "values": ["Plain", "CoatedMatteOffset"]},
        {"id": "EFPrintSize", "values": ["13x19"]},
    ]
    spec = resolve_job_spec(template, fiery_properties=properties)
    assert spec.print.attributes["EFMediaType"] == "Plain"

    bad_profile = PrinterProfile.objects.create(
        name="Bad Property Profile",
        fiery_options={"EFMediaType": "BogusMedia"},
    )
    template2, _ = _make_template(
        name="Bad Property Template", printer_profile=bad_profile
    )
    with pytest.raises(JobSpecError, match="EFMediaType"):
        resolve_job_spec(template2, fiery_properties=properties)


def test_resolver_carries_cutter_line_lists_and_profile_duplo():
    template, profile = _make_template(
        name="Lines Template", duplo="049", print_barcode=False
    )
    profile.crease_lines = [{"x": 100, "y1": 0, "y2": 100}]
    profile.slit_lines = [{"x": 50}]
    profile.perforation_lines = [{"y": 200}]
    profile.save()
    spec = resolve_job_spec(template)
    assert spec.geometry.duplo_code == "049"
    assert spec.geometry.print_barcode is False
    assert spec.geometry.crease_lines == ({"x": 100, "y1": 0, "y2": 100},)
    assert spec.geometry.slit_lines == ({"x": 50},)
    assert spec.geometry.perforation_lines == ({"y": 200},)


def test_template_26_scalar_cut_size_works_through_cutter_profile_size_without_printsize():
    print_size_count = PrintSize.objects.count()
    sheet_size = _size("13x19", 936, 1368)
    cut_size = _size("6x9", 432, 648)
    profile = CutterProfile.objects.create(
        name="Template 26 Profile",
        duplo_code="049",
        sheet_size=sheet_size,
        cut_size=cut_size,
        bleed=Decimal("9"),
        columns=2,
        rows=2,
        barcode_x=Decimal("14.184"),
        barcode_y=Decimal("14.184"),
        barcode_width=Decimal("57.6"),
        barcode_height=Decimal("18"),
    )
    template = ImpositionTemplate.objects.create(
        name="S13_6x9_4up_Half_Crease_Bleed",
        cutter_profile=profile,
        sheet_size=None,
        cut_size=None,
        cut_width=Decimal("432"),
        cut_height=Decimal("648"),
        sheet_width=Decimal("936"),
        sheet_height=Decimal("1368"),
        bleed=Decimal("9"),
        columns=2,
        rows=2,
    )
    assert template.cut_size_id is None
    assert PrintSize.objects.count() == print_size_count
    spec = resolve_job_spec(template)
    assert spec.geometry.cut_width == 432.0
    assert spec.geometry.cut_height == 648.0
    assert spec.geometry.duplo_code == "049"
    layout = get_template_effective_margins(template)
    assert layout["cell_w"] == pytest.approx(450.0)
    assert layout["cell_h"] == pytest.approx(666.0)


@pytest.mark.parametrize("row", LIVE_17_TEMPLATES, ids=lambda r: r["name"])
def test_17_live_shaped_templates_resolved_geometry_matches_legacy(row):
    sheet_size = _size(f"{row['sheet'][0]}x{row['sheet'][1]}", *row["sheet"])
    cut_size = _size(f"{row['cut'][0]}x{row['cut'][1]}", *row["cut"])
    profile = CutterProfile.objects.create(
        name=f"Live Profile {row['name']}",
        duplo_code=row["template_duplo"],
        sheet_size=sheet_size,
        cut_size=cut_size,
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
    program = None
    if row["duplo_code"]:
        program = CutterProgram.objects.create(
            name=f"Live Cutter {row['name']}",
            duplo_code=row["duplo_code"],
            barcode_x=Decimal(str(row["barcode"][0]))
            if row["barcode"][0] is not None
            else None,
            barcode_y=Decimal(str(row["barcode"][1]))
            if row["barcode"][1] is not None
            else None,
            barcode_width=Decimal(str(row["barcode"][2])),
            barcode_height=Decimal(str(row["barcode"][3])),
        )
    template = ImpositionTemplate.objects.create(
        name=row["name"],
        cutter_profile=profile,
        cutter_program=program,
        sheet_width=Decimal(str(row["sheet"][0])),
        sheet_height=Decimal(str(row["sheet"][1])),
        cut_width=Decimal(str(row["cut"][0])),
        cut_height=Decimal(str(row["cut"][1])),
        bleed=Decimal(str(row["bleed"])),
        columns=row["columns"],
        rows=row["rows"],
    )
    # Restore the legacy scalar duplicates exactly as imported before sync.
    ImpositionTemplate.objects.filter(pk=template.pk).update(
        barcode_x=Decimal(str(row["template_barcode_scalar"][0]))
        if row["template_barcode_scalar"][0] is not None
        else None,
        barcode_y=Decimal(str(row["template_barcode_scalar"][1]))
        if row["template_barcode_scalar"][1] is not None
        else None,
        barcode_width=Decimal(str(row["template_barcode_scalar"][2])),
        barcode_height=Decimal(str(row["template_barcode_scalar"][3])),
    )
    template.refresh_from_db()

    geometry, warnings = resolve_geometry(template)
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
    template, _profile = _make_template(
        name="Gutter Template",
        sheet=(1000, 1000),
        cut=(300, 300),
        bleed=0,
        columns=2,
        rows=2,
        gutters=(100, 50),
    )
    geometry, _warnings = resolve_geometry(template)
    assert geometry.cell_width == pytest.approx(300)
    first = geometry.cells[0]
    second_col = geometry.cells[1]
    next_row = geometry.cells[2]
    assert pytest.approx(first.trim_left) == geometry.margin_left
    assert pytest.approx(second_col.trim_left) == geometry.margin_left + 400
    assert pytest.approx(next_row.trim_bottom) == first.trim_bottom - 350
