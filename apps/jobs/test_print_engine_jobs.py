from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import ImpositionTemplate, Size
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


def _template_with_pairing(name="Engine Job Template", default_stock=None):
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
    template = ImpositionTemplate.objects.create(
        name=name,
        cutter_profile=cutter,
        printer_profile=printer,
        paper_stock=default_stock,
        sheet_width=Decimal("936"),
        sheet_height=Decimal("1368"),
        cut_width=Decimal("432"),
        cut_height=Decimal("288"),
        bleed=Decimal("9"),
        columns=2,
        rows=4,
    )
    return template, cutter, printer, stock


def test_upload_defaults_to_template_stock_and_writes_job_spec(
    client, user, monkeypatch
):
    template, cutter, printer, stock = _template_with_pairing(
        "Default Stock Template",
        default_stock=PaperStock.objects.get(key="13x19-60-omnilux"),
    )
    monkeypatch.setattr("apps.jobs.views.process_job_task.delay", lambda *a, **kw: None)
    client.force_login(user)
    pdf = SimpleUploadedFile(
        "card.pdf", _minimal_pdf_bytes(), content_type="application/pdf"
    )
    response = client.post(
        reverse("jobs:upload"),
        {"file": pdf, "template_id": str(template.pk)},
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


def test_upload_accepts_matching_paper_stock_override_and_rejects_mismatch(
    client, user, monkeypatch
):
    template, _cutter, _printer, _default_stock = _template_with_pairing(
        "Override Stock Template"
    )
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
            "template_id": str(template.pk),
            "paper_stock_id": str(wrong.pk),
        },
    )
    assert bad.status_code == 400
    assert not PrintJob.objects.exists()
    assert "does not match cutter profile sheet" in bad.content.decode()

    good_pdf = SimpleUploadedFile(
        "good.pdf", _minimal_pdf_bytes(), content_type="application/pdf"
    )
    good = client.post(
        reverse("jobs:upload"),
        {
            "file": good_pdf,
            "template_id": str(template.pk),
            "paper_stock_id": str(override.pk),
        },
    )
    assert good.status_code == 302
    job = PrintJob.objects.get()
    assert job.paper_stock_id == override.pk
    assert job.job_spec["media"]["paper_stock_key"] == override.key


def test_api_upload_with_template_and_paper_stock_override(
    client, api_auth_headers, monkeypatch
):
    template, _cutter, _printer, _stock = _template_with_pairing("API Stock Template")
    override = PaperStock.objects.get(key="13x19-80-blazer-text")
    monkeypatch.setattr("apps.jobs.tasks.process_job_task.delay", lambda *a, **kw: None)
    pdf = SimpleUploadedFile(
        "api.pdf", _minimal_pdf_bytes(), content_type="application/pdf"
    )
    response = client.post(
        f"/api/jobs/upload?template_id={template.pk}&paper_stock_id={override.pk}",
        {"file": pdf, "name": "api.pdf"},
        **api_auth_headers,
    )
    assert response.status_code == 200
    job = PrintJob.objects.get(pk=response.json()["id"])
    assert job.paper_stock_id == override.pk
    assert job.job_spec["media"]["paper_stock_key"] == override.key
    assert job.imposition_template_id == template.pk

    wrong = PaperStock.objects.get(key="8.5x11-60-omnilux")
    bad_pdf = SimpleUploadedFile(
        "badapi.pdf", _minimal_pdf_bytes(), content_type="application/pdf"
    )
    bad = client.post(
        f"/api/jobs/upload?template_id={template.pk}&paper_stock_id={wrong.pk}",
        {"file": bad_pdf, "name": "badapi.pdf"},
        **api_auth_headers,
    )
    assert bad.status_code == 400


def test_job_detail_lists_matching_stocks_and_applies_override(client, user):
    template, _cutter, _printer, stock = _template_with_pairing("Detail Stock Template")
    override = PaperStock.objects.get(key="13x19-130-finch-cover")
    job = PrintJob.objects.create(
        name="detail.pdf",
        owner=user,
        imposition_template=template,
        paper_stock=stock,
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


def test_job_detail_offers_send_for_profile_only_job(client, user):
    template, _cutter, _printer, stock = _template_with_pairing("Profile Only Send")
    job = PrintJob.objects.create(
        name="profileonly.pdf",
        owner=user,
        imposition_template=template,
        paper_stock=stock,
        status=PrintJob.Status.IMPOSED,
    )
    job.imposed_file.save(
        "profileonly_imposed.pdf",
        SimpleUploadedFile("x.pdf", _minimal_pdf_bytes()),
        save=True,
    )
    client.force_login(user)
    body = client.get(reverse("jobs:detail", kwargs={"pk": job.pk})).content.decode()
    assert "Send to Printer" in body
    assert f"/jobs/{job.pk}/resend/" in body
