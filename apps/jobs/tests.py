import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

pytestmark = pytest.mark.django_db

_TEMPLATE_SEQ = {"n": 0}


def _make_minimal_pdf() -> bytes:
    """Return a tiny but valid single-page PDF."""
    return (
        b"%PDF-1.4\n"
        b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]>>endobj\n"
        b"xref\n0 4\n0000000000 65535 f\n0000000009 00000 n\n"
        b"0000000058 00000 n\n0000000115 00000 n\n"
        b"trailer<</Size 4/Root 1 0 R>>\nstartxref\n190\n%%EOF"
    )


def _make_product_with_option(
    name,
    *,
    final_w,
    final_h,
    sheet_w=936,
    sheet_h=1368,
    category=None,
    stock_key="13x19-60-omnilux",
    columns=1,
    rows=1,
):
    """Create a Product with exactly one derived option (profile + stock).

    The cutter profile carries the cut/sheet Size FKs (geometry resolution)
    which the Stage 1 dimension readers fall back to for option pairing.
    """
    from decimal import Decimal

    from apps.cutter.models import CutterProfile
    from apps.estimates.models import PaperStock
    from apps.impose.models import Product, Size

    sheet, _ = Size.objects.get_or_create(
        width=Decimal(str(sheet_w)),
        height=Decimal(str(sheet_h)),
        defaults={"name": f"Test Sheet {sheet_w}x{sheet_h}"},
    )
    cut, _ = Size.objects.get_or_create(
        width=Decimal(str(final_w)),
        height=Decimal(str(final_h)),
        defaults={"name": f"Test Cut {final_w}x{final_h}"},
    )
    _TEMPLATE_SEQ["n"] += 1
    profile = CutterProfile.objects.create(
        name=f"{name} Cutter {_TEMPLATE_SEQ['n']}",
        sheet_size=sheet,
        cut_size=cut,
        bleed=Decimal("0"),
        columns=columns,
        rows=rows,
    )
    product = Product.objects.create(
        name=name,
        final_width=Decimal(str(final_w)),
        final_height=Decimal(str(final_h)),
        category=category,
    )
    stock = PaperStock.objects.get(key=stock_key)
    return product, profile, stock


class TestPrintJobModel:
    def test_create_job(self):
        from apps.jobs.models import PrintJob

        job = PrintJob.objects.create(name="test.pdf")
        assert job.pk is not None
        assert job.status == PrintJob.Status.PENDING

    def test_page_size_label_without_dimensions(self):
        from apps.jobs.models import PrintJob

        job = PrintJob(name="x.pdf")
        assert job.page_size_label == "—"

    def test_page_size_label_with_dimensions(self):
        from apps.jobs.models import PrintJob

        job = PrintJob(name="x.pdf", page_width=612, page_height=792)
        assert "8.5" in job.page_size_label
        assert "11" in job.page_size_label


class TestJobUploadView:
    def test_get_upload_page(self, client, user):
        client.force_login(user)
        response = client.get(reverse("jobs:upload"))
        assert response.status_code == 200

    def test_upload_page_includes_source_preview(self, client, user):
        """The chosen file is previewed before the form submits for impose."""
        client.force_login(user)
        response = client.get(reverse("jobs:upload"))
        html = response.content.decode()
        assert 'aria-label="File preview"' in html
        assert 'aria-label="Remove file"' in html
        assert 'x-ref="previewCanvas"' in html
        assert "renderPreview" in html
        assert "removeFile" in html
        assert "before imposition" in html
        assert html.index("Artwork placement") < html.index(">Category<")

    def test_other_category_is_last(self, client, user):
        client.force_login(user)
        from apps.impose.models import ProductCategory

        for name, dims in (
            ("Other", (300, 300)),
            ("Bookmark", (144, 504)),
            ("Postcard", (288, 432)),
        ):
            category = ProductCategory.objects.create(name=name)
            _make_product_with_option(
                f"{name} product",
                final_w=dims[0],
                final_h=dims[1],
                category=category,
            )
        body = client.get(reverse("jobs:upload")).content.decode()
        assert body.index(">Bookmark<") < body.index(">Other<")
        assert body.index(">Postcard<") < body.index(">Other<")

    def test_upload_choices_are_cards(self, client, user):
        client.force_login(user)
        from apps.impose.models import ProductCategory

        postcards = ProductCategory.objects.create(name="Postcard")
        posters = ProductCategory.objects.create(name="Poster")
        half, half_profile, half_stock = _make_product_with_option(
            "Half Page",
            final_w=396,
            final_h=612,
            category=postcards,
            columns=2,
            rows=2,
        )
        # An explicit default pair makes the default option unambiguous.
        half.default_cutter_profile = half_profile
        half.default_paper_stock = half_stock
        half.save(update_fields=["default_cutter_profile", "default_paper_stock"])
        _make_product_with_option(
            "Sign",
            final_w=648,
            final_h=936,
            category=posters,
        )
        response = client.get(reverse("jobs:upload"))
        body = response.content.decode()
        assert response.status_code == 200
        assert "<select" not in body
        assert 'name="category_id" value="" class="sr-only"' in body
        assert "--cat-cols:" in body
        assert 'name="product_id"' in body
        assert 'name="option"' in body
        assert "Postcard" in body
        assert "Poster" in body
        assert "5.5 × 8.5 in" in body
        assert "Half Page" in body
        assert "Sign" in body
        assert 'class="tpl-shape"' in body
        # 5.5 × 8.5 in (396 × 612 pt) keeps its proportions inside a 36px box.
        assert "width: 23px; height: 36px;" in body
        assert f'data-category="{postcards.pk}"' in body
        assert f'value="{half.pk}"' in body
        # The explicit default pair is marked as the default option.
        option_value = f"{half_profile.pk}:{half_stock.pk}"
        assert f'value="{option_value}"' in body
        assert "data-default=" in body

        rejected = client.post(
            reverse("jobs:upload"),
            {
                "file": SimpleUploadedFile(
                    "bad.pdf", b"NOT_A_PDF_AT_ALL", content_type="application/pdf"
                ),
                "category_id": str(postcards.pk),
                "product_id": str(half.pk),
                "option": option_value,
            },
        )
        rejected_body = rejected.content.decode()
        assert rejected.status_code == 400
        assert f"categoryId: '{postcards.pk}'" in rejected_body
        assert f"productId: '{half.pk}'" in rejected_body

    def test_upload_no_file(self, client, user):
        client.force_login(user)
        response = client.post(reverse("jobs:upload"), {})
        assert response.status_code == 400

    def test_upload_non_pdf(self, client, user):
        client.force_login(user)
        f = SimpleUploadedFile("test.txt", b"hello", content_type="text/plain")
        response = client.post(reverse("jobs:upload"), {"file": f})
        assert response.status_code == 400

    def test_upload_pdf(self, client, user, monkeypatch):
        client.force_login(user)
        monkeypatch.setattr(
            "apps.jobs.views.process_job_task.delay", lambda *a, **kw: None
        )

        product, profile, stock = _make_product_with_option(
            "Test Product", final_w=252, final_h=144
        )
        pdf = SimpleUploadedFile(
            "sample.pdf", _make_minimal_pdf(), content_type="application/pdf"
        )
        response = client.post(
            reverse("jobs:upload"),
            {
                "file": pdf,
                "product_id": str(product.pk),
                "option": f"{profile.pk}:{stock.pk}",
            },
        )
        # redirects to detail page
        assert response.status_code == 302

    def test_upload_pdf_with_options(self, client, user, monkeypatch):
        """Uploading a PDF with duplex/unique flags saves them on the job."""
        client.force_login(user)
        monkeypatch.setattr(
            "apps.jobs.views.process_job_task.delay", lambda *a, **kw: None
        )
        from apps.jobs.models import PrintJob

        product, profile, stock = _make_product_with_option(
            "Test Product 2", final_w=252, final_h=144
        )
        pdf = SimpleUploadedFile(
            "flyer.pdf", _make_minimal_pdf(), content_type="application/pdf"
        )
        response = client.post(
            reverse("jobs:upload"),
            {
                "file": pdf,
                "product_id": str(product.pk),
                "option": f"{profile.pk}:{stock.pk}",
                "is_double_sided": "on",
                "pages_are_unique": "on",
            },
        )
        assert response.status_code == 302
        job = PrintJob.objects.filter(owner=user).latest("created_at")
        assert job.is_double_sided is True
        assert job.pages_are_unique is True

    def test_upload_corrupt_pdf_rejected(self, client, user):
        """Completely unreadable bytes are rejected with an error message."""
        client.force_login(user)
        f = SimpleUploadedFile(
            "bad.pdf", b"NOT_A_PDF_AT_ALL", content_type="application/pdf"
        )
        response = client.post(reverse("jobs:upload"), {"file": f})
        assert response.status_code == 400

    def test_upload_fit_mode_center_saved(self, client, user, monkeypatch):
        """fit_mode=center on upload persists as the job's placement mode."""
        client.force_login(user)
        monkeypatch.setattr(
            "apps.jobs.views.process_job_task.delay", lambda *a, **kw: None
        )
        from apps.jobs.models import PrintJob

        product, profile, stock = _make_product_with_option(
            "Center Product", final_w=252, final_h=144
        )
        pdf = SimpleUploadedFile(
            "centered.pdf", _make_minimal_pdf(), content_type="application/pdf"
        )
        response = client.post(
            reverse("jobs:upload"),
            {
                "file": pdf,
                "product_id": str(product.pk),
                "option": f"{profile.pk}:{stock.pk}",
                "fit_mode": "center",
            },
        )
        assert response.status_code == 302
        job = PrintJob.objects.filter(owner=user).latest("created_at")
        assert job.fit_mode == "center"

    def test_upload_fit_mode_invalid_falls_back_to_cover(
        self, client, user, monkeypatch
    ):
        """An unrecognised fit_mode value falls back to the default 'cover'."""
        client.force_login(user)
        monkeypatch.setattr(
            "apps.jobs.views.process_job_task.delay", lambda *a, **kw: None
        )
        from apps.jobs.models import PrintJob

        product, profile, stock = _make_product_with_option(
            "Bogus Mode Product", final_w=252, final_h=144
        )
        pdf = SimpleUploadedFile(
            "bogus.pdf", _make_minimal_pdf(), content_type="application/pdf"
        )
        response = client.post(
            reverse("jobs:upload"),
            {
                "file": pdf,
                "product_id": str(product.pk),
                "option": f"{profile.pk}:{stock.pk}",
                "fit_mode": "bogus",
            },
        )
        assert response.status_code == 302
        job = PrintJob.objects.filter(owner=user).latest("created_at")
        assert job.fit_mode == "cover"

    def test_upload_without_fit_mode_defaults_to_cover(self, client, user, monkeypatch):
        """A missing fit_mode field saves the default 'cover'."""
        client.force_login(user)
        monkeypatch.setattr(
            "apps.jobs.views.process_job_task.delay", lambda *a, **kw: None
        )
        from apps.jobs.models import PrintJob

        product, profile, stock = _make_product_with_option(
            "No Mode Product", final_w=252, final_h=144
        )
        pdf = SimpleUploadedFile(
            "nomode.pdf", _make_minimal_pdf(), content_type="application/pdf"
        )
        response = client.post(
            reverse("jobs:upload"),
            {
                "file": pdf,
                "product_id": str(product.pk),
                "option": f"{profile.pk}:{stock.pk}",
            },
        )
        assert response.status_code == 302
        job = PrintJob.objects.filter(owner=user).latest("created_at")
        assert job.fit_mode == "cover"


