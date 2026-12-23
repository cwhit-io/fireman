"""Focused tests for selector per-1,000 pricing, default-paper lock,
featured products, Fiery job-list read-back & cost, and tray paper warnings.
"""

import io
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.estimates.pricing import BW_CLICK, COLOR_CLICK, money
from apps.impose.models import Product, ProductCategory
from apps.impose.options import product_cost_per_thousand
from apps.jobs.models import PrintJob
from apps.routing.fiery_api import FieryApiError
from apps.routing.fiery_readback import (
    attach_fiery_readback,
    check_job_paper_in_trays,
    parse_fiery_trays,
)
from apps.tracking.models import PrintLog

from .tests import _make_minimal_pdf, _make_product_with_option

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("legacy_active_stocks")]


@pytest.fixture(autouse=True)
def clear_cache(monkeypatch):
    cache.clear()
    monkeypatch.setattr("apps.routing.toner.get_sidebar_toners", lambda: [])
    yield
    cache.clear()


def _pdf(name="sample.pdf"):
    return SimpleUploadedFile(name, _make_minimal_pdf(), content_type="application/pdf")


# ---------------------------------------------------------------------------
# 1. Selector costs per 1,000 (1-sided & 2-sided full color)
# ---------------------------------------------------------------------------


class TestSelectorPricingPerThousand:
    def test_4x6_postcard_8up_matches_estimates_formula(self):
        stock = PaperStock.objects.get(key="13x19-100-blazer-cover")
        stock.price_per_m = Decimal("169.12")
        stock.save(update_fields=["price_per_m"])
        product, profile, _ = _make_product_with_option(
            "4 × 6 in Postcard",
            final_w=288,
            final_h=432,
            columns=2,
            rows=4,
            stock_key="13x19-100-blazer-cover",
        )
        product.default_cutter_profile = profile
        product.default_paper_stock = stock
        product.save(update_fields=["default_cutter_profile", "default_paper_stock"])

        pricing = product_cost_per_thousand(product)
        assert pricing.n_up == 8
        assert pricing.sheets_per_thousand == 125
        assert pricing.paper_unknown is False
        assert pricing.paper_cost == Decimal("21.14")
        assert pricing.one_sided_color_cost == Decimal("21.14") + money(
            Decimal(125) * COLOR_CLICK
        )
        assert pricing.two_sided_color_cost == Decimal("21.14") + money(
            Decimal(250) * COLOR_CLICK
        )
        assert pricing.one_sided_display == "$26.57"
        assert pricing.two_sided_display == "$32.00"

    def test_no_cutter_profile_program_insert_and_standard_letter(self):
        stock_11x17 = PaperStock.objects.get(key="11x17-60-omnilux")
        stock_11x17.price_per_m = Decimal("35.93")
        stock_11x17.save(update_fields=["price_per_m"])
        program_insert = Product.objects.create(
            name="5.5 × 8.5 in Program Insert",
            final_width=Decimal("396.000"),
            final_height=Decimal("612.000"),
            default_cutter_profile=None,
            default_paper_stock=stock_11x17,
        )
        pi_pricing = product_cost_per_thousand(program_insert)
        assert pi_pricing.n_up == 4
        assert pi_pricing.sheets_per_thousand == 250
        assert pi_pricing.paper_unknown is False
        assert pi_pricing.one_sided_display == "$19.84"
        assert pi_pricing.two_sided_display == "$30.69"

        stock_letter = PaperStock.objects.get(key="8.5x11-60-omnilux")
        stock_letter.price_per_m = Decimal("17.98")
        stock_letter.save(update_fields=["price_per_m"])
        standard = Product.objects.create(
            name="8.5 × 11 in Standard",
            final_width=Decimal("612.000"),
            final_height=Decimal("792.000"),
            default_cutter_profile=None,
            default_paper_stock=stock_letter,
        )
        std_pricing = product_cost_per_thousand(standard)
        assert std_pricing.n_up == 1
        assert std_pricing.sheets_per_thousand == 1000
        assert std_pricing.one_sided_display == "$61.40"
        assert std_pricing.two_sided_display == "$104.82"

    def test_missing_paper_price_falls_back_to_clicks_only(self, client, user):
        stock = PaperStock.objects.get(key="13x19-100-blazer-cover")
        stock.price_per_m = None
        stock.save(update_fields=["price_per_m"])
        product, profile, _ = _make_product_with_option(
            "Unpriced Card",
            final_w=288,
            final_h=432,
            columns=2,
            rows=4,
            stock_key="13x19-100-blazer-cover",
        )
        product.default_cutter_profile = profile
        product.default_paper_stock = stock
        product.save(update_fields=["default_cutter_profile", "default_paper_stock"])

        pricing = product_cost_per_thousand(product)
        assert pricing.paper_unknown is True
        assert pricing.paper_cost is None
        assert pricing.one_sided_display == "$5.43"
        assert pricing.two_sided_display == "$10.86"

        client.force_login(user)
        body = client.get(reverse("jobs:upload")).content.decode()
        assert "1-sided full color:" in body
        assert "2-sided full color:" in body
        assert "$5.43 / 1,000" in body
        assert "$10.86 / 1,000" in body
        assert "Clicks only" in body


# ---------------------------------------------------------------------------
# 2. Removal of paper stock selection
# ---------------------------------------------------------------------------


