"""Tests for the Option A curation plan/apply (apps/impose/curation.py)."""

from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.curation import (
    ARCHIVE_PROFILES,
    apply_curation_plan,
    build_curation_plan,
)
from apps.impose.models import ImpositionTemplate, Product, ProductCategory, Size
from apps.jobs.models import PrintJob
from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db

POINTS = Decimal("72")


@pytest.fixture(autouse=True)
def blank_slate(db):
    """Clear migration-seeded rows so each test controls ids/keys exactly.

    The test database is seeded by data migrations (21 Sizes, 30 PaperStocks,
    60 CutterProfiles, 1 PrinterProfile); the curation plan is id/key-based,
    so tests need a deterministic blank slate. pytest-django rolls the
    deletions back after each test.
    """
    PrintJob.objects.all().delete()
    ImpositionTemplate.objects.all().delete()
    Product.objects.all().delete()
    CutterProfile.objects.all().delete()
    PrinterProfile.objects.all().delete()
    PaperStock.objects.all().delete()
    Size.objects.all().delete()
    ProductCategory.objects.all().delete()


def make_size(width_in, height_in, name, **fields):
    size = Size.objects.create(
        width=Decimal(str(width_in)) * POINTS,
        height=Decimal(str(height_in)) * POINTS,
        name=name,
        **fields,
    )
    return size


def make_profile(name, cut_size=None, sheet_size=None, pk=None, **fields):
    return CutterProfile.objects.create(
        id=pk,
        name=name,
        cut_size=cut_size,
        sheet_size=sheet_size,
        **fields,
    )


def make_stock(key, name, sheet_size=None, **fields):
    return PaperStock.objects.create(
        key=key, name=name, sheet_size=sheet_size, **fields
    )


def make_template(name, profile, **fields):
    return ImpositionTemplate.objects.create(
        name=name, cutter_profile=profile, **fields
    )


def make_product(name, width_in, height_in, **fields):
    return Product.objects.create(
        name=name,
        final_width=Decimal(str(width_in)) * POINTS,
        final_height=Decimal(str(height_in)) * POINTS,
        **fields,
    )


def make_category(name):
    return ProductCategory.objects.create(name=name)


def make_pp(name, stock=None, **fields):
    return PrinterProfile.objects.create(name=name, paper_stock=stock, **fields)


def backfill_dimensions():
    """Mirror the Stage 1 migrations so dimension readers see column values."""
    from apps.impose.product_backfill import (
        backfill_cutter_profile_dimensions,
        backfill_paper_stock_dimensions,
    )

    backfill_cutter_profile_dimensions(CutterProfile)
    backfill_paper_stock_dimensions(PaperStock)


# ── Archive plan ────────────────────────────────────────────────────────────


def test_archive_list_deactivates_profiles_and_unpublishes_templates():
    cut = make_size(4, 2, "4 × 2 in")
    sheet = make_size(13, 19, "13 × 19 in")
    for pk, (name, _reason) in ARCHIVE_PROFILES.items():
        profile = make_profile(name, cut_size=cut, sheet_size=sheet, pk=pk)
        make_template(f"tpl-{name}", profile)
    backfill_dimensions()

    plan = build_curation_plan()

    assert plan["counts"]["profiles_to_archive"] == len(ARCHIVE_PROFILES)
    assert plan["counts"]["templates_to_unpublish"] == len(ARCHIVE_PROFILES)
    apply_curation_plan(plan)
    for pk, (name, _reason) in ARCHIVE_PROFILES.items():
        profile = CutterProfile.objects.get(pk=pk)
        assert profile.active is False, name
        template = ImpositionTemplate.objects.get(cutter_profile=profile)
        assert template.is_published is False
    # Rows are never deleted.
    assert CutterProfile.objects.count() == len(ARCHIVE_PROFILES)
    assert ImpositionTemplate.objects.count() == len(ARCHIVE_PROFILES)


def test_archive_skips_profile_referenced_by_jobs():
    cut = make_size(4, 2, "4 × 2 in")
    sheet = make_size(13, 19, "13 × 19 in")
    profile = make_profile("ss1", cut_size=cut, sheet_size=sheet, pk=66)
    template = make_template("tpl-ss1", profile)
    PrintJob.objects.create(name="history.pdf", imposition_template=template)
    backfill_dimensions()

    plan = build_curation_plan()

    assert plan["counts"]["profiles_to_archive"] == 0
    assert any("history safety" in w for w in plan["warnings"])
    apply_curation_plan(plan)
    profile.refresh_from_db()
    assert profile.active is True


