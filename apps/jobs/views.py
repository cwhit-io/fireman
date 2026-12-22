import logging
import math

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.files.base import ContentFile
from django.db import models
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.views import View
from django.views.generic import DeleteView, DetailView, ListView

from apps.estimates.models import PaperStock
from apps.impose.image_utils import image_to_contentfile
from apps.impose.jobspec import JobSpecError, job_spec_from_job, resolve_job_spec
from apps.impose.models import ImpositionTemplate, ProductCategory

from .models import PrintJob
from .services import (
    _routing_override_for_job,
    compute_fiery_name,
    validate_pdf_file,
)
from .tasks import process_job_task

logger = logging.getLogger(__name__)


def _apply_job_search(qs, query: str):
    """Filter a PrintJob queryset by name, notes, template, or cutter program."""
    query = (query or "").strip()
    if not query:
        return qs
    return qs.filter(
        models.Q(name__icontains=query)
        | models.Q(notes__icontains=query)
        | models.Q(imposition_template__name__icontains=query)
        | models.Q(imposition_template__cutter_profile__name__icontains=query)
        | models.Q(imposition_template__cutter_profile__duplo_code__icontains=query)
        | models.Q(paper_stock__name__icontains=query)
        | models.Q(paper_stock__key__icontains=query)
        | models.Q(cutter_program__name__icontains=query)
        | models.Q(cutter_program__duplo_code__icontains=query)
    )


def _preview_grid_for_template(template) -> dict | None:
    """Effective geometry for the job-detail cut-line overlay (matches imposition)."""
    if template is None:
        return None
    from apps.impose.jobspec import resolve_geometry

    geometry, _warnings = resolve_geometry(template, validate_fit=False, warn=False)
    if geometry.cut_width is None or geometry.cut_height is None:
        return None
    return {
        "cut_w_pt": float(geometry.cut_width),
        "cut_h_pt": float(geometry.cut_height),
        "sheet_w_pt": float(geometry.sheet_width),
        "sheet_h_pt": float(geometry.sheet_height),
        "bleed_pt": float(geometry.bleed),
        "columns": int(geometry.columns),
        "rows": int(geometry.rows),
    }


def _template_sheet_size(template) -> tuple[float, float] | None:
    if template is None:
        return None
    from apps.impose.jobspec import resolve_geometry

    geometry, _warnings = resolve_geometry(template, validate_fit=False, warn=False)
    return (geometry.sheet_width, geometry.sheet_height)


def _matching_paper_stocks(template):
    sheet = _template_sheet_size(template)
    if sheet is None:
        return PaperStock.objects.none()
    width, height = sheet
    qs = (
        PaperStock.objects.filter(active=True, kind=PaperStock.Kind.SHEET)
        .select_related("sheet_size")
        .order_by("id")
    )
    return qs.filter(
        models.Q(sheet_size__width=width, sheet_size__height=height)
        | models.Q(sheet_size__width=height, sheet_size__height=width)
    )


class JobListView(LoginRequiredMixin, ListView):
    model = PrintJob
    template_name = "jobs/job_list.html"
    context_object_name = "jobs"
    paginate_by = 25

    def get_search_query(self) -> str:
        return self.request.GET.get("q", "").strip()

    def get_queryset(self):
        qs = (
            super()
            .get_queryset()
            .filter(is_saved=False)
            .select_related(
                "imposition_template__sheet_size",
                "imposition_template__cutter_profile",
                "imposition_template__printer_profile",
                "imposition_template__routing_preset",
                "paper_stock",
                "cutter_program",
                "routing_preset",
            )
            .defer(
                "preflight_rules_triggered",
                "preflight_messages",
                "preflight_images",
                "preflight_notes",
            )
        )
        if not self.request.user.is_staff:
            qs = qs.filter(owner=self.request.user)
        return _apply_job_search(qs, self.get_search_query())

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        query = self.get_search_query()
        if self.request.user.is_staff:
            saved_qs = PrintJob.objects.filter(is_saved=True)
        else:
            saved_qs = PrintJob.objects.filter(is_saved=True).filter(
                models.Q(owner=self.request.user) | models.Q(is_global=True)
            )
        ctx["saved_jobs"] = _apply_job_search(
            saved_qs.select_related(
                "imposition_template__sheet_size",
                "imposition_template__cutter_profile",
                "imposition_template__printer_profile",
                "cutter_program",
                "routing_preset",
                "paper_stock",
            ).defer(
                "preflight_rules_triggered",
                "preflight_messages",
                "preflight_images",
                "preflight_notes",
            ),
            query,
        )
        ctx["search_query"] = query
        return ctx


