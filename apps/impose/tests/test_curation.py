"""Curation plan/apply tests for the post-retirement (Option A only) curation.

The retired Size / ImpositionTemplate / PrinterProfile inputs are gone;
these tests build worlds from Product, CutterProfile, PaperStock, and
ProductCategory only, and prove the plan is read-only, idempotent, and
safe (name-drift guard, job-history skip, no deletes).
"""

import json
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.curation import (
    apply_curation_plan,
    build_curation_plan,
    plan_products,
    plan_profile_archives,
    plan_stock_preset_clones,
)
from apps.impose.models import Product, ProductCategory
from apps.jobs.models import PrintJob

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("legacy_active_stocks")]


def make_size(width, height, name):
    size = SimpleNamespace(width=Decimal(str(width)), height=Decimal(str(height)))
    return size


def make_profile(name, *, cut=None, sheet=None, pk=None, **fields):
    kwargs = {"name": name, "bleed": Decimal("0"), "columns": 1, "rows": 1}
    kwargs.update(fields)
    if cut is not None:
        kwargs["cut_width"] = cut.width
        kwargs["cut_height"] = cut.height
    if sheet is not None:
        kwargs["sheet_width"] = sheet.width
        kwargs["sheet_height"] = sheet.height
    if pk is not None:
        kwargs["pk"] = pk
    return CutterProfile.objects.create(**kwargs)


def make_stock(key, name, *, sheet=None, kind=PaperStock.Kind.SHEET, **fields):
    kwargs = {"key": key, "name": name, "kind": kind}
    kwargs.setdefault("fiery_pcmid", f"test-{key}")
    kwargs.update(fields)
    if sheet is not None:
        kwargs["sheet_width"] = sheet.width
        kwargs["sheet_height"] = sheet.height
    return PaperStock.objects.create(**kwargs)


def make_product(name, width, height, **fields):
    return Product.objects.create(
        name=name,
        final_width=Decimal(str(width)),
        final_height=Decimal(str(height)),
        **fields,
    )


# ── Archive plan ────────────────────────────────────────────────────────────


def test_archive_list_deactivates_listed_profile():
    profile = make_profile("ss1", pk=66)
    archives, warnings = plan_profile_archives()
    entry = next(e for e in archives if e["id"] == 66)
    assert entry["name"] == "ss1"
    assert entry["changes"] == [
        {
            "field": "active",
            "from": True,
            "to": False,
            "reason": entry["changes"][0]["reason"],
        }
    ]
    assert entry["already_inactive"] is False

    plan = build_curation_plan()
    applied = apply_curation_plan(plan)
    assert applied["profiles_archived"] == 1
    profile.refresh_from_db()
    assert profile.active is False


def test_archive_name_drift_guard_skips_mismatched_id():
    make_profile("NotSs1", pk=66)
    archives, warnings = plan_profile_archives()
    assert all(e["id"] != 66 for e in archives)
    assert any("id drift guard" in w for w in warnings)


def test_archive_missing_id_warns():
    _archives, warnings = plan_profile_archives()
    assert any("not found; skipped" in w for w in warnings)


def test_archive_skips_profile_referenced_by_jobs():
    profile = make_profile("ss1", pk=66)
    PrintJob.objects.create(name="history.pdf", cutter_profile=profile)
    archives, warnings = plan_profile_archives()
    assert all(e["id"] != 66 for e in archives)
    assert any("history safety" in w for w in warnings)


def test_archive_second_run_reports_already_inactive():
    make_profile("ss1", pk=66, active=False)
    archives, _warnings = plan_profile_archives()
    entry = next(e for e in archives if e["id"] == 66)
    assert entry["already_inactive"] is True
    assert entry["changes"] == []


# ── Product plan ────────────────────────────────────────────────────────────