class TestPaperSelectionRemoved:
    def test_upload_enforces_default_paper_even_if_other_stock_posted(
        self, client, user, monkeypatch
    ):
        monkeypatch.setattr(
            "apps.jobs.views.process_job_task.delay", lambda *a, **kw: None
        )
        default_stock = PaperStock.objects.get(key="13x19-100-blazer-cover")
        other_stock = PaperStock.objects.get(key="13x19-130-finch-cover")
        product, profile, _ = _make_product_with_option(
            "Locked Stock Card",
            final_w=432,
            final_h=288,
            columns=2,
            rows=4,
            stock_key="13x19-100-blazer-cover",
        )
        product.default_cutter_profile = profile
        product.default_paper_stock = default_stock
        product.save(update_fields=["default_cutter_profile", "default_paper_stock"])

        client.force_login(user)
        upload_html = client.get(reverse("jobs:upload")).content.decode()
        assert "paper-stock-grid" not in upload_html
        assert other_stock.name not in upload_html

        # Even if a client posts a different stock ID in `option`, default stock wins.
        response = client.post(
            reverse("jobs:upload"),
            {
                "file": _pdf(),
                "product_id": str(product.pk),
                "option": f"{profile.pk}:{other_stock.pk}",
            },
        )
        assert response.status_code == 302
        job = PrintJob.objects.get()
        assert job.paper_stock_id == default_stock.pk
        assert job.job_spec["media"]["paper_stock_id"] == default_stock.pk

    def test_apply_option_uses_default_paper_without_option_field(
        self, client, user, monkeypatch
    ):
        monkeypatch.setattr(
            "apps.jobs.views.process_job_task.delay", lambda *a, **kw: None
        )
        default_stock = PaperStock.objects.get(key="13x19-100-blazer-cover")
        product, profile, _ = _make_product_with_option(
            "Reapply Default Product",
            final_w=432,
            final_h=288,
            columns=2,
            rows=4,
            stock_key="13x19-100-blazer-cover",
        )
        product.default_cutter_profile = profile
        product.default_paper_stock = default_stock
        product.save(update_fields=["default_cutter_profile", "default_paper_stock"])

        job = PrintJob.objects.create(
            name="change.pdf", owner=user, status=PrintJob.Status.PENDING
        )
        client.force_login(user)
        response = client.post(
            reverse("jobs:apply_option", kwargs={"pk": job.pk}),
            {"product_id": str(product.pk)},
        )
        assert response.status_code == 302
        job.refresh_from_db()
        assert job.product_id == product.pk
        assert job.cutter_profile_id == profile.pk
        assert job.paper_stock_id == default_stock.pk

    def test_no_cutter_other_products_hide_layout_and_impose_cleanly(
        self, client, user
    ):
        """Program Insert & Standard 8.5x11 need no cutter template: no layout
        section on upload/detail, and full upload -> impose -> detail works."""
        from io import BytesIO

        from pypdf import PdfReader

        from apps.cutter.models import CutterProfile
        from apps.jobs.tasks import process_job_task

        other_cat = ProductCategory.objects.create(name="Other")
        # Create competing 13x19 cutter profiles for 5.5x8.5 and 8.5x11 (just like dev-1).
        CutterProfile.objects.create(
            name="GC_A2_4up",
            duplo_code="087",
            sheet_width=Decimal("936"),
            sheet_height=Decimal("1368"),
            cut_width=Decimal("396"),
            cut_height=Decimal("612"),
            columns=2,
            rows=2,
        )
        CutterProfile.objects.create(
            name="PC_5.5x8.5_4up",
            duplo_code="101",
            sheet_width=Decimal("936"),
            sheet_height=Decimal("1368"),
            cut_width=Decimal("396"),
            cut_height=Decimal("612"),
            columns=2,
            rows=2,
        )
        CutterProfile.objects.create(
            name="FL_8.5x11_2up",
            duplo_code="073",
            sheet_width=Decimal("936"),
            sheet_height=Decimal("1368"),
            cut_width=Decimal("792"),
            cut_height=Decimal("612"),
            columns=1,
            rows=2,
        )
        CutterProfile.objects.create(
            name="FL_8.5x11_Half_1up",
            duplo_code="074",
            sheet_width=Decimal("936"),
            sheet_height=Decimal("1368"),
            cut_width=Decimal("612"),
            cut_height=Decimal("792"),
            columns=1,
            rows=1,
        )

        stock_11x17 = PaperStock.objects.get(key="11x17-60-omnilux")
        stock_letter = PaperStock.objects.get(key="8.5x11-60-omnilux")
        program_insert = Product.objects.create(
            name="5.5 × 8.5 in Program Insert",
            category=other_cat,
            final_width=Decimal("396.000"),
            final_height=Decimal("612.000"),
            default_cutter_profile=None,
            default_paper_stock=stock_11x17,
        )
        standard_letter = Product.objects.create(
            name="8.5 × 11 in Standard",
            category=other_cat,
            final_width=Decimal("612.000"),
            final_height=Decimal("792.000"),
            default_cutter_profile=None,
            default_paper_stock=stock_letter,
        )

        client.force_login(user)
        upload_html = client.get(reverse("jobs:upload")).content.decode()
        assert "5.5 × 8.5 in Program Insert" in upload_html
        assert "8.5 × 11 in Standard" in upload_html
        # Neither no-cutter product renders a Layout picker section.
        assert f'data-layouts-for="{program_insert.pk}"' not in upload_html
        assert f'data-layouts-for="{standard_letter.pk}"' not in upload_html

        # Submit Program Insert with product_id only (no option/cutter).
        resp = client.post(
            reverse("jobs:upload"),
            {"file": _pdf("insert.pdf"), "product_id": str(program_insert.pk)},
        )
        assert resp.status_code == 302
        job = PrintJob.objects.get(name="insert.pdf")
        assert job.cutter_profile_id is None
        assert job.paper_stock_id == stock_11x17.pk
        assert job.has_imposition_source is True
        assert job.has_cutter is False

        # Full processing pipeline imposes 4-up onto 11x17 with no barcode.
        process_job_task(str(job.pk))
        job.refresh_from_db()
        assert job.status == PrintJob.Status.IMPOSED
        assert job.imposed_file
        with job.imposed_file.open("rb") as fh:
            page = PdfReader(BytesIO(fh.read())).pages[0]
        assert float(page.mediabox.width) == pytest.approx(792.0)
        assert float(page.mediabox.height) == pytest.approx(1224.0)
        assert b"Code 39" not in page.get_contents().get_data()

        # Job detail renders cleanly with 4-up grid, no cutter, and no layout
        # option entries for the no-cutter products.
        detail_resp = client.get(reverse("jobs:detail", kwargs={"pk": job.pk}))
        assert detail_resp.status_code == 200
        assert detail_resp.context["per_sheet"] == 4
        detail_html = detail_resp.content.decode()
        assert "11 × 17 in" in detail_html
        assert "No cutter assigned." in detail_html
        assert f'data-product="{program_insert.pk}"' not in detail_html
        assert f'data-product="{standard_letter.pk}"' not in detail_html

        # Switching job to Standard 8.5x11 via apply_option works without option field.
        apply_resp = client.post(
            reverse("jobs:apply_option", kwargs={"pk": job.pk}),
            {"product_id": str(standard_letter.pk)},
        )
        assert apply_resp.status_code == 302
        job.refresh_from_db()
        assert job.product_id == standard_letter.pk
        assert job.cutter_profile_id is None
        assert job.paper_stock_id == stock_letter.pk
        assert job.job_spec["geometry"]["sheet_width"] == 612.0
        assert job.job_spec["geometry"]["sheet_height"] == 792.0
        assert job.job_spec["geometry"]["columns"] == 1
        assert job.job_spec["geometry"]["rows"] == 1


