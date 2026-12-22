"""Stage 1 foundation tests: additive backfills and the Product model."""

from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import ImpositionTemplate, Product, ProductCategory, Size
from apps.impose.product_backfill import (
    backfill_cutter_profile_dimensions,
    backfill_paper_stock_dimensions,
    backfill_products,
    fold_printer_profile_presets,
)
from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db


def make_size(width, height, name, **fields):
    size, _ = Size.objects.get_or_create(
        width=Decimal(str(width)),
        height=Decimal(str(height)),
        defaults={"name": name},
    )
    size.name = name
    for key, value in fields.items():
        setattr(size, key, value)
    size.save()
    return size


def make_profile(name, cut_size=None, sheet_size=None, **fields):
    return CutterProfile.objects.create(
        name=name, cut_size=cut_size, sheet_size=sheet_size, **fields
    )


def make_stock(key, name, sheet_size=None, **fields):
    return PaperStock.objects.create(
        key=key, name=name, sheet_size=sheet_size, **fields
    )


# ── CutterProfile dimension columns ────────────────────────────────────────


def test_cutter_dimension_backfill_fills_null_columns_from_fks():
    cut = make_size(360, 504, "5 × 7 in")
    sheet = make_size(864, 1296, "12 × 18 in")
    profile = make_profile("P1", cut_size=cut, sheet_size=sheet)

    result = backfill_cutter_profile_dimensions(CutterProfile)

    profile.refresh_from_db()
    assert profile.cut_width == Decimal("360.000")
    assert profile.cut_height == Decimal("504.000")
    assert profile.sheet_width == Decimal("864.000")
    assert profile.sheet_height == Decimal("1296.000")
    assert result["cutter_profiles_updated"] >= 1


def test_cutter_dimension_backfill_is_idempotent_and_never_clobbers():
    cut = make_size(360, 504, "5 × 7 in")
    sheet = make_size(864, 1296, "12 × 18 in")
    profile = make_profile("P1", cut_size=cut, sheet_size=sheet)
    backfill_cutter_profile_dimensions(CutterProfile)

    # A manual edit on a filled column must survive a re-run.
    profile.cut_width = Decimal("123.000")
    profile.save(update_fields=["cut_width"])
    backfill_cutter_profile_dimensions(CutterProfile)
    profile.refresh_from_db()
    assert profile.cut_width == Decimal("123.000")
    assert profile.sheet_width == Decimal("864.000")


def test_cutter_dimension_backfill_skips_profiles_without_fks():
    profile = make_profile("NoFKs")
    backfill_cutter_profile_dimensions(CutterProfile)
    profile.refresh_from_db()
    assert profile.cut_width is None
    assert profile.sheet_width is None


# ── PaperStock dimension columns ───────────────────────────────────────────


def test_paper_stock_dimension_backfill_fills_from_fk():
    sheet = make_size(864, 1296, "12 × 18 in")
    stock = make_stock("test-12x18-a", "Test 12x18 A", sheet_size=sheet)

    backfill_paper_stock_dimensions(PaperStock)

    stock.refresh_from_db()
    assert stock.sheet_width == Decimal("864.000")
    assert stock.sheet_height == Decimal("1296.000")


def test_paper_stock_dimension_backfill_skips_envelopes():
    stock = make_stock("test-env", "Test envelope", kind=PaperStock.Kind.ENVELOPE)
    backfill_paper_stock_dimensions(PaperStock)
    stock.refresh_from_db()
    assert stock.sheet_width is None
    assert stock.sheet_height is None


def test_migration_backfilled_stock_columns_match_fks():
    """The estimates.0005 migration backfilled the seeded stocks' columns."""
    for stock in PaperStock.objects.filter(sheet_size__isnull=False):
        assert stock.sheet_width == stock.sheet_size.width
        assert stock.sheet_height == stock.sheet_size.height


# ── PrinterProfile preset fold ─────────────────────────────────────────────