def test_flipped_duplicate_products_merge_to_one_active():
    keep = make_product("Portrait", 432, 648)
    flip = make_product("Landscape", 648, 432)
    # Give the canonical product an option so it is not a zero-option product.
    sheet = make_size(936, 1368, "13x19")
    cut = make_size(432, 648, "6x9")
    make_profile("Portrait Option Profile", cut=cut, sheet=sheet)
    merges, _updates, _warnings, info = plan_products(set())
    assert len(merges) == 1
    merge = merges[0]
    # Canonical tie-break prefers the lower pk when everything else ties.
    assert merge["canonical_id"] == keep.pk
    assert merge["deactivated_id"] == flip.pk
    assert any(c["field"] == "is_active" for c in merge["changes"])
    assert any("Size retired" in note for note in info)

    plan = build_curation_plan()
    apply_curation_plan(plan)
    keep.refresh_from_db()
    flip.refresh_from_db()
    assert keep.is_active is True
    assert flip.is_active is False
    assert flip.is_published is False


def test_category_fill_infers_from_profile_names():
    category = ProductCategory.objects.create(name="Greeting Card")
    sheet = make_size(936, 1368, "13x19")
    cut = make_size(432, 648, "6x9")
    make_profile("S13_6x9_4up_Bleed", cut=cut, sheet=sheet)
    product = make_product("6x9 Product", 432, 648)

    _merges, updates, _warnings, _info = plan_products(set())
    update = next(u for u in updates if u["id"] == product.pk)
    category_change = next(c for c in update["changes"] if c["field"] == "category")
    assert category_change["to"] == "Greeting Card"
    assert category_change["to_id"] == category.pk


def test_category_left_null_when_ambiguous():
    ProductCategory.objects.create(name="Postcard")
    ProductCategory.objects.create(name="Bookmark")
    sheet = make_size(936, 1368, "13x19")
    cut = make_size(432, 648, "6x9")
    make_profile("S13_6x9_4up_Bleed", cut=cut, sheet=sheet)  # -> Greeting Card
    make_profile("Bookmark 6x9", cut=cut, sheet=sheet)  # -> Bookmark
    product = make_product("Ambiguous Product", 432, 648)

    _merges, updates, warnings, _info = plan_products(set())
    assert all(u["id"] != product.pk for u in updates)
    assert any("category left NULL" in w for w in warnings)


def test_existing_category_is_never_changed():
    category = ProductCategory.objects.create(name="Postcard")
    other = ProductCategory.objects.create(name="Bookmark")
    sheet = make_size(936, 1368, "13x19")
    cut = make_size(432, 648, "6x9")
    make_profile("Bookmark 6x9", cut=cut, sheet=sheet)
    product = make_product("Categorized", 432, 648, category=category)

    _merges, updates, _warnings, _info = plan_products(set())
    update = next((u for u in updates if u["id"] == product.pk), None)
    if update is not None:
        assert all(c["field"] != "category" for c in update["changes"])
    product.refresh_from_db()
    assert product.category_id == category.pk
    assert product.category_id != other.pk


def _single_option_world():
    """Product + one active profile + one active stock on a private sheet."""
    sheet = make_size(1000, 1000, "Test 1000pt sheet")
    cut = make_size(200, 300, "Test 200x300 cut")
    profile = make_profile("Test Single Option Profile", cut=cut, sheet=sheet)
    stock = make_stock("test-single-stock", "Test Single Stock", sheet=sheet)
    product = make_product("Single Option Product", 200, 300)
    return product, profile, stock


def test_default_set_only_for_single_derived_option():
    product, profile, stock = _single_option_world()
    _merges, updates, _warnings, _info = plan_products(set())
    update = next(u for u in updates if u["id"] == product.pk)
    fields = {c["field"]: c for c in update["changes"]}
    assert fields["default_cutter_profile"]["to_id"] == profile.pk
    assert fields["default_paper_stock"]["to_id"] == stock.pk


