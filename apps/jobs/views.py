import logging
import math

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.files.base import ContentFile
from django.db import models
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.views import View
from django.views.generic import DeleteView, DetailView, ListView

from apps.estimates.models import PaperStock
from apps.impose.image_utils import image_to_contentfile
from apps.impose.jobspec import JobSpecError, job_spec_from_job, resolve_job_spec
from apps.impose.models import ImpositionTemplate, Product, ProductCategory

from .models import PrintJob
from .product_backfill import backfill_job_product_fields
from .services import (
    compute_fiery_name,
    printer_profile_override_for_job,
    resolve_job_spec_for_job,
    validate_pdf_file,
)
from .tasks import process_job_task

logger = logging.getLogger(__name__)


def _apply_job_search(qs, query: str):
    """Filter a PrintJob queryset by name, notes, product, template, or cutter."""
    query = (query or "").strip()
    if not query:
        return qs
    return qs.filter(
        models.Q(name__icontains=query)
        | models.Q(notes__icontains=query)
        | models.Q(product__name__icontains=query)
        | models.Q(product_option_label__icontains=query)
        | models.Q(cutter_profile__name__icontains=query)
        | models.Q(imposition_template__name__icontains=query)
        | models.Q(imposition_template__cutter_profile__name__icontains=query)
        | models.Q(imposition_template__cutter_profile__duplo_code__icontains=query)
        | models.Q(imposition_template__printer_profile__name__icontains=query)
        | models.Q(paper_stock__name__icontains=query)
        | models.Q(paper_stock__key__icontains=query)
    )


def _preview_grid_for_profile(profile) -> dict | None:
    """Effective geometry for the job-detail cut-line overlay (matches imposition)."""
    if profile is None:
        return None
    from apps.impose.jobspec import JobSpecError, resolve_profile_geometry

    try:
        geometry, _warnings = resolve_profile_geometry(
            profile, validate_fit=False, warn=False
        )
    except JobSpecError:
        return None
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


def _preview_grid_for_job(job) -> dict | None:
    """Preview grid from the job's own cutter profile (product or template)."""
    return _preview_grid_for_profile(job.effective_cutter_profile)


def _matching_paper_stocks_for_profile(profile):
    """Active sheet stocks whose sheet dims match the cutter profile's sheet."""
    from apps.impose.options import cutter_sheet_dims, stock_sheet_dims

    if profile is None:
        return PaperStock.objects.none()
    sheet = cutter_sheet_dims(profile)
    if sheet is None:
        return PaperStock.objects.none()
    qs = PaperStock.objects.filter(active=True, kind=PaperStock.Kind.SHEET).order_by(
        "id"
    )
    return [stock for stock in qs if stock_sheet_dims(stock) == sheet]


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
                "imposition_template__cutter_profile",
                "imposition_template__printer_profile",
                "printer_profile",
                "paper_stock",
                "product",
                "cutter_profile",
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
                "imposition_template__cutter_profile",
                "imposition_template__printer_profile",
                "printer_profile",
                "paper_stock",
                "product",
                "cutter_profile",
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
                "imposition_template__cutter_profile__sheet_size",
                "imposition_template__cutter_profile__cut_size",
                "imposition_template__printer_profile__paper_stock",
                "printer_profile",
                "paper_stock",
                "product",
                "cutter_profile__sheet_size",
                "cutter_profile__cut_size",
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
            "cutter_profile__sheet_size",
            "cutter_profile__cut_size",
            "printer_profile",
        ).order_by("name")
        job = self.object
        grid = _preview_grid_for_job(job)
        ctx["preview_grid"] = grid
        if job.has_imposition_source:
            per_sheet = (grid["columns"] * grid["rows"]) if grid else 1
            ctx["per_sheet"] = per_sheet
            if job.pages_are_unique and job.page_count and per_sheet:
                sheets_needed = math.ceil(job.page_count / per_sheet)
                ctx["sheets_needed"] = sheets_needed
                ctx["sheets_remaining"] = max(sheets_needed - 1, 0)
        ctx["paper_stocks"] = _matching_paper_stocks_for_profile(
            job.effective_cutter_profile
        )
        spec = None
        try:
            spec = job_spec_from_job(job, use_snapshot=True)
        except JobSpecError:
            spec = None
        ctx["job_spec"] = spec
        ctx["current_paper_stock_id"] = (
            job.paper_stock_id
            or (spec.media.paper_stock_id if spec is not None else None)
            or (
                job.imposition_template.default_paper_stock_id
                if job.imposition_template is not None
                else None
            )
        )
        ctx["fiery_name"] = compute_fiery_name(job)
        return ctx


