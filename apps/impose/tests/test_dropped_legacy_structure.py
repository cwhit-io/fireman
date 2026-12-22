"""Ensure the retired legacy models/fields are gone and Option A is the only
print structure (Product + CutterProfile + PaperStock + ProductCategory)."""

import pytest

pytestmark = pytest.mark.django_db


def test_legacy_models_are_gone():
    from django.apps import apps

    labels = {m._meta.label for m in apps.get_models()}
    for retired in (
        "impose.PrintSize",
        "cutter.CutterProgram",
        "routing.RoutingPreset",
        "impose.ImpositionTemplate",
    ):
        assert retired not in labels


def test_option_a_models_are_the_print_structure():
    from django.apps import apps

    labels = {m._meta.label for m in apps.get_models()}
    for required in (
        "impose.Product",
        "impose.ProductCategory",
        "cutter.CutterProfile",
        "estimates.PaperStock",
    ):
        assert required in labels


def test_legacy_template_and_job_fields_are_gone():
    from apps.cutter.models import CutterProfile
    from apps.jobs.models import PrintJob
    from apps.mailmerge.models import MailMergeJob
    from apps.routing.models import PrinterProfile

    job_fields = {f.name for f in PrintJob._meta.get_fields()}
    assert "imposition_template" not in job_fields
    assert {"cutter_program", "routing_preset"}.isdisjoint(job_fields)
    # Option A reference fields are present instead.
    assert {"product", "cutter_profile", "paper_stock"} <= job_fields
    assert "printer_profile" in job_fields  # retired in the PrinterProfile lane

    mailmerge_fields = {f.name for f in MailMergeJob._meta.get_fields()}
    assert "impose_template" not in mailmerge_fields
    assert {"product", "cutter_profile", "paper_stock"} <= mailmerge_fields

    assert "legacy_cutter_program" not in {
        f.name for f in CutterProfile._meta.get_fields()
    }
    assert "legacy_routing_preset" not in {
        f.name for f in PrinterProfile._meta.get_fields()
    }


def test_legacy_pricing_constants_and_imports_are_gone():
    from apps.estimates import pricing

    for name in (
        "STOCKS",
        "STOCKS_BY_KEY",
        "_STOCK_SIZE_NAMES",
        "_STOCK_SIZE_BY_POINTS",
    ):
        assert not hasattr(pricing, name)

    source = open(pricing.__file__).read()
    assert "STOCKS:" not in source
    assert "def _sheet(" not in source
    assert "def _eagle(" not in source
    assert "17.98" not in source
    assert "169.12" not in source


def test_every_job_with_an_option_resolves_a_job_spec():
    """The Option A send contract: option jobs resolve; bare jobs don't."""
    from decimal import Decimal

    from apps.cutter.models import CutterProfile
    from apps.estimates.models import PaperStock
    from apps.impose.jobspec import JobSpecError, job_spec_from_job
    from apps.impose.models import Product, Size
    from apps.jobs.models import PrintJob

    stock = PaperStock.objects.get(key="13x19-60-omnilux")
    sheet, _ = Size.objects.get_or_create(
        width=Decimal("936"),
        height=Decimal("1368"),
        defaults={"name": "Structure Sheet"},
    )
    cut, _ = Size.objects.get_or_create(
        width=Decimal("288"),
        height=Decimal("432"),
        defaults={"name": "Structure Cut"},
    )
    profile = CutterProfile.objects.create(
        name="Structure Cutter",
        sheet_size=sheet,
        cut_size=cut,
        bleed=Decimal("0"),
        columns=2,
        rows=2,
    )
    product = Product.objects.create(
        name="Structure Product",
        final_width=Decimal("288"),
        final_height=Decimal("432"),
    )
    job = PrintJob.objects.create(
        name="structure.pdf",
        product=product,
        cutter_profile=profile,
        paper_stock=stock,
        uses_product_option=True,
    )
    spec = job_spec_from_job(job, use_snapshot=False, validate_fiery=False)
    assert spec.geometry.cut_width == 288.0
    assert spec.media.paper_stock_key == stock.key

    bare = PrintJob.objects.create(name="bare.pdf")
    with pytest.raises(JobSpecError):
        job_spec_from_job(bare, use_snapshot=False, validate_fiery=False)