def test_default_left_null_when_multiple_profiles():
    product, profile, stock = _single_option_world()
    cut = SimpleNamespace(width=profile.cut_width, height=profile.cut_height)
    sheet = SimpleNamespace(width=profile.sheet_width, height=profile.sheet_height)
    make_profile("Test Second Option Profile", cut=cut, sheet=sheet)

    _merges, updates, warnings, _info = plan_products(set())
    assert all(u["id"] != product.pk for u in updates)
    assert any("ambiguous" in w and "default cutter" in w for w in warnings)


def test_default_skipped_when_profile_has_no_matching_stock():
    sheet = make_size(1000, 1000, "Test 1000pt sheet")
    cut = make_size(200, 300, "Test 200x300 cut")
    make_profile("Test Stockless Profile", cut=cut, sheet=sheet)
    product = make_product("Stockless Product", 200, 300)

    _merges, updates, warnings, _info = plan_products(set())
    assert all(u["id"] != product.pk for u in updates)
    assert any("no matching paper stock" in w for w in warnings)


def test_zero_option_product_deactivated_and_unpublished():
    profile = make_profile(
        "Zero Option Profile",
        cut=make_size(200, 300, "cut"),
        sheet=make_size(1000, 1000, "no stock sheet"),
    )
    zero = make_product("Zero Product", 200, 300, is_published=True)
    _merges, _updates, _warnings, _info = plan_products(set())

    plan = build_curation_plan()
    entry = next(e for e in plan["zero_option_products"] if e["id"] == zero.pk)
    assert {c["field"] for c in entry["changes"]} == {"is_active", "is_published"}

    applied = apply_curation_plan(plan)
    assert applied["zero_option_products_deactivated"] == 1
    zero.refresh_from_db()
    assert zero.is_active is False
    assert zero.is_published is False

    # The profile without stock is also deactivated as an orphan.
    profile.refresh_from_db()
    assert profile.active is False


def test_product_with_flipped_option_stays_active():
    # Product 8 (8.5 × 11.315) gets options from the flipped 11.315 × 8.5
    # profile on a 12×18 stock.
    sheet = make_size(864, 1296, "12x18")
    make_stock("test-12x18-flip", "Test 12x18 Flip", sheet=sheet)
    flipped_cut = make_size(814.680, 612, "11.315x8.5")
    make_profile("Flipped Booklet Option", cut=flipped_cut, sheet=sheet)
    product = make_product("8.5 × 11.315 in", 612, 814.680, is_published=True)

    plan = build_curation_plan()
    assert all(e["id"] != product.pk for e in plan["zero_option_products"])
    apply_curation_plan(plan)
    product.refresh_from_db()
    assert product.is_active is True


def test_orphan_profile_skipped_when_referenced_by_job():
    profile = make_profile(
        "Job Orphan Profile",
        cut=make_size(200, 300, "cut"),
        sheet=make_size(1000, 1000, "sheet"),
    )
    product = make_product("Job Orphan Product", 200, 300)
    PrintJob.objects.create(name="orphan.pdf", cutter_profile=profile)
    plan = build_curation_plan()
    assert all(e["id"] != profile.pk for e in plan["orphan_profiles"])
    assert any("history safety" in w for w in plan["warnings"])
    # Product has no active option (profile has no stock) and is deactivated.
    assert any(e["id"] == product.pk for e in plan["zero_option_products"])


