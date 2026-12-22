"""Mail-merge cutover tests: Product + derived-option selection (Option A).

Covers the picker rows, upload/edit POST handling, gang-up generation through
the option's cutter profile, send-to-Fiery JobSpec resolution via
resolve_product_job_spec, and the legacy template fallback. All fixtures are
local; isolated test DB/media via pytest-django and conftest.
"""

import io
from decimal import Decimal
from unittest import mock

import pytest
from django.core.files.base import ContentFile
from django.urls import reverse
from pypdf import PageObject, PdfReader, PdfWriter

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import ImpositionTemplate, Product, ProductCategory, Size
from apps.mailmerge.models import MailMergeJob
from apps.mailmerge.options import (
    job_layout_source,
    mailmerge_option_rows,
    map_template_to_option,
    resolve_mailmerge_job_spec,
    resolve_option_choice,
)
from apps.mailmerge.tasks import process_mail_merge_task
from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db

SHEET_W, SHEET_H = Decimal("936"), Decimal("1368")  # 13×19 in
CUT_W, CUT_H = Decimal("288"), Decimal("432")  # 4×6 in
STOCK_KEY = "13x19-60-omnilux"


def _pdf_bytes(width=288, height=432):
    buf = io.BytesIO()
    writer = PdfWriter()
    writer.add_page(PageObject.create_blank_page(width=width, height=height))
    writer.write(buf)
    return buf.getvalue()


@pytest.fixture
def mm_setup(db):
    """A mail-merge eligible Product with one derived option on 13×19 stock."""
    category, _ = ProductCategory.objects.get_or_create(name="Postcard")
    sheet, _ = Size.objects.get_or_create(
        width=SHEET_W,
        height=SHEET_H,
        defaults={"name": "13 × 19 in", "size_type": Size.SizeType.SHEET},
    )
    cut, _ = Size.objects.get_or_create(
        width=CUT_W,
        height=CUT_H,
        defaults={"name": "4 × 6 in", "size_type": Size.SizeType.CUT},
    )
    profile = CutterProfile.objects.create(
        name="MM 4x6 6up",
        sheet_size=sheet,
        cut_size=cut,
        bleed=Decimal("0"),
        columns=3,
        rows=2,
        barcode_x=Decimal("18"),
        barcode_y=Decimal("18"),
        barcode_width=Decimal("90"),
        barcode_height=Decimal("25.2"),
    )
    product = Product.objects.create(
        name="4 × 6 in",
        final_width=CUT_W,
        final_height=CUT_H,
        category=category,
    )
    stock = PaperStock.objects.get(key=STOCK_KEY)
    template = ImpositionTemplate.objects.create(
        name="MM 4x6 Template",
        product_category=category,
        cutter_profile=profile,
        allow_mailmerge=True,
    )
    return {
        "category": category,
        "sheet": sheet,
        "cut": cut,
        "profile": profile,
        "product": product,
        "stock": stock,
        "template": template,
    }


def _staff(client, django_user_model):
    user = django_user_model.objects.create_user(
        username="mm-staff",
        password="pw-test-123",
        is_staff=True,
        can_use_mail_merge=True,
    )
    client.force_login(user)
    return user


def _csv_bytes():
    return (
        b"no,name,primary street,city-state-zip,imbno,encodedimbno\n"
        b"1,ALICE,123 MAIN ST,CITY ST 12345,IMB001,ENC001\n"
        b"2,BOB,456 OAK AVE,TOWN CA 90210,IMB002,ENC002\n"
        b"3,CAROL,789 ELM RD,METRO TX 75001,IMB003,ENC003\n"
        b"4,DAVE,321 PINE ST,SUBURB FL 33101,IMB004,ENC004\n"
        b"5,EVE,654 CEDAR AV,LAKE WI 53201,IMB005,ENC005\n"
        b"6,FRANK,987 BIRCH BL, VILLAGE OH 44101,IMB006,ENC006\n"
        b"7,GRACE,555 SPRUCE CT,HAMLET GA 30301,IMB007,ENC007\n"
    )


def _artwork_upload():
    from django.core.files.uploadedfile import SimpleUploadedFile

    return SimpleUploadedFile("card.pdf", _pdf_bytes(), content_type="application/pdf")


