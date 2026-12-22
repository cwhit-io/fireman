import io
from decimal import Decimal
from unittest import mock

import pytest
from django.core.files.base import ContentFile
from django.urls import reverse
from pypdf import PageObject, PdfWriter

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import Product
from apps.mailmerge.models import MailMergeJob
from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db


def _pdf_bytes(width=432, height=288):
    buf = io.BytesIO()
    writer = PdfWriter()
    writer.add_page(PageObject.create_blank_page(width=width, height=height))
    writer.write(buf)
    return buf.getvalue()


def _option_setup(with_profile=True):
    """A mail-merge eligible product option on 13×19 stock."""
    stock = PaperStock.objects.get(key="13x19-60-omnilux")
    sheet = stock.sheet_size
    cutter = CutterProfile.objects.create(
        name="Mailmerge Send Cutter",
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
        name="Mailmerge Send Product",
        final_width=sheet.width,
        final_height=sheet.height,
        allow_mailmerge=True,
    )
    printer = (
        PrinterProfile.objects.create(
            name="Mailmerge Send Printer", paper_stock=stock, copies=2
        )
        if with_profile
        else None
    )
    return product, cutter, stock, printer


def _staff(client, django_user_model):
    user = django_user_model.objects.create_user(
        username="mm-staff",
        password="pw-test-123",
        is_staff=True,
        can_use_mail_merge=True,
    )
    client.force_login(user)
    return user


def _job(product, cutter, stock, file_field="gangup_file"):
    job = MailMergeJob.objects.create(
        name="Mailmerge send job",
        product=product,
        cutter_profile=cutter,
        paper_stock=stock,
        status=MailMergeJob.Status.DONE,
    )
    getattr(job, file_field).save("gangup.pdf", ContentFile(_pdf_bytes()), save=True)
    return job


def test_gangup_and_address_sends_resolve_jobspec(client, django_user_model):
    product, cutter, stock, printer = _option_setup()
    _staff(client, django_user_model)

    gangup_job = _job(product, cutter, stock, "gangup_file")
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

    addr_job = _job(product, cutter, stock, "address_pdf_file")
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


def test_mailmerge_send_uses_stock_preset_without_mapped_profile(
    client, django_user_model
):
    """Without a mapped PrinterProfile the stock's own preset drives the send."""
    product, cutter, stock, _printer = _option_setup(with_profile=False)
    _staff(client, django_user_model)
    job = _job(product, cutter, stock, "gangup_file")
    with mock.patch(
        "apps.routing.services.send_to_fiery", return_value={"fiery_job_id": "Z"}
    ) as send:
        response = client.post(
            reverse("mailmerge:send_gangup_to_fiery", kwargs={"pk": job.pk})
        )
    assert response.status_code == 302
    send.assert_called_once()
    _args, kwargs = send.call_args
    assert kwargs["job_spec"].print.source == "paper_stock"


def test_mailmerge_send_requires_product_option(client, django_user_model):
    _staff(client, django_user_model)
    job = MailMergeJob.objects.create(name="No option", status=MailMergeJob.Status.DONE)
    job.gangup_file.save("gangup.pdf", ContentFile(_pdf_bytes()), save=True)
    with mock.patch("apps.routing.services.send_to_fiery") as send:
        response = client.post(
            reverse("mailmerge:send_gangup_to_fiery", kwargs={"pk": job.pk}),
            follow=True,
        )
    assert response.status_code == 200
    assert "Could not resolve job specification" in response.content.decode()
    send.assert_not_called()