class TestValidateAndRepairPDF:
    def test_clean_pdf_passes(self):
        import io

        from django.core.files.base import ContentFile
        from pypdf import PageObject, PdfWriter

        from apps.jobs.models import PrintJob
        from apps.jobs.services import validate_and_repair_pdf

        buf = io.BytesIO()
        w = PdfWriter()
        w.add_page(PageObject.create_blank_page(width=612, height=792))
        w.write(buf)
        pdf_bytes = buf.getvalue()

        job = PrintJob.objects.create(name="ok.pdf")
        job.file.save("ok.pdf", ContentFile(pdf_bytes), save=True)
        repaired, warnings = validate_and_repair_pdf(job.file)
        assert repaired is not None
        assert warnings == []

    def test_unreadable_bytes_returns_none(self):
        from django.core.files.base import ContentFile

        from apps.jobs.models import PrintJob
        from apps.jobs.services import validate_and_repair_pdf

        job = PrintJob.objects.create(name="corrupt.pdf")
        job.file.save("corrupt.pdf", ContentFile(b"GARBAGE_BYTES_NOT_PDF"), save=True)
        repaired, warnings = validate_and_repair_pdf(job.file)
        assert repaired is None
        assert len(warnings) > 0


class TestExtractPDFMetadata:
    def test_extract_metadata(self, tmp_path):
        from django.core.files.base import ContentFile

        from apps.jobs.models import PrintJob
        from apps.jobs.services import extract_pdf_metadata

        pdf_bytes = _make_minimal_pdf()
        job = PrintJob.objects.create(name="meta.pdf")
        job.file.save("meta.pdf", ContentFile(pdf_bytes), save=True)

        extract_pdf_metadata(job)
        job.refresh_from_db()
        assert job.page_count == 1
        assert float(job.page_width) == pytest.approx(612.0)
        assert float(job.page_height) == pytest.approx(792.0)