# ---------------------------------------------------------------------------
# 3. Featured products
# ---------------------------------------------------------------------------


class TestFeaturedProducts:
    def test_featured_products_sort_first_and_render_badge_and_filter(
        self, client, user
    ):
        cat = ProductCategory.objects.create(name="Postcard")
        small, small_cp, small_stock = _make_product_with_option(
            "2 × 3.5 in Card",
            final_w=144,
            final_h=252,
            category=cat,
            columns=3,
            rows=8,
        )
        small.default_cutter_profile = small_cp
        small.default_paper_stock = small_stock
        small.save()

        featured, feat_cp, feat_stock = _make_product_with_option(
            "4 × 6 in Postcard",
            final_w=288,
            final_h=432,
            category=cat,
            columns=2,
            rows=4,
        )
        featured.default_cutter_profile = feat_cp
        featured.default_paper_stock = feat_stock
        featured.is_featured = True
        featured.save()

        client.force_login(user)
        body = client.get(reverse("jobs:upload")).content.decode()
        assert 'value="featured"' in body
        assert 'name="category_id" value=""' not in body
        assert ">All<" not in body
        assert "categoryId: 'featured'" in body
        # Featured is the first category tab (before Postcard).
        assert body.index(">Featured<") < body.index(">Postcard<")
        assert "★ Featured" in body
        assert "size-row-featured" in body
        # Spec line (size · n-up · paper stock) is on the card tooltip, not visible card body,
        # and the selector renders as a 3-4 column desktop card grid.
        assert f'title="4 × 6 in · 8-up · {feat_stock.name}"' in body
        assert "repeat(3, minmax(0, 1fr))" in body
        assert "repeat(4, minmax(0, 1fr))" in body
        # Featured product appears BEFORE the smaller non-featured product.
        assert body.index("4 × 6 in Postcard") < body.index("2 × 3.5 in Card")

        # Public templates page also shows the featured badge.
        tpl_body = client.get(reverse("impose:print_templates")).content.decode()
        assert "★ Featured" in tpl_body

    def test_zero_featured_products_renders_featured_default_cleanly(
        self, client, user
    ):
        cat = ProductCategory.objects.create(name="Flyer")
        product, cp, stock = _make_product_with_option(
            "Standard Flyer", final_w=612, final_h=792, category=cat
        )
        product.default_cutter_profile = cp
        product.default_paper_stock = stock
        product.is_featured = False
        product.save()

        client.force_login(user)
        response = client.get(reverse("jobs:upload"))
        assert response.status_code == 200
        body = response.content.decode()
        assert 'name="category_id" value="featured"' in body
        assert 'name="category_id" value=""' not in body
        assert "categoryId: 'featured'" in body
        assert "No featured products yet." in body
        assert ">Flyer<" in body

    def test_admin_can_toggle_and_bulk_feature_products(
        self, client, django_user_model
    ):
        staff = django_user_model.objects.create_superuser(
            "feat-admin", "feat@example.com", "pw-test-123"
        )
        client.force_login(staff)
        product, _, _ = _make_product_with_option(
            "Admin Feature Card", final_w=288, final_h=432
        )
        assert product.is_featured is False

        changelist = reverse("admin:impose_product_changelist")
        resp = client.post(
            changelist,
            {"action": "feature_selected", "_selected_action": [str(product.pk)]},
        )
        assert resp.status_code == 302
        product.refresh_from_db()
        assert product.is_featured is True

        resp = client.post(
            changelist,
            {"action": "unfeature_selected", "_selected_action": [str(product.pk)]},
        )
        assert resp.status_code == 302
        product.refresh_from_db()
        assert product.is_featured is False


# ---------------------------------------------------------------------------
# 4. Fiery job-list read-back (printed timestamp + cost)
# ---------------------------------------------------------------------------