def test_fold_copies_preset_from_mapped_profile():
    sheet = make_size(936, 1368, "13 × 19 in")
    stock = make_stock("test-13x19-fold", "Test 13x19 Fold", sheet_size=sheet)
    PrinterProfile.objects.create(
        name="Test 13x19 Cover",
        paper_stock=stock,
        duplex=PrinterProfile.Duplex.DUPLEX_LONG,
        color_mode=PrinterProfile.ColorMode.BW,
        finishing="trim",
        fiery_options={"EFMediaType": "Plain", "EFPrintSize": "13x19"},
        extra_lpr_options="EFDuplex=TopTop",
        fiery_preset_id="preset-1",
        printer_queue="fiery_hold",
        hold=True,
    )

    result = fold_printer_profile_presets(PaperStock, PrinterProfile)

    stock.refresh_from_db()
    assert stock.duplex == "duplex_long"
    assert stock.color_mode == "bw"
    assert stock.finishing == "trim"
    assert stock.fiery_options == {"EFMediaType": "Plain", "EFPrintSize": "13x19"}
    assert stock.extra_lpr_options == "EFDuplex=TopTop"
    assert stock.fiery_preset_id == "preset-1"
    assert stock.printer_queue == "fiery_hold"
    assert stock.hold is True
    assert result["paper_stocks_folded"] >= 1


def test_fold_leaves_stocks_without_mapped_profile_at_defaults():
    sheet = make_size(936, 1368, "13 × 19 in")
    stock = make_stock("test-13x19-plain", "Test 13x19 Plain", sheet_size=sheet)

    fold_printer_profile_presets(PaperStock, PrinterProfile)

    stock.refresh_from_db()
    assert stock.duplex == "auto"
    assert stock.color_mode == "auto"
    assert stock.fiery_options == {}
    assert stock.printer_queue == "fiery_hold"
    assert stock.hold is True


def test_fold_ignores_print_to_pdf_debug_profiles():
    sheet = make_size(936, 1368, "13 × 19 in")
    stock = make_stock("test-13x19-debug", "Test 13x19 Debug", sheet_size=sheet)
    PrinterProfile.objects.create(
        name="Test PDF Debug Queue",
        paper_stock=stock,
        printer_queue="PDF",
        hold=False,
        fiery_options={"EFMediaType": "Plain"},
    )

    fold_printer_profile_presets(PaperStock, PrinterProfile)

    stock.refresh_from_db()
    assert stock.fiery_options == {}
    assert stock.printer_queue == "fiery_hold"
    assert stock.hold is True


def test_fold_prefers_active_then_lowest_pk_and_is_idempotent():
    sheet = make_size(936, 1368, "13 × 19 in")
    stock = make_stock("test-13x19-multi", "Test 13x19 Multi", sheet_size=sheet)
    PrinterProfile.objects.create(
        name="Test Inactive", paper_stock=stock, active=False, duplex="simplex"
    )
    first_active = PrinterProfile.objects.create(
        name="Test Active One", paper_stock=stock, duplex="duplex_short"
    )
    PrinterProfile.objects.create(
        name="Test Active Two", paper_stock=stock, duplex="duplex_long"
    )

    fold_printer_profile_presets(PaperStock, PrinterProfile)
    stock.refresh_from_db()
    # Active beats inactive; among actives the lowest pk wins.
    assert stock.duplex == first_active.duplex == "duplex_short"

    # Re-running copies the same values (idempotent).
    fold_printer_profile_presets(PaperStock, PrinterProfile)
    stock.refresh_from_db()
    assert stock.duplex == "duplex_short"


# ── Product backfill ───────────────────────────────────────────────────────