class TestPreflight:
    """Tests for apps/jobs/preflight.py — the preflight rule engine."""

    def _make_pdf_bytes(self, width: float = 612, height: float = 792) -> bytes:
        """Return a minimal single-page PDF at the given dimensions (pts)."""
        import io

        from pypdf import PageObject, PdfWriter

        buf = io.BytesIO()
        w = PdfWriter()
        w.add_page(PageObject.create_blank_page(width=width, height=height))
        w.write(buf)
        return buf.getvalue()

    def test_no_trim_dims_skips_checks(self):
        from apps.jobs.preflight import run_preflight

        result = run_preflight(self._make_pdf_bytes(), 0.0, 0.0)
        # No trim dims — checks skipped, notes explain why
        assert any("skipped" in n.lower() for n in result.notes)
        # images should be empty when nothing triggered
        assert result.images == []

    def test_exact_trim_no_bleed_triggers_r1(self):
        """PDF exactly matches trim → R1 (no bleed)."""
        from apps.jobs.preflight import run_preflight

        # 3.5 × 2 in business card = 252 × 144 pt
        trim_w, trim_h = 252.0, 144.0
        result = run_preflight(self._make_pdf_bytes(trim_w, trim_h), trim_w, trim_h)
        assert "R1" in result.rules_triggered
        assert result.status == "warn"
        # message/image pairing remains aligned
        assert len(result.images) == len(result.messages)
        assert result.images[0] == "ruler.webp"

    def test_preflight_images_exist_and_legacy_png_normalizes_to_webp(self):
        from pathlib import Path

        from apps.jobs.models import PrintJob
        from apps.jobs.preflight import PREFLIGHT_IMAGES

        preflight_dir = Path(__file__).resolve().parents[2] / "static" / "preflight"
        for img in set(PREFLIGHT_IMAGES.values()) | {
            "medal.webp",
            "caution_tape.webp",
            "yield.webp",
        }:
            assert img.endswith(".webp")
            assert (preflight_dir / img).is_file(), f"Missing {img}"

        legacy_job = PrintJob(name="old.pdf", preflight_images=["ruler.png"])
        assert legacy_job.preflight_header_image == "ruler.webp"

    def test_clean_bleed_triggers_r2(self):
        """PDF with ~9pt bleed per side → R2 (clean bleed)."""
        from apps.jobs.preflight import run_preflight

        trim_w, trim_h = 252.0, 144.0
        bleed = 9.0
        result = run_preflight(
            self._make_pdf_bytes(trim_w + bleed * 2, trim_h + bleed * 2),
            trim_w,
            trim_h,
        )
        assert "R2" in result.rules_triggered
        assert result.status == "ok"

    def test_canva_style_triggers_r3(self):
        """PDF with ~17pt overage per side → R3 (Canva crop marks)."""
        from apps.jobs.preflight import run_preflight

        trim_w, trim_h = 252.0, 144.0
        canva_margin = 17.0
        result = run_preflight(
            self._make_pdf_bytes(trim_w + canva_margin * 2, trim_h + canva_margin * 2),
            trim_w,
            trim_h,
        )
        assert "R3" in result.rules_triggered

    def test_oversized_unrecognized_triggers_r4(self):
        """PDF with >22pt overage per side → R4 (oversized, unrecognized)."""
        from apps.jobs.preflight import run_preflight

        trim_w, trim_h = 252.0, 144.0
        big_margin = 30.0
        result = run_preflight(
            self._make_pdf_bytes(trim_w + big_margin * 2, trim_h + big_margin * 2),
            trim_w,
            trim_h,
        )
        assert "R4" in result.rules_triggered
        assert result.status == "warn"

    def test_wrong_size_same_ar_triggers_r5(self):
        """PDF at half size but same AR → R5 (scale to trim)."""
        from apps.jobs.preflight import run_preflight

        trim_w, trim_h = 252.0, 144.0
        result = run_preflight(
            self._make_pdf_bytes(trim_w * 0.8, trim_h * 0.8),
            trim_w,
            trim_h,
        )
        assert "R5" in result.rules_triggered
        assert result.status == "warn"

    def test_orientation_flip_triggers_r5_rotated(self):
        """PDF is the same card but portrait instead of landscape → R5_ROTATED."""
        from apps.jobs.preflight import run_preflight

        trim_w, trim_h = 252.0, 144.0
        result = run_preflight(
            self._make_pdf_bytes(trim_h, trim_w),  # portrait vs landscape
            trim_w,
            trim_h,
        )
        assert "R5_ROTATED" in result.rules_triggered
        assert result.corrected_bytes is not None
        assert result.status == "warn"

    def test_wrong_size_ar_mismatch_triggers_r6(self):
        """Same-orientation PDF with a genuinely different aspect ratio → R6 (squished)."""
        from apps.jobs.preflight import run_preflight

        # 11 × 8.5 in (landscape letter, AR 1.29) against a 3.5 × 2 in landscape card trim (AR 1.75)
        trim_w, trim_h = 252.0, 144.0
        result = run_preflight(
            self._make_pdf_bytes(792.0, 612.0),
            trim_w,
            trim_h,
        )
        assert "R6" in result.rules_triggered
        assert result.status == "warn"

    def test_empty_bytes_handled_gracefully(self):
        from apps.jobs.preflight import run_preflight

        result = run_preflight(b"", 252.0, 144.0)
        assert result.status == "ok"  # no crash; notes explain skip

    def test_run_preflight_for_job_saves_results(self):
        """services.run_preflight_for_job() persists preflight data on the job."""
        import io

        from django.core.files.base import ContentFile
        from pypdf import PageObject, PdfWriter

        from apps.jobs.models import PrintJob
        from apps.jobs.services import run_preflight_for_job

        product, profile, stock = _make_product_with_option(
            "Preflight Test Product", final_w=252, final_h=144
        )

        # Build PDF at exact trim size (triggers R1)
        buf = io.BytesIO()
        w = PdfWriter()
        w.add_page(PageObject.create_blank_page(width=252, height=144))
        w.write(buf)
        pdf_bytes = buf.getvalue()

        job = PrintJob.objects.create(
            name="pf.pdf",
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
        )
        job.file.save("pf.pdf", ContentFile(pdf_bytes), save=True)

        run_preflight_for_job(job, pdf_bytes=pdf_bytes)
        job.refresh_from_db()

        assert job.preflight_status in ("ok", "warn", "error")
        assert isinstance(job.preflight_rules_triggered, list)
        assert isinstance(job.preflight_messages, list)
        assert isinstance(job.preflight_images, list)
        # message_pairs should be a list of 2-tuples and line up
        pairs = job.preflight_message_pairs
        assert all(isinstance(p, tuple) and len(p) == 2 for p in pairs)
        assert len(pairs) == len(job.preflight_messages)
        assert job.preflight_acknowledged is False

    def test_r1_message_cover_vs_center(self):
        """The no-bleed (R1) message reflects the job's artwork placement mode."""
        import io

        from pypdf import PageObject, PdfWriter

        from apps.jobs.preflight import run_preflight

        trim_w, trim_h = 252.0, 144.0
        buf = io.BytesIO()
        w = PdfWriter()
        w.add_page(PageObject.create_blank_page(width=trim_w, height=trim_h))
        w.write(buf)

        cover = run_preflight(buf.getvalue(), trim_w, trim_h, fit_mode="cover")
        assert "R1" in cover.rules_triggered
        assert "stretched" in " ".join(cover.messages).lower()

        center = run_preflight(buf.getvalue(), trim_w, trim_h, fit_mode="center")
        assert "R1_CENTER" in center.rules_triggered
        assert "R1" not in center.rules_triggered
        assert "centred" in " ".join(center.messages).lower()

    def test_run_preflight_for_job_center_message(self):
        """run_preflight_for_job stores the centred wording for a center job."""
        import io as _io

        from django.core.files.base import ContentFile
        from pypdf import PageObject, PdfWriter

        from apps.jobs.models import PrintJob
        from apps.jobs.services import run_preflight_for_job

        product, profile, stock = _make_product_with_option(
            "R1 Center Product", final_w=252, final_h=144
        )
        buf = _io.BytesIO()
        w = PdfWriter()
        w.add_page(PageObject.create_blank_page(width=252, height=144))
        w.write(buf)
        pdf_bytes = buf.getvalue()

        job = PrintJob.objects.create(
            name="pf-center.pdf",
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
            fit_mode="center",
        )
        job.file.save("pf-center.pdf", ContentFile(pdf_bytes), save=True)

        run_preflight_for_job(job, pdf_bytes=pdf_bytes)
        job.refresh_from_db()

        assert "R1_CENTER" in job.preflight_rules_triggered
        assert any("centred" in m.lower() for m in job.preflight_messages)

    def _make_raster_pdf_bytes(
        self,
        width_pt: float,
        height_pt: float,
        img_w_px: int,
        img_h_px: int,
        *,
        pages: int = 1,
        trim_box: tuple[float, float, float, float] | None = None,
        bleed_box: tuple[float, float, float, float] | None = None,
        mode: str = "CMYK",
    ) -> bytes:
        """Build a synthetic PDF with a full-bleed raster image and optional boxes."""
        import io

        from PIL import Image
        from pypdf import PdfReader, PdfWriter
        from pypdf.generic import NameObject, RectangleObject
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfgen import canvas

        fill = (10, 20, 30, 0) if mode == "CMYK" else (120, 80, 40)
        img = Image.new(mode, (img_w_px, img_h_px), color=fill)
        img_reader = ImageReader(img)

        raw_buf = io.BytesIO()
        c = canvas.Canvas(raw_buf, pagesize=(width_pt, height_pt), pageCompression=1)
        for _ in range(pages):
            c.drawImage(img_reader, 0, 0, width=width_pt, height=height_pt)
            c.showPage()
        c.save()

        if trim_box is None and bleed_box is None:
            return raw_buf.getvalue()

        reader = PdfReader(io.BytesIO(raw_buf.getvalue()))
        writer = PdfWriter()
        for page in reader.pages:
            out_page = writer.add_page(page)
            if trim_box is not None:
                out_page[NameObject("/TrimBox")] = RectangleObject(list(trim_box))
            if bleed_box is not None:
                out_page[NameObject("/BleedBox")] = RectangleObject(list(bleed_box))
        out_buf = io.BytesIO()
        writer.write(out_buf)
        return out_buf.getvalue()

    def test_rotate_pdf_pages_does_not_mutate_shared_reader(self):
        """Passing a shared PdfReader to _rotate_pdf_pages leaves its pages intact."""
        import io

        from pypdf import PdfReader

        from apps.jobs.preflight import _rotate_pdf_pages

        w_pt, h_pt = 1536.048, 1024.056  # 21.334 × 14.223 in landscape
        pdf_bytes = self._make_raster_pdf_bytes(
            w_pt,
            h_pt,
            300,
            200,
            pages=2,
            trim_box=(0.0, 0.0, w_pt, h_pt),
            bleed_box=(0.0, 0.0, w_pt, h_pt),
        )

        # Simulate prior DPI/safe-zone reads on a shared reader
        shared_reader = PdfReader(io.BytesIO(pdf_bytes), strict=False)
        page0 = shared_reader.pages[0]
        _ = page0.get_contents().operations
        _ = page0.extract_text()

        rotated_shared = _rotate_pdf_pages(pdf_bytes, 90, reader=shared_reader)
        rotated_fresh = _rotate_pdf_pages(pdf_bytes, 90)

        assert rotated_shared is not None
        assert rotated_shared == rotated_fresh

        # Caller-owned reader must keep its original boxes and mediabox
        assert page0.get("/TrimBox") is not None
        assert page0.get("/BleedBox") is not None
        assert float(page0.mediabox.width) == pytest.approx(w_pt)
        assert float(page0.mediabox.height) == pytest.approx(h_pt)

        # Output PDF must have swapped mediabox and stripped pre-rotation boxes
        out_reader = PdfReader(io.BytesIO(rotated_shared), strict=False)
        assert len(out_reader.pages) == 2
        for rotated_page in out_reader.pages:
            assert float(rotated_page.mediabox.width) == pytest.approx(h_pt)
            assert float(rotated_page.mediabox.height) == pytest.approx(w_pt)
            assert rotated_page.get("/TrimBox") is None
            assert rotated_page.get("/BleedBox") is None

    def test_oversized_rotated_pdf_with_boxes_does_not_trigger_r4(self):
        """Oversized landscape PDF with TrimBox/BleedBox rotated to portrait does not falsely add R4."""
        from apps.jobs.preflight import run_preflight

        # 21.334 × 14.223 in landscape (~3.556x of 6×4") against 4×6" portrait trim
        w_pt, h_pt = 21.334 * 72.0, 14.223 * 72.0
        trim_w_pt, trim_h_pt = 4.0 * 72.0, 6.0 * 72.0
        pdf_bytes = self._make_raster_pdf_bytes(
            w_pt,
            h_pt,
            2731,
            1821,
            pages=2,
            trim_box=(0.0, 0.0, w_pt, h_pt),
            bleed_box=(0.0, 0.0, w_pt, h_pt),
            mode="RGB",
        )

        result = run_preflight(pdf_bytes, trim_w_pt, trim_h_pt)
        assert "R5_ROTATED" in result.rules_triggered
        assert "R8" in result.rules_triggered
        assert "R4" not in result.rules_triggered
        assert "R9_CRITICAL" not in result.rules_triggered
        assert "R9_MARGINAL" not in result.rules_triggered
        assert result.corrected_bytes is not None

    def test_rotated_pdf_preserves_r7_thin_bleedbox_check(self):
        """Thin BleedBox on a rotated PDF still triggers R7 instead of losing its boxes."""
        from apps.jobs.preflight import run_preflight

        # 6.125 × 4.125 in landscape with 4.5pt (< 7pt) BleedBox margin vs 4×6" portrait trim
        w_pt, h_pt = 441.0, 297.0
        pdf_bytes = self._make_raster_pdf_bytes(
            w_pt,
            h_pt,
            1800,
            1200,
            trim_box=(4.5, 4.5, w_pt - 4.5, h_pt - 4.5),
            bleed_box=(0.0, 0.0, w_pt, h_pt),
        )

        result = run_preflight(pdf_bytes, 288.0, 432.0)
        assert "R5_ROTATED" in result.rules_triggered
        assert "R7" in result.rules_triggered

    def test_proportionally_oversized_artboard_uses_post_scale_dpi(self):
        """Proportionally oversized artboard (~3.556x of 6×4\") evaluates DPI at printed trim size."""
        from apps.jobs.preflight import run_preflight

        # 21.334 × 14.223 in artboard with 2731 × 1821 px image:
        # ~128 DPI unscaled at artboard size, ~455 DPI once R5 scales to 6×4" trim.
        w_pt, h_pt = 21.334 * 72.0, 14.223 * 72.0
        trim_w_pt, trim_h_pt = 6.0 * 72.0, 4.0 * 72.0
        pdf_bytes = self._make_raster_pdf_bytes(w_pt, h_pt, 2731, 1821)

        result = run_preflight(pdf_bytes, trim_w_pt, trim_h_pt)
        assert "R5" in result.rules_triggered
        assert "R9_CRITICAL" not in result.rules_triggered
        assert "R9_MARGINAL" not in result.rules_triggered

    def test_proportionally_oversized_artboard_marginal_printed_dpi_triggers_r9_marginal(
        self,
    ):
        """Proportionally oversized artboard with ~200 printed DPI triggers R9_MARGINAL, not R9_CRITICAL."""
        from apps.jobs.preflight import run_preflight

        # 21.334 × 14.223 in artboard with 1200 × 800 px image:
        # ~56 DPI unscaled, 200 DPI once R5 scales to 6×4" trim.
        w_pt, h_pt = 21.334 * 72.0, 14.223 * 72.0
        trim_w_pt, trim_h_pt = 6.0 * 72.0, 4.0 * 72.0
        pdf_bytes = self._make_raster_pdf_bytes(w_pt, h_pt, 1200, 800)

        result = run_preflight(pdf_bytes, trim_w_pt, trim_h_pt)
        assert "R5" in result.rules_triggered
        assert "R9_MARGINAL" in result.rules_triggered
        assert "R9_CRITICAL" not in result.rules_triggered

    def test_genuinely_low_dpi_at_trim_size_still_triggers_r9_critical(self):
        """A genuinely low-DPI image at actual 6×4\" trim size still triggers R9_CRITICAL."""
        from apps.jobs.preflight import run_preflight

        trim_w_pt, trim_h_pt = 6.0 * 72.0, 4.0 * 72.0
        # 600 × 400 px at 6×4" = 100 DPI (< 150)
        pdf_bytes = self._make_raster_pdf_bytes(trim_w_pt, trim_h_pt, 600, 400)

        result = run_preflight(pdf_bytes, trim_w_pt, trim_h_pt)
        assert "R9_CRITICAL" in result.rules_triggered

    def test_oversized_artboard_with_low_printed_dpi_still_triggers_r9_critical(self):
        """An oversized artboard whose post-scale printed DPI is still <150 fires R9_CRITICAL."""
        from apps.jobs.preflight import run_preflight

        # 21.334 × 14.223 in artboard with 600 × 400 px image:
        # ~28 DPI unscaled, still only 100 DPI printed at 6×4" (and 4×6" rotated).
        w_pt, h_pt = 21.334 * 72.0, 14.223 * 72.0
        pdf_bytes = self._make_raster_pdf_bytes(w_pt, h_pt, 600, 400)

        same_orient = run_preflight(pdf_bytes, 6.0 * 72.0, 4.0 * 72.0)
        assert "R5" in same_orient.rules_triggered
        assert "R9_CRITICAL" in same_orient.rules_triggered
        assert any("99" in note or "100" in note for note in same_orient.notes)

        rotated = run_preflight(pdf_bytes, 4.0 * 72.0, 6.0 * 72.0)
        assert "R5_ROTATED" in rotated.rules_triggered
        assert "R9_CRITICAL" in rotated.rules_triggered
        assert any("99" in note or "100" in note for note in rotated.notes)

    def test_non_proportional_oversized_pdf_still_triggers_r9_critical(self):
        """A non-scaled (R6 AR mismatch) low-DPI PDF does not get R5 DPI scaling."""
        from apps.jobs.preflight import run_preflight

        # 11 × 8.5 in landscape letter (AR 1.29) against 3.5 × 2 in card (AR 1.75) → R6
        # 800 × 600 px on 11 × 8.5 in = ~70 DPI unscaled (< 150)
        pdf_bytes = self._make_raster_pdf_bytes(792.0, 612.0, 800, 600)

        result = run_preflight(pdf_bytes, 252.0, 144.0)
        assert "R6" in result.rules_triggered
        assert "R9_CRITICAL" in result.rules_triggered