class JobDetailView(LoginRequiredMixin, DetailView):
    model = PrintJob
    template_name = "jobs/job_detail.html"
    context_object_name = "job"

    def get_queryset(self):
        qs = (
            super()
            .get_queryset()
            .select_related(
                "imposition_template__cutter_program",
                "imposition_template__cutter_profile__sheet_size",
                "imposition_template__cutter_profile__cut_size",
                "imposition_template__printer_profile__paper_stock",
                "imposition_template__cut_size",
                "imposition_template__sheet_size",
                "imposition_template__routing_preset",
                "paper_stock",
                "cutter_program",
                "routing_preset",
            )
        )
        if not self.request.user.is_staff:
            qs = qs.filter(
                models.Q(owner=self.request.user)
                | models.Q(is_global=True, is_saved=True)
            )
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["templates"] = ImpositionTemplate.objects.select_related(
            "product_category",
            "routing_preset",
            "cutter_profile",
            "printer_profile",
        ).order_by("name")
        job = self.object
        tmpl = job.imposition_template
        if tmpl:
            grid = _preview_grid_for_template(tmpl)
            per_sheet = (grid["columns"] * grid["rows"]) if grid else 1
            ctx["per_sheet"] = per_sheet
            if job.pages_are_unique and job.page_count and per_sheet:
                sheets_needed = math.ceil(job.page_count / per_sheet)
                ctx["sheets_needed"] = sheets_needed
                ctx["sheets_remaining"] = max(sheets_needed - 1, 0)
            ctx["paper_stocks"] = _matching_paper_stocks(tmpl)
        else:
            ctx["paper_stocks"] = PaperStock.objects.none()
        spec = None
        try:
            spec = job_spec_from_job(job, use_snapshot=True)
        except JobSpecError:
            spec = None
        ctx["job_spec"] = spec
        ctx["current_paper_stock_id"] = (
            job.paper_stock_id
            or (spec.media.paper_stock_id if spec is not None else None)
            or (tmpl.default_paper_stock_id if tmpl is not None else None)
        )
        ctx["preview_grid"] = _preview_grid_for_template(tmpl)
        ctx["fiery_name"] = compute_fiery_name(job)
        return ctx