def test_backfill_products_creates_one_per_distinct_cut_size():
    category = ProductCategory.objects.create(name="Test Postcards")
    cut = make_size(
        360,
        504,
        "5 × 7 in",
        category=category,
        canva_template_url="https://canva.example/5x7",
        is_published=False,
        thumbnail="print_sizes/thumbnails/5x7.png",
    )
    sheet12 = make_size(864, 1296, "12 × 18 in")
    sheet13 = make_size(936, 1368, "13 × 19 in")
    other_cut = make_size(252, 144, "Business Card")
    p1 = make_profile("P1", cut_size=cut, sheet_size=sheet12)
    p2 = make_profile("P2", cut_size=cut, sheet_size=sheet13)
    make_profile("P3", cut_size=other_cut, sheet_size=sheet13)
    ImpositionTemplate.objects.create(
        name="T1", cutter_profile=p1, product_category=category
    )
    ImpositionTemplate.objects.create(
        name="T2", cutter_profile=p2, product_category=category
    )

    result = backfill_products(Product, CutterProfile, Size, ImpositionTemplate)

    assert result["products_created"] == 2
    product = Product.objects.get(final_width=Decimal("360.000"))
    assert product.final_height == Decimal("504.000")
    assert product.name == "5 × 7 in"
    assert product.category == category
    assert product.canva_template_url == "https://canva.example/5x7"
    assert product.is_published is False
    assert product.thumbnail.name == "print_sizes/thumbnails/5x7.png"
    assert product.is_active is True
    assert Product.objects.get(final_width=Decimal("252.000")).name == "Business Card"


def test_backfill_products_is_idempotent_and_never_overwrites():
    cut = make_size(360, 504, "5 × 7 in")
    sheet = make_size(864, 1296, "12 × 18 in")
    make_profile("P1", cut_size=cut, sheet_size=sheet)
    # A second profile with the same cut dimensions must not produce a
    # second Product or inflate the distinct-dimension iteration.
    make_profile("P2", cut_size=cut, sheet_size=sheet)
    backfill_products(Product, CutterProfile, Size, ImpositionTemplate)
    assert Product.objects.filter(final_width=Decimal("360.000")).count() == 1

    product = Product.objects.get(final_width=Decimal("360.000"))
    product.name = "Curated Name"
    product.save(update_fields=["name"])

    result = backfill_products(Product, CutterProfile, Size, ImpositionTemplate)
    assert result["products_created"] == 0
    # One distinct cut dimension across both profiles (Meta.ordering must not
    # defeat the DISTINCT dedupe).
    assert result["products_existing"] == 1
    product.refresh_from_db()
    assert product.name == "Curated Name"


def test_backfill_products_category_ambiguous_when_templates_disagree():
    cat_a = ProductCategory.objects.create(name="Test Cat A")
    cat_b = ProductCategory.objects.create(name="Test Cat B")
    cut = make_size(432, 648, "6 × 9 in")
    sheet = make_size(936, 1368, "13 × 19 in")
    p1 = make_profile("PA", cut_size=cut, sheet_size=sheet)
    p2 = make_profile("PB", cut_size=cut, sheet_size=sheet)
    ImpositionTemplate.objects.create(
        name="TA", cutter_profile=p1, product_category=cat_a
    )
    ImpositionTemplate.objects.create(
        name="TB", cutter_profile=p2, product_category=cat_b
    )

    backfill_products(Product, CutterProfile, Size, ImpositionTemplate)

    product = Product.objects.get(final_width=Decimal("432.000"))
    assert product.category is None


def test_backfill_products_category_falls_back_to_size_when_no_templates():
    category = ProductCategory.objects.create(name="Test Size Cat")
    cut = make_size(288, 432, "4 × 6 in", category=category)
    sheet = make_size(936, 1368, "13 × 19 in")
    make_profile("P1", cut_size=cut, sheet_size=sheet)

    backfill_products(Product, CutterProfile, Size, ImpositionTemplate)

    product = Product.objects.get(final_width=Decimal("288.000"))
    assert product.category == category


def test_dimension_label_fallback_format():
    """The name fallback for Size-less products is the 'W × H in' label."""
    from apps.impose.product_backfill import _dims_label

    assert _dims_label(Decimal("360.000"), Decimal("504.000")) == "5 × 7 in"
    assert _dims_label(Decimal("252.000"), Decimal("144.000")) == "3.5 × 2 in"