class TestFieryJobListReadback:
    def test_job_list_displays_fiery_printed_time_and_accurate_cost(
        self, client, user, settings, monkeypatch
    ):
        settings.FIERY_IP = "127.0.0.1"
        settings.FIERY_API_PASS = "test-pass"

        cover = PaperStock.objects.get(key="13x19-100-blazer-cover")
        cover.price_per_m = Decimal("169.12")
        cover.save(update_fields=["price_per_m"])

        bw_stock = PaperStock.objects.get(key="11x17-60-omnilux")
        bw_stock.price_per_m = Decimal("35.93")
        bw_stock.save(update_fields=["price_per_m"])

        # 125 sheets, 2-sided full color (250 color clicks) -> $32.00 exact!
        PrintJob.objects.create(
            name="easter_postcards.pdf",
            owner=user,
            status=PrintJob.Status.SENT,
            fiery_job_id="A00244361.TEST.100",
            paper_stock=cover,
            is_double_sided=True,
        )
        # 125 sheets, 2-sided B&W (250 B&W clicks) matched by CUPS printer_job_name
        PrintJob.objects.create(
            name="program_insert.pdf",
            owner=user,
            status=PrintJob.Status.SENT,
            printer_job_name="Program Inserts_dec20",
            paper_stock=bw_stock,
            is_double_sided=True,
        )

        fiery_rows = [
            {
                "id": "A00244361.TEST.100",
                "title": "easter_postcards.pdf",
                "status": "done printing",
                "state": "completed",
                "pqm queue": "printed",
                "timestamp done printing": "1797440139:810337",
                "copies printed": "125",
                "total color pages printed": "250",
                "total bw pages printed": "0",
                "total pages printed": "250",
                "total sheets printed": "125",
                "EFDuplex": "TopTop",
            },
            {
                "id": "A00244361.TEST.200",
                "title": "Program Inserts_dec20",
                "status": "done printing",
                "state": "completed",
                "pqm queue": "printed",
                "timestamp done printing": "1797440200:000000",
                "copies printed": "125",
                "total color pages printed": "0",
                "total bw pages printed": "250",
                "total pages printed": "250",
                "total sheets printed": "125",
                "EFDuplex": "TopTop",
            },
        ]
        monkeypatch.setattr(
            "apps.routing.fiery_readback._fetch_fiery_jobs_raw",
            lambda timeout=3.0: fiery_rows,
        )

        client.force_login(user)
        response = client.get(reverse("jobs:list"))
        assert response.status_code == 200
        body = response.content.decode()

        # Exact cost match with per-1,000 formula ($21.14 paper + $10.86 clicks = $32.00)
        assert "$32.00" in body
        expected_bw = money(Decimal(125) * bw_stock.price_per_sheet) + money(
            Decimal(250) * BW_CLICK
        )
        assert f"${expected_bw}" in body
        assert "125 shts · 2-sided" in body
        # Created and Printed date columns are removed; Cost & Status (Printed badge) remain.
        assert ">Created</th>" not in body
        assert ">Printed</th>" not in body
        assert ">Cost</th>" in body
        assert ">Status</th>" in body
        assert "badge-success" in body and ">Printed</span>" in body

    def test_job_list_resilient_when_fiery_unreachable_and_falls_back_to_print_log(
        self, client, user, settings, monkeypatch
    ):
        settings.FIERY_IP = "127.0.0.1"
        settings.FIERY_API_PASS = "test-pass"

        cover = PaperStock.objects.get(key="13x19-100-blazer-cover")
        cover.price_per_m = Decimal("169.12")
        cover.save(update_fields=["price_per_m"])

        job = PrintJob.objects.create(
            name="logged_job.pdf",
            owner=user,
            status=PrintJob.Status.SENT,
            fiery_job_id="A00244361.OFFLINE.1",
            paper_stock=cover,
            is_double_sided=False,
        )
        PrintLog.objects.create(
            fiery_job_id="A00244361.OFFLINE.1",
            username="Ember",
            job_name="logged_job.pdf",
            printed_at=datetime(2026, 12, 20, 15, 30, tzinfo=UTC),
            color_pages=1,
            bw_pages=0,
            copies=10,
            duplex=False,
            paper_stock=cover,
        )

        def boom(timeout=3.0):
            raise FieryApiError("Fiery timed out")

        monkeypatch.setattr("apps.routing.fiery_readback._fetch_fiery_jobs_raw", boom)

        client.force_login(user)
        response = client.get(reverse("jobs:list"))
        assert response.status_code == 200
        body = response.content.decode()
        assert "Fiery offline" in body
        # Fallback PrintLog cost: 10 sheets * 0.16912 ($1.69) + 10 * 0.04342 ($0.43) = $2.12
        assert "$2.12" in body
        assert "10 shts · 1-sided" in body

        # Confirm direct attach_fiery_readback returns False without raising
        available = attach_fiery_readback([job])
        assert available is False
        assert job.fiery_readback.source == "print_log"
        assert job.fiery_readback.total_cost == Decimal("2.12")


# ---------------------------------------------------------------------------
# 5. Tray paper availability warning
# ---------------------------------------------------------------------------


LIVE_CONSUMABLES_SAMPLE = {
    "kind": "FieryCutSheetConsumables",
    "item": {
        "colorants": [{"name": "Cyan", "level": 12}],
        "trays": [
            {
                "name": "Tray2",
                "trayid": 2,
                "i18n": "Tray 2",
                "dimensions": [612.0, 792.0],
                "lef": True,
                "level": 100,
                "attributes": {
                    "EFMediaColor": "White",
                    "EFMediaType": "Plain",
                    "EFMediaWeight": "81_91",
                    "PageSize": "Letter",
                },
                "pcmid": 55386,
            },
            {
                "name": "Tray4",
                "trayid": 6,
                "i18n": "Tray 4 (3 tray PFU)",
                "dimensions": [936.0, 1368.0],
                "lef": False,
                "level": 56,
                "attributes": {
                    "EFMediaColor": "Any",
                    "EFMediaType": "Plain",
                    "EFMediaWeight": "301_350",
                    "PageSize": "13x19",
                },
                "pcmid": 114569,
            },
            {
                "name": "Tray5",
                "trayid": 7,
                "i18n": "Tray 5 (3 tray PFU)",
                "dimensions": [936.0, 1368.0],
                "lef": False,
                "level": 0,
                "attributes": {
                    "EFMediaColor": "White",
                    "EFMediaType": "CoatedMatteOffset",
                    "EFMediaWeight": "136_176",
                    "PageSize": "13x19",
                },
                "pcmid": 11,
            },
        ],
    },
}


