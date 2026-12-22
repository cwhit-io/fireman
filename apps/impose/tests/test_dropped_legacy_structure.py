"""Ensure Stage 2b dropped legacy models/constants and legacy template fields."""

import pytest

pytestmark = pytest.mark.django_db


def test_legacy_models_are_gone():
    from django.apps import apps

    labels = {m._meta.label for m in apps.get_models()}
    for retired in (
        "impose.PrintSize",
        "cutter.CutterProgram",
        "routing.RoutingPreset",
    ):
        assert retired not in labels


def test_legacy_template_and_job_fields_are_gone():
    from apps.cutter.models import CutterProfile
    from apps.impose.models import ImpositionTemplate
    from apps.jobs.models import PrintJob
    from apps.routing.models import PrinterProfile

    template_fields = {f.name for f in ImpositionTemplate._meta.get_fields()}
    retired_template_fields = {
        "cut_size",
        "sheet_size",
        "cut_width",
        "cut_height",
        "sheet_width",
        "sheet_height",
        "bleed",
        "margin_top",
        "margin_right",
        "margin_bottom",
        "margin_left",
        "barcode_x",
        "barcode_y",
        "barcode_width",
        "barcode_height",
        "columns",
        "rows",
        "print_barcode",
        "cutter_program",
        "routing_preset",
    }
    assert template_fields.isdisjoint(retired_template_fields)
    assert {"cutter_profile", "printer_profile", "paper_stock"} <= template_fields

    job_fields = {f.name for f in PrintJob._meta.get_fields()}
    assert {"cutter_program", "routing_preset"}.isdisjoint(job_fields)
    assert "printer_profile" in job_fields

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