def test_archive_name_drift_guard_skips_mismatched_id():
    cut = make_size(4, 2, "4 × 2 in")
    sheet = make_size(13, 19, "13 × 19 in")
    # id 66 is expected to be 'ss1'; a different name means id drift.
    make_profile("something-else", cut_size=cut, sheet_size=sheet, pk=66)
    backfill_dimensions()

    plan = build_curation_plan()

    assert plan["counts"]["profiles_to_archive"] == 0
    assert any("id drift guard" in w for w in plan["warnings"])
    assert CutterProfile.objects.get(pk=66).active is True


def test_archive_missing_id_warns():
    plan = build_curation_plan()
    assert plan["counts"]["profiles_to_archive"] == 0
    assert any("not found" in w for w in plan["warnings"])


def test_archive_second_run_reports_already_inactive():
    cut = make_size(4, 2, "4 × 2 in")
    sheet = make_size(13, 19, "13 × 19 in")
    make_profile("ss1", cut_size=cut, sheet_size=sheet, pk=66, active=False)
    backfill_dimensions()

    plan = build_curation_plan()

    assert plan["counts"]["profiles_to_archive"] == 0
    assert plan["counts"]["profiles_already_inactive"] == 1


# ── Product merges / publish / names / categories / defaults ────────────────


def test_flipped_duplicate_products_merge_to_published_orientation():
    category = make_category("Postcard")
    # One Size row per distinct dims (unique width/height constraint); the
    # published 6x4 row doubles as the cut size, like the live data.
    published = make_size(6, 4, "6 × 4 in", is_published=True, category=category)
    flipped = make_size(4, 6, "4 × 6 in", is_published=False)
    sheet = make_size(13, 19, "13 × 19 in")
    profile_a = make_profile("P-6x4", cut_size=published, sheet_size=sheet)
    profile_b = make_profile("P-4x6", cut_size=flipped, sheet_size=sheet)
    make_stock("s13", "13x19 stock", sheet_size=sheet)
    make_template("tpl-a", profile_a)
    make_template("tpl-b", profile_b)
    keep = make_product("6 × 4 in", 6, 4, is_published=True, category=category)
    dup = make_product("4 × 6 in", 4, 6, is_published=False)
    backfill_dimensions()

    plan = build_curation_plan()
    apply_curation_plan(plan)

    keep.refresh_from_db()
    dup.refresh_from_db()
    assert keep.is_active is True
    assert dup.is_active is False
    assert dup.is_published is False
    assert Product.objects.count() == 2  # never deleted
    merge = next(m for m in plan["product_merges"] if m["deactivated_id"] == dup.pk)
    assert merge["canonical_id"] == keep.pk


def test_publish_flag_follows_published_size_within_tolerance():
    # Published size is 5.8333 × 8.2639 in; the product stores Duplo mm
    # points (5.8281 × 8.268 in) — within the 0.01 in tolerance.
    make_size(5.83333, 8.26389, "A6 Folded Card", is_published=True)
    product = make_product("5.8281 × 8.268 in", 5.82812, 8.268, is_published=False)
    backfill_dimensions()

    plan = build_curation_plan()
    apply_curation_plan(plan)

    product.refresh_from_db()
    assert product.is_published is True
    assert product.name == "A6 Folded Card"


def test_unpublished_product_without_published_size_stays_unpublished():
    make_size(5, 7, "5 × 7 in", is_published=False)
    product = make_product("5 × 7 in", 5, 7, is_published=True)
    backfill_dimensions()

    plan = build_curation_plan()
    apply_curation_plan(plan)

    product.refresh_from_db()
    assert product.is_published is False
    # Name already matches; no rename planned.
    assert product.name == "5 × 7 in"


def test_category_fill_prefers_published_size():
    category = make_category("Brochure")
    make_size(8.5, 11, "Letter", is_published=True, category=category)
    product = make_product("Letter", 8.5, 11, is_published=True)
    backfill_dimensions()

    plan = build_curation_plan()
    apply_curation_plan(plan)

    product.refresh_from_db()
    assert product.category == category


