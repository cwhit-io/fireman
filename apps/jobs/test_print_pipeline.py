from io import BytesIO
from unittest.mock import Mock, patch

import pytest
from django.template.loader import get_template
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject, NumberObject, RectangleObject
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from apps.cutter.models import CutterProfile
from apps.impose import services
from apps.impose.services import profile_imposition_target
from core.pdf_utils import validate_pdf_file

from . import preflight
from .models import PrintJob
from .services import run_preflight_for_job
from .tasks import process_job_task


@pytest.mark.django_db
def test_prints_barcode_reflects_duplo_zone_placement():
    from decimal import Decimal

    good = CutterProfile.objects.create(
        name="Good Barcode Layout",
        duplo_code="006",
        sheet_width=Decimal("936"),
        sheet_height=Decimal("1368"),
        cut_width=Decimal("288"),
        cut_height=Decimal("432"),
        bleed=Decimal("0"),
        margin_top=Decimal("36"),
        margin_right=Decimal("36"),
        margin_bottom=Decimal("36"),
        margin_left=Decimal("36"),
        columns=2,
        rows=2,
        print_barcode=True,
    )
    bad = CutterProfile.objects.create(
        name="No Lead Waste Layout",
        duplo_code="006",
        sheet_width=Decimal("936"),
        sheet_height=Decimal("1368"),
        cut_width=Decimal("432"),
        cut_height=Decimal("648"),
        bleed=Decimal("9"),
        columns=2,
        rows=2,
        print_barcode=True,
    )
    disabled = CutterProfile.objects.create(
        name="Disabled Barcode Layout",
        duplo_code="006",
        sheet_width=Decimal("936"),
        sheet_height=Decimal("1368"),
        cut_width=Decimal("288"),
        cut_height=Decimal("432"),
        bleed=Decimal("0"),
        margin_top=Decimal("36"),
        margin_right=Decimal("36"),
        margin_bottom=Decimal("36"),
        margin_left=Decimal("36"),
        columns=2,
        rows=2,
        print_barcode=False,
    )
    good_job = PrintJob.objects.create(
        name="good.pdf", cutter_profile=good, uses_product_option=True
    )
    bad_job = PrintJob.objects.create(
        name="bad.pdf", cutter_profile=bad, uses_product_option=True
    )
    disabled_job = PrintJob.objects.create(
        name="disabled.pdf", cutter_profile=disabled, uses_product_option=True
    )
    assert good_job.prints_barcode is True
    assert bad_job.prints_barcode is False
    assert disabled_job.prints_barcode is False


def pdf(w):
    out = BytesIO()
    w.write(out)
    return out.getvalue()


def _unsaved_profile(sheet_w=500, sheet_h=500, cut_w=None, cut_h=None, **kwargs):
    return CutterProfile(
        name="Unsaved Cutter",
        sheet_width=sheet_w,
        sheet_height=sheet_h,
        cut_width=cut_w,
        cut_height=cut_h,
        bleed=0,
        columns=kwargs.pop("columns", 1),
        rows=kwargs.pop("rows", 1),
    )


def _unsaved_target(**kwargs):
    """Unsaved CutterProfile exposed through the option-impose target shim."""
    return profile_imposition_target(_unsaved_profile(**kwargs))


def test_empty():
    data = pdf(PdfWriter())
    assert not validate_pdf_file(BytesIO(data))[0]
    with pytest.raises(ValueError, match="Input PDF contains no pages"):
        services.impose_from_template(
            _unsaved_target(),
            BytesIO(data),
            BytesIO(),
        )


@pytest.mark.parametrize(
    "angle,dimensions", [(450, (160, 360)), (180, (360, 160)), (270, (160, 360))]
)
def test_form(angle, dimensions):
    page = PdfWriter().add_blank_page(200, 100)
    page.rotation = angle
    page[NameObject("/UserUnit")] = NumberObject(2)
    page.trimbox = RectangleObject((10, 10, 190, 90))
    assert services.detect_source_trim(page) == (*dimensions, 20, 20)
    form = services._page_to_form_xobject(
        PdfWriter(), page, 20, 20, *dimensions
    ).get_object()
    assert tuple(form["/BBox"]) == (10, 10, 190, 90)
    assert abs(form["/Matrix"][0]) + abs(form["/Matrix"][1]) == 2


def test_bleed_and_rotation():
    w = PdfWriter()
    p = w.add_blank_page(400, 200)
    p.trimbox = p.bleedbox = RectangleObject((0, 0, 400, 200))
    assert "R1" in preflight.run_preflight(pdf(w), 400, 200).rules_triggered
    p.bleedbox = RectangleObject((-10, -10, 410, 210))
    rules = preflight.run_preflight(pdf(w), 100, 200).rules_triggered
    assert {"R5_ROTATED", "R5", "R1"} <= set(rules)
    assert "R6" in preflight.run_preflight(pdf(w), 100, 500).rules_triggered


def test_nested_image_and_safe_zone():
    out = BytesIO()
    c = Canvas(out, pagesize=(400, 200))
    c.beginForm("photo")
    c.drawImage(ImageReader(Image.new("RGB", (100, 100))), 0, 0, 36, 36)
    c.endForm()
    c.saveState()
    c.scale(2, 2)
    c.doForm("photo")
    c.restoreState()
    c.translate(-90, 0)
    c.drawString(100, 100, "Edge")
    c.save()
    p = PdfReader(out).pages[0]
    assert preflight._detect_rgb_colorspace(p)
    assert preflight._check_image_dpi(p, 400, 200)[0] == 100
    assert preflight._check_safe_zone(p, 100, 200, 6, page_scale=0.5, rotated=True)


@pytest.mark.django_db
def test_pending():
    j = PrintJob.objects.create(page_count=1, page_width=100, page_height=200)
    with patch("apps.jobs.services.generate_job_thumbnail"):
        process_job_task(str(j.pk))
    j.refresh_from_db()
    assert j.status == "pending"
    template = get_template("jobs/job_detail.html").template.source
    content, js = template.split("{% block extra_js %}")
    assert "pdf.min.js" in js and "workerSrc" in js and "destroy()" in js
    assert "pdf.min.js" not in content and "date:'u'" in content
    assert "job.status == 'pending' and job.has_imposition_source" in content


@pytest.mark.parametrize("fail", [True, False])
def test_replace(fail):
    w = PdfWriter()
    w.add_blank_page(400, 200)
    job = Mock(fit_mode="cover")
    job.cutter_profile_id = 1
    job.cutter_profile = _unsaved_profile(
        sheet_w=936, sheet_h=1368, cut_w=200, cut_h=400
    )
    job.file.name = "old.pdf"

    def save(*args, **kwargs):
        job.file.name = "new.pdf"

    job.file.save.side_effect = save
    if fail:
        job.save.side_effect = [OSError(), None]
    run_preflight_for_job(job, pdf(w))
    if fail:
        job.file.storage.delete.assert_not_called()
    else:
        job.file.storage.delete.assert_called_once_with("old.pdf")
        assert (job.page_width, job.page_height) == (200, 400)