class TestTrayPaperAvailabilityWarning:
    def _make_sendable_job(self, user, stock_key):
        stock = PaperStock.objects.get(key=stock_key)
        if stock_key == "13x19-130-finch-cover":
            stock.fiery_pcmid = "114569"
            stock.fiery_media_type = "Plain"
            stock.fiery_media_weight = "301_350"
            stock.fiery_media_color = "White"
            stock.fiery_print_size = "13x19"
            stock.save()
        elif stock_key == "13x19-100-blazer-cover":
            stock.fiery_pcmid = "82442"
            stock.fiery_media_type = "CoatedMatteOffset"
            stock.fiery_media_weight = "257_300"
            stock.fiery_media_color = "White"
            stock.fiery_print_size = "13x19"
            stock.save()
        elif stock_key == "13x19-100-blazer-text":
            stock.fiery_pcmid = "11"
            stock.fiery_media_type = "CoatedMatteOffset"
            stock.fiery_media_weight = "136_176"
            stock.fiery_media_color = "White"
            stock.fiery_print_size = "13x19"
            stock.save()
        elif stock_key == "8.5x11-60-omnilux":
            stock.fiery_pcmid = "127444"
            stock.fiery_media_type = "Plain"
            stock.fiery_media_weight = "81_91"
            stock.fiery_media_color = "White"
            stock.fiery_print_size = "LetterR"
            stock.save()

        sheet_w = float(stock.sheet_width or 936)
        sheet_h = float(stock.sheet_height or 1368)
        cut_w = min(sheet_w, 432)
        cut_h = min(sheet_h, 288)
        product, profile, _ = _make_product_with_option(
            f"Tray Test {stock_key}",
            final_w=cut_w,
            final_h=cut_h,
            sheet_w=sheet_w,
            sheet_h=sheet_h,
            stock_key=stock_key,
        )
        job = PrintJob.objects.create(
            name=f"{stock_key}.pdf",
            owner=user,
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
            uses_product_option=True,
            status=PrintJob.Status.IMPOSED,
        )
        job.imposed_file.save(
            "imposed.pdf", ContentFile(_make_minimal_pdf()), save=True
        )
        from apps.jobs.services import resolve_and_persist_job_spec

        resolve_and_persist_job_spec(job)
        job.refresh_from_db()
        return job, stock

    def test_parse_trays_and_matching_rules(self, user, settings, monkeypatch):
        settings.FIERY_IP = "127.0.0.1"
        settings.FIERY_API_PASS = "test-pass"
        monkeypatch.setattr(
            "apps.routing.fiery_readback._fetch_consumables_raw",
            lambda timeout=3.0: LIVE_CONSUMABLES_SAMPLE,
        )

        trays = parse_fiery_trays(LIVE_CONSUMABLES_SAMPLE)
        assert len(trays) == 3

        # 1. Exact pcmid match (Tray4 pcmid=114569, level=56%)
        finch_job, _ = self._make_sendable_job(user, "13x19-130-finch-cover")
        res_loaded = check_job_paper_in_trays(finch_job, use_cache=False)
        assert res_loaded.status == "loaded"
        assert not res_loaded.has_warning
        assert "Tray 4" in res_loaded.info

        # 2. Attribute+dimension match across LEF/SEF pcmid variant (Tray2)
        letter_job, _ = self._make_sendable_job(user, "8.5x11-60-omnilux")
        res_letter = check_job_paper_in_trays(letter_job, use_cache=False)
        assert res_letter.status == "loaded"
        assert "Tray 2" in res_letter.info

        # 3. Missing paper (13x19 100# Blazer Cover not loaded in any tray)
        cover_job, cover_stock = self._make_sendable_job(
            user, "13x19-100-blazer-cover"
        )
        res_missing = check_job_paper_in_trays(cover_job, use_cache=False)
        assert res_missing.status == "missing"
        assert res_missing.has_warning
        assert cover_stock.name in res_missing.warning
        assert "Tray 4" in res_missing.warning

        # 4. Matching tray exists but is empty (level == 0)
        text_job, text_stock = self._make_sendable_job(user, "13x19-100-blazer-text")
        res_empty = check_job_paper_in_trays(text_job, use_cache=False)
        assert res_empty.status == "empty"
        assert res_empty.has_warning
        assert "empty" in res_empty.warning.lower()
        assert text_stock.name in res_empty.warning

    def test_detail_and_send_surface_warning_without_blocking_send(
        self, client, user, settings, monkeypatch
    ):
        settings.FIERY_IP = "127.0.0.1"
        settings.FIERY_API_PASS = "test-pass"
        monkeypatch.setattr(
            "apps.routing.fiery_readback._fetch_consumables_raw",
            lambda timeout=3.0: LIVE_CONSUMABLES_SAMPLE,
        )
        monkeypatch.setattr(
            "apps.routing.services.send_to_fiery",
            lambda *a, **kw: {"fiery_job_id": "A00244361.SENT.1"},
        )

        cover_job, cover_stock = self._make_sendable_job(
            user, "13x19-100-blazer-cover"
        )
        client.force_login(user)

        # Detail page warns operator BEFORE sending.
        detail_html = client.get(
            reverse("jobs:detail", kwargs={"pk": cover_job.pk})
        ).content.decode()
        assert 'data-tray-warning="missing"' in detail_html
        assert cover_stock.name in detail_html
        assert "Not loaded in any tray" in detail_html

        # Clicking Send still sends AND shows warning flash message.
        resp = client.post(
            reverse("jobs:resend", kwargs={"pk": cover_job.pk}), follow=True
        )
        assert resp.status_code == 200
        cover_job.refresh_from_db()
        assert cover_job.status == PrintJob.Status.SENT
        msgs = [m.message for m in resp.context["messages"]]
        assert any("sent to printer" in m for m in msgs)
        assert any("not loaded in any available tray" in m for m in msgs)

    def test_tray_check_failure_shows_informative_warning_and_sends(
        self, client, user, settings, api_auth_headers, monkeypatch
    ):
        settings.FIERY_IP = "127.0.0.1"
        settings.FIERY_API_PASS = "test-pass"

        def fail_consumables(timeout=3.0):
            raise FieryApiError("Connection refused")

        monkeypatch.setattr(
            "apps.routing.fiery_readback._fetch_consumables_raw", fail_consumables
        )
        monkeypatch.setattr(
            "apps.routing.services.send_to_fiery",
            lambda *a, **kw: {"fiery_job_id": "A00244361.SENT.2"},
        )
        monkeypatch.setattr(
            "apps.routing.tasks.send_job_task.delay", lambda *a, **kw: None
        )

        cover_job, _ = self._make_sendable_job(user, "13x19-100-blazer-cover")
        client.force_login(user)

        resp = client.post(
            reverse("jobs:resend", kwargs={"pk": cover_job.pk}), follow=True
        )
        assert resp.status_code == 200
        cover_job.refresh_from_db()
        assert cover_job.status == PrintJob.Status.SENT
        msgs = [m.message for m in resp.context["messages"]]
        assert any("Could not confirm loaded printer trays" in m for m in msgs)

        # API send endpoint also returns tray_status + tray_warning cleanly.
        api_resp = client.post(
            f"/api/routing/{cover_job.pk}/send", **api_auth_headers
        )
        assert api_resp.status_code == 200
        data = api_resp.json()
        assert data["queued"] is True
        assert data["tray_status"] == "unavailable"
        assert "Could not confirm loaded printer trays" in data["tray_warning"]


