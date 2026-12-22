import importlib
from decimal import Decimal

import pytest
from django.apps import apps as django_apps

from apps.cutter.models import CutterProfile, CutterProgram
from apps.estimates.models import PaperStock
from apps.estimates.pricing import STOCKS
from apps.impose.models import ImpositionTemplate, PrintSize, Size
from apps.routing.models import PrinterProfile, RoutingPreset

pytestmark = pytest.mark.django_db

size_backfill = importlib.import_module("apps.impose.migrations.0018_size_unification")
paper_stock_backfill = importlib.import_module(
    "apps.estimates.migrations.0003_backfill_paper_stocks"
)
cutter_backfill = importlib.import_module("apps.cutter.migrations.0003_cutterprofile")
routing_backfill = importlib.import_module(
    "apps.routing.migrations.0006_printerprofile"
)
pairing_backfill = importlib.import_module(
    "apps.impose.migrations.0019_template_pairing"
)


def test_migration_backfills_30_stocks_with_stable_keys_and_pricing():
    rows = {row.key: row for row in PaperStock.objects.all()}
    assert set(rows) == {stock.key for stock in STOCKS}
    assert len(rows) == 30

    for item in STOCKS:
        row = rows[item.key]
        assert row.name == item.name
        assert row.kind == item.kind
        assert row.cmp_item == item.cmp_item
        assert row.core is item.core
        assert row.carton == item.carton
        assert row.notes == item.note
        assert row.active is True
        expected = (
            Decimal(str(item.price_per_m)) if item.price_per_m is not None else None
        )
        assert row.price_per_m == expected
        # No invented press identity during the pricing backfill.
        assert row.fiery_pcmid == ""
        assert row.fiery_catalog_name == ""
        if item.kind == "sheet":
            assert row.sheet_size_id is not None
            assert row.sheet_size.width > 0
            assert row.sheet_size.height > 0
        else:
            assert row.sheet_size_id is None

    assert not hasattr(PaperStock, "tray")
    assert rows["env-10-window"].price_per_m is None
    assert rows["13x19-60-omnilux"].sheet_size.width == Decimal("936.000")
    assert rows["13x19-60-omnilux"].sheet_size.height == Decimal("1368.000")


def test_paper_stock_backfill_is_idempotent_and_preserves_local_pricing():
    stock = PaperStock.objects.get(key="8.5x11-60-omnilux")
    stock.price_per_m = Decimal("19.99")
    stock.notes = "Locally edited price"
    stock.save(update_fields=["price_per_m", "notes"])

    result = paper_stock_backfill.forwards(django_apps, None)

    stock.refresh_from_db()
    assert PaperStock.objects.count() == 30
    assert result["created"] == 0
    assert stock.price_per_m == Decimal("19.99")
    assert stock.notes == "Locally edited price"


def test_size_backfill_maps_print_sizes_and_template_26_scalar_fallback():
    assert PrintSize.objects.count() >= 20
    assert not PrintSize.objects.filter(size__isnull=True).exists()

    sheet = PrintSize.objects.get(name="13 × 19 in")
    assert sheet.size_id is not None
    assert (sheet.size.width, sheet.size.height) == (
        Decimal("936.000"),
        Decimal("1368.000"),
    )

    print_size_count = PrintSize.objects.count()
    template = ImpositionTemplate.objects.create(
        name="S13_6x9_4up_Half_Crease_Bleed",
        cut_size=None,
        sheet_size=sheet,
        cut_width=Decimal("432.000"),
        cut_height=Decimal("648.000"),
        sheet_width=Decimal("936.000"),
        sheet_height=Decimal("1368.000"),
        bleed=Decimal("9.000"),
        columns=2,
        rows=2,
        notes="6x9 half-crease — 4up",
    )

    size_backfill.forwards(django_apps, None)

    cut_size = Size.objects.get(width=Decimal("432.000"), height=Decimal("648.000"))
    assert cut_size.name == "6 × 9 in"
    assert PrintSize.objects.count() == print_size_count
    assert not PrintSize.objects.filter(width=432, height=648).exists()
    template.refresh_from_db()
    assert template.cut_size_id is None
    assert template.cut_width == Decimal("432.000")
    assert template.cut_height == Decimal("648.000")


