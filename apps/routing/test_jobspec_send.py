from decimal import Decimal
from unittest import mock

import pytest
import requests
from django.core.files.base import ContentFile
from django.urls import reverse

from apps.estimates.models import PaperStock
from apps.impose.jobspec import resolve_option_job_spec
from apps.impose.models import Product, Size
from apps.jobs.models import PrintJob
from apps.routing import services as routing_services
from apps.routing.fiery_api import (
    FieryClient,
    FierySubmitResult,
    FieryValidationError,
    map_job_spec_to_fiery_attributes,
)
from apps.routing.models import PrinterProfile
from apps.routing.profile_resolution import resolve_profile_stock
from apps.routing.properties import PROPERTIES_CACHE_KEY, cache_fiery_properties

pytestmark = pytest.mark.django_db


def _mock_response(status_code=200, json_body=None):
    resp = mock.MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.headers = {}
    resp.json.return_value = json_body if json_body is not None else {}
    resp.content = b"{}" if json_body is not None else b""
    return resp


def _sample_pdf(tmp_path, name="sample.pdf"):
    pdf = tmp_path / name
    pdf.write_bytes(b"%PDF-1.4\n%mock pdf\n%%EOF\n")
    return pdf


def _build_spec(name="Spec Option", *, pcmid="123", with_profile=True):
    stock = PaperStock.objects.get(key="13x19-60-omnilux")
    stock.fiery_pcmid = pcmid
    stock.fiery_catalog_name = "13x19_086gsm_Text_065#_Plain"
    stock.fiery_media_type = "Plain"
    stock.fiery_media_weight = "81_91"
    stock.fiery_media_color = "White"
    stock.fiery_print_size = "13x19"
    stock.fiery_dimension = "936.0 1368.0"
    stock.save()
    sheet = stock.sheet_size
    cut, _ = Size.objects.get_or_create(
        width=Decimal("252.000"),
        height=Decimal("144.000"),
        defaults={"name": "Spec Cut Card"},
    )
    from apps.cutter.models import CutterProfile

    cutter = CutterProfile.objects.create(
        name=f"Cutter {name}",
        duplo_code="003",
        sheet_size=sheet,
        cut_size=cut,
        bleed=Decimal("9"),
        columns=3,
        rows=8,
        barcode_x=Decimal("14.184"),
        barcode_y=Decimal("14.184"),
        barcode_width=Decimal("57.6"),
        barcode_height=Decimal("18"),
    )
    printer = None
    if with_profile:
        printer = PrinterProfile.objects.create(
            name=f"Printer {name}",
            paper_stock=stock,
            copies=2,
            duplex="duplex_long",
            color_mode="bw",
            finishing="trim to bleed",
            fiery_options={
                "InputSlot": "Tray5",
                "EFScaleToFit": "OFF",
                "EFMediaColor": "EFMediaColorDEF",
            },
            extra_lpr_options="-o EFSort=Sort",
            fiery_preset_id="42",
            printer_queue="fiery_hold",
            hold=True,
        )
    product, _ = Product.objects.get_or_create(
        final_width=Decimal("252.000"),
        final_height=Decimal("144.000"),
        defaults={"name": name},
    )
    return product, cutter, stock, printer


def test_map_job_spec_builds_attributes_from_printer_profile_and_paper_stock():
    _product, cutter, stock, printer = _build_spec("Map Profile Option")
    spec = resolve_option_job_spec(
        cutter_profile=cutter, paper_stock=stock, printer_profile=printer
    )
    attrs, warnings = map_job_spec_to_fiery_attributes(
        spec, sheet_size_pt=spec.sheet_size_pt
    )
    assert attrs["num copies"] == "2"
    assert attrs["EFDuplex"] == "TopTop"
    assert attrs["EFColorMode"] == "Grayscale"
    assert attrs["InputSlot"] == "Tray5"
    assert attrs["EFSort"] == "Sort"
    assert attrs["EFMediaType"] == "Plain"
    assert attrs["EFMediaWeight"] == "81_91"
    assert attrs["EFMediaColor"] == "White"
    assert attrs["EFPrintSize"] == "13x19"
    assert attrs["PageSize"] == "13x19"
    assert attrs["pcmid"] == "123"
    assert attrs["Notes1"] == "trim to bleed"
    assert "EFMediaColorDEF" not in attrs.values()
    # override copies still honored
    overridden, _ = map_job_spec_to_fiery_attributes(spec, copies=5)
    assert overridden["num copies"] == "5"
    # no stock -> no pcmid
    _product2, cutter2, _stock2, _printer2 = _build_spec(
        "No Stock Option", with_profile=False
    )
    spec2 = resolve_option_job_spec(cutter_profile=cutter2)
    attrs2, _ = map_job_spec_to_fiery_attributes(spec2)
    assert "pcmid" not in attrs2
    assert "EFDuplex" not in attrs2


