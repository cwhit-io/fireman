"""Option A product/option upload + processing tests (jobs lane).

Covers the derived-option upload flow (web + API), job processing through
``resolve_product_job_spec``, impose/barcode from the CutterProfile, send
resolution, legacy template compatibility, the backfill helper, and
resume-from-snapshot behaviour. All data is created inside the isolated test
database; no customer data is used.
"""

from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.estimates.models import PaperStock
from apps.impose.models import ImpositionTemplate
from apps.jobs.models import PrintJob
from apps.routing.models import PrinterProfile

from .tests import _make_minimal_pdf, _make_product_with_option, _make_template

pytestmark = pytest.mark.django_db


def _pdf(name="option.pdf"):
    return SimpleUploadedFile(name, _make_minimal_pdf(), content_type="application/pdf")


def _option_value(profile, stock):
    return f"{profile.pk}:{stock.pk}"


# ---------------------------------------------------------------------------
# Web upload flow
# ---------------------------------------------------------------------------


class TestProductUploadView:
    def test_upload_page_lists_products_and_option_labels(self, client, user):
        client.force_login(user)
        product, profile, stock = _make_product_with_option(
            "Option Card", final_w=432, final_h=648
        )
        body = client.get(reverse("jobs:upload")).content.decode()
        assert "Option Card" in body
        assert "6 × 9 in" in body
        assert 'name="product_id"' in body
        assert 'name="option"' in body
        # Option label shows crease profile + sheet + paper stock.
        assert profile.name in body
        assert "13 × 19 in sheet" in body
        assert stock.name in body
        assert "no crease" in body
        # The old template picker and paper-size cards are gone.
        assert 'name="template_id"' not in body
        assert 'name="paper_stock_id"' not in body

    def test_upload_product_option_creates_option_job(self, client, user, monkeypatch):
        monkeypatch.setattr(
            "apps.jobs.views.process_job_task.delay", lambda *a, **kw: None
        )
        client.force_login(user)
        product, profile, stock = _make_product_with_option(
            "Option Job", final_w=432, final_h=648, columns=2, rows=2
        )
        # Production keeps templates 1:1 with cutter profiles (template_sync).
        bridge = ImpositionTemplate.objects.create(
            name="Option Job Template", cutter_profile=profile
        )
        response = client.post(
            reverse("jobs:upload"),
            {
                "file": _pdf(),
                "product_id": str(product.pk),
                "option": _option_value(profile, stock),
            },
        )
        assert response.status_code == 302
        job = PrintJob.objects.get()
        assert job.product_id == product.pk
        assert job.cutter_profile_id == profile.pk
        assert job.paper_stock_id == stock.pk
        assert job.uses_product_option is True
        assert job.product_option_label
        assert profile.name in job.product_option_label
        assert stock.name in job.product_option_label
        # JobSpec snapshot resolved through the product option path.
        spec = job.job_spec
        assert spec["template_id"] is None
        assert spec["template_name"] == product.name
        assert spec["geometry"]["sheet_width"] == 936.0
        assert spec["geometry"]["cut_width"] == 432.0
        assert spec["media"]["paper_stock_id"] == stock.pk
        # Transition bridge: the paired template keeps legacy paths working.
        assert job.imposition_template_id == bridge.pk
        assert job.imposition_template.cutter_profile_id == profile.pk

    def test_upload_rejects_option_of_another_product(self, client, user, monkeypatch):
        monkeypatch.setattr(
            "apps.jobs.views.process_job_task.delay", lambda *a, **kw: None
        )
        client.force_login(user)
        product, profile, stock = _make_product_with_option(
            "Right Product", final_w=432, final_h=648
        )
        other, other_profile, _ = _make_product_with_option(
            "Wrong Product", final_w=396, final_h=612
        )
        response = client.post(
            reverse("jobs:upload"),
            {
                "file": _pdf(),
                "product_id": str(product.pk),
                "option": _option_value(other_profile, stock),
            },
        )
        assert response.status_code == 400
        assert not PrintJob.objects.exists()

    def test_upload_requires_option(self, client, user, monkeypatch):
        monkeypatch.setattr(
            "apps.jobs.views.process_job_task.delay", lambda *a, **kw: None
        )
        client.force_login(user)
        product, profile, stock = _make_product_with_option(
            "No Option Picked", final_w=432, final_h=648
        )
        response = client.post(
            reverse("jobs:upload"),
            {"file": _pdf(), "product_id": str(product.pk), "option": ""},
        )
        assert response.status_code == 400
        assert not PrintJob.objects.exists()

    def test_upload_product_without_selection_rejected(self, client, user):
        client.force_login(user)
        response = client.post(reverse("jobs:upload"), {"file": _pdf()})
        assert response.status_code == 400

    def test_legacy_template_post_still_works(self, client, user, monkeypatch):
        """Transition: template_id posts keep creating legacy jobs."""
        monkeypatch.setattr(
            "apps.jobs.views.process_job_task.delay", lambda *a, **kw: None
        )
        client.force_login(user)
        tmpl = _make_template(
            name="Legacy Still Works", sheet_w=936, sheet_h=1368, columns=1, rows=1
        )
        response = client.post(
            reverse("jobs:upload"), {"file": _pdf(), "template_id": str(tmpl.pk)}
        )
        assert response.status_code == 302
        job = PrintJob.objects.get()
        assert job.imposition_template_id == tmpl.pk
        assert job.uses_product_option is False
        # Display/curation reference fields are backfilled without switching
        # the job onto the product resolution path.
        assert job.cutter_profile_id == tmpl.cutter_profile_id