# ---------------------------------------------------------------------------
# 6. Page Preview cut/crease lines + Stretch/Scale/Center dynamic switcher
# ---------------------------------------------------------------------------


class TestPagePreviewCutCreaseAndFitMode:
    """Tests for CutterProfile-derived preview lines and dynamic fit-mode reload."""

    def _make_pdf_bytes(self, width: float = 200.0, height: float = 350.0) -> bytes:
        from pypdf import PageObject, PdfWriter
        from pypdf.generic import DecodedStreamObject, NameObject

        buf = io.BytesIO()
        w = PdfWriter()
        pg = PageObject.create_blank_page(width=width, height=height)
        st = DecodedStreamObject()
        st.set_data(f"0 0 {width:g} {height:g} re f\n".encode())
        pg[NameObject("/Contents")] = st
        w.add_page(pg)
        w.write(buf)
        return buf.getvalue()

    def _extract_preview_grid(self, html: str) -> dict | None:
        import json
        import re

        m = re.search(
            r'<script id="preview-grid-data" type="application/json">(.*?)</script>',
            html,
            re.DOTALL,
        )
        return json.loads(m.group(1)) if m else None

    def test_slit_and_cut_profile_preview_lines_match_duplo_geometry(
        self, client, user
    ):
        """A guttered slit+cut profile emits exact Duplo slits & cuts and zero creases."""
        stock = PaperStock.objects.get(key="13x19-100-blazer-cover")
        profile = CutterProfile.objects.create(
            name="PC_4x6_8up_Preview",
            duplo_code="096",
            sheet_width=Decimal("936.000"),
            sheet_height=Decimal("1368.000"),
            cut_width=Decimal("432.000"),
            cut_height=Decimal("288.000"),
            bleed=Decimal("0.000"),
            margin_top=Decimal("81.360"),
            margin_right=Decimal("27.000"),
            margin_bottom=Decimal("80.640"),
            margin_left=Decimal("27.000"),
            gutter_horizontal=Decimal("18.000"),
            gutter_vertical=Decimal("18.000"),
            columns=2,
            rows=4,
            crease_lines=[{"enabled": False}],
        )
        product = Product.objects.create(
            name="4 × 6 in Preview Postcard",
            final_width=Decimal("432.000"),
            final_height=Decimal("288.000"),
            default_cutter_profile=profile,
            default_paper_stock=stock,
        )
        job = PrintJob.objects.create(
            name="pc.pdf",
            owner=user,
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
            uses_product_option=True,
            status=PrintJob.Status.IMPOSED,
        )
        job.imposed_file.save(
            "pc_imposed.pdf", ContentFile(self._make_pdf_bytes(936, 1368)), save=True
        )

        client.force_login(user)
        html = client.get(
            reverse("jobs:detail", kwargs={"pk": job.pk})
        ).content.decode()
        grid = self._extract_preview_grid(html)
        assert grid is not None
        assert grid["has_slitters"] is True
        assert grid["has_cuts"] is True
        assert grid["has_creases"] is False

        slits = [
            ln["position_pt"] for ln in grid["lines"] if ln["kind"] == "slitter"
        ]
        cuts = [ln["position_pt"] for ln in grid["lines"] if ln["kind"] == "cut"]
        creases = [
            ln["position_pt"] for ln in grid["lines"] if ln["kind"] == "crease"
        ]
        assert slits == pytest.approx([27.0, 459.0, 477.0, 909.0], abs=0.5)
        assert len(cuts) == 8
        assert cuts[0] == pytest.approx(81.36, abs=0.5)
        assert cuts[1] == pytest.approx(369.36, abs=0.5)
        assert cuts[2] == pytest.approx(387.36, abs=0.5)
        assert creases == []
        assert "Show cut lines" in html
        assert "Show cut &amp; crease lines" not in html

    def test_creased_profile_emits_exact_crease_lines_and_legend(self, client, user):
        """A folded/creased profile includes exact crease positions and Crease legend."""
        stock = PaperStock.objects.get(key="13x19-100-blazer-cover")
        profile = CutterProfile.objects.create(
            name="BC_3.5x4_12up_Preview",
            duplo_code="070",
            sheet_width=Decimal("936.000"),
            sheet_height=Decimal("1368.000"),
            cut_width=Decimal("252.000"),
            cut_height=Decimal("288.000"),
            bleed=Decimal("0.000"),
            margin_top=Decimal("81.360"),
            margin_right=Decimal("71.784"),
            margin_bottom=Decimal("80.640"),
            margin_left=Decimal("72.216"),
            gutter_horizontal=Decimal("18.000"),
            gutter_vertical=Decimal("18.000"),
            columns=3,
            rows=4,
            crease_lines=[
                {"source": "duplo_jm646", "position": 225.36},
                {"source": "duplo_jm646", "position": 531.216},
                {"source": "duplo_jm646", "position": 837.072},
                {"source": "duplo_jm646", "position": 1143.0},
            ],
        )
        product = Product.objects.create(
            name="3.5 × 4 in Folded Preview Card",
            final_width=Decimal("252.000"),
            final_height=Decimal("288.000"),
            default_cutter_profile=profile,
            default_paper_stock=stock,
        )
        job = PrintJob.objects.create(
            name="folded.pdf",
            owner=user,
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
            uses_product_option=True,
            status=PrintJob.Status.IMPOSED,
        )
        job.imposed_file.save(
            "folded_imposed.pdf",
            ContentFile(self._make_pdf_bytes(936, 1368)),
            save=True,
        )

        client.force_login(user)
        html = client.get(
            reverse("jobs:detail", kwargs={"pk": job.pk})
        ).content.decode()
        grid = self._extract_preview_grid(html)
        assert grid is not None
        assert grid["has_creases"] is True
        creases = [
            ln["position_pt"] for ln in grid["lines"] if ln["kind"] == "crease"
        ]
        assert creases == pytest.approx([225.36, 531.216, 837.072, 1143.0], abs=0.05)
        assert "Show cut &amp; crease lines" in html
        assert "Crease" in html

    def test_unconfigured_empty_crease_lines_does_not_invent_midpoints(
        self, client, user
    ):
        """Empty crease_lines=[] with no duplo_settings creases draws zero creases."""
        stock = PaperStock.objects.get(key="13x19-100-blazer-cover")
        profile = CutterProfile.objects.create(
            name="Plain_2x2_NoCrease",
            sheet_width=Decimal("792.000"),
            sheet_height=Decimal("1224.000"),
            cut_width=Decimal("396.000"),
            cut_height=Decimal("612.000"),
            columns=2,
            rows=2,
            crease_lines=[],
        )
        product = Product.objects.create(
            name="Plain 2x2",
            final_width=Decimal("396.000"),
            final_height=Decimal("612.000"),
            default_cutter_profile=profile,
            default_paper_stock=stock,
        )
        job = PrintJob.objects.create(
            name="plain.pdf",
            owner=user,
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
            uses_product_option=True,
            status=PrintJob.Status.IMPOSED,
        )
        job.imposed_file.save(
            "plain_imposed.pdf",
            ContentFile(self._make_pdf_bytes(792, 1224)),
            save=True,
        )

        client.force_login(user)
        html = client.get(
            reverse("jobs:detail", kwargs={"pk": job.pk})
        ).content.decode()
        grid = self._extract_preview_grid(html)
        assert grid is not None
        assert grid["has_creases"] is False
        assert [ln for ln in grid["lines"] if ln["kind"] == "crease"] == []

    def test_no_cutter_product_omits_preview_overlay_but_keeps_per_sheet(
        self, client, user
    ):
        """Sheet-only products (no cutter profile) omit cut/crease overlay cleanly."""
        stock = PaperStock.objects.get(key="11x17-60-omnilux")
        product = Product.objects.create(
            name="No-Cutter Program Insert",
            final_width=Decimal("396.000"),
            final_height=Decimal("612.000"),
            default_cutter_profile=None,
            default_paper_stock=stock,
        )
        job = PrintJob.objects.create(
            name="insert.pdf",
            owner=user,
            product=product,
            cutter_profile=None,
            paper_stock=stock,
            uses_product_option=True,
            status=PrintJob.Status.IMPOSED,
        )
        job.imposed_file.save(
            "insert_imposed.pdf",
            ContentFile(self._make_pdf_bytes(792, 1224)),
            save=True,
        )

        client.force_login(user)
        resp = client.get(reverse("jobs:detail", kwargs={"pk": job.pk}))
        html = resp.content.decode()
        assert self._extract_preview_grid(html) is None
        assert 'id="preview-grid-data"' not in html
        assert "Show cut lines" not in html
        assert resp.context["per_sheet"] == 4

    def test_dynamic_fit_mode_endpoint_reimposes_and_persists(
        self, client, user, django_user_model
    ):
        """POST /jobs/<pk>/fit-mode/ switches stretch/cover/center dynamically."""
        import json
        import re

        from pypdf import PdfReader

        stock = PaperStock.objects.get(key="13x19-100-blazer-cover")
        profile = CutterProfile.objects.create(
            name="Dynamic_Fit_BC",
            duplo_code="070",
            sheet_width=Decimal("936.000"),
            sheet_height=Decimal("1368.000"),
            cut_width=Decimal("252.000"),
            cut_height=Decimal("288.000"),
            bleed=Decimal("0.000"),
            margin_top=Decimal("81.360"),
            margin_right=Decimal("71.784"),
            margin_bottom=Decimal("80.640"),
            margin_left=Decimal("72.216"),
            gutter_horizontal=Decimal("18.000"),
            gutter_vertical=Decimal("18.000"),
            columns=3,
            rows=4,
            crease_lines=[{"enabled": False}],
        )
        product = Product.objects.create(
            name="Dynamic Fit Card",
            final_width=Decimal("252.000"),
            final_height=Decimal("288.000"),
            default_cutter_profile=profile,
            default_paper_stock=stock,
        )
        job = PrintJob.objects.create(
            name="tall_art.pdf",
            owner=user,
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
            uses_product_option=True,
            pages_are_unique=False,
            status=PrintJob.Status.IMPOSED,
        )
        # Default model fit_mode is stretch
        assert job.fit_mode == PrintJob.FitMode.STRETCH
        job.file.save(
            "tall_art.pdf", ContentFile(self._make_pdf_bytes(180, 360)), save=True
        )
        job.imposed_file.save(
            "tall_art_imposed.pdf",
            ContentFile(self._make_pdf_bytes(936, 1368)),
            save=True,
        )

        client.force_login(user)
        # Detail page displays the 3 fit-mode buttons on Page Preview
        detail_html = client.get(
            reverse("jobs:detail", kwargs={"pk": job.pk})
        ).content.decode()
        assert "Stretch to fill bleed" in detail_html
        assert "Scale to fill bleed" in detail_html
        assert ">Center<" in detail_html or "Center\n" in detail_html

        url = reverse("jobs:fit_mode", kwargs={"pk": job.pk})

        # Invalid mode -> 400
        bad = client.post(
            url,
            data=json.dumps({"fit_mode": "invalid"}),
            content_type="application/json",
        )
        assert bad.status_code == 400

        # Switch through cover, center, and back to stretch
        for mode, expected_label in (
            ("cover", "Scale to fill bleed"),
            ("center", "Center"),
            ("stretch", "Stretch to fill bleed"),
        ):
            resp = client.post(
                url,
                data=json.dumps({"fit_mode": mode}),
                content_type="application/json",
            )
            assert resp.status_code == 200
            data = resp.json()
            assert data["ok"] is True
            assert data["fit_mode"] == mode
            assert data["fit_mode_label"] == expected_label
            assert f"/jobs/{job.pk}/preview/?v=" in data["preview_url"]

            job.refresh_from_db()
            assert job.fit_mode == mode
            with job.imposed_file.open("rb") as fh:
                stream = (
                    PdfReader(fh).pages[0].get_contents().get_data().decode("latin1")
                )
            cms = [
                tuple(float(v) for v in m.groups())
                for m in re.finditer(
                    r"(-?[\d.]+)\s+0\s+0\s+(-?[\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)\s+cm",
                    stream,
                )
            ]
            clips = re.findall(
                r"(-?[\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)\s+(-?[\d.]+)\s+re\s+W\s+n",
                stream,
            )
            assert len(cms) == 12
            assert len(clips) == 12
            sx, sy, _, _ = cms[0]
            if mode == "stretch":
                assert sx != pytest.approx(sy)
            elif mode == "cover":
                assert sx == pytest.approx(sy)
                assert sx > 1.0
            else:
                assert sx == pytest.approx(1.0)
                assert sy == pytest.approx(1.0)

        # Another non-staff user gets 404
        other = django_user_model.objects.create_user(
            username="other_fit_user", email="other_fit@example.com", password="pw"
        )
        client.force_login(other)
        denied = client.post(
            url,
            data=json.dumps({"fit_mode": "center"}),
            content_type="application/json",
        )
        assert denied.status_code == 404


