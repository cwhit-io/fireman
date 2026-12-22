from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import Product, Size
from apps.jobs.models import PrintJob
from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db


def _minimal_pdf_bytes():
    return (
        b"%PDF-1.4\n"
        b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 288 432]>>endobj\n"
        b"xref\n0 4\n0000000000 65535 f\n0000000009 00000 n\n"
        b"0000000058 00000 n\n0000000115 00000 n\n"
        b"trailer<</Size 4/Root 1 0 R>>\nstartxref\n190\n%%EOF"
    )


def _size(width, height, name="Size"):
    size, _ = Size.objects.get_or_create(
        width=Decimal(str(width)),
        height=Decimal(str(height)),
        defaults={"name": f"{name} {width}x{height}"},
    )
    return size


def _option_with_pairing(name="Engine Job Option"):
    """Product + cutter profile + mapped printer + stock (one derived option)."""
    stock = PaperStock.objects.get(key="13x19-60-omnilux")
    stock.fiery_pcmid = "999"
    stock.fiery_media_type = "Plain"
    stock.fiery_media_weight = "81_91"
    stock.fiery_media_color = "White"
    stock.fiery_print_size = "13x19"
    stock.save()
    cutter = CutterProfile.objects.create(
        name=f"Cutter {name}",
        duplo_code="049",
        sheet_size=_size(936, 1368, "13x19"),
        cut_size=_size(432, 288, "6x4"),
        bleed=Decimal("9"),
        columns=2,
        rows=4,
        barcode_x=Decimal("14.184"),
        barcode_y=Decimal("14.184"),
        barcode_width=Decimal("57.6"),
        barcode_height=Decimal("18"),
    )
    printer = PrinterProfile.objects.create(
        name=f"Printer {name}",
        paper_stock=stock,
        copies=1,
    )
    product = Product.objects.create(
        name=name,
        final_width=Decimal("432"),
        final_height=Decimal("288"),
    )
    return product, cutter, printer, stock


def test_upload_defaults_to_option_stock_and_writes_job_spec(client, user, monkeypatch):
    product, cutter, printer, stock = _option_with_pairing("Default Stock Option")
    monkeypatch.setattr("apps.jobs.views.process_job_task.delay", lambda *a, **kw: None)
    client.force_login(user)
    pdf = SimpleUploadedFile(
        "card.pdf", _minimal_pdf_bytes(), content_type="application/pdf"
    )
    response = client.post(
        reverse("jobs:upload"),
        {
            "file": pdf,
            "product_id": str(product.pk),
            "option": f"{cutter.pk}:{stock.pk}",
        },
    )
    assert response.status_code == 302
    job = PrintJob.objects.get()
    assert job.paper_stock_id == stock.pk
    assert job.job_spec["geometry"]["duplo_code"] == "049"
    assert job.job_spec["media"]["paper_stock_key"] == stock.key
    assert job.job_spec["media"]["pcmid"] == "999"
    assert job.job_spec["print"]["printer_profile_name"] == printer.name
    assert job.job_spec["geometry"]["columns"] == 2
    assert job.job_spec["geometry"]["rows"] == 4


def test_upload_accepts_matching_stock_option_and_rejects_mismatch(
    client, user, monkeypatch
):
    product, cutter, _printer, _stock = _option_with_pairing("Override Stock Option")
    override = PaperStock.objects.get(key="13x19-130-finch-cover")
    wrong = PaperStock.objects.get(key="8.5x11-60-omnilux")
    monkeypatch.setattr("apps.jobs.views.process_job_task.delay", lambda *a, **kw: None)
    client.force_login(user)

    bad_pdf = SimpleUploadedFile(
        "bad.pdf", _minimal_pdf_bytes(), content_type="application/pdf"
    )
    bad = client.post(
        reverse("jobs:upload"),
        {
            "file": bad_pdf,
            "product_id": str(product.pk),
            "option": f"{cutter.pk}:{wrong.pk}",
        },
    )
    assert bad.status_code == 400
    assert not PrintJob.objects.exists()

    good_pdf = SimpleUploadedFile(
        "good.pdf", _minimal_pdf_bytes(), content_type="application/pdf"
    )
    good = client.post(
        reverse("jobs:upload"),
        {
            "file": good_pdf,
            "product_id": str(product.pk),
            "option": f"{cutter.pk}:{override.pk}",
        },
    )
    assert good.status_code == 302
    job = PrintJob.objects.get()
    assert job.paper_stock_id == override.pk
    assert job.job_spec["media"]["paper_stock_key"] == override.key