def _csv_upload():
    from django.core.files.uploadedfile import SimpleUploadedFile

    return SimpleUploadedFile("addr.csv", _csv_bytes(), content_type="text/csv")


class TestPickerRows:
    def test_option_rows_include_eligible_products(self, mm_setup):
        products, options = mailmerge_option_rows()
        assert [p["id"] for p in products] == [mm_setup["product"].pk]
        assert len(options) >= 1
        row = next(
            o
            for o in options
            if o["cutter_profile_id"] == mm_setup["profile"].pk
            and o["paper_stock_id"] == mm_setup["stock"].pk
        )
        assert row["value"] == f"{mm_setup['profile'].pk}:{mm_setup['stock'].pk}"
        assert row["product_id"] == mm_setup["product"].pk
        assert mm_setup["profile"].name in row["label"]

    def test_profiles_without_allow_mailmerge_are_excluded(self, mm_setup):
        mm_setup["template"].allow_mailmerge = False
        mm_setup["template"].save(update_fields=["allow_mailmerge"])
        products, options = mailmerge_option_rows()
        assert products == []
        assert options == []


class TestResolveOptionChoice:
    def test_valid_choice_resolves(self, mm_setup):
        resolved = resolve_option_choice(
            mm_setup["product"].pk, f"{mm_setup['profile'].pk}:{mm_setup['stock'].pk}"
        )
        assert resolved is not None
        product, profile, stock = resolved
        assert product.pk == mm_setup["product"].pk
        assert profile.pk == mm_setup["profile"].pk
        assert stock.pk == mm_setup["stock"].pk

    def test_mismatched_stock_is_rejected(self, mm_setup):
        other = PaperStock.objects.get(key="8.5x11-60-omnilux")
        assert (
            resolve_option_choice(
                mm_setup["product"].pk, f"{mm_setup['profile'].pk}:{other.pk}"
            )
            is None
        )

    def test_mismatched_product_is_rejected(self, mm_setup):
        other_product = Product.objects.create(
            name="Other", final_width=Decimal("100"), final_height=Decimal("100")
        )
        assert (
            resolve_option_choice(
                other_product.pk, f"{mm_setup['profile'].pk}:{mm_setup['stock'].pk}"
            )
            is None
        )

    def test_garbage_values_are_rejected(self, mm_setup):
        assert resolve_option_choice("abc", "1:2") is None
        assert resolve_option_choice(mm_setup["product"].pk, "no-colon") is None
        assert resolve_option_choice("", "") is None