def test_category_fill_majority_template_category():
    category = make_category("Postcard")
    other = make_category("Other")
    sheet = make_size(13, 19, "13 × 19 in")
    cut = make_size(5.5, 8.5, "cut 5.5x8.5")
    profiles = [make_profile(f"P{i}", cut_size=cut, sheet_size=sheet) for i in range(3)]
    make_template("t0", profiles[0], product_category=category)
    make_template("t1", profiles[1], product_category=category)
    make_template("t2", profiles[2], product_category=other)
    make_stock("s13", "stock", sheet_size=sheet)
    product = make_product("5.5 × 8.5 in", 5.5, 8.5)
    backfill_dimensions()

    plan = build_curation_plan()
    apply_curation_plan(plan)

    product.refresh_from_db()
    assert product.category == category


def test_category_left_null_when_ambiguous():
    sheet = make_size(13, 19, "13 × 19 in")
    cut = make_size(5, 18, "cut 5x18")
    profile = make_profile("S12_5x7.25_Table_Tent", cut_size=cut, sheet_size=sheet)
    make_template("t", profile)  # no category
    make_stock("s13", "stock", sheet_size=sheet)
    product = make_product("5 × 18 in", 5, 18)
    backfill_dimensions()

    plan = build_curation_plan()
    apply_curation_plan(plan)

    product.refresh_from_db()
    assert product.category_id is None
    assert any("category left NULL" in w for w in plan["warnings"])


def test_existing_category_is_never_changed():
    category = make_category("Postcard")
    other = make_category("Other")
    make_size(6, 4, "6 × 4 in", is_published=True, category=other)
    product = make_product("6 × 4 in", 6, 4, category=category, is_published=True)
    backfill_dimensions()

    plan = build_curation_plan()
    apply_curation_plan(plan)

    product.refresh_from_db()
    assert product.category == category


def test_default_set_only_for_single_profile_with_stock():
    sheet = make_size(13, 19, "13 × 19 in")
    cut = make_size(4, 4, "cut 4x4")
    profile = make_profile("P-4x4", cut_size=cut, sheet_size=sheet)
    stock = make_stock("s13", "stock", sheet_size=sheet)
    pp = make_pp("PP-13x19", stock=stock)
    make_template("t", profile, paper_stock=stock, printer_profile=pp)
    product = make_product("NameTag", 4, 4)
    backfill_dimensions()

    plan = build_curation_plan()
    apply_curation_plan(plan)

    product.refresh_from_db()
    assert product.default_cutter_profile == profile
    assert product.default_paper_stock == stock


def test_default_left_null_when_multiple_profiles():
    sheet = make_size(13, 19, "13 × 19 in")
    cut = make_size(5, 7, "cut 5x7")
    for name in ("P-a", "P-b"):
        profile = make_profile(name, cut_size=cut, sheet_size=sheet)
        make_template(f"t-{name}", profile)
    make_stock("s13", "stock", sheet_size=sheet)
    product = make_product("5 × 7 in", 5, 7)
    backfill_dimensions()

    plan = build_curation_plan()
    apply_curation_plan(plan)

    product.refresh_from_db()
    assert product.default_cutter_profile_id is None
    assert product.default_paper_stock_id is None
    assert any("ambiguous" in w for w in plan["warnings"])


def test_default_skipped_when_profile_has_no_matching_stock():
    sheet = make_size(9, 12, "9 × 12 in")  # no stock uses this sheet
    profile = make_profile("Brochure Crease", cut_size=sheet, sheet_size=sheet)
    make_template("t", profile)
    product = make_product("9 × 12 in", 9, 12)
    backfill_dimensions()

    plan = build_curation_plan()
    apply_curation_plan(plan)

    product.refresh_from_db()
    assert product.default_cutter_profile_id is None
    assert any("no matching paper stock" in w for w in plan["warnings"])


# ── PaperStock preset clones ────────────────────────────────────────────────


def _letter_world():
    sheet = make_size(8.5, 11, "8.5 × 11 in")
    source_stock = make_stock("8.5x11-60-omnilux", "Omnilux", sheet_size=sheet)
    make_pp(
        "8.5x11",
        stock=source_stock,
        fiery_options={
            "EFRaster": "True",
            "InputSlot": "Tray2",
            "EFMediaType": "Plain",
            "EFPrintSize": "LetterR",
        },
    )
    return sheet, source_stock


