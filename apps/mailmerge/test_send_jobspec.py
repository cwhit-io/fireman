import io
from decimal import Decimal
from unittest import mock

import pytest
from django.core.files.base import ContentFile
from django.urls import reverse
from pypdf import PageObject, PdfWriter

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import ImpositionTemplate
from apps.mailmerge.models import MailMergeJob
from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db


def _pdf_bytes(width=432, height=288):
    buf = io.BytesIO()
    writer = PdfWriter()
    writer.add_page(PageObject.create_blank_page(width=width, height=height))
    writer.write(buf)
    return buf.getvalue()


def _mailmerge_template(with_profile=True):
    stock = PaperStock.objects.get(key="13x19-60-omnilux")
    cutter = CutterProfile.objects.create(
        name="Mailmerge Send Cutter",
        sheet_size=stock.sheet_size,
        cut_size=stock.sheet_size,
        bleed=Decimal("0"),
        columns=1,
        rows=1,
    )
    printer = (
        PrinterProfile.objects.create(
            name="Mailmerge Send Printer", paper_stock=stock, copies=2
        )
        if with_profile
        else None
    )
    template = ImpositionTemplate.objects.create(
        name="Mailmerge Send Template",
        cutter_profile=cutter,
        printer_profile=printer,
        allow_mailmerge=True,
    )
    return template, stock, printer


def _staff(client, django_user_model):
    user = django_user_model.objects.create_user(
        username="mm-staff",
        password="pw-test-123",
        is_staff=True,
        can_use_mail_merge=True,
    )
    client.force_login(user)
    return user


def _job(template, file_field="gangup_file"):
    job = MailMergeJob.objects.create(
        name="Mailmerge send job",
        impose_template=template,
        status=MailMergeJob.Status.DONE,
    )
    getattr(job, file_field).save("gangup.pdf", ContentFile(_pdf_bytes()), save=True)
    return job


def test_gangup_and_address_sends_resolve_jobspec(client, django_user_model):
    template, stock, printer = _mailmerge_template()
    _staff(client, django_user_model)

    gangup_job = _job(template, "gangup_file")
    with mock.patch(
        "apps.routing.services.send_to_fiery", return_value={"fiery_job_id": "X"}
    ) as send:
        response = client.post(
            reverse("mailmerge:send_gangup_to_fiery", kwargs={"pk": gangup_job.pk})
        )
    assert response.status_code == 302
    send.assert_called_once()
    args, kwargs = send.call_args
    spec = kwargs["job_spec"]
    assert spec.print.source == "printer_profile"
    assert spec.print.copies == 2
    assert spec.media.paper_stock_key == stock.key
    assert kwargs["sheet_size_pt"] == spec.sheet_size_pt
    assert args[1] is None
    assert kwargs["extra_attributes"] == {"EFCreateMaster": "formC1"}

    addr_job = _job(template, "address_pdf_file")
    with mock.patch(
        "apps.routing.services.send_to_fiery", return_value={"fiery_job_id": "Y"}
    ) as send:
        response = client.post(
            reverse("mailmerge:send_addresses_to_fiery", kwargs={"pk": addr_job.pk})
        )
    assert response.status_code == 302
    send.assert_called_once()
    _args, kwargs = send.call_args
    assert kwargs["job_spec"].print.source == "printer_profile"
    assert kwargs["extra_attributes"] == {"EFUseMaster": "formC1"}


def test_mailmerge_send_requires_paired_printer_profile(client, django_user_model):
    template, _stock, _printer = _mailmerge_template(with_profile=False)
    _staff(client, django_user_model)
    job = _job(template, "gangup_file")
    with mock.patch("apps.routing.services.send_to_fiery") as send:
        response = client.post(
            reverse("mailmerge:send_gangup_to_fiery", kwargs={"pk": job.pk}),
            follow=True,
        )
    assert response.status_code == 200
    assert "No PrinterProfile is paired" in response.content.decode()
    send.assert_not_called()