class TestUploadView:
    def test_post_with_product_option_creates_job(
        self, client, django_user_model, mm_setup
    ):
        _staff(client, django_user_model)
        with mock.patch("apps.mailmerge.views.process_mail_merge_task.delay") as delay:
            response = client.post(
                reverse("mailmerge:upload"),
                {
                    "artwork_file": _artwork_upload(),
                    "csv_file": _csv_upload(),
                    "name": "Option Run",
                    "product_id": str(mm_setup["product"].pk),
                    "option": f"{mm_setup['profile'].pk}:{mm_setup['stock'].pk}",
                },
            )
        assert response.status_code == 302
        job = MailMergeJob.objects.get(name="Option Run")
        assert job.product_id == mm_setup["product"].pk
        assert job.cutter_profile_id == mm_setup["profile"].pk
        assert job.paper_stock_id == mm_setup["stock"].pk
        assert job.impose_template_id is None
        delay.assert_called_once_with(str(job.pk))

    def test_post_with_invalid_option_returns_400(
        self, client, django_user_model, mm_setup
    ):
        _staff(client, django_user_model)
        response = client.post(
            reverse("mailmerge:upload"),
            {
                "artwork_file": _artwork_upload(),
                "csv_file": _csv_upload(),
                "product_id": str(mm_setup["product"].pk),
                "option": "999999:999999",
            },
        )
        assert response.status_code == 400
        assert MailMergeJob.objects.count() == 0

    def test_post_with_product_only_returns_400(
        self, client, django_user_model, mm_setup
    ):
        _staff(client, django_user_model)
        response = client.post(
            reverse("mailmerge:upload"),
            {
                "artwork_file": _artwork_upload(),
                "csv_file": _csv_upload(),
                "product_id": str(mm_setup["product"].pk),
                "option": "",
            },
        )
        assert response.status_code == 400
        assert MailMergeJob.objects.count() == 0

    def test_legacy_template_post_maps_to_option(
        self, client, django_user_model, mm_setup
    ):
        # The legacy template's profile + stock fully resolve to a product
        # option, so the job is stored on the Option A path.
        mm_setup["template"].paper_stock = mm_setup["stock"]
        mm_setup["template"].save(update_fields=["paper_stock"])
        _staff(client, django_user_model)
        with mock.patch("apps.mailmerge.views.process_mail_merge_task.delay"):
            response = client.post(
                reverse("mailmerge:upload"),
                {
                    "artwork_file": _artwork_upload(),
                    "csv_file": _csv_upload(),
                    "name": "Legacy Mapped",
                    "impose_template_id": str(mm_setup["template"].pk),
                },
            )
        assert response.status_code == 302
        job = MailMergeJob.objects.get(name="Legacy Mapped")
        assert job.product_id == mm_setup["product"].pk
        assert job.cutter_profile_id == mm_setup["profile"].pk
        assert job.impose_template_id is None

    def test_legacy_template_post_keeps_template_when_unmapped(
        self, client, django_user_model, mm_setup
    ):
        # No Product matches → the legacy template stays as the fallback.
        mm_setup["product"].delete()
        _staff(client, django_user_model)
        with mock.patch("apps.mailmerge.views.process_mail_merge_task.delay"):
            response = client.post(
                reverse("mailmerge:upload"),
                {
                    "artwork_file": _artwork_upload(),
                    "csv_file": _csv_upload(),
                    "name": "Legacy Kept",
                    "impose_template_id": str(mm_setup["template"].pk),
                },
            )
        assert response.status_code == 302
        job = MailMergeJob.objects.get(name="Legacy Kept")
        assert job.impose_template_id == mm_setup["template"].pk
        assert job.product_id is None

    def test_upload_page_renders_product_picker(
        self, client, django_user_model, mm_setup
    ):
        _staff(client, django_user_model)
        body = client.get(reverse("mailmerge:upload")).content.decode()
        assert f'value="{mm_setup["product"].pk}"' in body
        assert f"{mm_setup['profile'].pk}:{mm_setup['stock'].pk}" in body


class TestEditView:
    def test_edit_sets_product_option(self, client, django_user_model, mm_setup):
        _staff(client, django_user_model)
        job = MailMergeJob.objects.create(name="Edit Me")
        with mock.patch("apps.mailmerge.views.process_mail_merge_task.delay"):
            response = client.post(
                reverse("mailmerge:edit", kwargs={"pk": job.pk}),
                {
                    "name": "Edit Me",
                    "product_id": str(mm_setup["product"].pk),
                    "option": f"{mm_setup['profile'].pk}:{mm_setup['stock'].pk}",
                },
            )
        assert response.status_code == 302
        job.refresh_from_db()
        assert job.product_id == mm_setup["product"].pk
        assert job.cutter_profile_id == mm_setup["profile"].pk
        assert job.paper_stock_id == mm_setup["stock"].pk

    def test_edit_clears_product_option(self, client, django_user_model, mm_setup):
        _staff(client, django_user_model)
        job = MailMergeJob.objects.create(
            name="Clear Me",
            product=mm_setup["product"],
            cutter_profile=mm_setup["profile"],
            paper_stock=mm_setup["stock"],
        )
        with mock.patch("apps.mailmerge.views.process_mail_merge_task.delay"):
            response = client.post(
                reverse("mailmerge:edit", kwargs={"pk": job.pk}),
                {"name": "Clear Me", "product_id": "", "option": ""},
            )
        assert response.status_code == 302
        job.refresh_from_db()
        assert job.product_id is None
        assert job.cutter_profile_id is None
        assert job.paper_stock_id is None