def test_preset_clone_onto_unmapped_stock_with_tray_adjustment():
    sheet, source_stock = _letter_world()
    target = make_stock("8.5x11-20-boise", "Boise", sheet_size=sheet)
    backfill_dimensions()

    plan = build_curation_plan()
    apply_curation_plan(plan)

    target.refresh_from_db()
    assert target.fiery_options["InputSlot"] == "AutoSelect"
    assert target.fiery_options["EFPrintSize"] == "LetterR"
    assert target.printer_queue == "fiery_hold"
    clone = next(c for c in plan["stock_preset_clones"] if c["stock_key"] == target.key)
    assert clone["source_printer_profile"] == "8.5x11"
    assert any("Tray2 -> AutoSelect" in a for a in clone["adjustments"])
    # The mapped source stock is never re-cloned or modified by the command
    # (its preset columns are only folded by the Stage 1 migration).
    source_stock.refresh_from_db()
    assert source_stock.fiery_options == {}


def test_preset_clone_uses_stocks_own_catalog_media_values():
    sheet = make_size(13, 19, "13 × 19 in")
    cover = make_stock("13x19-130-finch-cover", "Finch", sheet_size=sheet)
    make_pp(
        "13x19 Cover",
        stock=cover,
        fiery_options={"EFMediaType": "Plain", "EFMediaWeight": "301_350"},
    )
    target = make_stock(
        "13x19-80-blazer-text",
        "Blazer text",
        sheet_size=sheet,
        fiery_pcmid="123691",
        fiery_media_type="CoatedMatteOffset",
        fiery_media_weight="106_135",
    )
    backfill_dimensions()

    plan = build_curation_plan()
    apply_curation_plan(plan)

    target.refresh_from_db()
    assert target.fiery_options["EFMediaType"] == "CoatedMatteOffset"
    assert target.fiery_options["EFMediaWeight"] == "106_135"
    clone = next(c for c in plan["stock_preset_clones"] if c["stock_key"] == target.key)
    assert clone["warnings"] == []  # synced stock: no unsynced warning


def test_preset_clone_warns_for_unsynced_stock():
    sheet, _source = _letter_world()
    target = make_stock("8.5x11-80-gloss", "Gloss", sheet_size=sheet)
    backfill_dimensions()

    plan = build_curation_plan()

    clone = next(c for c in plan["stock_preset_clones"] if c["stock_key"] == target.key)
    assert any("not Fiery-synced" in w for w in clone["warnings"])


def test_preset_clone_skips_envelopes_and_mapped_stocks():
    sheet, source_stock = _letter_world()
    make_stock("env-10", "Envelope", kind=PaperStock.Kind.ENVELOPE)
    backfill_dimensions()

    plan = build_curation_plan()

    keys = {c["stock_key"] for c in plan["stock_preset_clones"]}
    assert "env-10" not in keys
    assert source_stock.key not in keys


def test_preset_clone_skips_stock_with_custom_preset_values():
    sheet, _source = _letter_world()
    target = make_stock(
        "8.5x11-custom", "Custom", sheet_size=sheet, printer_queue="special_queue"
    )
    backfill_dimensions()

    plan = build_curation_plan()

    assert all(c["stock_key"] != target.key for c in plan["stock_preset_clones"])
    assert any("custom preset values" in w for w in plan["warnings"])
    target.refresh_from_db()
    assert target.printer_queue == "special_queue"


def test_preset_clone_never_touches_pricing_or_fiery_identity():
    sheet = make_size(13, 19, "13 × 19 in")
    cover = make_stock("13x19-130-finch-cover", "Finch", sheet_size=sheet)
    make_pp("13x19 Cover", stock=cover, fiery_options={"EFMediaWeight": "301_350"})
    target = make_stock(
        "13x19-100-blazer-cover",
        "Blazer cover",
        sheet_size=sheet,
        price_per_m=Decimal("169.12"),
        cmp_item="CMP-1",
        fiery_pcmid="",
        fiery_media_type="",
    )
    backfill_dimensions()

    plan = build_curation_plan()
    apply_curation_plan(plan)

    target.refresh_from_db()
    assert target.price_per_m == Decimal("169.12")
    assert target.cmp_item == "CMP-1"
    assert target.fiery_pcmid == ""
    assert target.fiery_media_type == ""
    assert target.key == "13x19-100-blazer-cover"