def test_job_product_fks_repointed_from_deactivated_duplicate():
    keep = make_product("Letter Canonical", 612, 792, is_published=True)
    duplicate = make_product("Letter Duplicate", 792, 612, is_active=False)
    sheet = make_size(936, 1368, "13x19")
    cut = make_size(612, 792, "Letter")
    profile = make_profile("Letter Cut Profile", cut=cut, sheet=sheet)
    job = PrintJob.objects.create(
        name="letter.pdf",
        product=duplicate,
        cutter_profile=profile,
        job_spec={"geometry": {"sheet_width": 936.0}, "sentinel": True},
    )
    from apps.mailmerge.models import MailMergeJob

    mm_job = MailMergeJob.objects.create(name="legacy unassigned")
    mm_dup_job = MailMergeJob.objects.create(
        name="mm duplicate",
        product=duplicate,
        cutter_profile=profile,
    )

    plan = build_curation_plan()
    repoints = {
        (entry["model"], str(entry["job_id"])): entry
        for entry in plan["job_product_repoints"]
    }
    assert repoints[("PrintJob", str(job.pk))]["to_product_id"] == keep.pk
    assert repoints[("MailMergeJob", str(mm_dup_job.pk))]["to_product_id"] == keep.pk
    assert ("MailMergeJob", str(mm_job.pk)) not in repoints

    applied = apply_curation_plan(plan)
    assert applied["print_jobs_repointed"] == 1
    assert applied["mailmerge_jobs_repointed"] == 1
    job.refresh_from_db()
    assert job.product_id == keep.pk
    assert job.cutter_profile_id == profile.pk
    assert job.job_spec == {
        "geometry": {"sheet_width": 936.0},
        "sentinel": True,
    }
    mm_job.refresh_from_db()
    assert (
        mm_job.product_id,
        mm_job.cutter_profile_id,
        mm_job.paper_stock_id,
    ) == (None, None, None)
    mm_dup_job.refresh_from_db()
    assert mm_dup_job.product_id == keep.pk


# ── PaperStock preset clone plan ────────────────────────────────────────────


def _letter_source_with_preset():
    """Give the seeded letter source stock a deterministic preset."""
    source = PaperStock.objects.get(key="8.5x11-60-omnilux")
    source.duplex = PaperStock.Duplex.DUPLEX_LONG
    source.color_mode = PaperStock.ColorMode.BW
    source.finishing = "trim to bleed"
    source.fiery_options = {
        "InputSlot": "Tray2",
        "EFMediaType": "Plain",
        "EFMediaWeight": "81_91",
    }
    source.extra_lpr_options = "-o EFSort=Sort"
    source.fiery_preset_id = "42"
    source.printer_queue = "fiery_hold"
    source.hold = True
    source.save()
    return source


def test_preset_clone_onto_unmapped_stock_with_tray_adjustment():
    _letter_source_with_preset()
    letter = make_size(612, 792, "Letter")
    make_stock(
        "test-letter-clone",
        "Test Letter Clone",
        sheet=letter,
        fiery_pcmid="777",
        fiery_media_type="Coated",
        fiery_media_weight="100_120",
    )
    clones, _warnings, _info = plan_stock_preset_clones()
    clone = next(c for c in clones if c["stock_key"] == "test-letter-clone")
    assert clone["source_stock_key"] == "8.5x11-60-omnilux"
    adjustments = " ".join(clone["adjustments"])
    assert "Tray2 -> AutoSelect" in adjustments
    assert "EFMediaType Plain -> Coated" in adjustments
    assert "EFMediaWeight 81_91 -> 100_120" in adjustments
    new_options = next(
        c["to"] for c in clone["changes"] if c["field"] == "fiery_options"
    )
    assert new_options["InputSlot"] == "AutoSelect"
    assert new_options["EFMediaType"] == "Coated"
    assert new_options["EFMediaWeight"] == "100_120"
    # Local pricing and catalog identity are never clone targets.
    assert all(c["field"] != "price_per_m" for c in clone["changes"])
    assert all(c["field"] != "fiery_pcmid" for c in clone["changes"])


def test_preset_clone_skips_stocks_with_existing_presets():
    _letter_source_with_preset()
    letter = make_size(612, 792, "Letter")
    make_stock(
        "test-letter-edited",
        "Test Letter Edited",
        sheet=letter,
        duplex=PaperStock.Duplex.SIMPLEX,
    )
    clones, _warnings, info = plan_stock_preset_clones()
    assert all(c["stock_key"] != "test-letter-edited" for c in clones)
    assert any("already carry preset" in note for note in info)