class TestJobApplyOptionView:
    """Tests for the Change-product-option flow, including fit-mode selection."""

    def _make_job(self, user):
        import io

        from django.core.files.base import ContentFile
        from pypdf import PageObject, PdfWriter

        from apps.jobs.models import PrintJob

        job = PrintJob.objects.create(name="apply.pdf", owner=user)
        buf = io.BytesIO()
        w = PdfWriter()
        w.add_page(PageObject.create_blank_page(width=252, height=144))
        w.write(buf)
        job.file.save("apply.pdf", ContentFile(buf.getvalue()), save=True)
        return job

    def test_apply_option_updates_fit_mode(self, client, user, monkeypatch):
        client.force_login(user)
        monkeypatch.setattr(
            "apps.jobs.views.process_job_task.delay", lambda *a, **kw: None
        )

        product, profile, stock = _make_product_with_option(
            "Apply Product", final_w=252, final_h=144
        )
        job = self._make_job(user)
        response = client.post(
            reverse("jobs:apply_option", kwargs={"pk": job.pk}),
            {
                "product_id": str(product.pk),
                "option": f"{profile.pk}:{stock.pk}",
                "fit_mode": "center",
            },
        )
        assert response.status_code == 302
        job.refresh_from_db()
        assert job.product == product
        assert job.cutter_profile == profile
        assert job.paper_stock == stock
        assert job.uses_product_option is True
        assert job.fit_mode == "center"

    def test_apply_option_missing_fit_mode_keeps_existing(
        self, client, user, monkeypatch
    ):
        """Omitting fit_mode leaves the job's current placement mode alone."""
        client.force_login(user)
        monkeypatch.setattr(
            "apps.jobs.views.process_job_task.delay", lambda *a, **kw: None
        )

        product, profile, stock = _make_product_with_option(
            "Keep Mode Product", final_w=252, final_h=144
        )
        job = self._make_job(user)
        job.fit_mode = "center"
        job.save(update_fields=["fit_mode"])

        response = client.post(
            reverse("jobs:apply_option", kwargs={"pk": job.pk}),
            {
                "product_id": str(product.pk),
                "option": f"{profile.pk}:{stock.pk}",
            },
        )
        assert response.status_code == 302
        job.refresh_from_db()
        assert job.cutter_profile == profile
        assert job.fit_mode == "center"

    def test_apply_option_invalid_fit_mode_keeps_existing(
        self, client, user, monkeypatch
    ):
        client.force_login(user)
        monkeypatch.setattr(
            "apps.jobs.views.process_job_task.delay", lambda *a, **kw: None
        )

        product, profile, stock = _make_product_with_option(
            "Invalid Mode Product", final_w=252, final_h=144
        )
        job = self._make_job(user)
        job.fit_mode = "cover"
        job.save(update_fields=["fit_mode"])

        response = client.post(
            reverse("jobs:apply_option", kwargs={"pk": job.pk}),
            {
                "product_id": str(product.pk),
                "option": f"{profile.pk}:{stock.pk}",
                "fit_mode": "nope",
            },
        )
        assert response.status_code == 302
        job.refresh_from_db()
        assert job.fit_mode == "cover"