def test_cutter_profile_backfill_geometry_and_barcode_precedence():
    sheet = PrintSize.objects.get(name="13 × 19 in")
    cut = PrintSize.objects.get(name="3.5 × 2 in")
    print_size_count = PrintSize.objects.count()

    cutter_program = CutterProgram.objects.create(
        name="S13_3.5x2_24up_Business_Card",
        duplo_code="003",
        barcode_x=Decimal("18.000"),
        barcode_y=Decimal("9.000"),
        barcode_width=Decimal("90.000"),
        barcode_height=Decimal("25.200"),
    )
    template = ImpositionTemplate.objects.create(
        name="S13_3.5x2_24up_Business_Card",
        cut_size=cut,
        sheet_size=sheet,
        bleed=Decimal("9.000"),
        columns=3,
        rows=8,
        barcode_x=Decimal("14.184"),
        barcode_y=Decimal("14.184"),
        barcode_width=Decimal("57.600"),
        barcode_height=Decimal("18.000"),
        cutter_program=cutter_program,
    )

    # Template 26-like row: no cutter_program, scalar 6x9 cut fallback, and a
    # same-named current cutter program row (code 049 in the live DB).
    CutterProgram.objects.create(
        name="S13_6x9_4up_Half_Crease_Bleed",
        duplo_code="049",
        barcode_width=Decimal("90.000"),
        barcode_height=Decimal("25.200"),
    )
    legacy_template = ImpositionTemplate.objects.create(
        name="S13_6x9_4up_Half_Crease_Bleed",
        cut_size=None,
        sheet_size=sheet,
        cut_width=Decimal("432.000"),
        cut_height=Decimal("648.000"),
        sheet_width=Decimal("936.000"),
        sheet_height=Decimal("1368.000"),
        bleed=Decimal("9.000"),
        columns=2,
        rows=2,
        barcode_x=Decimal("14.184"),
        barcode_y=Decimal("14.184"),
        barcode_width=Decimal("57.600"),
        barcode_height=Decimal("18.000"),
        cutter_program=None,
        notes="6x9 half-crease — 4up",
    )

    result = cutter_backfill.forwards(django_apps, None)

    assert result["templates_backfilled"] == 2
    assert CutterProfile.objects.count() >= 60

    profile = CutterProfile.objects.get(legacy_cutter_program=cutter_program)
    assert profile.name == template.name
    assert profile.duplo_code == "003"
    assert profile.sheet_size_id == sheet.size_id
    assert profile.cut_size_id == cut.size_id
    assert profile.columns == 3
    assert profile.rows == 8
    assert profile.bleed == Decimal("9.000")
    # Cutter program barcode placement wins over template fallback.
    assert profile.barcode_x == Decimal("18.000")
    assert profile.barcode_y == Decimal("9.000")
    assert profile.barcode_width == Decimal("90.000")
    assert profile.barcode_height == Decimal("25.200")

    legacy_profile = CutterProfile.objects.get(name=legacy_template.name)
    assert legacy_profile.cut_size.width == Decimal("432.000")
    assert legacy_profile.cut_size.name == "6 × 9 in"
    # No legacy cutter_program on template 26 -> template barcode wins.
    assert legacy_profile.barcode_x == Decimal("14.184")
    assert legacy_profile.barcode_width == Decimal("57.600")
    assert legacy_profile.barcode_height == Decimal("18.000")
    # 6x9 geometry came from scalar fallback, never a new PrintSize row.
    assert PrintSize.objects.count() == print_size_count
    assert not PrintSize.objects.filter(width=432, height=648).exists()

    # Idempotent second pass.
    count_before = CutterProfile.objects.count()
    cutter_backfill.forwards(django_apps, None)
    assert CutterProfile.objects.count() == count_before