class JobUploadView(LoginRequiredMixin, View):
    template_name = "jobs/job_upload.html"

    @staticmethod
    def _template_context(category_id=None, selected_template=""):
        qs = ImpositionTemplate.objects.select_related(
            "product_category",
            "routing_preset",
            "cutter_program",
            "cutter_profile__sheet_size",
            "cutter_profile__cut_size",
            "printer_profile__paper_stock",
            "paper_stock",
            "cut_size",
            "sheet_size",
        ).order_by("cut_width", "cut_height", "name")
        categories = (
            ProductCategory.objects.annotate(
                template_count=models.Count("imposition_templates"),
                sort_last=models.Case(
                    models.When(name__iexact="Other", then=models.Value(1)),
                    default=models.Value(0),
                    output_field=models.IntegerField(),
                ),
            )
            .filter(template_count__gt=0)
            .order_by("sort_last", "name")
        )
        category_total = categories.count() + 1
        paper_stocks = (
            PaperStock.objects.filter(active=True, kind=PaperStock.Kind.SHEET)
            .select_related("sheet_size")
            .order_by("id")
        )
        return {
            "templates": qs,
            "product_categories": categories,
            "category_columns": max(1, (category_total + 1) // 2),
            "selected_category": str(category_id) if category_id else "",
            "selected_template": str(selected_template or ""),
            "paper_stocks": paper_stocks,
        }

    def get(self, request):
        category_id = request.GET.get("category", "").strip() or None
        return render(request, self.template_name, self._template_context(category_id))

    def post(self, request):
        file = request.FILES.get("file")
        category_id = request.POST.get("category_id", "").strip() or None
        template_id = request.POST.get("template_id", "").strip()

        def _error_ctx():
            return self._template_context(category_id, template_id)

        if not file:
            messages.error(request, "No file selected.")
            return render(request, self.template_name, _error_ctx(), status=400)

        max_bytes = settings.MAX_PDF_UPLOAD_BYTES
        if file.size > max_bytes:
            max_mb = max_bytes // (1024 * 1024)
            messages.error(
                request, f"File is too large. Maximum allowed size is {max_mb} MB."
            )
            return render(request, self.template_name, _error_ctx(), status=400)

        # Accept image uploads (JPG/PNG) and convert to single-page PDF
        if not file.name.lower().endswith(".pdf"):
            content_type = getattr(file, "content_type", "").lower()
            if content_type in (
                "image/jpeg",
                "image/jpg",
                "image/png",
            ) or file.name.lower().endswith((".jpg", ".jpeg", ".png")):
                try:
                    file = image_to_contentfile(
                        file, name=file.name.rsplit(".", 1)[0] + ".pdf"
                    )
                except Exception:
                    # fallback: keep original file and let validation report an error
                    pass

        if not file.name.lower().endswith(".pdf"):
            messages.error(request, "Only PDF files are accepted.")
            return render(request, self.template_name, _error_ctx(), status=400)

        if not template_id:
            messages.error(request, "Please select a template.")
            return render(request, self.template_name, _error_ctx(), status=400)
        try:
            template = ImpositionTemplate.objects.select_related(
                "cutter_program",
                "routing_preset",
                "cutter_profile__sheet_size",
                "cutter_profile__cut_size",
                "printer_profile__paper_stock",
                "paper_stock",
            ).get(pk=int(template_id))
        except (ImpositionTemplate.DoesNotExist, ValueError):
            messages.error(request, "Selected template not found.")
            return render(request, self.template_name, _error_ctx(), status=400)

        paper_stock_override = None
        paper_stock_id = request.POST.get("paper_stock_id", "").strip()
        if paper_stock_id:
            paper_stock_override = PaperStock.objects.filter(
                pk=paper_stock_id, active=True
            ).first()
            if paper_stock_override is None:
                messages.error(request, "Selected paper stock not found.")
                return render(request, self.template_name, _error_ctx(), status=400)
        try:
            spec = resolve_job_spec(template, paper_stock_override=paper_stock_override)
        except JobSpecError as exc:
            messages.error(request, str(exc))
            return render(request, self.template_name, _error_ctx(), status=400)
        resolved_stock = None
        if spec.media.paper_stock_id:
            resolved_stock = PaperStock.objects.filter(
                pk=spec.media.paper_stock_id
            ).first()

        # Validate directly from the upload handle; only buffer bytes on repair.
        ok, repaired_bytes, pdf_warnings, meta = validate_pdf_file(file)
        if not ok:
            for w in pdf_warnings:
                messages.error(request, w)
            return render(request, self.template_name, _error_ctx(), status=400)

        # Capture user-provided job options
        pages_are_unique = request.POST.get("pages_are_unique") == "on"
        is_double_sided = request.POST.get("is_double_sided") == "on"
        fit_mode = request.POST.get("fit_mode", "")
        if fit_mode not in PrintJob.FitMode.values:
            fit_mode = PrintJob.FitMode.COVER

        job = PrintJob.objects.create(
            name=file.name,
            is_double_sided=is_double_sided,
            pages_are_unique=pages_are_unique,
            fit_mode=fit_mode,
            page_count=meta.get("page_count"),
            page_width=meta.get("page_width"),
            page_height=meta.get("page_height"),
            imposition_template=template,
            cutter_program=template.cutter_program,
            routing_preset=template.routing_preset,
            paper_stock=resolved_stock,
            job_spec=spec.to_dict(),
            owner=request.user if request.user.is_authenticated else None,
        )
        # Save clean uploads directly without copying into a bytes buffer.
        if repaired_bytes is not None:
            job.file.save(file.name, ContentFile(repaired_bytes), save=True)
        else:
            job.file.save(file.name, file, save=True)

        for w in pdf_warnings:
            messages.warning(request, w)

        # Preflight runs inside process_job_task so Daphne stays non-blocking.
        process_job_task.delay(str(job.pk))
        messages.success(request, f"Job '{job.name}' submitted successfully.")
        return redirect("jobs:detail", pk=job.pk)


class JobUploadTemplatesView(LoginRequiredMixin, View):
    """HTMX endpoint: return filtered template options for the upload form."""

    def get(self, request):
        from django.utils.html import escape

        category_id = request.GET.get("category_id", "").strip() or None
        qs = ImpositionTemplate.objects.select_related("cut_size").order_by("name")
        if category_id:
            try:
                qs = qs.filter(product_category_id=int(category_id))
            except (ValueError, TypeError):
                pass
        html = '<option value="" disabled selected>— Select template —</option>'
        for tmpl in qs:
            if category_id:
                label = escape(tmpl.picker_label)
            else:
                label = escape(tmpl.name)
                if tmpl.notes:
                    label += " - " + escape(tmpl.notes)
            html += f'<option value="{tmpl.pk}">{label}</option>'
        return HttpResponse(html)


class JobApplyTemplateView(LoginRequiredMixin, View):
    """Manually apply a template to a job and immediately re-process it."""

    def post(self, request, pk):
        if request.user.is_staff:
            job = get_object_or_404(PrintJob, pk=pk)
        else:
            job = get_object_or_404(PrintJob, pk=pk, owner=request.user)
        template_id = request.POST.get("template_id", "").strip()

        if not template_id:
            messages.error(request, "No template selected.")
            return redirect("jobs:detail", pk=pk)

        try:
            template = ImpositionTemplate.objects.select_related(
                "cutter_program",
                "routing_preset",
                "cutter_profile__sheet_size",
                "cutter_profile__cut_size",
                "printer_profile__paper_stock",
                "paper_stock",
            ).get(pk=int(template_id))
        except (ImpositionTemplate.DoesNotExist, ValueError):
            messages.error(request, "Template not found.")
            return redirect("jobs:detail", pk=pk)

        job.imposition_template = template
        job.cutter_program = template.cutter_program
        job.routing_preset = template.routing_preset
        fit_mode = request.POST.get("fit_mode", "")
        if fit_mode in PrintJob.FitMode.values:
            job.fit_mode = fit_mode
        stock_override = job.paper_stock
        try:
            spec = resolve_job_spec(
                template,
                paper_stock_override=stock_override,
                routing_preset_override=_routing_override_for_job(job, template),
            )
        except JobSpecError:
            # A prior paper-stock override may not fit the new cutter geometry.
            job.paper_stock = None
            try:
                spec = resolve_job_spec(
                    template,
                    routing_preset_override=_routing_override_for_job(job, template),
                )
            except JobSpecError as exc:
                messages.error(request, str(exc))
                return redirect("jobs:detail", pk=pk)
        if spec.media.paper_stock_id:
            job.paper_stock = PaperStock.objects.filter(
                pk=spec.media.paper_stock_id
            ).first()
        job.job_spec = spec.to_dict()
        job.status = PrintJob.Status.PENDING
        job.preflight_status = ""
        job.preflight_rules_triggered = []
        job.preflight_messages = []
        job.preflight_images = []
        job.preflight_notes = []
        job.preflight_acknowledged = False
        job.save(
            update_fields=[
                "imposition_template",
                "cutter_program",
                "routing_preset",
                "fit_mode",
                "paper_stock",
                "job_spec",
                "status",
                "preflight_status",
                "preflight_rules_triggered",
                "preflight_messages",
                "preflight_images",
                "preflight_notes",
                "preflight_acknowledged",
                "updated_at",
            ]
        )
        # Preflight + imposition run inside process_job_task.
        process_job_task.delay(str(job.pk))
        messages.success(
            request, f"Template '{template.name}' applied — job is being re-processed."
        )
        return redirect("jobs:detail", pk=pk)


class JobToggleSaveView(LoginRequiredMixin, View):
    """Toggle the is_saved flag on a print job."""

    def post(self, request, pk):
        if request.user.is_staff:
            job = get_object_or_404(PrintJob, pk=pk)
        else:
            job = get_object_or_404(PrintJob, pk=pk, owner=request.user)
        job.is_saved = not job.is_saved
        job.save(update_fields=["is_saved"])
        return redirect(request.POST.get("next", "jobs:list"))


class JobRenameView(LoginRequiredMixin, View):
    """Update the display name of a print job."""

    def post(self, request, pk):
        if request.user.is_staff:
            job = get_object_or_404(PrintJob, pk=pk)
        else:
            job = get_object_or_404(PrintJob, pk=pk, owner=request.user)
        new_name = request.POST.get("name", "").strip()
        if new_name:
            job.name = new_name
            job.save(update_fields=["name"])
            messages.success(request, f"Job renamed to '{new_name}'.")
        else:
            messages.error(request, "Name cannot be empty.")
        return redirect("jobs:detail", pk=pk)


class JobDeleteView(LoginRequiredMixin, DeleteView):
    model = PrintJob
    template_name = "jobs/job_confirm_delete.html"
    success_url = reverse_lazy("jobs:list")

    def get_queryset(self):
        qs = super().get_queryset()
        if not self.request.user.is_staff:
            qs = qs.filter(owner=self.request.user)
        return qs

    def form_valid(self, form):
        messages.success(self.request, "Job deleted.")
        return super().form_valid(form)


class JobThumbnailView(LoginRequiredMixin, View):
    """Serve (and lazily generate) a small first-page JPEG for the job list."""

    def get(self, request, pk):
        from django.http import FileResponse, Http404

        if request.user.is_staff:
            job = get_object_or_404(PrintJob, pk=pk)
        else:
            job = get_object_or_404(
                PrintJob,
                models.Q(owner=request.user) | models.Q(is_global=True, is_saved=True),
                pk=pk,
            )
        missing = not job.thumbnail or not job.thumbnail.storage.exists(
            job.thumbnail.name
        )
        if missing:
            from apps.jobs.tasks import queue_thumbnail

            queue_thumbnail("jobs", str(job.pk))
            raise Http404("Thumbnail pending")
        if not job.thumbnail:
            raise Http404("No thumbnail available for this job.")
        try:
            fh = job.thumbnail.open("rb")
        except FileNotFoundError as exc:
            raise Http404("Thumbnail file not found on disk.") from exc
        response = FileResponse(fh, content_type="image/jpeg")
        response["Cache-Control"] = "private, max-age=86400"
        return response


class JobPreviewView(LoginRequiredMixin, View):
    """Serve the imposed PDF inline for browser preview before sending to printer."""

    def get(self, request, pk):
        import hashlib
        import os

        from django.http import FileResponse, Http404
        from django.utils.cache import get_conditional_response
        from django.utils.http import http_date, quote_etag

        if request.user.is_staff:
            job = get_object_or_404(PrintJob, pk=pk)
        else:
            job = get_object_or_404(
                PrintJob,
                models.Q(owner=request.user) | models.Q(is_global=True, is_saved=True),
                pk=pk,
            )
        if not job.imposed_file:
            raise Http404("No imposed file available for this job.")

        # Compute ETag and Last-Modified from the stored file metadata + job.updated_at
        # so re-impositions immediately invalidate conditional caches even if the
        # storage filename is reused.
        try:
            local_path = job.imposed_file.path
        except (NotImplementedError, AttributeError, ValueError):
            local_path = None

        mtime_ns = (
            int(job.updated_at.timestamp() * 1_000_000_000) if job.updated_at else 0
        )
        last_modified_ts = int(job.updated_at.timestamp()) if job.updated_at else None
        if local_path:
            try:
                st = os.stat(local_path)
            except FileNotFoundError as exc:
                raise Http404("Imposed PDF file not found on disk.") from exc
            mtime_ns = max(mtime_ns, st.st_mtime_ns)
            last_modified_ts = max(last_modified_ts or 0, int(st.st_mtime))
            size = st.st_size
        else:
            try:
                size = job.imposed_file.size
            except FileNotFoundError as exc:
                raise Http404("Imposed PDF file not found on disk.") from exc

        raw_tag = f"{job.pk}:{job.imposed_file.name}:{size}:{mtime_ns}"
        etag = quote_etag(hashlib.sha256(raw_tag.encode()).hexdigest()[:32])
        # Authenticated print PDFs must never use public caching.
        # Versioned URLs (?v=<updated_at>) can be cached privately for 5 minutes;
        # unversioned URLs revalidate on each load so re-impositions appear immediately.
        cache_control = (
            "private, max-age=300" if request.GET.get("v") else "private, no-cache"
        )

        conditional = get_conditional_response(
            request, etag=etag, last_modified=last_modified_ts
        )
        if conditional is not None:
            conditional["ETag"] = etag
            if last_modified_ts is not None:
                conditional["Last-Modified"] = http_date(last_modified_ts)
            conditional["Cache-Control"] = cache_control
            return conditional

        try:
            fh = job.imposed_file.open("rb")
        except FileNotFoundError as exc:
            raise Http404("Imposed PDF file not found on disk.") from exc
        response = FileResponse(
            fh,
            as_attachment=False,
            filename=f"preview_{job.name}",
            content_type="application/pdf",
        )
        response["ETag"] = etag
        if last_modified_ts is not None:
            response["Last-Modified"] = http_date(last_modified_ts)
        response["Cache-Control"] = cache_control
        return response


class JobSourcePreviewView(LoginRequiredMixin, View):
    """Serve the original (pre-imposition) PDF inline for preview."""

    def get(self, request, pk):
        from django.http import FileResponse, Http404

        if request.user.is_staff:
            job = get_object_or_404(PrintJob, pk=pk)
        else:
            job = get_object_or_404(
                PrintJob,
                models.Q(owner=request.user) | models.Q(is_global=True, is_saved=True),
                pk=pk,
            )
        if not job.file:
            raise Http404("No source file available for this job.")
        try:
            fh = job.file.open("rb")
        except FileNotFoundError as exc:
            raise Http404("Source PDF file not found on disk.") from exc
        response = FileResponse(
            fh,
            as_attachment=False,
            filename=f"source_{job.name}",
            content_type="application/pdf",
        )
        return response


class JobDownloadView(LoginRequiredMixin, View):
    """Serve the imposed PDF for download."""

    def get(self, request, pk):
        from django.http import FileResponse, Http404

        if request.user.is_staff:
            job = get_object_or_404(PrintJob, pk=pk)
        else:
            job = get_object_or_404(
                PrintJob,
                models.Q(owner=request.user) | models.Q(is_global=True, is_saved=True),
                pk=pk,
            )
        if not job.imposed_file:
            raise Http404("No imposed file available for this job.")
        try:
            fh = job.imposed_file.open("rb")
        except FileNotFoundError as exc:
            raise Http404("Imposed PDF file not found on disk.") from exc
        response = FileResponse(
            fh,
            as_attachment=True,
            filename=f"imposed_{job.name}",
        )
        return response


class JobApplyPaperStockView(LoginRequiredMixin, View):
    """Select/override the job's paper stock (must match cutter sheet size)."""

    def post(self, request, pk):
        if request.user.is_staff:
            job = get_object_or_404(PrintJob, pk=pk)
        else:
            job = get_object_or_404(PrintJob, pk=pk, owner=request.user)
        if not job.imposition_template_id:
            messages.error(request, "Assign an imposition template first.")
            return redirect("jobs:detail", pk=pk)

        raw_id = request.POST.get("paper_stock_id", "").strip()
        selected = None
        if raw_id:
            selected = PaperStock.objects.filter(pk=raw_id, active=True).first()
            if selected is None:
                messages.error(request, "Selected paper stock not found.")
                return redirect("jobs:detail", pk=pk)

        template = job.imposition_template
        try:
            spec = resolve_job_spec(
                template,
                paper_stock_override=selected,
                routing_preset_override=_routing_override_for_job(job, template),
            )
        except JobSpecError as exc:
            messages.error(request, str(exc))
            return redirect("jobs:detail", pk=pk)

        if spec.media.paper_stock_id:
            job.paper_stock = PaperStock.objects.filter(
                pk=spec.media.paper_stock_id
            ).first()
        else:
            job.paper_stock = None
        job.job_spec = spec.to_dict()
        job.save(update_fields=["paper_stock", "job_spec", "updated_at"])
        label = job.paper_stock.name if job.paper_stock_id else "template default"
        messages.success(request, f"Paper stock set to {label}.")
        return redirect("jobs:detail", pk=pk)


class JobResendView(LoginRequiredMixin, View):
    """Re-send an already-processed job to the printer using its JobSpec snapshot."""

    def post(self, request, pk):
        import os
        import tempfile

        from apps.routing.services import send_to_fiery

        if request.user.is_staff:
            job = get_object_or_404(PrintJob, pk=pk)
        else:
            job = get_object_or_404(PrintJob, pk=pk, owner=request.user)
        if not job.imposed_file:
            messages.error(request, "No imposed file available to send.")
            return redirect("jobs:detail", pk=pk)

        spec = None
        has_snapshot = isinstance(job.job_spec, dict) and bool(
            job.job_spec.get("geometry")
        )
        if job.imposition_template_id or has_snapshot:
            try:
                spec = job_spec_from_job(job, use_snapshot=True)
            except JobSpecError as exc:
                messages.error(request, f"Could not resolve job specification: {exc}")
                return redirect("jobs:detail", pk=pk)
        use_spec = bool(spec is not None and spec.print.has_target)
        if not use_spec and not job.routing_preset:
            messages.error(request, "No printer preset is assigned to this job.")
            return redirect("jobs:detail", pk=pk)

        # Allow per-send duplex override
        is_double_sided = request.POST.get("is_double_sided") == "1"
        duplex_override = "duplex_long" if is_double_sided else "simplex"

        tmp_path = None
        try:
            import shutil

            try:
                local_path = job.imposed_file.path
            except (NotImplementedError, AttributeError, ValueError):
                local_path = None

            if local_path and os.path.isfile(local_path):
                send_path = local_path
            else:
                with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                    with job.imposed_file.open("rb") as f:
                        shutil.copyfileobj(f, tmp)
                    tmp_path = tmp.name
                send_path = tmp_path

            sheet_size_pt = None
            if use_spec:
                sheet_size_pt = spec.sheet_size_pt
            elif job.imposition_template_id:
                sheet_size_pt = _template_sheet_size(job.imposition_template)

            save_fields = ["status", "fiery_job_id", "printer_job_id"]
            if use_spec and job.job_spec != spec.to_dict():
                job.job_spec = spec.to_dict()
                save_fields.append("job_spec")
            job_title = compute_fiery_name(job)
            job.fiery_job_id = ""
            job.printer_job_id = None
            job.status = PrintJob.Status.ROUTING
            job.save(update_fields=save_fields)
            result = send_to_fiery(
                send_path,
                job.routing_preset,
                title=job_title,
                duplex_override=duplex_override,
                print_user=f"Ember - {request.user.username}",
                sheet_size_pt=sheet_size_pt,
                via="lpr",
                job_spec=spec if use_spec else None,
            )
            job.status = PrintJob.Status.SENT
            job.sent_at = timezone.now()
            job.fiery_job_id = (
                (result.get("fiery_job_id") or "") if isinstance(result, dict) else ""
            )
            job.printer_job_name = job_title
            job.printer_job_id = None
            job.save(
                update_fields=[
                    "status",
                    "sent_at",
                    "fiery_job_id",
                    "printer_job_name",
                    "printer_job_id",
                ]
            )
            messages.success(request, f"Job '{job.name}' sent to printer.")
        except Exception as exc:
            if job.status == PrintJob.Status.ROUTING:
                job.status = PrintJob.Status.ERROR
                job.error_message = "Resend failed"
                job.save(update_fields=["status", "error_message"])
            messages.error(request, f"Failed to send job: {exc}")
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass

        return redirect("jobs:detail", pk=pk)


class JobPreflightAcknowledgeView(LoginRequiredMixin, View):
    """Mark preflight results as acknowledged (dismisses the modal)."""

    def post(self, request, pk):
        if request.user.is_staff:
            job = get_object_or_404(PrintJob, pk=pk)
        else:
            job = get_object_or_404(PrintJob, pk=pk, owner=request.user)
        job.preflight_acknowledged = True
        job.save(update_fields=["preflight_acknowledged"])
        return redirect("jobs:detail", pk=pk)


@login_required
def calc_sheets(request, pk):
    """Calculate sheets needed for gangup (step-and-repeat) jobs based on a user-supplied finished quantity."""
    if request.user.is_staff:
        job = get_object_or_404(PrintJob, pk=pk)
    else:
        job = get_object_or_404(PrintJob, pk=pk, owner=request.user)

    if request.method != "POST":
        return redirect("jobs:detail", pk=pk)

    try:
        finished_qty = max(1, int(request.POST.get("finished_qty", 1)))
    except (ValueError, TypeError):
        finished_qty = 1

    tmpl = job.imposition_template
    grid = _preview_grid_for_template(tmpl)
    per_sheet = grid["columns"] * grid["rows"] if grid else 1
    sheets_needed = math.ceil(finished_qty / per_sheet) if per_sheet else 1

    ctx = {
        "job": job,
        "finished_qty": finished_qty,
        "sheets_needed": sheets_needed,
        "per_sheet": per_sheet,
        "sheets_remaining": max(sheets_needed - 1, 0),
        "templates": ImpositionTemplate.objects.select_related(
            "product_category", "routing_preset", "cutter_profile", "printer_profile"
        ).order_by("name"),
        "preview_grid": _preview_grid_for_template(tmpl),
        "fiery_name": compute_fiery_name(job),
    }
    return render(request, "jobs/job_detail.html", ctx)