class JobUploadView(LoginRequiredMixin, View):
    template_name = "jobs/job_upload.html"

    @staticmethod
    def _product_context(category_id=None, selected_product="", selected_option=""):
        """Products (final cut sizes) with their derived option groups."""
        from types import SimpleNamespace

        from apps.impose.options import default_option, derive_option_groups

        def _option_view(opt):
            return SimpleNamespace(
                key=f"{opt.cutter_profile_id}:{opt.paper_stock_id}",
                label=opt.label,
                cutter_profile_name=opt.cutter_profile_name,
                paper_stock_name=opt.paper_stock_name,
                crease_label=opt.crease_label,
                sheet_label=opt.sheet_label,
            )

        products = Product.objects.filter(is_active=True).select_related("category")
        items = []
        for product in products.order_by("name"):
            groups = [
                SimpleNamespace(
                    cutter_profile=group.cutter_profile,
                    crease_label=group.crease_label,
                    sheet_label=group.sheet_label,
                    options=[_option_view(opt) for opt in group.options],
                )
                for group in derive_option_groups(product)
            ]
            default = default_option(product) if groups else None
            items.append(
                {
                    "product": product,
                    "groups": groups,
                    "default_key": (
                        f"{default.cutter_profile_id}:{default.paper_stock_id}"
                        if default is not None
                        else ""
                    ),
                }
            )
        categories = (
            ProductCategory.objects.annotate(
                product_count=models.Count(
                    "products", filter=models.Q(products__is_active=True)
                ),
                sort_last=models.Case(
                    models.When(name__iexact="Other", then=models.Value(1)),
                    default=models.Value(0),
                    output_field=models.IntegerField(),
                ),
            )
            .filter(product_count__gt=0)
            .order_by("sort_last", "name")
        )
        category_total = categories.count() + 1
        return {
            "product_items": items,
            "product_categories": categories,
            "category_columns": max(1, (category_total + 1) // 2),
            "selected_category": str(category_id) if category_id else "",
            "selected_product": str(selected_product or ""),
            "selected_option": str(selected_option or ""),
        }

    def get(self, request):
        category_id = request.GET.get("category", "").strip() or None
        return render(request, self.template_name, self._product_context(category_id))

    def post(self, request):
        file = request.FILES.get("file")
        category_id = request.POST.get("category_id", "").strip() or None
        product_id = request.POST.get("product_id", "").strip()
        option_raw = request.POST.get("option", "").strip()
        # Legacy transition: the old template picker is gone from the page, but
        # template_id posts keep working until the retirement lane removes them.
        template_id = request.POST.get("template_id", "").strip()

        def _error_ctx():
            return self._product_context(
                category_id,
                selected_product=product_id,
                selected_option=option_raw,
            )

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

        if product_id:
            return self._post_product_option(
                request, file, product_id, option_raw, _error_ctx
            )
        if template_id:
            return self._post_legacy_template(request, file, template_id, _error_ctx)
        messages.error(request, "Please select a product.")
        return render(request, self.template_name, _error_ctx(), status=400)

    def _post_product_option(self, request, file, product_id, option_raw, _error_ctx):
        """Create a job from a Product + derived option (Option A path)."""
        from apps.cutter.models import CutterProfile
        from apps.impose.options import derive_options, resolve_product_job_spec
        from apps.routing.models import PrinterProfile

        try:
            product = Product.objects.get(pk=int(product_id), is_active=True)
        except (Product.DoesNotExist, ValueError):
            messages.error(request, "Selected product not found.")
            return render(request, self.template_name, _error_ctx(), status=400)

        try:
            cutter_raw, stock_raw = option_raw.split(":", 1)
            cutter_id, stock_id = int(cutter_raw), int(stock_raw)
        except ValueError:
            messages.error(request, "Please select an option for this product.")
            return render(request, self.template_name, _error_ctx(), status=400)

        option = next(
            (
                opt
                for opt in derive_options(product)
                if opt.cutter_profile_id == cutter_id and opt.paper_stock_id == stock_id
            ),
            None,
        )
        if option is None:
            messages.error(
                request, "That option is not available for the selected product."
            )
            return render(request, self.template_name, _error_ctx(), status=400)

        cutter_profile = CutterProfile.objects.filter(pk=cutter_id).first()
        stock = PaperStock.objects.filter(pk=stock_id).first()
        if cutter_profile is None or stock is None:
            messages.error(request, "Selected option is no longer available.")
            return render(request, self.template_name, _error_ctx(), status=400)

        try:
            spec = resolve_product_job_spec(product, cutter_profile, stock)
        except JobSpecError as exc:
            messages.error(request, str(exc))
            return render(request, self.template_name, _error_ctx(), status=400)

        ok, repaired_bytes, pdf_warnings, meta = validate_pdf_file(file)
        if not ok:
            for w in pdf_warnings:
                messages.error(request, w)
            return render(request, self.template_name, _error_ctx(), status=400)

        job = self._create_job(
            request,
            file,
            meta,
            product=product,
            cutter_profile=cutter_profile,
            paper_stock=stock,
            uses_product_option=True,
            product_option_label=option.label,
            imposition_template=ImpositionTemplate.objects.filter(
                cutter_profile=cutter_profile
            ).first(),
            printer_profile=(
                PrinterProfile.objects.filter(pk=spec.print.printer_profile_id).first()
                if spec.print.printer_profile_id
                else None
            ),
            job_spec=spec.to_dict(),
        )
        return self._finish_upload(request, job, file, repaired_bytes, pdf_warnings)

    def _post_legacy_template(self, request, file, template_id, _error_ctx):
        """Legacy transition path: create a job from an ImpositionTemplate id."""
        try:
            template = ImpositionTemplate.objects.select_related(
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

        ok, repaired_bytes, pdf_warnings, meta = validate_pdf_file(file)
        if not ok:
            for w in pdf_warnings:
                messages.error(request, w)
            return render(request, self.template_name, _error_ctx(), status=400)

        job = self._create_job(
            request,
            file,
            meta,
            imposition_template=template,
            printer_profile=template.printer_profile,
            paper_stock=resolved_stock,
            job_spec=spec.to_dict(),
        )
        # Fill the Option A reference fields for display/curation; the job
        # keeps resolving through its template (uses_product_option=False).
        backfill_job_product_fields(job)
        return self._finish_upload(request, job, file, repaired_bytes, pdf_warnings)

    def _create_job(self, request, file, meta, **fields):
        """Create the PrintJob with the shared upload options captured."""
        pages_are_unique = request.POST.get("pages_are_unique") == "on"
        is_double_sided = request.POST.get("is_double_sided") == "on"
        fit_mode = request.POST.get("fit_mode", "")
        if fit_mode not in PrintJob.FitMode.values:
            fit_mode = PrintJob.FitMode.COVER
        return PrintJob.objects.create(
            name=file.name,
            is_double_sided=is_double_sided,
            pages_are_unique=pages_are_unique,
            fit_mode=fit_mode,
            page_count=meta.get("page_count"),
            page_width=meta.get("page_width"),
            page_height=meta.get("page_height"),
            owner=request.user if request.user.is_authenticated else None,
            **fields,
        )

    def _finish_upload(self, request, job, file, repaired_bytes, pdf_warnings):
        """Save the uploaded file, queue processing, and redirect to detail."""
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
                "cutter_profile__sheet_size",
                "cutter_profile__cut_size",
                "printer_profile__paper_stock",
                "paper_stock",
            ).get(pk=int(template_id))
        except (ImpositionTemplate.DoesNotExist, ValueError):
            messages.error(request, "Template not found.")
            return redirect("jobs:detail", pk=pk)

        job.imposition_template = template
        job.printer_profile = template.printer_profile
        # Applying a legacy template converts a product-option job back to the
        # legacy resolution path; the Option A reference fields are refilled
        # from the new pairing afterwards (display/curation only).
        job.product = None
        job.cutter_profile = None
        job.uses_product_option = False
        job.product_option_label = ""
        fit_mode = request.POST.get("fit_mode", "")
        if fit_mode in PrintJob.FitMode.values:
            job.fit_mode = fit_mode
        stock_override = job.paper_stock
        try:
            spec = resolve_job_spec(
                template,
                paper_stock_override=stock_override,
                printer_profile_override=printer_profile_override_for_job(
                    job, template
                ),
            )
        except JobSpecError:
            # A prior paper-stock override may not fit the new cutter geometry.
            job.paper_stock = None
            try:
                spec = resolve_job_spec(
                    template,
                    printer_profile_override=printer_profile_override_for_job(
                        job, template
                    ),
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
                "printer_profile",
                "product",
                "cutter_profile",
                "uses_product_option",
                "product_option_label",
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
        backfill_job_product_fields(job)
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
        if not job.has_imposition_source:
            messages.error(request, "Assign a product option or template first.")
            return redirect("jobs:detail", pk=pk)

        raw_id = request.POST.get("paper_stock_id", "").strip()
        selected = None
        if raw_id:
            selected = PaperStock.objects.filter(pk=raw_id, active=True).first()
            if selected is None:
                messages.error(request, "Selected paper stock not found.")
                return redirect("jobs:detail", pk=pk)

        if job.uses_product_option and job.product_id and job.cutter_profile_id:
            return self._apply_product_stock(request, job, selected, pk)

        template = job.imposition_template
        if template is None:
            messages.error(request, "Assign an imposition template first.")
            return redirect("jobs:detail", pk=pk)
        try:
            spec = resolve_job_spec(
                template,
                paper_stock_override=selected,
                printer_profile_override=printer_profile_override_for_job(
                    job, template
                ),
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

    def _apply_product_stock(self, request, job, selected, pk):
        """Re-resolve a product-option job through its option with a new stock."""
        from apps.impose.options import derive_option_groups, resolve_product_job_spec
        from apps.routing.models import PrinterProfile

        if selected is None:
            messages.error(request, "Choose a paper stock for this product option.")
            return redirect("jobs:detail", pk=pk)

        # The new stock must be a valid derived option for the job's product
        # on the same cutter profile (same sheet size pairing rule).
        option = None
        for group in derive_option_groups(job.product):
            if group.cutter_profile.pk != job.cutter_profile_id:
                continue
            for opt in group.options:
                if opt.paper_stock_id == selected.pk:
                    option = opt
                    break
        if option is None:
            messages.error(
                request,
                "That paper stock does not match this product option's sheet size.",
            )
            return redirect("jobs:detail", pk=pk)

        try:
            spec = resolve_product_job_spec(job.product, job.cutter_profile, selected)
        except JobSpecError as exc:
            messages.error(request, str(exc))
            return redirect("jobs:detail", pk=pk)

        job.paper_stock = selected
        job.product_option_label = option.label
        job.printer_profile = (
            PrinterProfile.objects.filter(pk=spec.print.printer_profile_id).first()
            if spec.print.printer_profile_id
            else None
        )
        job.job_spec = spec.to_dict()
        job.save(
            update_fields=[
                "paper_stock",
                "product_option_label",
                "printer_profile",
                "job_spec",
                "updated_at",
            ]
        )
        messages.success(request, f"Paper stock set to {selected.name}.")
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

        has_snapshot = isinstance(job.job_spec, dict) and bool(
            job.job_spec.get("geometry")
        )
        if not job.has_imposition_source and not has_snapshot:
            messages.error(request, "Assign a product option or template first.")
            return redirect("jobs:detail", pk=pk)
        try:
            spec = job_spec_from_job(job, use_snapshot=True)
        except JobSpecError as exc:
            # Product-option jobs without a persisted snapshot resolve through
            # their derived option instead of a template.
            try:
                spec = resolve_job_spec_for_job(job)
            except (JobSpecError, ValueError):
                messages.error(request, f"Could not resolve job specification: {exc}")
                return redirect("jobs:detail", pk=pk)
        if not (spec.print.has_target or spec.print.source == "paper_stock"):
            messages.error(
                request,
                "No print preset is paired with this product option or template.",
            )
            return redirect("jobs:detail", pk=pk)
        use_spec = True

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

            sheet_size_pt = spec.sheet_size_pt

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
                None,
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

    grid = _preview_grid_for_job(job)
    per_sheet = (grid["columns"] * grid["rows"]) if grid else 1
    sheets_needed = math.ceil(finished_qty / per_sheet) if per_sheet else 1

    ctx = {
        "job": job,
        "finished_qty": finished_qty,
        "sheets_needed": sheets_needed,
        "per_sheet": per_sheet,
        "sheets_remaining": max(sheets_needed - 1, 0),
        "templates": ImpositionTemplate.objects.select_related(
            "product_category",
            "cutter_profile__sheet_size",
            "cutter_profile__cut_size",
            "printer_profile",
        ).order_by("name"),
        "preview_grid": grid,
        "fiery_name": compute_fiery_name(job),
    }
    return render(request, "jobs/job_detail.html", ctx)