def test_api_upload_with_option_and_paper_stock_override(
    client, api_auth_headers, monkeypatch
):
    product, cutter, _printer, _stock = _option_with_pairing("API Stock Option")
    override = PaperStock.objects.get(key="13x19-80-blazer-text")
    monkeypatch.setattr("apps.jobs.tasks.process_job_task.delay", lambda *a, **kw: None)
    pdf = SimpleUploadedFile(
        "api.pdf", _minimal_pdf_bytes(), content_type="application/pdf"
    )
    response = client.post(
        f"/api/jobs/upload?product_id={product.pk}"
        f"&cutter_profile_id={cutter.pk}&paper_stock_id={override.pk}",
        {"file": pdf, "name": "api.pdf"},
        **api_auth_headers,
    )
    assert response.status_code == 200
    job = PrintJob.objects.get(pk=response.json()["id"])
    assert job.paper_stock_id == override.pk
    assert job.job_spec["media"]["paper_stock_key"] == override.key
    assert job.product_id == product.pk

    wrong = PaperStock.objects.get(key="8.5x11-60-omnilux")
    bad_pdf = SimpleUploadedFile(
        "badapi.pdf", _minimal_pdf_bytes(), content_type="application/pdf"
    )
    bad = client.post(
        f"/api/jobs/upload?product_id={product.pk}"
        f"&cutter_profile_id={cutter.pk}&paper_stock_id={wrong.pk}",
        {"file": bad_pdf, "name": "badapi.pdf"},
        **api_auth_headers,
    )
    assert bad.status_code == 400


def test_job_detail_lists_matching_stocks_and_applies_override(client, user):
    product, cutter, _printer, stock = _option_with_pairing("Detail Stock Option")
    override = PaperStock.objects.get(key="13x19-130-finch-cover")
    job = PrintJob.objects.create(
        name="detail.pdf",
        owner=user,
        product=product,
        cutter_profile=cutter,
        paper_stock=stock,
        uses_product_option=True,
    )
    client.force_login(user)
    body = client.get(reverse("jobs:detail", kwargs={"pk": job.pk})).content.decode()
    assert "Paper stock" in body
    assert stock.name in body
    assert "8.5×11 60# White Omnilux" not in body
    assert "049" in body

    response = client.post(
        reverse("jobs:apply_paper_stock", kwargs={"pk": job.pk}),
        {"paper_stock_id": str(override.pk)},
    )
    assert response.status_code == 302
    job.refresh_from_db()
    assert job.paper_stock_id == override.pk
    assert job.job_spec["media"]["paper_stock_key"] == override.key

    wrong = PaperStock.objects.get(key="8.5x11-60-omnilux")
    response = client.post(
        reverse("jobs:apply_paper_stock", kwargs={"pk": job.pk}),
        {"paper_stock_id": str(wrong.pk)},
    )
    assert response.status_code == 302
    job.refresh_from_db()
    assert job.paper_stock_id == override.pk
    assert job.job_spec["media"]["paper_stock_key"] == override.key


def test_job_detail_offers_send_for_option_job(client, user):
    product, cutter, _printer, stock = _option_with_pairing("Option Send")
    job = PrintJob.objects.create(
        name="optiononly.pdf",
        owner=user,
        product=product,
        cutter_profile=cutter,
        paper_stock=stock,
        uses_product_option=True,
        status=PrintJob.Status.IMPOSED,
    )
    job.imposed_file.save(
        "optiononly_imposed.pdf",
        SimpleUploadedFile("x.pdf", _minimal_pdf_bytes()),
        save=True,
    )
    from apps.jobs.services import resolve_and_persist_job_spec

    resolve_and_persist_job_spec(job)
    job.refresh_from_db()
    client.force_login(user)
    body = client.get(reverse("jobs:detail", kwargs={"pk": job.pk})).content.decode()
    assert "Send to Printer" in body
    assert f"/jobs/{job.pk}/resend/" in body