class TestGangupThroughOption:
    def test_process_task_uses_option_cutter_profile_grid(self, mm_setup):
        job = MailMergeJob.objects.create(
            name="Option gangup",
            artwork_page_count=1,
            card_width=CUT_W,
            card_height=CUT_H,
            product=mm_setup["product"],
            cutter_profile=mm_setup["profile"],
            paper_stock=mm_setup["stock"],
        )
        job.artwork_file.save("art.pdf", ContentFile(_pdf_bytes()), save=False)
        job.csv_file.save("addr.csv", ContentFile(_csv_bytes()), save=False)
        job.save()

        process_mail_merge_task(str(job.pk))
        job.refresh_from_db()
        assert job.status == MailMergeJob.Status.DONE, job.error_message
        assert job.gangup_cols == 3
        assert job.gangup_rows == 2

        gangup = PdfReader(job.gangup_file.path).pages[0].mediabox
        assert float(gangup.width) == pytest.approx(936.0)
        assert float(gangup.height) == pytest.approx(1368.0)
        addresses = PdfReader(job.address_pdf_file.path).pages[0].mediabox
        assert float(addresses.width) == pytest.approx(936.0)
        assert float(addresses.height) == pytest.approx(1368.0)

    def test_layout_source_prefers_option_over_template(self, mm_setup):
        job = MailMergeJob.objects.create(
            name="Both",
            product=mm_setup["product"],
            cutter_profile=mm_setup["profile"],
            paper_stock=mm_setup["stock"],
            impose_template=mm_setup["template"],
        )
        source = job_layout_source(job)
        assert source is not None
        assert source.cutter_profile.pk == mm_setup["profile"].pk

    def test_layout_source_falls_back_to_template(self, mm_setup):
        job = MailMergeJob.objects.create(
            name="Legacy", impose_template=mm_setup["template"]
        )
        assert job_layout_source(job) is mm_setup["template"]

    def test_layout_source_none_without_selection(self):
        job = MailMergeJob.objects.create(name="Bare")
        assert job_layout_source(job) is None


class TestSendJobspec:
    def _job_with_file(self, mm_setup, file_field, **kwargs):
        job = MailMergeJob.objects.create(
            name="Send job",
            status=MailMergeJob.Status.DONE,
            product=mm_setup["product"],
            cutter_profile=mm_setup["profile"],
            paper_stock=mm_setup["stock"],
            **kwargs,
        )
        getattr(job, file_field).save("out.pdf", ContentFile(_pdf_bytes()), save=True)
        return job

    def test_option_send_resolves_product_job_spec(
        self, client, django_user_model, mm_setup
    ):
        printer = PrinterProfile.objects.create(
            name="MM Option Printer", paper_stock=mm_setup["stock"], copies=2
        )
        _staff(client, django_user_model)
        job = self._job_with_file(mm_setup, "gangup_file")
        with mock.patch(
            "apps.routing.services.send_to_fiery", return_value={"fiery_job_id": "X"}
        ) as send:
            response = client.post(
                reverse("mailmerge:send_gangup_to_fiery", kwargs={"pk": job.pk})
            )
        assert response.status_code == 302
        send.assert_called_once()
        _args, kwargs = send.call_args
        spec = kwargs["job_spec"]
        assert spec.print.source == "printer_profile"
        assert spec.print.printer_profile_id == printer.pk
        assert spec.media.paper_stock_key == STOCK_KEY
        assert kwargs["extra_attributes"] == {"EFCreateMaster": "formC1"}

    def test_option_send_without_mapped_printer_profile_is_blocked(
        self, client, django_user_model, mm_setup
    ):
        _staff(client, django_user_model)
        job = self._job_with_file(mm_setup, "gangup_file")
        with mock.patch("apps.routing.services.send_to_fiery") as send:
            response = client.post(
                reverse("mailmerge:send_gangup_to_fiery", kwargs={"pk": job.pk}),
                follow=True,
            )
        assert response.status_code == 200
        assert "No PrinterProfile is mapped to this paper stock" in (
            response.content.decode()
        )
        send.assert_not_called()

    def test_address_send_uses_option_path(self, client, django_user_model, mm_setup):
        PrinterProfile.objects.create(
            name="MM Addr Printer", paper_stock=mm_setup["stock"]
        )
        _staff(client, django_user_model)
        job = self._job_with_file(mm_setup, "address_pdf_file")
        with mock.patch(
            "apps.routing.services.send_to_fiery", return_value={"fiery_job_id": "Y"}
        ) as send:
            response = client.post(
                reverse("mailmerge:send_addresses_to_fiery", kwargs={"pk": job.pk})
            )
        assert response.status_code == 302
        send.assert_called_once()
        _args, kwargs = send.call_args
        assert kwargs["job_spec"].media.paper_stock_key == STOCK_KEY
        assert kwargs["extra_attributes"] == {"EFUseMaster": "formC1"}

    def test_resolve_mailmerge_job_spec_prefers_option(self, mm_setup):
        PrinterProfile.objects.create(
            name="MM Spec Printer", paper_stock=mm_setup["stock"]
        )
        job = MailMergeJob.objects.create(
            name="Spec",
            product=mm_setup["product"],
            cutter_profile=mm_setup["profile"],
            paper_stock=mm_setup["stock"],
            impose_template=mm_setup["template"],
        )
        spec = resolve_mailmerge_job_spec(job)
        assert spec.media.paper_stock_key == STOCK_KEY
        assert spec.template_id is None  # option path, not the template

    def test_resolve_mailmerge_job_spec_legacy_template(self, mm_setup):
        job = MailMergeJob.objects.create(
            name="Legacy spec", impose_template=mm_setup["template"]
        )
        spec = resolve_mailmerge_job_spec(job)
        assert spec.template_id == mm_setup["template"].pk

    def test_resolve_mailmerge_job_spec_requires_a_selection(self):
        job = MailMergeJob.objects.create(name="No selection")
        with pytest.raises(Exception, match="Assign a product option"):
            resolve_mailmerge_job_spec(job)