def test_debug_and_unpaired_profiles_are_never_clone_sources():
    sheet = make_size(13, 19, "13 × 19 in")
    make_pp("Print to PDF (Debug)", printer_queue="PDF", hold=False)
    make_pp("13x19 Text", fiery_options={"EFMediaWeight": "177_216"})
    target = make_stock("13x19-60-omnilux", "Omnilux", sheet_size=sheet)
    backfill_dimensions()

    plan = build_curation_plan()

    # No '13x19 Cover' source exists, so the stock is skipped with a warning
    # rather than cloned from the unpaired/debug profiles.
    assert all(c["stock_key"] != target.key for c in plan["stock_preset_clones"])
    assert any("clone source" in w for w in plan["warnings"])
    info = " ".join(plan["info"])
    assert "13x19 Text" in info
    assert "Print to PDF (Debug)" in info


# ── Command-level: dry-run, apply, idempotency, JSON ────────────────────────


def _command_world():
    category = make_category("Postcard")
    sheet = make_size(13, 19, "13 × 19 in")
    cut = make_size(4, 2, "4 × 2 in")
    profile = make_profile("ss1", cut_size=cut, sheet_size=sheet, pk=66)
    make_template("tpl-ss1", profile)
    make_stock("s13", "stock", sheet_size=sheet)
    make_product("4 × 2 in", 4, 2, category=category)
    backfill_dimensions()


def test_command_default_is_read_only_dry_run():
    _command_world()
    before = list(CutterProfile.objects.order_by("id").values_list("id", "active"))
    out = StringIO()
    call_command("curate_products", stdout=out)
    after = list(CutterProfile.objects.order_by("id").values_list("id", "active"))
    assert before == after
    assert CutterProfile.objects.get(pk=66).active is True
    assert "DRY-RUN" in out.getvalue()


def test_command_apply_then_rerun_changes_zero():
    _command_world()
    out = StringIO()
    call_command("curate_products", "--apply", stdout=out)
    assert CutterProfile.objects.get(pk=66).active is False
    assert "APPLIED" in out.getvalue()

    plan = build_curation_plan()
    assert plan["counts"]["total_changes"] == 0


def test_command_json_output_parses():
    _command_world()
    out = StringIO()
    call_command("curate_products", "--json", stdout=out)
    import json

    payload = json.loads(out.getvalue())
    assert payload["dry_run"] is True
    assert payload["counts"]["profiles_to_archive"] == 1
    assert "warnings" in payload and "info" in payload


def test_command_apply_json_reports_applied_counts():
    _command_world()
    out = StringIO()
    call_command("curate_products", "--apply", "--json", stdout=out)
    import json

    payload = json.loads(out.getvalue())
    assert payload["dry_run"] is False
    assert payload["applied"]["profiles_archived"] == 1


def test_command_rejects_apply_and_dry_run_together():
    _command_world()
    with pytest.raises(CommandError, match="mutually exclusive"):
        call_command("curate_products", "--apply", "--dry-run")


def test_no_rows_deleted_by_apply():
    _command_world()
    counts_before = {
        "profiles": CutterProfile.objects.count(),
        "templates": ImpositionTemplate.objects.count(),
        "products": Product.objects.count(),
        "stocks": PaperStock.objects.count(),
        "pps": PrinterProfile.objects.count(),
        "sizes": Size.objects.count(),
    }
    call_command("curate_products", "--apply", stdout=StringIO())
    counts_after = {
        "profiles": CutterProfile.objects.count(),
        "templates": ImpositionTemplate.objects.count(),
        "products": Product.objects.count(),
        "stocks": PaperStock.objects.count(),
        "pps": PrinterProfile.objects.count(),
        "sizes": Size.objects.count(),
    }
    assert counts_before == counts_after


def test_hide_list_and_rename_candidates_are_reported_not_applied():
    sheet = make_size(13, 19, "13 × 19 in")
    cut = make_size(5.5, 8.5, "cut 5.5x8.5")
    hide = make_profile("Program Inserts", cut_size=cut, sheet_size=sheet, pk=61)
    rename = make_profile(
        "S13_3.5_2.5_18up_Trading_Cards", cut_size=cut, sheet_size=sheet, pk=40
    )
    backfill_dimensions()

    plan = build_curation_plan()
    apply_curation_plan(plan)

    hide.refresh_from_db()
    rename.refresh_from_db()
    assert hide.active is True
    assert rename.name == "S13_3.5_2.5_18up_Trading_Cards"
    assert any("hide-list profile id=61" in i for i in plan["info"])
    assert any("id=40" in w and "not renamed" in w for w in plan["warnings"])
