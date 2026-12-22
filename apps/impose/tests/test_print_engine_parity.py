import json
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace

import pytest
from django.core.management import call_command

from apps.cutter.models import CutterProfile
from apps.estimates.models import Estimate, PaperStock
from apps.impose.models import Product
from apps.jobs.models import PrintJob

pytestmark = pytest.mark.django_db


def test_parity_command_reports_clean_baseline_and_documented_exceptions():
    from apps.routing.models import PrinterProfile

    PrinterProfile.objects.create(
        name="13x19 Text",
        needs_review=True,
        fiery_options={
            "EFMediaType": "CoatedMatteOffset",
            "EFPrintSize": "13x19",
            "EFMediaWeight": "177_216",
        },
    )
    out = StringIO()
    call_command("print_engine_parity", "--json", stdout=out)
    report = json.loads(out.getvalue())
    assert report["ok"] is True, report["drift"]
    assert report["stocks"]["rate_sheet"] == 30
    assert report["stocks"]["price_mismatches"] == []
    assert report["stocks"]["field_mismatches"] == []
    needs_review = {p["name"]: p for p in report["profiles"] if p["needs_review"]}
    # Documented Stage 2b exceptions: no invented paper/pricing links.
    assert "13x19 Text" in needs_review
    assert needs_review["13x19 Text"]["paper_stock"] is None
    assert needs_review["13x19 Text"]["exception"]
    assert "Print to PDF (Debug)" in needs_review
    assert needs_review["Print to PDF (Debug)"]["paper_stock"] is None
    assert needs_review["Print to PDF (Debug)"]["hold"] is False


def test_parity_command_flags_unresolved_estimate_stock_and_job_spec_errors():
    stock_13x19 = PaperStock.objects.get(key="13x19-60-omnilux")
    stock_letter = PaperStock.objects.get(key="8.5x11-60-omnilux")
    sheet = SimpleNamespace(
        width=stock_13x19.sheet_width, height=stock_13x19.sheet_height
    )
    cut = SimpleNamespace(width=Decimal("288"), height=Decimal("432"))
    cutter = CutterProfile.objects.create(
        name="Parity Cutter",
        sheet_width=sheet.width,
        sheet_height=sheet.height,
        cut_width=cut.width,
        cut_height=cut.height,
        columns=1,
        rows=1,
    )
    product = Product.objects.create(
        name="Parity Product",
        final_width=cut.width,
        final_height=cut.height,
    )
    # Deliberately mismatched stock on the job (valid via objects.create,
    # not full_clean): the cutter sheet is 13x19, the stock is letter.
    PrintJob.objects.create(
        name="Parity Job",
        product=product,
        cutter_profile=cutter,
        paper_stock=stock_letter,
    )
    Estimate.objects.create(
        title="Bad stock estimate",
        lines=[{"stock_key": "does-not-exist", "quantity": 1}],
    )
    out = StringIO()
    with pytest.raises(SystemExit):
        call_command("print_engine_parity", "--json", stdout=out)
    report = json.loads(out.getvalue())
    assert report["ok"] is False
    assert any("cannot resolve a JobSpec" in d for d in report["drift"])
    assert any("unresolved" in d.lower() for d in report["drift"])


def test_parity_command_matches_golden_layout_for_a_profile():
    from apps.impose.tests.test_golden_layouts import _golden_entries

    entry = _golden_entries()[0]
    profile_data = entry["cutter_profile"]
    sheet = SimpleNamespace(
        width=Decimal(str(profile_data["sheet_width"])),
        height=Decimal(str(profile_data["sheet_height"])),
    )
    cut = SimpleNamespace(
        width=Decimal(str(profile_data["cut_width"])),
        height=Decimal(str(profile_data["cut_height"])),
    )
    CutterProfile.objects.create(
        name=profile_data["name"],
        duplo_code=profile_data["duplo_code"],
        sheet_width=sheet.width,
        sheet_height=sheet.height,
        cut_width=cut.width,
        cut_height=cut.height,
        bleed=Decimal(str(profile_data["bleed"])),
        margin_top=Decimal(str(profile_data["margin_top"])),
        margin_right=Decimal(str(profile_data["margin_right"])),
        margin_bottom=Decimal(str(profile_data["margin_bottom"])),
        margin_left=Decimal(str(profile_data["margin_left"])),
        gutter_horizontal=Decimal(str(profile_data["gutter_horizontal"])),
        gutter_vertical=Decimal(str(profile_data["gutter_vertical"])),
        columns=profile_data["columns"],
        rows=profile_data["rows"],
        barcode_x=Decimal(str(profile_data["barcode_x"])),
        barcode_y=Decimal(str(profile_data["barcode_y"])),
        barcode_width=Decimal(str(profile_data["barcode_width"])),
        barcode_height=Decimal(str(profile_data["barcode_height"])),
        print_barcode=profile_data["print_barcode"],
        crease_lines=profile_data["crease_lines"],
        slit_lines=profile_data["slit_lines"],
        perforation_lines=profile_data["perforation_lines"],
    )
    out = StringIO()
    call_command("print_engine_parity", "--json", stdout=out)
    report = json.loads(out.getvalue())
    assert report["ok"] is True, report["drift"]
    checked = [
        p for p in report["cutter_profiles"] if p["name"] == profile_data["name"]
    ]
    assert checked, "golden-named profile missing from the report"
    assert all(p["golden_mismatches"] == [] for p in checked)
    assert report["counts"]["golden_profiles_checked"] >= 1
