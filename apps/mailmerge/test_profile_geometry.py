import io
from decimal import Decimal

import pytest
from django.core.files.base import ContentFile
from pypdf import PageObject, PdfReader, PdfWriter

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import Product, Size
from apps.mailmerge.models import MailMergeJob
from apps.mailmerge.tasks import process_mail_merge_task

pytestmark = pytest.mark.django_db


def _pdf(width, height):
    buf = io.BytesIO()
    writer = PdfWriter()
    writer.add_page(PageObject.create_blank_page(width=width, height=height))
    writer.write(buf)
    return buf.getvalue()


def test_mail_merge_uses_cutter_profile_sheet_grid_and_margins():
    sheet, _ = Size.objects.get_or_create(
        width=Decimal("792"), height=Decimal("1224"), defaults={"name": "11x17"}
    )
    cut, _ = Size.objects.get_or_create(
        width=Decimal("396"), height=Decimal("612"), defaults={"name": "5.5x8.5"}
    )
    profile = CutterProfile.objects.create(
        name="Mailmerge Profile",
        sheet_size=sheet,
        cut_size=cut,
        sheet_width=Decimal("792"),
        sheet_height=Decimal("1224"),
        cut_width=Decimal("396"),
        cut_height=Decimal("612"),
        bleed=Decimal("0"),
        columns=2,
        rows=2,
        barcode_x=Decimal("18"),
        barcode_y=Decimal("18"),
        barcode_width=Decimal("90"),
        barcode_height=Decimal("25.2"),
    )
    product = Product.objects.create(
        name="5.5 × 8.5 in",
        final_width=Decimal("396"),
        final_height=Decimal("612"),
        allow_mailmerge=True,
    )
    stock = PaperStock.objects.get(key="11x17-60-omnilux")
    csv_bytes = (
        b"no,name,primary street,city-state-zip,imbno\n"
        b"1,ALICE,123 MAIN ST,CITY ST 12345,IMB001\n"
        b"2,BOB,456 OAK AVE,TOWN CA 90210,IMB002\n"
        b"3,CAROL,789 ELM RD,METRO TX 75001,IMB003\n"
        b"4,DAVE,321 PINE ST,SUBURB FL 33101,IMB004\n"
        b"5,EVE,654 CEDAR AV,LAKE WI 53201,IMB005\n"
    )
    job = MailMergeJob.objects.create(
        name="Profile mailmerge",
        artwork_page_count=1,
        card_width=Decimal("396"),
        card_height=Decimal("612"),
        product=product,
        cutter_profile=profile,
        paper_stock=stock,
    )
    job.artwork_file.save("art.pdf", ContentFile(_pdf(396, 612)), save=False)
    job.csv_file.save("addr.csv", ContentFile(csv_bytes), save=False)
    job.save()

    process_mail_merge_task(str(job.pk))
    job.refresh_from_db()
    assert job.status == MailMergeJob.Status.DONE, job.error_message
    assert job.gangup_cols == 2
    assert job.gangup_rows == 2

    gangup = PdfReader(job.gangup_file.path).pages[0].mediabox
    assert float(gangup.width) == pytest.approx(792.0)
    assert float(gangup.height) == pytest.approx(1224.0)
    addresses = PdfReader(job.address_pdf_file.path).pages[0].mediabox
    assert float(addresses.width) == pytest.approx(792.0)
    assert float(addresses.height) == pytest.approx(1224.0)