def test_submit_and_update_support_pcmid_and_preset_as_api_parameters(tmp_path):
    pdf = _sample_pdf(tmp_path)
    session = mock.MagicMock(spec=requests.Session)
    session.cookies = requests.cookies.RequestsCookieJar()
    captured = {}

    def fake_request(method, url, **kwargs):
        captured.setdefault("calls", []).append((method, url, kwargs))
        if method == "POST":
            captured["data"] = kwargs["data"]
            return _mock_response(
                200,
                {
                    "data": {
                        "item": {
                            "id": "A00244361.6B2993A6.9999",
                            "status": "spooling",
                            "queue": "hold",
                        }
                    }
                },
            )
        return _mock_response(200, {"data": {"item": {"attributes": True}}})

    session.request.side_effect = fake_request
    client = FieryClient("10.10.96.103", session=session)
    result = client.submit_pdf_to_hold(
        pdf,
        title="pcmid job",
        attributes={"InputSlot": "Tray5", "num copies": "2"},
        pcmid="123",
        preset_id="42",
    )
    assert result.job_id == "A00244361.6B2993A6.9999"
    data = captured["data"]
    assert data["pcmid"] == "123"
    assert data["preset"] == "42"
    assert "attributes[pcmid]" not in data
    assert data["attributes[InputSlot]"] == "Tray5"
    assert data["attributes[action]"] == "hold"
    assert data["attributes[queue]"] == "hold"
    assert data["attributes[job action]"] == "hold"

    client.update_job_attributes(
        "A00244361.6B2993A6.9999", {"InputSlot": "Tray4", "pcmid": "456"}
    )
    put = captured["calls"][-1]
    assert put[0] == "PUT"
    assert put[2]["json"] == {"attributes": {"InputSlot": "Tray4"}}
    assert put[2]["params"] == {"pcmid": "456"}


def test_send_to_fiery_api_job_spec_passes_attributes_pcmid_and_preset(tmp_path):
    _product, cutter, stock, printer = _build_spec("API Send Profile Option")
    spec = resolve_option_job_spec(
        cutter_profile=cutter, paper_stock=stock, printer_profile=printer
    )
    pdf = _sample_pdf(tmp_path)
    fake_client = mock.MagicMock(spec=FieryClient)
    fake_client.submit_pdf_to_hold.return_value = FierySubmitResult(
        job_id="JOB-1", status="spooling", queue="hold", elapsed_ms=12.0, warnings=[]
    )
    result = services_send_to_fiery_api(
        str(pdf), None, job_spec=spec, client=fake_client, title="Spec Job"
    )
    assert result["fiery_job_id"] == "JOB-1"
    kwargs = fake_client.submit_pdf_to_hold.call_args.kwargs
    assert kwargs["attributes"]["num copies"] == "2"
    assert kwargs["attributes"]["EFMediaType"] == "Plain"
    assert kwargs["pcmid"] == "123"
    assert kwargs["preset_id"] == "42"


def services_send_to_fiery_api(*args, **kwargs):
    from apps.routing.services import send_to_fiery_api

    return send_to_fiery_api(*args, **kwargs)


def test_send_to_fiery_api_validates_cached_fiery_property_constraints(tmp_path):
    from django.core.cache import cache

    from apps.routing.services import send_to_fiery_api

    _product, cutter, stock, printer = _build_spec("Bad Attr Send Option")
    spec = resolve_option_job_spec(
        cutter_profile=cutter, paper_stock=stock, printer_profile=printer
    )
    from dataclasses import replace

    spec = replace(
        spec,
        print=replace(
            spec.print,
            duplex="auto",
            fiery_options={**spec.print.fiery_options, "EFDuplex": "Bogus"},
        ),
    )
    pdf = _sample_pdf(tmp_path)
    cache_fiery_properties([{"id": "EFDuplex", "values": ["TopTop", "False"]}])
    try:
        fake_client = mock.MagicMock(spec=FieryClient)
        with pytest.raises(FieryValidationError, match="EFDuplex"):
            send_to_fiery_api(
                str(pdf), None, job_spec=spec, client=fake_client, title="bad"
            )
        fake_client.submit_pdf_to_hold.assert_not_called()
    finally:
        cache.delete(PROPERTIES_CACHE_KEY)