# ---------------------------------------------------------------------------
# Intake service tests
# ---------------------------------------------------------------------------


class TestIntakeService:
    """Tests for apps/jobs/services.py intake helpers."""

    def _make_pdf_bytes(self) -> bytes:
        import io

        from pypdf import PageObject, PdfWriter

        buf = io.BytesIO()
        w = PdfWriter()
        w.add_page(PageObject.create_blank_page(width=612, height=792))
        w.write(buf)
        return buf.getvalue()

    def test_compute_fiery_name_no_preset(self):
        """Without a routing preset the fiery name is just the stem."""
        from apps.jobs.models import PrintJob
        from apps.jobs.services import compute_fiery_name

        job = PrintJob(name="my_file.pdf")
        result = compute_fiery_name(job)
        assert result == "my_file"

    def test_compute_fiery_name_with_preset(self):
        """With a routing preset the fiery name starts with the preset name."""
        from apps.jobs.models import PrintJob
        from apps.routing.models import PrinterProfile

        profile = PrinterProfile.objects.create(name="CoatedStock", printer_queue="q1")
        job = PrintJob.objects.create(name="flyer.pdf", printer_profile=profile)
        from apps.jobs.services import compute_fiery_name

        result = compute_fiery_name(job)
        assert result.startswith("CoatedStock_")
        assert "flyer" in result

    def test_run_preflight_for_job_no_option(self):
        """Without a product option, preflight still runs without crashing."""
        from django.core.files.base import ContentFile

        from apps.jobs.models import PrintJob
        from apps.jobs.services import run_preflight_for_job

        job = PrintJob.objects.create(name="no_tmpl.pdf")
        job.file.save("no_tmpl.pdf", ContentFile(self._make_pdf_bytes()), save=True)
        # Should not raise
        run_preflight_for_job(job)

    def test_extract_pdf_metadata_via_services(self):
        """services.extract_pdf_metadata is re-exported from core.pdf_utils."""
        from django.core.files.base import ContentFile

        from apps.jobs.models import PrintJob
        from apps.jobs.services import extract_pdf_metadata

        job = PrintJob.objects.create(name="reexport.pdf")
        job.file.save("reexport.pdf", ContentFile(self._make_pdf_bytes()), save=True)
        extract_pdf_metadata(job)
        job.refresh_from_db()
        assert job.page_count == 1


# ---------------------------------------------------------------------------
# PrintJob immutability / field tests
# ---------------------------------------------------------------------------