class TestSimplifiedFieryTitles:
    """Tests for clean, ASCII-safe, simplified Fiery job titles and read-back matching."""

    def test_compute_fiery_name_strips_stock_barcode_imposed_and_unicode(self):
        from apps.jobs.services import FIERY_TITLE_MAX_LENGTH, compute_fiery_name

        job = PrintJob.objects.create(
            name="4×6 — Spring Postcard_imposed.pdf",
            job_spec={
                "print": {
                    "printer_profile_name": "13×19 100# Blazer Digital Satin Cover"
                },
                "geometry": {"duplo_code": "096", "print_barcode": True},
            },
        )
        title = compute_fiery_name(job)
        assert title == "4x6 - Spring Postcard"
        assert title.isascii()

        long_name = ("Very Long Event Brochure Name " * 5).strip() + ".pdf"
        long_job = PrintJob(name=long_name)
        short = compute_fiery_name(long_job)
        assert len(short) <= FIERY_TITLE_MAX_LENGTH
        assert short.isascii()
        assert not short.endswith((" ", "_", "-", "."))

    def test_readback_matches_simplified_title_fallback(self, settings, monkeypatch):
        settings.FIERY_IP = "127.0.0.1"
        settings.FIERY_API_PASS = "test-pass"

        cover = PaperStock.objects.get(key="13x19-100-blazer-cover")
        cover.price_per_m = Decimal("169.12")
        cover.save(update_fields=["price_per_m"])

        job = PrintJob.objects.create(
            name="Easter_Invite_4x6.pdf",
            status=PrintJob.Status.SENT,
            sent_at=datetime(2026, 12, 22, 10, 0, tzinfo=UTC),
            printer_job_name="Easter_Invite_4x6",
            paper_stock=cover,
            is_double_sided=True,
        )

        fiery_rows = [
            {
                "id": "A00244361.SIMPLE.1",
                "title": "Easter_Invite_4x6.pdf",
                "status": "done printing",
                "state": "completed",
                "timestamp done printing": "Tue, 22 Dec 2026 10:02:00 GMT",
                "copies printed": 50,
                "total color pages printed": 100,
                "total bw pages printed": 0,
                "total sheets printed": 50,
                "EFDuplex": "TopTop",
            }
        ]
        monkeypatch.setattr(
            "apps.routing.fiery_readback._fetch_fiery_jobs_raw",
            lambda timeout=3.0: fiery_rows,
        )

        ok = attach_fiery_readback([job], use_cache=False)
        assert ok is True
        assert job.fiery_readback.is_printed is True
        assert job.fiery_readback.sheets == 50
        assert job.fiery_readback.source == "fiery"