def test_cups_fallback_uses_profile_and_stock_identity(tmp_path, settings):
    _product, cutter, stock, printer = _build_spec("CUPS Profile Option")
    spec = resolve_option_job_spec(
        cutter_profile=cutter, paper_stock=stock, printer_profile=printer
    )
    pdf = _sample_pdf(tmp_path)
    adapter = routing_services.build_cups_preset_from_spec(spec)
    assert adapter.printer_queue == "fiery_hold"
    assert adapter.copies == 2
    assert adapter.fiery_options["EFDuplex"] == "TopTop"
    assert adapter.fiery_options["EFColorMode"] == "Grayscale"
    assert adapter.fiery_options["EFPCMID"] == "123"
    assert adapter.fiery_options["EFMediaType"] == "Plain"
    assert adapter.fiery_options["EFMediaWeight"] == "81_91"
    assert adapter.fiery_options["EFMediaColor"] == "White"
    assert adapter.fiery_options["EFPrintSize"] == "13x19"
    assert adapter.extra_lpr_options == "-o EFSort=Sort"

    settings.FIERY_TRANSPORT = "cups"
    with (
        mock.patch("apps.routing.services.send_to_fiery_ipp") as mock_ipp,
        mock.patch("apps.routing.services.send_to_fiery_api") as mock_api,
    ):
        routing_services.send_to_fiery(
            str(pdf), None, title="Spec CUPS", job_spec=spec, via="ipp"
        )
    mock_api.assert_not_called()
    mock_ipp.assert_called_once()
    call_args = mock_ipp.call_args.args
    assert call_args[1] == "fiery_hold"
    assert call_args[2].copies == 2
    assert call_args[2].fiery_options["EFPCMID"] == "123"


def test_send_job_task_writes_and_uses_job_spec_snapshot(tmp_path, settings):
    from apps.routing.tasks import send_job_task

    settings.FIERY_TRANSPORT = "api"
    product, cutter, stock, _printer = _build_spec("Snapshot Send Option")
    pdf = _sample_pdf(tmp_path, "snapshot.pdf")
    job = PrintJob.objects.create(
        name="snapshot.pdf",
        product=product,
        cutter_profile=cutter,
        paper_stock=stock,
        uses_product_option=True,
    )
    job.file.save("snapshot.pdf", ContentFile(pdf.read_bytes()), save=True)
    job.imposed_file.save(
        "snapshot_imposed.pdf", ContentFile(pdf.read_bytes()), save=True
    )

    with mock.patch(
        "apps.routing.services.send_to_fiery_api",
        return_value={
            "transport": "api",
            "fiery_job_id": "SNAP1",
            "status": "spooling",
            "queue": "hold",
            "elapsed_ms": 10.0,
            "warnings": [],
        },
    ) as mock_api:
        result = send_job_task(str(job.pk))
    assert result["status"] == PrintJob.Status.SENT
    assert mock_api.call_args.kwargs["job_spec"] is not None
    assert mock_api.call_args.kwargs["job_spec"].print.copies == 2
    assert mock_api.call_args.kwargs["job_spec"].media.pcmid == "123"
    job.refresh_from_db()
    assert job.job_spec["media"]["pcmid"] == "123"
    assert job.status == PrintJob.Status.SENT


def test_resend_uses_persisted_snapshot_after_profile_changes(
    client, django_user_model, settings, tmp_path
):
    product, cutter, stock, printer = _build_spec("Resend Snapshot Option")
    spec = resolve_option_job_spec(
        cutter_profile=cutter, paper_stock=stock, printer_profile=printer
    )
    pdf = _sample_pdf(tmp_path, "resume.pdf")
    owner = django_user_model.objects.create_user("resender", password="pw-test-123")
    job = PrintJob.objects.create(
        name="resume.pdf",
        owner=owner,
        product=product,
        cutter_profile=cutter,
        paper_stock=stock,
        uses_product_option=True,
        job_spec=spec.to_dict(),
    )
    job.imposed_file.save(
        "resume_imposed.pdf", ContentFile(pdf.read_bytes()), save=True
    )

    # Change the live profile after the snapshot was captured.
    printer.copies = 9
    printer.duplex = "simplex"
    printer.save()
    client.force_login(owner)
    with mock.patch(
        "apps.routing.services.send_to_fiery", return_value={}
    ) as mock_send:
        response = client.post(reverse("jobs:resend", kwargs={"pk": job.pk}))
    assert response.status_code == 302
    sent_spec = mock_send.call_args.kwargs["job_spec"]
    assert sent_spec.print.copies == 2
    assert sent_spec.print.duplex == "duplex_long"
    assert sent_spec.media.pcmid == "123"
    job.refresh_from_db()
    assert job.status == PrintJob.Status.SENT