def test_product_final_size_is_unique():
    Product.objects.create(
        name="Unique", final_width=Decimal("360.000"), final_height=Decimal("504.000")
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        Product.objects.create(
            name="Duplicate",
            final_width=Decimal("360.000"),
            final_height=Decimal("504.000"),
        )


def test_product_label_and_inches():
    product = Product.objects.create(
        name="BC", final_width=Decimal("252.000"), final_height=Decimal("144.000")
    )
    assert product.label == "3.5 × 2 in"
    assert product.width_in == 3.5
    assert product.height_in == 2.0


def test_fresh_migrate_creates_no_products_without_cut_fks():
    """The migration-seeded DB has no profiles with cut_size FKs set."""
    assert not CutterProfile.objects.filter(cut_size__isnull=False).exists()
    assert Product.objects.count() == 0


# ── Product.allow_mailmerge backfill (Lane G) ──────────────────────────────


def test_allow_mailmerge_backfill_flags_matching_product():
    from apps.impose.product_backfill import backfill_product_allow_mailmerge

    cut = make_size(252, 144, "3.5 × 2 in")
    sheet = make_size(936, 1368, "13 × 19 in")
    profile = make_profile(
        "MM Profile",
        cut_size=cut,
        sheet_size=sheet,
        cut_width=Decimal("252.000"),
        cut_height=Decimal("144.000"),
    )
    product = Product.objects.create(
        name="Business Card",
        final_width=Decimal("252.000"),
        final_height=Decimal("144.000"),
    )
    ImpositionTemplate.objects.create(
        name="MM Template", cutter_profile=profile, allow_mailmerge=True
    )
    result = backfill_product_allow_mailmerge(Product, ImpositionTemplate)
    assert result["products_flagged"] == 1
    product.refresh_from_db()
    assert product.allow_mailmerge is True


def test_allow_mailmerge_backfill_tolerance_match():
    from apps.impose.product_backfill import backfill_product_allow_mailmerge

    cut = make_size(252, 144, "3.5 × 2 in")
    profile = make_profile(
        "MM Tol Profile",
        cut_size=cut,
        cut_width=Decimal("252.005"),
        cut_height=Decimal("144.004"),
    )
    product = Product.objects.create(
        name="BC Tol",
        final_width=Decimal("252.000"),
        final_height=Decimal("144.000"),
    )
    ImpositionTemplate.objects.create(
        name="MM Tol Template", cutter_profile=profile, allow_mailmerge=True
    )
    result = backfill_product_allow_mailmerge(Product, ImpositionTemplate)
    assert result["products_flagged"] == 1
    product.refresh_from_db()
    assert product.allow_mailmerge is True


def test_allow_mailmerge_backfill_is_idempotent_and_never_clears():
    from apps.impose.product_backfill import backfill_product_allow_mailmerge

    cut = make_size(252, 144, "3.5 × 2 in")
    profile = make_profile(
        "MM Idem Profile",
        cut_size=cut,
        cut_width=Decimal("252.000"),
        cut_height=Decimal("144.000"),
    )
    product = Product.objects.create(
        name="BC Idem",
        final_width=Decimal("252.000"),
        final_height=Decimal("144.000"),
        allow_mailmerge=True,
    )
    ImpositionTemplate.objects.create(
        name="MM Idem Template", cutter_profile=profile, allow_mailmerge=True
    )
    result = backfill_product_allow_mailmerge(Product, ImpositionTemplate)
    assert result["products_flagged"] == 0
    assert result["products_already_flagged"] == 1
    product.refresh_from_db()
    assert product.allow_mailmerge is True


def test_allow_mailmerge_backfill_reports_unmatched_templates():
    from apps.impose.product_backfill import backfill_product_allow_mailmerge

    cut = make_size(999, 888, "Unmatched Cut")
    profile = make_profile(
        "MM Unmatched Profile",
        cut_size=cut,
        cut_width=Decimal("999.000"),
        cut_height=Decimal("888.000"),
    )
    ImpositionTemplate.objects.create(
        name="MM Unmatched Template", cutter_profile=profile, allow_mailmerge=True
    )
    result = backfill_product_allow_mailmerge(Product, ImpositionTemplate)
    assert result["products_flagged"] == 0
    assert result["templates_without_product_match"] == ["MM Unmatched Template"]