class TestPrintJobImmutability:
    """Verify that critical PrintJob fields behave as expected after creation."""

    def test_pk_is_uuid_and_stable(self):
        """The primary key must be a UUID and must not change after save."""
        import uuid

        from apps.jobs.models import PrintJob

        job = PrintJob.objects.create(name="stable.pdf")
        pk_before = job.pk
        job.name = "changed.pdf"
        job.save(update_fields=["name"])
        assert job.pk == pk_before
        assert isinstance(job.pk, uuid.UUID)

    def test_status_default_is_pending(self):
        from apps.jobs.models import PrintJob

        job = PrintJob.objects.create(name="new.pdf")
        assert job.status == PrintJob.Status.PENDING

    def test_is_saved_defaults_to_false(self):
        from apps.jobs.models import PrintJob

        job = PrintJob.objects.create(name="x.pdf")
        assert job.is_saved is False

    def test_pages_are_unique_defaults_to_true(self):
        from apps.jobs.models import PrintJob

        job = PrintJob.objects.create(name="y.pdf")
        assert job.pages_are_unique is True

    def test_created_at_is_not_updated_on_save(self):
        """created_at must remain fixed after subsequent saves."""
        from apps.jobs.models import PrintJob

        job = PrintJob.objects.create(name="ts.pdf")
        original_created_at = job.created_at
        job.name = "ts_renamed.pdf"
        job.save(update_fields=["name"])
        job.refresh_from_db()
        assert job.created_at == original_created_at


# ---------------------------------------------------------------------------
# Celery task behaviour
# ---------------------------------------------------------------------------


class TestProcessJobTaskBehavior:
    """Integration tests for apps/jobs/tasks.process_job_task."""

    def _make_pdf_bytes(self) -> bytes:
        import io

        from pypdf import PageObject, PdfWriter

        buf = io.BytesIO()
        w = PdfWriter()
        w.add_page(PageObject.create_blank_page(width=612, height=792))
        w.write(buf)
        return buf.getvalue()

    def test_task_sets_status_to_error_on_missing_job(self):
        """Calling the task with an unknown job ID should return silently."""
        from apps.jobs.tasks import process_job_task

        # Should not raise
        process_job_task("00000000-0000-0000-0000-000000000000")

    def test_task_processes_job_without_option(self):
        """A job without a product option returns to pending after metadata extraction."""
        from django.core.files.base import ContentFile

        from apps.jobs.models import PrintJob
        from apps.jobs.tasks import process_job_task

        job = PrintJob.objects.create(name="notmpl.pdf")
        job.file.save("notmpl.pdf", ContentFile(self._make_pdf_bytes()), save=True)
        process_job_task(str(job.pk))
        job.refresh_from_db()
        assert job.status == PrintJob.Status.PENDING

    def test_task_processes_job_with_option(self):
        """A job with a product option should reach IMPOSED status after task execution."""
        from django.core.files.base import ContentFile

        from apps.jobs.models import PrintJob
        from apps.jobs.tasks import process_job_task

        product, profile, stock = _make_product_with_option(
            "2-up test", final_w=252, final_h=144, columns=2, rows=1
        )
        job = PrintJob.objects.create(
            name="withoption.pdf",
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
            uses_product_option=True,
        )
        job.file.save("withtmpl.pdf", ContentFile(self._make_pdf_bytes()), save=True)
        process_job_task(str(job.pk))
        job.refresh_from_db()
        assert job.status == PrintJob.Status.IMPOSED
        assert job.imposed_file

    def test_task_imposes_before_generating_thumbnail(self, monkeypatch):
        """Imposition commits IMPOSED status before thumbnail generation runs."""
        from django.core.files.base import ContentFile

        from apps.jobs import services as job_services
        from apps.jobs.models import PrintJob
        from apps.jobs.tasks import process_job_task

        product, profile, stock = _make_product_with_option(
            "Order check", final_w=252, final_h=144, columns=2, rows=1
        )
        job = PrintJob.objects.create(
            name="order.pdf",
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
            uses_product_option=True,
        )
        job.file.save("order.pdf", ContentFile(self._make_pdf_bytes()), save=True)

        events = []
        real_impose = job_services.impose_job_to_storage

        def fake_impose(j, *args, **kwargs):
            events.append("impose")
            return real_impose(j, *args, **kwargs)

        def fake_thumb(j):
            events.append("thumbnail")
            db_status = PrintJob.objects.values_list("status", flat=True).get(pk=j.pk)
            assert db_status == PrintJob.Status.IMPOSED
            return True

        monkeypatch.setattr(job_services, "impose_job_to_storage", fake_impose)
        monkeypatch.setattr(job_services, "generate_job_thumbnail", fake_thumb)

        process_job_task(str(job.pk))
        assert events == ["impose", "thumbnail"]

    def test_task_keeps_imposed_status_when_thumbnail_fails(self, monkeypatch):
        """A thumbnail exception must never revert IMPOSED status to ERROR."""
        from django.core.files.base import ContentFile

        from apps.jobs import services as job_services
        from apps.jobs.models import PrintJob
        from apps.jobs.tasks import process_job_task

        product, profile, stock = _make_product_with_option(
            "Thumb fail check", final_w=252, final_h=144, columns=2, rows=1
        )
        job = PrintJob.objects.create(
            name="thumbfail.pdf",
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
            uses_product_option=True,
        )
        job.file.save("thumbfail.pdf", ContentFile(self._make_pdf_bytes()), save=True)

        def boom(_job):
            raise RuntimeError("pdftoppm crashed")

        monkeypatch.setattr(job_services, "generate_job_thumbnail", boom)

        process_job_task(str(job.pk))
        job.refresh_from_db()
        assert job.status == PrintJob.Status.IMPOSED
        assert job.imposed_file
        assert job.error_message == ""


# ---------------------------------------------------------------------------
# Upload view security: file size limit
# ---------------------------------------------------------------------------


class TestUploadFileSizeLimit:
    """The upload view must reject files that exceed MAX_PDF_UPLOAD_BYTES."""

    def test_oversized_pdf_rejected(self, client, user, settings):
        """Files larger than MAX_PDF_UPLOAD_BYTES should return HTTP 400."""
        from django.core.files.uploadedfile import SimpleUploadedFile

        client.force_login(user)
        settings.MAX_PDF_UPLOAD_BYTES = 10  # very small limit for the test

        f = SimpleUploadedFile(
            "big.pdf",
            b"%PDF-1.4 " + b"X" * 20,  # 29 bytes > 10
            content_type="application/pdf",
        )
        from django.urls import reverse

        response = client.post(reverse("jobs:upload"), {"file": f})
        assert response.status_code == 400


# ---------------------------------------------------------------------------
# 30-day purge
# ---------------------------------------------------------------------------


class TestPurgeUnsavedJobs:
    def _make_job(self, *, name, is_saved=False, days_ago=0):
        from datetime import timedelta

        from django.utils import timezone

        from apps.jobs.models import PrintJob

        job = PrintJob.objects.create(name=name, is_saved=is_saved)
        if days_ago:
            PrintJob.objects.filter(pk=job.pk).update(
                created_at=timezone.now() - timedelta(days=days_ago)
            )
            job.refresh_from_db()
        return job

    def test_deletes_old_unsaved_keeps_saved_and_recent(self):
        from apps.jobs.models import PrintJob
        from apps.jobs.services import purge_unsaved_jobs

        old = self._make_job(name="old.pdf", days_ago=45)
        saved = self._make_job(name="saved.pdf", is_saved=True, days_ago=45)
        recent = self._make_job(name="recent.pdf", days_ago=5)

        result = purge_unsaved_jobs(days=30)
        assert result["deleted"] == 1
        assert result["dry_run"] is False

        assert not PrintJob.objects.filter(pk=old.pk).exists()
        assert PrintJob.objects.filter(pk=saved.pk).exists()
        assert PrintJob.objects.filter(pk=recent.pk).exists()

    def test_dry_run_does_not_delete(self):
        from apps.jobs.models import PrintJob
        from apps.jobs.services import purge_unsaved_jobs

        job = self._make_job(name="old.pdf", days_ago=40)
        result = purge_unsaved_jobs(days=30, dry_run=True)
        assert result["count"] == 1
        assert result["deleted"] == 0
        assert PrintJob.objects.filter(pk=job.pk).exists()

    def test_management_command(self, capsys):
        from django.core.management import call_command

        from apps.jobs.models import PrintJob

        self._make_job(name="stale.pdf", days_ago=90)
        call_command("purge_old_jobs", "--days", "30")
        captured = capsys.readouterr()
        assert "Deleted 1 job" in captured.out
        assert not PrintJob.objects.filter(name="stale.pdf").exists()


