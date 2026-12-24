"""Foundation tests: preset folding, Product model, allow_mailmerge backfill.

The Size-FK dimension backfills (backfill_cutter_profile_dimensions /
backfill_paper_stock_dimensions) are migration-frozen helpers that read the
retired FKs through historical models; they can no longer run against live
models, so their tests were removed in lane G slice D. They are verified by
the fresh-database migrate run and the dev-1 data-copy rehearsal instead.
"""

from decimal import Decimal

import pytest

from apps.estimates.models import PaperStock
from apps.impose.models import Product

pytestmark = pytest.mark.django_db


def make_stock(key, name, **fields):
    return PaperStock.objects.create(key=key, name=name, **fields)


def test_dimension_label_fallback_format():
    """The name fallback for Size-less products is the 'W × H in' label."""
    from apps.impose.product_backfill import _dims_label

    assert _dims_label(Decimal("360.000"), Decimal("504.000")) == "5 × 7 in"
    assert _dims_label(Decimal("252.000"), Decimal("144.000")) == "3.5 × 2 in"


def test_product_final_size_is_not_unique():
    """The unique-final-size constraint was removed (migration 0033)."""
    Product.objects.create(
        name="Unique", final_width=Decimal("360.000"), final_height=Decimal("504.000")
    )
    Product.objects.create(
        name="Duplicate",
        final_width=Decimal("360.000"),
        final_height=Decimal("504.000"),
    )
    assert Product.objects.filter(final_width=Decimal("360.000")).count() == 2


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


def test_allow_mailmerge_backfill_matches_flipped_product(db):
    from apps.impose.product_backfill import backfill_product_allow_mailmerge

    profile = _fake_profile(4, "MM Flipped Profile", 252, 144)
    template = _fake_template("MM Flipped Template", profile)
    product = Product.objects.create(
        name="Flipped Business Card",
        final_width=Decimal("144.000"),
        final_height=Decimal("252.000"),
    )
    result = backfill_product_allow_mailmerge(Product, _FakeModel([template]))
    assert result["products_flagged"] == 1
    product.refresh_from_db()
    assert product.allow_mailmerge is True


# ── Orientation-normalized curation migration helpers ──────────────────────


def _option_profile(name, cut, sheet):
    from apps.cutter.models import CutterProfile

    return CutterProfile.objects.create(
        name=name,
        cut_width=cut[0],
        cut_height=cut[1],
        sheet_width=sheet[0],
        sheet_height=sheet[1],
        columns=1,
        rows=1,
    )


def test_deactivate_zero_option_products_uses_orientation_matching(db):
    from apps.cutter.models import CutterProfile
    from apps.impose.product_backfill import deactivate_zero_option_products

    sheet = (Decimal("936"), Decimal("1368"))
    _option_profile("Backfill Option", (Decimal("432"), Decimal("288")), sheet)
    kept = Product.objects.create(
        name="Kept Product",
        final_width=Decimal("288"),
        final_height=Decimal("432"),
        is_published=True,
    )
    flipped_kept = Product.objects.create(
        name="Flipped Kept Product",
        final_width=Decimal("432"),
        final_height=Decimal("288"),
        is_published=True,
    )
    zero = Product.objects.create(
        name="Zero Product",
        final_width=Decimal("222"),
        final_height=Decimal("222"),
        is_published=True,
    )
    result = deactivate_zero_option_products(Product, CutterProfile, PaperStock)
    assert result["product_ids"] == [zero.pk]
    kept.refresh_from_db()
    flipped_kept.refresh_from_db()
    zero.refresh_from_db()
    assert kept.is_active is True
    assert flipped_kept.is_active is True
    assert zero.is_active is False
    assert zero.is_published is False
    # Idempotent second run.
    assert (
        deactivate_zero_option_products(Product, CutterProfile, PaperStock)[
            "products_deactivated"
        ]
        == 0
    )


def test_deactivate_zero_option_profiles_matches_flipped_sheet_and_skips_jobs(db):
    from apps.cutter.models import CutterProfile
    from apps.impose.models import Product
    from apps.impose.product_backfill import deactivate_zero_option_profiles
    from apps.jobs.models import PrintJob

    Product.objects.create(
        name="Active Product",
        final_width=Decimal("432"),
        final_height=Decimal("288"),
    )
    kept = _option_profile(
        "Flipped Sheet Profile",
        (Decimal("288"), Decimal("432")),
        (Decimal("1368"), Decimal("936")),
    )
    orphan = _option_profile(
        "No Stock Profile",
        (Decimal("432"), Decimal("288")),
        (Decimal("1000"), Decimal("1000")),
    )
    history = _option_profile(
        "Job History Profile",
        (Decimal("432"), Decimal("288")),
        (Decimal("1100"), Decimal("1100")),
    )
    PrintJob.objects.create(name="history.pdf", cutter_profile=history)
    result = deactivate_zero_option_profiles(
        CutterProfile, Product, PaperStock, job_model=PrintJob
    )
    assert result["profile_ids"] == [orphan.pk]
    assert result["profiles_skipped_for_jobs"] == [history.pk]
    kept.refresh_from_db()
    orphan.refresh_from_db()
    history.refresh_from_db()
    assert kept.active is True
    assert orphan.active is False
    assert history.active is True


