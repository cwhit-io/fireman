"""Foundation tests: preset folding, Product model, allow_mailmerge backfill.

The Size-FK dimension backfills (backfill_cutter_profile_dimensions /
backfill_paper_stock_dimensions) are migration-frozen helpers that read the
retired FKs through historical models; they can no longer run against live
models, so their tests were removed in lane G slice D. They are verified by
the fresh-database migrate run and the dev-1 data-copy rehearsal instead.
"""

from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction

from apps.estimates.models import PaperStock
from apps.impose.models import Product
from apps.impose.product_backfill import fold_printer_profile_presets
from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db


def make_stock(key, name, **fields):
    return PaperStock.objects.create(key=key, name=name, **fields)


# ── PrinterProfile preset folding ──────────────────────────────────────────


def test_fold_copies_preset_from_mapped_profile():
    stock = make_stock(
        "test-13x19-fold",
        "Test 13x19 Fold",
        sheet_width=Decimal("936"),
        sheet_height=Decimal("1368"),
    )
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


# ── Product.allow_mailmerge backfill (Lane G; fake template model) ──────────


class _FakeQuery:
    def __init__(self, rows):
        self._rows = rows

    def iterator(self):
        return iter(self._rows)


class _FakeManager:
    def __init__(self, rows):
        self._rows = rows

    def filter(self, **kwargs):
        rows = self._rows
        for key, value in kwargs.items():
            rows = [r for r in rows if getattr(r, key) == value]
        return _FakeQuery(rows)

    def all(self):
        return _FakeQuery(self._rows)


class _FakeModel:
    def __init__(self, rows):
        self.objects = _FakeManager(rows)


def _fake_template(name, profile):
    from types import SimpleNamespace

    return SimpleNamespace(
        pk=hash(name) % 10000,
        name=name,
        allow_mailmerge=True,
        cutter_profile_id=profile.pk if profile else None,
        cutter_profile=profile,
    )


def _fake_profile(pk, name, cut_width, cut_height):
    from types import SimpleNamespace

    return SimpleNamespace(
        pk=pk,
        name=name,
        cut_width=Decimal(str(cut_width)),
        cut_height=Decimal(str(cut_height)),
        cut_size_id=None,
        cut_size=None,
    )


def test_allow_mailmerge_backfill_flags_matching_product(db):
    from apps.impose.product_backfill import backfill_product_allow_mailmerge

    profile = _fake_profile(1, "MM Profile", 252, 144)
    template = _fake_template("MM Template", profile)
    product = Product.objects.create(
        name="Business Card",
        final_width=Decimal("252.000"),
        final_height=Decimal("144.000"),
    )
    result = backfill_product_allow_mailmerge(Product, _FakeModel([template]))
    assert result["products_flagged"] == 1
    product.refresh_from_db()
    assert product.allow_mailmerge is True


def test_allow_mailmerge_backfill_tolerance_and_idempotent(db):
    from apps.impose.product_backfill import backfill_product_allow_mailmerge

    profile = _fake_profile(2, "MM Tol Profile", 252.005, 144.004)
    template = _fake_template("MM Tol Template", profile)
    product = Product.objects.create(
        name="BC Tol",
        final_width=Decimal("252.000"),
        final_height=Decimal("144.000"),
    )
    fake_templates = _FakeModel([template])
    result = backfill_product_allow_mailmerge(Product, fake_templates)
    assert result["products_flagged"] == 1
    # Re-run: already flagged, never cleared.
    result = backfill_product_allow_mailmerge(Product, fake_templates)
    assert result["products_flagged"] == 0
    assert result["products_already_flagged"] == 1
    product.refresh_from_db()
    assert product.allow_mailmerge is True


def test_allow_mailmerge_backfill_reports_unmatched(db):
    from apps.impose.product_backfill import backfill_product_allow_mailmerge

    profile = _fake_profile(3, "MM Unmatched Profile", 999, 888)
    template = _fake_template("MM Unmatched Template", profile)
    result = backfill_product_allow_mailmerge(Product, _FakeModel([template]))
    assert result["products_flagged"] == 0
    assert result["templates_without_product_match"] == ["MM Unmatched Template"]