def test_resolve_profile_stock_deterministic_decisions():
    stocks = list(PaperStock.objects.select_related("sheet_size").order_by("id"))
    cover = resolve_profile_stock(
        {"EFMediaType": "Plain", "EFPrintSize": "13x19", "EFMediaWeight": "301_350"},
        stocks,
    )
    assert cover["status"] == "matched"
    assert cover["stock"].key == "13x19-130-finch-cover"

    text = resolve_profile_stock(
        {
            "EFMediaType": "CoatedMatteOffset",
            "EFPrintSize": "13x19",
            "EFMediaWeight": "177_216",
            "EFMediaColor": "EFMediaColorDEF",
        },
        stocks,
    )
    assert text["status"] == "unmatched"
    debug = resolve_profile_stock({}, stocks)
    assert debug["status"] == "unmatched"


def test_send_job_task_requires_resolvable_jobspec_and_profile():
    from apps.routing.tasks import send_job_task

    job = PrintJob.objects.create(name="no-option.pdf")
    assert send_job_task(str(job.pk)) is None


def test_profile_without_paper_stock_is_supported_with_warning():
    stock = PaperStock.objects.get(key="13x19-60-omnilux")
    sheet = stock.sheet_size
    cut, _ = Size.objects.get_or_create(
        width=Decimal("432.000"),
        height=Decimal("648.000"),
        defaults={"name": "Stockless Cut"},
    )
    from apps.cutter.models import CutterProfile

    cutter = CutterProfile.objects.create(
        name="Stockless Cutter",
        sheet_size=sheet,
        cut_size=cut,
        bleed=Decimal("9"),
        columns=2,
        rows=2,
    )
    profile = PrinterProfile.objects.create(
        name="13x19 Text Duplicate",
        paper_stock=None,
        needs_review=True,
        fiery_options={
            "EFMediaType": "CoatedMatteOffset",
            "EFPrintSize": "13x19",
            "EFMediaWeight": "177_216",
        },
    )
    spec = resolve_option_job_spec(
        cutter_profile=cutter, printer_profile=profile, validate_fiery=False
    )
    assert spec.media.paper_stock_id is None
    assert spec.print.source == "printer_profile"
    assert spec.print.has_target is True
    assert spec.print.attributes["EFMediaType"] == "CoatedMatteOffset"
    assert any("No paper stock resolved" in w for w in spec.warnings)
    assert any("needs review" in w for w in spec.warnings)


def test_send_job_task_accepts_product_option_job_with_stock_preset(tmp_path, settings):
    """Lane G: send_job_task resolves product-option jobs without a bridge
    template and accepts paper_stock-sourced print presets."""
    from apps.cutter.models import CutterProfile
    from apps.impose.models import Product
    from apps.routing.tasks import send_job_task

    settings.FIERY_TRANSPORT = "api"
    stock = PaperStock.objects.get(key="13x19-60-omnilux")
    stock.fiery_pcmid = "123"
    stock.printer_queue = "fiery_hold"
    stock.hold = True
    stock.duplex = "duplex_long"
    stock.save()
    sheet = stock.sheet_size
    cutter = CutterProfile.objects.create(
        name="Option Send Cutter",
        sheet_size=sheet,
        cut_size=sheet,
        sheet_width=sheet.width,
        sheet_height=sheet.height,
        cut_width=sheet.width,
        cut_height=sheet.height,
        bleed=Decimal("0"),
        columns=1,
        rows=1,
    )
    product = Product.objects.create(
        name="Option Send Product",
        final_width=sheet.width,
        final_height=sheet.height,
    )
    pdf = _sample_pdf(tmp_path, "option.pdf")
    job = PrintJob.objects.create(
        name="option.pdf",
        product=product,
        cutter_profile=cutter,
        paper_stock=stock,
        uses_product_option=True,
    )
    job.file.save("option.pdf", ContentFile(pdf.read_bytes()), save=True)
    job.imposed_file.save(
        "option_imposed.pdf", ContentFile(pdf.read_bytes()), save=True
    )

    with mock.patch(
        "apps.routing.services.send_to_fiery_api",
        return_value={
            "transport": "api",
            "fiery_job_id": "OPT1",
            "status": "spooling",
            "queue": "hold",
            "elapsed_ms": 10.0,
            "warnings": [],
        },
    ) as mock_api:
        result = send_job_task(str(job.pk))
    assert result is not None
    assert result["status"] == PrintJob.Status.SENT
    sent_spec = mock_api.call_args.kwargs["job_spec"]
    assert sent_spec.print.source == "paper_stock"
    assert sent_spec.media.paper_stock_key == stock.key
    job.refresh_from_db()
    assert job.status == PrintJob.Status.SENT
    assert job.job_spec["print"]["source"] == "paper_stock"