def test_repoint_job_product_fks_preserves_other_fields_and_null_legacy(db):
    from apps.estimates.models import PaperStock
    from apps.impose.product_backfill import repoint_job_product_fks
    from apps.jobs.models import PrintJob
    from apps.mailmerge.models import MailMergeJob

    canonical = Product.objects.create(
        name="Letter Canonical", final_width=Decimal("612"), final_height=Decimal("792")
    )
    duplicate = Product.objects.create(
        name="Letter Duplicate",
        final_width=Decimal("792"),
        final_height=Decimal("612"),
        is_active=False,
    )
    stock = PaperStock.objects.get(key="13x19-60-omnilux")
    profile = _option_profile(
        "Repoint Profile",
        (Decimal("792"), Decimal("612")),
        (stock.sheet_width, stock.sheet_height),
    )
    job = PrintJob.objects.create(
        name="repoint.pdf",
        product=duplicate,
        cutter_profile=profile,
        paper_stock=stock,
        job_spec={"geometry": {"sheet_width": 936.0}},
    )
    legacy_mm = MailMergeJob.objects.create(name="legacy", status="error")
    mm_job = MailMergeJob.objects.create(
        name="mm", product=duplicate, cutter_profile=profile, paper_stock=stock
    )
    result = repoint_job_product_fks(PrintJob, Product)
    assert result["jobs_repointed"] == 1
    mm_result = repoint_job_product_fks(MailMergeJob, Product)
    assert mm_result["jobs_repointed"] == 1

    job.refresh_from_db()
    assert job.product_id == canonical.pk
    assert job.cutter_profile_id == profile.pk
    assert job.paper_stock_id == stock.pk
    assert job.job_spec == {"geometry": {"sheet_width": 936.0}}
    legacy_mm.refresh_from_db()
    assert (
        legacy_mm.product_id,
        legacy_mm.cutter_profile_id,
        legacy_mm.paper_stock_id,
    ) == (None, None, None)
    mm_job.refresh_from_db()
    assert mm_job.product_id == canonical.pk
    # Idempotent: nothing left to repoint.
    assert repoint_job_product_fks(PrintJob, Product)["jobs_repointed"] == 0


def test_dead_legacy_backfill_helpers_are_guarded(db):
    from types import SimpleNamespace

    from apps.cutter.models import CutterProfile
    from apps.impose.models import Product, ProductCategory
    from apps.impose.product_backfill import (
        backfill_cutter_profile_dimensions,
        backfill_paper_stock_dimensions,
        backfill_products,
    )
    from apps.impose.template_sync import ensure_templates_for_cutter_profiles
    from apps.jobs.models import PrintJob
    from apps.mailmerge.models import MailMergeJob

    with pytest.raises(RuntimeError, match="legacy migration-only"):
        backfill_cutter_profile_dimensions(CutterProfile)
    with pytest.raises(RuntimeError, match="legacy migration-only"):
        backfill_paper_stock_dimensions(PaperStock)
    with pytest.raises(RuntimeError, match="legacy migration-only"):
        backfill_products(Product, CutterProfile, Product, ProductCategory)

    from apps.jobs.product_backfill import (
        backfill_all_jobs,
        backfill_job_product_fields,
    )

    job = PrintJob.objects.create(name="guard.pdf")
    with pytest.raises(RuntimeError, match="legacy migration-only"):
        backfill_job_product_fields(job)
    with pytest.raises(RuntimeError, match="legacy migration-only"):
        backfill_all_jobs(PrintJob)

    from apps.mailmerge.product_backfill import (
        backfill_all_mailmerge_jobs,
        backfill_mailmerge_job_product_fields,
    )

    mm_job = MailMergeJob.objects.create(name="guard")
    with pytest.raises(RuntimeError, match="legacy migration-only"):
        backfill_mailmerge_job_product_fields(mm_job)
    with pytest.raises(RuntimeError, match="legacy migration-only"):
        backfill_all_mailmerge_jobs(MailMergeJob)

    with pytest.raises(RuntimeError, match="legacy migration-only"):
        ensure_templates_for_cutter_profiles(
            cutter_profile_model=CutterProfile,
            template_model=SimpleNamespace,
            category_model=ProductCategory,
            printer_profile_model=SimpleNamespace,
            paper_stock_model=PaperStock,
        )