def test_preset_clone_warns_for_unsynced_stock():
    _letter_source_with_preset()
    letter = make_size(612, 792, "Letter")
    make_stock("test-letter-unsynced", "Test Letter Unsynced", sheet=letter)
    clones, _warnings, _info = plan_stock_preset_clones()
    clone = next(c for c in clones if c["stock_key"] == "test-letter-unsynced")
    assert any("not Fiery-synced" in w for w in clone["warnings"])


def test_preset_clone_skips_envelopes():
    _letter_source_with_preset()
    make_stock(
        "test-envelope",
        "Test Envelope",
        kind=PaperStock.Kind.ENVELOPE,
    )
    clones, _warnings, _info = plan_stock_preset_clones()
    assert all(c["stock_key"] != "test-envelope" for c in clones)


def test_preset_clone_warns_when_no_sheet_class_source():
    odd_sheet = make_size(1000, 1000, "Odd sheet")
    make_stock("test-odd-stock", "Test Odd Stock", sheet=odd_sheet)
    _clones, warnings, _info = plan_stock_preset_clones()
    assert any(
        "no sheet-class preset source" in w and "test-odd-stock" in w for w in warnings
    )


def test_preset_clone_apply_then_replan_is_noop():
    _letter_source_with_preset()
    letter = make_size(612, 792, "Letter")
    target = make_stock("test-letter-noop", "Test Letter Noop", sheet=letter)
    plan = build_curation_plan()
    assert any(
        c["stock_key"] == "test-letter-noop" for c in plan["stock_preset_clones"]
    )
    apply_curation_plan(plan)
    target.refresh_from_db()
    assert target.duplex == PaperStock.Duplex.DUPLEX_LONG
    assert target.printer_queue == "fiery_hold"

    plan2 = build_curation_plan()
    assert all(
        c["stock_key"] != "test-letter-noop" for c in plan2["stock_preset_clones"]
    )


# ── Top-level plan / apply + command ────────────────────────────────────────


def test_build_plan_apply_replan_total_changes_zero():
    make_profile("ss1", pk=66)
    keep = make_product("Portrait", 432, 648)
    make_product("Landscape", 648, 432)
    sheet = make_size(936, 1368, "13x19")
    make_profile(
        "Portrait Option Profile",
        cut=make_size(432, 648, "6x9"),
        sheet=sheet,
    )
    _letter_source_with_preset()
    letter = make_size(612, 792, "Letter")
    make_stock("test-letter-full", "Test Letter Full", sheet=letter)

    plan = build_curation_plan()
    assert plan["dry_run"] is True
    assert plan["counts"]["total_changes"] > 0
    applied = apply_curation_plan(plan)
    assert applied["profiles_archived"] == 1
    assert applied["products_deactivated"] == 1
    assert applied["stock_presets_cloned"] >= 1

    plan2 = build_curation_plan()
    assert plan2["counts"]["total_changes"] == 0
    keep.refresh_from_db()
    assert keep.is_active is True


def test_command_dry_run_writes_nothing():
    profile = make_profile("ss1", pk=66)
    out = StringIO()
    call_command("curate_products", stdout=out)
    assert "DRY-RUN" in out.getvalue()
    profile.refresh_from_db()
    assert profile.active is True


def test_command_apply_writes():
    profile = make_profile("ss1", pk=66)
    out = StringIO()
    call_command("curate_products", "--apply", stdout=out)
    assert "APPLIED" in out.getvalue()
    profile.refresh_from_db()
    assert profile.active is False


def test_command_apply_and_dry_run_are_mutually_exclusive():
    with pytest.raises(CommandError):
        call_command("curate_products", "--apply", "--dry-run")


def test_command_json_output():
    out = StringIO()
    call_command("curate_products", "--json", stdout=out)
    plan = json.loads(out.getvalue())
    assert plan["dry_run"] is True
    assert "archive_profiles" in plan
    assert "stock_preset_clones" in plan
    assert "counts" in plan
    assert plan["applied"] == {}