def test_printer_profile_backfill_maps_only_unambiguous_stocks_and_flags_rest():
    preset_12x18 = RoutingPreset.objects.create(
        name="12x18 Cover",
        printer_queue="fiery_hold",
        copies=2,
        fiery_options={
            "EFDuplex": "TopTop",
            "EFColorMode": "CMYK",
            "EFMediaType": "Plain",
            "EFPrintSize": "TabloidExtra",
        },
    )
    preset_letter = RoutingPreset.objects.create(
        name="8.5x11",
        printer_queue="fiery_hold",
        fiery_options={"InputSlot": "Tray2", "EFMediaType": "Plain"},
    )
    preset_13x19_cover = RoutingPreset.objects.create(
        name="13x19 Cover",
        fiery_options={
            "EFDuplex": "TopTop",
            "EFMediaType": "Plain",
            "EFPrintSize": "13x19",
        },
    )
    preset_13x19_text = RoutingPreset.objects.create(
        name="13x19 Text",
        fiery_options={
            "EFColorMode": "Grayscale",
            "EFMediaType": "CoatedMatteOffset",
            "EFPrintSize": "13x19",
        },
    )

    result = routing_backfill.forwards(django_apps, None)
    assert result["created"] >= 4

    cover = PrinterProfile.objects.get(legacy_routing_preset=preset_12x18)
    assert cover.paper_stock.key == "12x18-80-blazer-cover"
    assert cover.copies == 2
    assert cover.duplex == PrinterProfile.Duplex.DUPLEX_LONG
    assert cover.color_mode == PrinterProfile.ColorMode.COLOR
    assert cover.hold is True
    assert cover.needs_review is False
    assert cover.fiery_options["EFDuplex"] == "TopTop"

    letter = PrinterProfile.objects.get(legacy_routing_preset=preset_letter)
    assert letter.paper_stock.key == "8.5x11-60-omnilux"
    assert letter.printer_queue == "fiery_hold"
    assert letter.needs_review is False

    unmapped_cover = PrinterProfile.objects.get(
        legacy_routing_preset=preset_13x19_cover
    )
    assert unmapped_cover.paper_stock_id is None
    assert unmapped_cover.needs_review is True
    assert "multiple" in unmapped_cover.notes.lower()

    unmapped_text = PrinterProfile.objects.get(legacy_routing_preset=preset_13x19_text)
    assert unmapped_text.paper_stock_id is None
    assert unmapped_text.needs_review is True
    assert unmapped_text.color_mode == PrinterProfile.ColorMode.BW

    # Existing seeded debug preset profile was flagged without a paper stock.
    debug = PrinterProfile.objects.get(name="Print to PDF (Debug)")
    assert debug.paper_stock_id is None
    assert debug.needs_review is True
    assert debug.hold is False

    count_before = PrinterProfile.objects.count()
    routing_backfill.forwards(django_apps, None)
    assert PrinterProfile.objects.count() == count_before


def test_template_pairing_backfill_preserves_old_fields_and_template_26_name_match():
    stock = PaperStock.objects.get(key="8.5x11-60-omnilux")
    preset = RoutingPreset.objects.create(name="Pairing Preset")
    printer_profile = PrinterProfile.objects.create(
        name="Pairing Preset Profile",
        paper_stock=stock,
        legacy_routing_preset=preset,
    )
    cutter_program = CutterProgram.objects.create(
        name="Pairing Cutter Program", duplo_code="901"
    )
    cutter_profile = CutterProfile.objects.create(
        name="Pairing Cutter Program", legacy_cutter_program=cutter_program
    )
    cutter_26 = CutterProfile.objects.create(name="S13_6x9_4up_Half_Crease_Bleed")

    template = ImpositionTemplate.objects.create(
        name="Pairing Cutter Program",
        sheet_width=Decimal("612"),
        sheet_height=Decimal("792"),
        cut_width=Decimal("396"),
        cut_height=Decimal("612"),
        columns=2,
        rows=2,
        routing_preset=preset,
        cutter_program=cutter_program,
        notes="original notes",
    )
    template_26 = ImpositionTemplate.objects.create(
        name="S13_6x9_4up_Half_Crease_Bleed",
        cut_size=None,
        cut_width=Decimal("432"),
        cut_height=Decimal("648"),
        sheet_width=Decimal("936"),
        sheet_height=Decimal("1368"),
        columns=2,
        rows=2,
        routing_preset=None,
        cutter_program=None,
        notes="6x9 fallback",
    )

    result = pairing_backfill.forwards(django_apps, None)
    assert result["updated"] >= 2

    template.refresh_from_db()
    assert template.cutter_profile_id == cutter_profile.pk
    assert template.printer_profile_id == printer_profile.pk
    assert template.paper_stock_id == stock.pk
    # Old behaviour/fields untouched.
    assert template.routing_preset_id == preset.pk
    assert template.cutter_program_id == cutter_program.pk
    assert template.cut_width == Decimal("396")
    assert template.notes == "original notes"

    template_26.refresh_from_db()
    assert template_26.cutter_profile_id == cutter_26.pk
    assert template_26.printer_profile_id is None
    assert template_26.paper_stock_id is None
    assert template_26.cut_size_id is None
    assert template_26.cut_width == Decimal("432")
    assert template_26.cut_height == Decimal("648")

    pairing_backfill.forwards(django_apps, None)
    template_26.refresh_from_db()
    assert template_26.cutter_profile_id == cutter_26.pk