# ---------------------------------------------------------------------------
# API upload
# ---------------------------------------------------------------------------


class TestProductApiUpload:
    def test_api_upload_product_option(self, client, api_auth_headers, monkeypatch):
        monkeypatch.setattr(
            "apps.jobs.tasks.process_job_task.delay", lambda *a, **kw: None
        )
        product, profile, stock = _make_product_with_option(
            "Api Option", final_w=432, final_h=648
        )
        response = client.post(
            f"/api/jobs/upload?product_id={product.pk}"
            f"&cutter_profile_id={profile.pk}&paper_stock_id={stock.pk}",
            {"file": _pdf("api.pdf"), "name": "api.pdf"},
            **api_auth_headers,
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["product_id"] == product.pk
        assert payload["cutter_profile_id"] == profile.pk
        assert payload["uses_product_option"] is True
        assert payload["product_option_label"]
        job = PrintJob.objects.get(pk=payload["id"])
        assert job.uses_product_option is True
        assert job.job_spec["geometry"]["cut_width"] == 432.0
        assert job.job_spec["media"]["paper_stock_id"] == stock.pk

    def test_api_upload_product_requires_full_option(
        self, client, api_auth_headers, monkeypatch
    ):
        monkeypatch.setattr(
            "apps.jobs.tasks.process_job_task.delay", lambda *a, **kw: None
        )
        product, profile, stock = _make_product_with_option(
            "Api Incomplete", final_w=432, final_h=648
        )
        response = client.post(
            f"/api/jobs/upload?product_id={product.pk}",
            {"file": _pdf("api.pdf")},
            **api_auth_headers,
        )
        assert response.status_code == 400

    def test_api_upload_rejects_invalid_pairing(
        self, client, api_auth_headers, monkeypatch
    ):
        monkeypatch.setattr(
            "apps.jobs.tasks.process_job_task.delay", lambda *a, **kw: None
        )
        product, profile, stock = _make_product_with_option(
            "Api Pairing", final_w=432, final_h=648
        )
        wrong_stock = PaperStock.objects.get(key="8.5x11-60-omnilux")
        response = client.post(
            f"/api/jobs/upload?product_id={product.pk}"
            f"&cutter_profile_id={profile.pk}&paper_stock_id={wrong_stock.pk}",
            {"file": _pdf("api.pdf")},
            **api_auth_headers,
        )
        assert response.status_code == 400
        assert not PrintJob.objects.exists()

    def test_api_legacy_template_upload_still_works(
        self, client, api_auth_headers, monkeypatch
    ):
        monkeypatch.setattr(
            "apps.jobs.tasks.process_job_task.delay", lambda *a, **kw: None
        )
        tmpl = _make_template(
            name="Api Legacy", sheet_w=936, sheet_h=1368, columns=1, rows=1
        )
        response = client.post(
            f"/api/jobs/upload?template_id={tmpl.pk}",
            {"file": _pdf("api.pdf"), "name": "api.pdf"},
            **api_auth_headers,
        )
        assert response.status_code == 200
        job = PrintJob.objects.get(pk=response.json()["id"])
        assert job.imposition_template_id == tmpl.pk
        assert job.uses_product_option is False


# ---------------------------------------------------------------------------
# Resolution + processing
# ---------------------------------------------------------------------------


class TestProductJobResolution:
    def test_resolve_job_spec_for_job_uses_product_path(self):
        from apps.jobs.services import resolve_job_spec_for_job

        product, profile, stock = _make_product_with_option(
            "Resolve Product", final_w=432, final_h=648, columns=2, rows=2
        )
        job = PrintJob.objects.create(
            name="resolve.pdf",
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
            uses_product_option=True,
        )
        spec = resolve_job_spec_for_job(job)
        assert spec.template_id is None
        assert spec.template_name == product.name
        assert spec.geometry.cut_width == 432.0
        assert spec.geometry.columns == 2
        assert spec.media.paper_stock_id == stock.pk

    def test_resolve_job_spec_for_job_legacy_path_unchanged(self):
        from apps.jobs.services import resolve_job_spec_for_job

        tmpl = _make_template(
            name="Resolve Legacy", sheet_w=936, sheet_h=1368, columns=3, rows=1
        )
        job = PrintJob.objects.create(name="legacy.pdf", imposition_template=tmpl)
        spec = resolve_job_spec_for_job(job)
        assert spec.template_id == tmpl.pk
        assert spec.geometry.columns == 3

    def test_print_settings_follow_mapped_printer_profile(self):
        from apps.jobs.services import resolve_job_spec_for_job

        product, profile, stock = _make_product_with_option(
            "Mapped Profile", final_w=432, final_h=648
        )
        printer = PrinterProfile.objects.create(
            name="Mapped Preset", paper_stock=stock, printer_queue="fiery_hold"
        )
        job = PrintJob.objects.create(
            name="mapped.pdf",
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
            uses_product_option=True,
        )
        spec = resolve_job_spec_for_job(job)
        assert spec.print.source == "printer_profile"
        assert spec.print.printer_profile_id == printer.pk

    def test_print_settings_fall_back_to_paper_stock_preset(self):
        from apps.jobs.services import resolve_job_spec_for_job

        product, profile, stock = _make_product_with_option(
            "Stock Preset", final_w=432, final_h=648
        )
        job = PrintJob.objects.create(
            name="stockpreset.pdf",
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
            uses_product_option=True,
        )
        spec = resolve_job_spec_for_job(job)
        # No PrinterProfile is mapped to this stock in the test database.
        assert spec.print.source == "paper_stock"
        assert spec.print.printer_queue == stock.printer_queue

    def test_process_job_task_imposes_product_job_from_profile(
        self, client, user, monkeypatch
    ):
        """End-to-end: product upload -> process -> imposed from CutterProfile."""
        monkeypatch.setattr(
            "apps.jobs.views.process_job_task.delay", lambda *a, **kw: None
        )
        client.force_login(user)
        product, profile, stock = _make_product_with_option(
            "Impose Product", final_w=432, final_h=648, columns=2, rows=2
        )
        profile.duplo_code = "049"
        profile.barcode_x = Decimal("14.184")
        profile.barcode_y = Decimal("14.184")
        profile.barcode_width = Decimal("57.6")
        profile.barcode_height = Decimal("18")
        profile.save()
        response = client.post(
            reverse("jobs:upload"),
            {
                "file": _pdf("impose.pdf"),
                "product_id": str(product.pk),
                "option": _option_value(profile, stock),
            },
        )
        assert response.status_code == 302
        job = PrintJob.objects.get()

        from apps.jobs.tasks import process_job_task

        process_job_task(str(job.pk))
        job.refresh_from_db()
        assert job.status == PrintJob.Status.IMPOSED
        assert job.imposed_file
        assert job.imposed_file.name.endswith("_049_imposed.pdf")

        from io import BytesIO

        from pypdf import PdfReader

        with job.imposed_file.open("rb") as fh:
            reader = PdfReader(BytesIO(fh.read()))
        page = reader.pages[0]
        assert float(page.mediabox.width) == pytest.approx(936.0)
        assert float(page.mediabox.height) == pytest.approx(1368.0)
        # Barcode stamped from the CutterProfile geometry.
        content = page.get_contents().get_data()
        assert b"57.600 0 0 18.000 14.184 14.184 cm" in content

    def test_process_job_task_product_job_without_bridge_template(
        self, client, user, monkeypatch
    ):
        """Product jobs still impose when no legacy template is paired."""
        monkeypatch.setattr(
            "apps.jobs.views.process_job_task.delay", lambda *a, **kw: None
        )
        client.force_login(user)
        product, profile, stock = _make_product_with_option(
            "No Bridge", final_w=432, final_h=648
        )
        response = client.post(
            reverse("jobs:upload"),
            {
                "file": _pdf("nobridge.pdf"),
                "product_id": str(product.pk),
                "option": _option_value(profile, stock),
            },
        )
        assert response.status_code == 302
        job = PrintJob.objects.get()
        job.imposition_template = None
        job.save(update_fields=["imposition_template"])

        from apps.jobs.tasks import process_job_task

        process_job_task(str(job.pk))
        job.refresh_from_db()
        assert job.status == PrintJob.Status.IMPOSED
        assert job.imposed_file

    def test_preflight_uses_product_cutter_profile_trim(self):
        from django.core.files.base import ContentFile

        from apps.jobs.services import run_preflight_for_job

        product, profile, stock = _make_product_with_option(
            "Preflight Product", final_w=432, final_h=648
        )
        job = PrintJob.objects.create(
            name="preflight.pdf",
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
            uses_product_option=True,
        )
        job.file.save("preflight.pdf", ContentFile(_make_minimal_pdf()), save=True)
        run_preflight_for_job(job)
        job.refresh_from_db()
        assert job.preflight_status

    def test_resume_uses_persisted_snapshot(self):
        """Resend/reprint resolves from the immutable snapshot, not live rows."""
        from apps.impose.jobspec import job_spec_from_job

        product, profile, stock = _make_product_with_option(
            "Snapshot Product", final_w=432, final_h=648
        )
        job = PrintJob.objects.create(
            name="snapshot.pdf",
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
            uses_product_option=True,
        )
        from apps.jobs.services import resolve_and_persist_job_spec

        resolve_and_persist_job_spec(job)
        job.refresh_from_db()
        snapshot = job.job_spec
        assert snapshot["geometry"]["cut_width"] == 432.0

        # Mutating the live product must not change the persisted snapshot.
        product.name = "Renamed Product"
        product.save(update_fields=["name"])
        spec = job_spec_from_job(job, use_snapshot=True)
        assert spec.template_name == "Snapshot Product"
        assert spec.geometry.cut_width == 432.0


# ---------------------------------------------------------------------------
# Detail/list display + stock changes + template conversion
# ---------------------------------------------------------------------------


class TestProductJobViews:
    def _make_product_job(self, user, name="Detail Product"):
        product, profile, stock = _make_product_with_option(
            name, final_w=432, final_h=648
        )
        job = PrintJob.objects.create(
            name="detail.pdf",
            owner=user,
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
            uses_product_option=True,
            product_option_label=f"{profile.name} — no crease, 13 × 19 in sheet — {stock.name}",
            status=PrintJob.Status.IMPOSED,
        )
        return job, product, profile, stock

    def test_detail_shows_product_and_option(self, client, user):
        job, product, profile, stock = self._make_product_job(user)
        client.force_login(user)
        body = client.get(
            reverse("jobs:detail", kwargs={"pk": job.pk})
        ).content.decode()
        assert "Product" in body
        assert product.name in body
        assert "Option" in body
        assert profile.name in body
        assert stock.name in body

    def test_list_shows_product_display(self, client, user):
        job, product, profile, stock = self._make_product_job(user)
        client.force_login(user)
        body = client.get(reverse("jobs:list")).content.decode()
        assert product.name in body

    def test_apply_paper_stock_resolves_through_product_option(
        self, client, user, monkeypatch
    ):
        monkeypatch.setattr(
            "apps.jobs.views.process_job_task.delay", lambda *a, **kw: None
        )
        job, product, profile, stock = self._make_product_job(user)
        other_stock = PaperStock.objects.get(key="13x19-130-finch-cover")
        client.force_login(user)
        response = client.post(
            reverse("jobs:apply_paper_stock", kwargs={"pk": job.pk}),
            {"paper_stock_id": str(other_stock.pk)},
        )
        assert response.status_code == 302
        job.refresh_from_db()
        assert job.paper_stock_id == other_stock.pk
        assert job.job_spec["media"]["paper_stock_id"] == other_stock.pk
        assert other_stock.name in job.product_option_label
        assert job.uses_product_option is True

    def test_apply_paper_stock_rejects_wrong_sheet(self, client, user):
        job, product, profile, stock = self._make_product_job(user)
        wrong = PaperStock.objects.get(key="8.5x11-60-omnilux")
        client.force_login(user)
        response = client.post(
            reverse("jobs:apply_paper_stock", kwargs={"pk": job.pk}),
            {"paper_stock_id": str(wrong.pk)},
        )
        assert response.status_code == 302
        job.refresh_from_db()
        assert job.paper_stock_id == stock.pk

    def test_apply_template_converts_product_job_to_legacy(
        self, client, user, monkeypatch
    ):
        monkeypatch.setattr(
            "apps.jobs.views.process_job_task.delay", lambda *a, **kw: None
        )
        job, product, profile, stock = self._make_product_job(user)
        tmpl = _make_template(
            name="Convert Target", sheet_w=936, sheet_h=1368, columns=1, rows=1
        )
        client.force_login(user)
        response = client.post(
            reverse("jobs:apply_template", kwargs={"pk": job.pk}),
            {"template_id": str(tmpl.pk)},
        )
        assert response.status_code == 302
        job.refresh_from_db()
        assert job.imposition_template_id == tmpl.pk
        assert job.uses_product_option is False
        assert job.product_option_label == ""
        assert job.job_spec["template_id"] == tmpl.pk


# ---------------------------------------------------------------------------
# Resend / send resolution
# ---------------------------------------------------------------------------


class TestProductJobResend:
    def _make_imposed_product_job(self, user, name="Resend Product"):
        product, profile, stock = _make_product_with_option(
            name, final_w=432, final_h=648
        )
        job = PrintJob.objects.create(
            name="resend.pdf",
            owner=user,
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
            uses_product_option=True,
            status=PrintJob.Status.IMPOSED,
        )
        from django.core.files.base import ContentFile

        job.imposed_file.save(
            "resend_imposed.pdf", ContentFile(_make_minimal_pdf()), save=True
        )
        from apps.jobs.services import resolve_and_persist_job_spec

        resolve_and_persist_job_spec(job)
        job.refresh_from_db()
        return job, product, profile, stock

    def test_resend_uses_snapshot_with_paper_stock_preset(
        self, client, user, monkeypatch
    ):
        """A product option whose stock has no mapped PrinterProfile can send."""
        job, product, profile, stock = self._make_imposed_product_job(user)
        assert job.job_spec["print"]["source"] == "paper_stock"
        sent = {}

        def fake_send(path, preset, **kwargs):
            sent["path"] = path
            sent["job_spec"] = kwargs.get("job_spec")
            return {"fiery_job_id": "123"}

        monkeypatch.setattr("apps.routing.services.send_to_fiery", fake_send)
        client.force_login(user)
        response = client.post(reverse("jobs:resend", kwargs={"pk": job.pk}))
        assert response.status_code == 302
        job.refresh_from_db()
        assert job.status == PrintJob.Status.SENT
        assert sent["job_spec"] is not None
        assert sent["job_spec"].media.paper_stock_id == stock.pk

    def test_resend_without_snapshot_resolves_through_option(
        self, client, user, monkeypatch
    ):
        job, product, profile, stock = self._make_imposed_product_job(user)
        job.job_spec = {}
        job.save(update_fields=["job_spec"])
        monkeypatch.setattr(
            "apps.routing.services.send_to_fiery",
            lambda *a, **kw: {"fiery_job_id": "1"},
        )
        client.force_login(user)
        response = client.post(reverse("jobs:resend", kwargs={"pk": job.pk}))
        assert response.status_code == 302
        job.refresh_from_db()
        assert job.status == PrintJob.Status.SENT
        assert job.job_spec["geometry"]["cut_width"] == 432.0


# ---------------------------------------------------------------------------
# Backfill helper
# ---------------------------------------------------------------------------


class TestProductBackfill:
    def test_backfill_fills_legacy_job_references(self):
        from apps.jobs.product_backfill import backfill_job_product_fields

        product, profile, stock = _make_product_with_option(
            "Backfill Product", final_w=432, final_h=648
        )
        tmpl = ImpositionTemplate.objects.create(
            name="Backfill Template", cutter_profile=profile
        )
        job = PrintJob.objects.create(name="old.pdf", imposition_template=tmpl)
        changed = backfill_job_product_fields(job)
        job.refresh_from_db()
        assert set(changed) >= {"cutter_profile", "product"}
        assert job.cutter_profile_id == profile.pk
        assert job.product_id == product.pk
        assert job.uses_product_option is False
        # Idempotent: a second run changes nothing.
        assert backfill_job_product_fields(job) == []

    def test_backfill_never_touches_product_option_jobs(self):
        from apps.jobs.product_backfill import backfill_job_product_fields

        product, profile, stock = _make_product_with_option(
            "Untouched Product", final_w=432, final_h=648
        )
        job = PrintJob.objects.create(
            name="new.pdf",
            product=product,
            cutter_profile=profile,
            paper_stock=stock,
            uses_product_option=True,
        )
        assert backfill_job_product_fields(job) == []

    def test_backfill_all_jobs_counts(self):
        from apps.jobs.product_backfill import backfill_all_jobs

        product, profile, stock = _make_product_with_option(
            "Counted Product", final_w=432, final_h=648
        )
        tmpl = ImpositionTemplate.objects.create(
            name="Counted Template", cutter_profile=profile
        )
        PrintJob.objects.create(name="old1.pdf", imposition_template=tmpl)
        PrintJob.objects.create(name="old2.pdf", imposition_template=tmpl)
        result = backfill_all_jobs(PrintJob)
        assert result["jobs"] >= 2
        assert result["updated"] >= 2
        assert result["fields"].get("cutter_profile", 0) >= 2

    def test_backfill_skips_jobs_without_template(self):
        from apps.jobs.product_backfill import backfill_job_product_fields

        job = PrintJob.objects.create(name="naked.pdf")
        assert backfill_job_product_fields(job) == []
        job.refresh_from_db()
        assert job.product_id is None
        assert job.cutter_profile_id is None