class TestModelProperties:
    def test_printer_display_name_from_mapped_profile(self, mm_setup):
        PrinterProfile.objects.create(
            name="MM Display Printer", paper_stock=mm_setup["stock"]
        )
        job = MailMergeJob.objects.create(
            name="Display",
            product=mm_setup["product"],
            cutter_profile=mm_setup["profile"],
            paper_stock=mm_setup["stock"],
        )
        assert job.printer_display_name == "MM Display Printer"
        assert job.has_printer_target

    def test_printer_display_name_empty_without_mapped_profile(self, mm_setup):
        job = MailMergeJob.objects.create(
            name="No printer",
            product=mm_setup["product"],
            cutter_profile=mm_setup["profile"],
            paper_stock=mm_setup["stock"],
        )
        assert job.printer_display_name == ""
        assert not job.has_printer_target

    def test_legacy_template_printer_display_unchanged(self, mm_setup):
        printer = PrinterProfile.objects.create(name="Legacy Printer")
        mm_setup["template"].printer_profile = printer
        mm_setup["template"].save(update_fields=["printer_profile"])
        job = MailMergeJob.objects.create(
            name="Legacy display", impose_template=mm_setup["template"]
        )
        assert job.printer_display_name == "Legacy Printer"
        assert job.has_printer_target

    def test_option_label(self, mm_setup):
        job = MailMergeJob.objects.create(
            name="Label",
            product=mm_setup["product"],
            cutter_profile=mm_setup["profile"],
            paper_stock=mm_setup["stock"],
        )
        label = job.option_label
        assert "4 × 6 in" in label
        assert mm_setup["profile"].name in label
        assert mm_setup["stock"].name in label

    def test_map_template_to_option(self, mm_setup):
        mm_setup["template"].paper_stock = mm_setup["stock"]
        mm_setup["template"].save(update_fields=["paper_stock"])
        mapped = map_template_to_option(mm_setup["template"])
        assert mapped is not None
        product, profile, stock = mapped
        assert product.pk == mm_setup["product"].pk
        assert profile.pk == mm_setup["profile"].pk
        assert stock.pk == mm_setup["stock"].pk

    def test_detail_page_shows_option_label(self, client, django_user_model, mm_setup):
        _staff(client, django_user_model)
        job = MailMergeJob.objects.create(
            name="Detail",
            product=mm_setup["product"],
            cutter_profile=mm_setup["profile"],
            paper_stock=mm_setup["stock"],
        )
        body = client.get(
            reverse("mailmerge:detail", kwargs={"pk": job.pk})
        ).content.decode()
        assert "Product option" in body
        assert mm_setup["profile"].name in body