# ---------------------------------------------------------------------------
# Job list search + thumbnails
# ---------------------------------------------------------------------------


class TestJobListSearch:
    def test_requires_login(self, client):
        response = client.get(reverse("jobs:list"))
        assert response.status_code == 302

    def test_search_filters_by_name(self, client, user):
        from apps.jobs.models import PrintJob

        client.force_login(user)
        PrintJob.objects.create(name="Spring postcard.pdf", owner=user)
        PrintJob.objects.create(name="Sunday bulletin.pdf", owner=user)

        response = client.get(reverse("jobs:list"), {"q": "postcard"})
        assert response.status_code == 200
        names = [j.name for j in response.context["jobs"]]
        assert names == ["Spring postcard.pdf"]
        assert response.context["search_query"] == "postcard"

    def test_search_also_filters_saved_jobs(self, client, user):
        from apps.jobs.models import PrintJob

        client.force_login(user)
        PrintJob.objects.create(name="Keep me.pdf", owner=user, is_saved=True)
        PrintJob.objects.create(name="Other saved.pdf", owner=user, is_saved=True)

        response = client.get(reverse("jobs:list"), {"q": "Keep"})
        saved_names = [j.name for j in response.context["saved_jobs"]]
        assert saved_names == ["Keep me.pdf"]


class TestJobThumbnail:
    def _pdf_bytes(self) -> bytes:
        import io

        from pypdf import PageObject, PdfWriter

        buf = io.BytesIO()
        w = PdfWriter()
        w.add_page(PageObject.create_blank_page(width=612, height=792))
        w.write(buf)
        return buf.getvalue()

    def test_generate_thumbnail_from_pdf(self):
        from django.core.files.base import ContentFile

        from apps.jobs.models import PrintJob
        from apps.jobs.services import generate_job_thumbnail

        job = PrintJob.objects.create(name="thumb.pdf")
        job.file.save("thumb.pdf", ContentFile(self._pdf_bytes()), save=True)
        ok = generate_job_thumbnail(job)
        assert ok is True
        job.refresh_from_db()
        assert job.thumbnail
        assert job.thumbnail.size > 0

    def test_thumbnail_view_serves_jpeg(self, client, user):
        from django.core.files.base import ContentFile

        from apps.jobs.models import PrintJob

        client.force_login(user)
        job = PrintJob.objects.create(name="view.pdf", owner=user)
        job.file.save("view.pdf", ContentFile(self._pdf_bytes()), save=True)
        from apps.jobs.tasks import generate_job_thumbnail_task

        generate_job_thumbnail_task("jobs", str(job.pk))
        response = client.get(reverse("jobs:thumbnail", kwargs={"pk": job.pk}))
        assert response.status_code == 200
        assert response["Content-Type"] == "image/jpeg"

    def test_process_job_creates_thumbnail(self):
        from django.core.files.base import ContentFile

        from apps.jobs.models import PrintJob
        from apps.jobs.tasks import process_job_task

        job = PrintJob.objects.create(name="task-thumb.pdf")
        job.file.save("task-thumb.pdf", ContentFile(self._pdf_bytes()), save=True)
        process_job_task(str(job.pk))
        job.refresh_from_db()
        assert job.thumbnail

    def test_thumbnail_missing_returns_404(self, client, user):
        from apps.jobs.models import PrintJob

        client.force_login(user)
        job = PrintJob.objects.create(name="empty.pdf", owner=user)
        response = client.get(reverse("jobs:thumbnail", kwargs={"pk": job.pk}))
        assert response.status_code == 404

    def test_job_thumb_placeholder_fallback(self, client, user):
        from django.core.files.base import ContentFile

        from apps.jobs.models import PrintJob

        client.force_login(user)
        no_file_job = PrintJob.objects.create(name="no-file.pdf", owner=user)
        with_file_job = PrintJob.objects.create(name="has-file.pdf", owner=user)
        with_file_job.file.save(
            "has-file.pdf", ContentFile(self._pdf_bytes()), save=True
        )

        html = client.get(reverse("jobs:list")).content.decode()
        no_file_thumb_url = reverse("jobs:thumbnail", kwargs={"pk": no_file_job.pk})
        with_file_thumb_url = reverse("jobs:thumbnail", kwargs={"pk": with_file_job.pk})

        # Job without any source/imposed/thumbnail file skips the guaranteed-404 <img>.
        assert no_file_thumb_url not in html
        # Job with a file includes the thumbnail <img> plus an onerror fallback to the SVG placeholder.
        assert with_file_thumb_url in html
        assert "this.nextElementSibling.classList.remove('hidden')" in html


class TestJobDetailPreviewAndPolling:
    """Regression tests for PDF.js double-fetch prevention and fast-start HTMX polling."""

    def test_job_detail_no_duplicate_pdf_preview_init(self, client, user):
        from pathlib import Path

        from django.core.files.base import ContentFile

        from apps.jobs.models import PrintJob

        # Static template guard across the entire templates/ tree
        templates_root = Path(__file__).resolve().parents[2] / "templates"
        for tpl in templates_root.rglob("*.html"):
            text = tpl.read_text(encoding="utf-8")
            assert 'x-init="init()"' not in text, f"Duplicate x-init in {tpl}"

        client.force_login(user)
        job = PrintJob.objects.create(
            name="preview-test.pdf",
            owner=user,
            status=PrintJob.Status.IMPOSED,
        )
        job.imposed_file.save(
            "preview-test_imposed.pdf", ContentFile(_make_minimal_pdf()), save=True
        )
        html = client.get(
            reverse("jobs:detail", kwargs={"pk": job.pk})
        ).content.decode()
        assert 'x-data="pdfPreview(' in html
        assert 'x-init="init()"' not in html
        assert "this._initStarted" in html

    def test_job_detail_fast_backoff_polling(self, client, user):
        from apps.jobs.models import PrintJob

        client.force_login(user)
        pending = PrintJob.objects.create(
            name="pending.pdf", owner=user, status=PrintJob.Status.PENDING
        )
        pending_html = client.get(
            reverse("jobs:detail", kwargs={"pk": pending.pk})
        ).content.decode()
        assert 'hx-trigger="poll-job"' not in pending_html

        product, profile, stock = _make_product_with_option(
            "Polling Product", final_w=252, final_h=144
        )
        pending.product = product
        pending.cutter_profile = profile
        pending.paper_stock = stock
        pending.uses_product_option = True
        pending.save()
        pending_html = client.get(
            reverse("jobs:detail", kwargs={"pk": pending.pk})
        ).content.decode()
        assert 'hx-trigger="every 2s"' not in pending_html
        assert 'hx-trigger="poll-job"' in pending_html
        assert "[300, 600, 1200, 2000]" in pending_html

        imposed = PrintJob.objects.create(
            name="done.pdf", owner=user, status=PrintJob.Status.IMPOSED
        )
        imposed_html = client.get(
            reverse("jobs:detail", kwargs={"pk": imposed.pk})
        ).content.decode()
        assert 'hx-trigger="poll-job"' not in imposed_html


class TestJobPreviewCaching:
    """Verify JobPreviewView serves private caching headers and supports ETag/304."""

    def test_preview_private_cache_etag_and_304(self, client, user):
        from pathlib import Path

        from django.core.files.base import ContentFile

        from apps.jobs.models import PrintJob

        client.force_login(user)
        job = PrintJob.objects.create(
            name="cached.pdf",
            owner=user,
            status=PrintJob.Status.IMPOSED,
        )
        job.imposed_file.save(
            "cached_imposed.pdf", ContentFile(_make_minimal_pdf()), save=True
        )
        preview_url = reverse("jobs:preview", kwargs={"pk": job.pk})

        # Unversioned request: private, no-cache (never public), with ETag & Last-Modified
        resp_unversioned = client.get(preview_url)
        assert resp_unversioned.status_code == 200
        cc_unv = resp_unversioned["Cache-Control"].lower()
        assert "private" in cc_unv
        assert "public" not in cc_unv
        assert "no-cache" in cc_unv
        etag = resp_unversioned["ETag"]
        assert etag
        assert resp_unversioned["Last-Modified"]

        # Versioned (?v=...) request: private, max-age=300 (never public)
        resp_versioned = client.get(f"{preview_url}?v=12345")
        assert resp_versioned.status_code == 200
        cc_ver = resp_versioned["Cache-Control"].lower()
        assert "private" in cc_ver
        assert "max-age=300" in cc_ver
        assert "public" not in cc_ver
        assert resp_versioned["ETag"] == etag

        # Conditional GET with matching ETag returns 304 Not Modified and stays private
        resp_304 = client.get(
            f"{preview_url}?v=12345",
            HTTP_IF_NONE_MATCH=etag,
        )
        assert resp_304.status_code == 304
        assert "private" in resp_304["Cache-Control"].lower()
        assert "public" not in resp_304["Cache-Control"].lower()
        assert resp_304["ETag"] == etag

        # Updating the imposed file changes ETag and serves 200 OK even with the old ETag
        new_pdf = _make_minimal_pdf() + b"\n% updated\n"
        job.imposed_file.delete(save=False)
        job.imposed_file.save("cached_imposed.pdf", ContentFile(new_pdf), save=True)
        resp_updated = client.get(
            f"{preview_url}?v=12346",
            HTTP_IF_NONE_MATCH=etag,
        )
        assert resp_updated.status_code == 200
        assert resp_updated["ETag"] != etag

        # Missing file on disk returns 404 even when If-None-Match is sent
        Path(job.imposed_file.path).unlink()
        resp_missing = client.get(
            f"{preview_url}?v=12346",
            HTTP_IF_NONE_MATCH=resp_updated["ETag"],
        )
        assert resp_missing.status_code == 404


class TestJobsApiUpload:
    def test_upload_requires_auth(self, client):
        pdf = SimpleUploadedFile(
            "sample.pdf", _make_minimal_pdf(), content_type="application/pdf"
        )
        response = client.post("/api/jobs/upload", {"file": pdf})
        assert response.status_code == 401

    def test_upload_sets_printer_profile_override(
        self, client, api_auth_headers, monkeypatch
    ):
        from apps.jobs.models import PrintJob
        from apps.routing.models import PrinterProfile

        monkeypatch.setattr(
            "apps.jobs.tasks.process_job_task.delay", lambda *a, **kw: None
        )
        profile = PrinterProfile.objects.create(
            name="API Profile", printer_queue="fiery_hold"
        )
        product, cutter, stock = _make_product_with_option(
            "API Product", final_w=252, final_h=144
        )
        pdf = SimpleUploadedFile(
            "sample.pdf", _make_minimal_pdf(), content_type="application/pdf"
        )
        response = client.post(
            f"/api/jobs/upload?product_id={product.pk}"
            f"&cutter_profile_id={cutter.pk}&paper_stock_id={stock.pk}"
            f"&printer_profile_id={profile.pk}",
            {"file": pdf, "name": "sample.pdf"},
            **api_auth_headers,
        )
        assert response.status_code == 200
        job = PrintJob.objects.get(pk=response.json()["id"])
        assert job.printer_profile_id == profile.pk

    def test_upload_with_option_resolves_job_spec(
        self, client, api_auth_headers, monkeypatch
    ):
        from apps.jobs.models import PrintJob
        from apps.routing.models import PrinterProfile

        monkeypatch.setattr(
            "apps.jobs.tasks.process_job_task.delay", lambda *a, **kw: None
        )
        profile = PrinterProfile.objects.create(
            name="Option Upload Profile", printer_queue="fiery_hold"
        )
        product, cutter, stock = _make_product_with_option(
            "Upload API Product",
            final_w=252,
            final_h=144,
            columns=3,
            rows=8,
        )
        pdf = SimpleUploadedFile(
            "sample.pdf", _make_minimal_pdf(), content_type="application/pdf"
        )
        response = client.post(
            f"/api/jobs/upload?product_id={product.pk}"
            f"&cutter_profile_id={cutter.pk}&paper_stock_id={stock.pk}"
            f"&printer_profile_id={profile.pk}",
            {"file": pdf, "name": "sample.pdf"},
            **api_auth_headers,
        )
        assert response.status_code == 200
        job = PrintJob.objects.get(pk=response.json()["id"])
        assert job.product_id == product.pk
        assert job.cutter_profile_id == cutter.pk
        assert job.job_spec["geometry"]["sheet_width"] == 936.0
        assert job.job_spec["print"]["printer_profile_name"] == profile.name


class TestEffectiveGeometryInJobUI:
    def test_upload_product_card_uses_product_final_size(self, client, user):
        """The upload picker labels products with their final cut dimensions."""
        from decimal import Decimal

        from apps.impose.models import Product

        Product.objects.create(
            name="Drift Card",
            final_width=Decimal("396"),
            final_height=Decimal("612"),
        )
        client.force_login(user)
        body = client.get(reverse("jobs:upload")).content.decode()
        assert "5.5 × 8.5 in" in body
        assert "0.0139" not in body

    def test_job_detail_preview_and_paper_size_use_profile_geometry(self, client, user):
        from decimal import Decimal

        from django.core.files.base import ContentFile

        from apps.cutter.models import CutterProfile
        from apps.estimates.models import PaperStock
        from apps.impose.models import Product, Size
        from apps.jobs.models import PrintJob

        cut, _ = Size.objects.get_or_create(
            width=Decimal("396"), height=Decimal("612"), defaults={"name": "Detail Cut"}
        )
        sheet = Size.objects.get(width=Decimal("936.000"), height=Decimal("1368.000"))
        profile = CutterProfile.objects.create(
            name="Detail Cutter",
            sheet_size=sheet,
            cut_size=cut,
            bleed=9,
            columns=2,
            rows=2,
        )
        product = Product.objects.create(
            name="Detail Product",
            final_width=Decimal("396"),
            final_height=Decimal("612"),
        )
        stock = PaperStock.objects.get(key="13x19-60-omnilux")
        job = PrintJob.objects.create(
            name="geometry.pdf",
            owner=user,
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
            uses_product_option=True,
            status=PrintJob.Status.IMPOSED,
        )
        job.imposed_file.save(
            "geometry_imposed.pdf", ContentFile(_make_minimal_pdf()), save=True
        )
        client.force_login(user)
        html = client.get(
            reverse("jobs:detail", kwargs={"pk": job.pk})
        ).content.decode()
        assert "cut_w_pt: 396.0, cut_h_pt: 612.0" in html
        assert "bleed_pt: 9.0, columns: 2, rows: 2" in html
        assert "13 × 19 in" in html

    def test_job_detail_create_product_link_points_to_admin_add(self, client, user):
        from apps.jobs.models import PrintJob

        job = PrintJob.objects.create(name="no-options.pdf", owner=user)
        client.force_login(user)
        html = client.get(
            reverse("jobs:detail", kwargs={"pk": job.pk})
        ).content.decode()
        assert reverse("admin:impose_product_add") in html
        assert "Create a product" in html
