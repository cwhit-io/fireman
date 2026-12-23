import json
import logging
import math

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.files.base import ContentFile
from django.db import models
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views import View
from django.views.generic import DeleteView, DetailView, ListView

from apps.estimates.models import PaperStock
from apps.impose.image_utils import image_to_contentfile
from apps.impose.jobspec import JobSpecError, job_spec_from_job
from apps.impose.models import Product, ProductCategory

from .models import PrintJob
from .services import (
    compute_fiery_name,
    resolve_job_spec_for_job,
    validate_pdf_file,
)
from .tasks import process_job_task

logger = logging.getLogger(__name__)


def _apply_job_search(qs, query: str):
    """Filter a PrintJob queryset by name, notes, product, option, or cutter."""
    query = (query or "").strip()
    if not query:
        return qs
    return qs.filter(
        models.Q(name__icontains=query)
        | models.Q(notes__icontains=query)
        | models.Q(product__name__icontains=query)
        | models.Q(product_option_label__icontains=query)
        | models.Q(cutter_profile__name__icontains=query)
        | models.Q(cutter_profile__duplo_code__icontains=query)
        | models.Q(paper_stock__name__icontains=query)
        | models.Q(paper_stock__key__icontains=query)
    )


def _preview_grid_for_profile(profile) -> dict | None:
    """Effective cutter-profile geometry and cut/crease lines for Page Preview."""
    if profile is None:
        return None
    from apps.cutter.duplo_geometry import DuploGeometryError, derive_duplo_layout
    from apps.impose.jobspec import JobSpecError, resolve_profile_geometry

    try:
        geometry, _warnings = resolve_profile_geometry(
            profile, validate_fit=False, warn=False
        )
    except JobSpecError:
        return None
    if geometry.cut_width is None or geometry.cut_height is None:
        return None
    sheet_w = float(geometry.sheet_width)
    sheet_h = float(geometry.sheet_height)
    if sheet_w <= 0 or sheet_h <= 0:
        return None

    bleed_pt = float(geometry.bleed or 0.0)
    cells = [
        {
            "left_pt": round(float(cell.trim_left), 4),
            "top_pt": round(
                sheet_h - float(cell.trim_bottom) - float(cell.trim_height), 4
            ),
            "width_pt": round(float(cell.trim_width), 4),
            "height_pt": round(float(cell.trim_height), 4),
        }
        for cell in geometry.cells
    ]

    lines: list[dict] = []
    has_slitters = False
    has_cuts = False
    has_creases = False
    has_perforations = False

    try:
        layout = derive_duplo_layout(profile)
    except DuploGeometryError:
        layout = None

    if layout is not None:
        for pos in layout.longitudinal_cut_positions_pt:
            if 0.0 <= pos <= sheet_w:
                lines.append(
                    {
                        "kind": "slitter",
                        "orientation": "longitudinal",
                        "position_pt": round(float(pos), 4),
                    }
                )
                has_slitters = True
        for pos in layout.transverse_cut_positions_pt:
            if 0.0 <= pos <= sheet_h:
                lines.append(
                    {
                        "kind": "cut",
                        "orientation": "transverse",
                        "position_pt": round(float(pos), 4),
                    }
                )
                has_cuts = True
        # Only emit crease lines when explicitly configured on the profile
        # (crease_lines or duplo_settings["creases"]); an empty crease_lines
        # list derives default row midpoints for the Duplo codec, not fold
        # intent for uncreased profiles.
        if layout.crease_source != "default_midpoints":
            for pos in layout.crease_positions_pt:
                if 0.0 <= pos <= sheet_h:
                    lines.append(
                        {
                            "kind": "crease",
                            "orientation": "transverse",
                            "position_pt": round(float(pos), 4),
                        }
                    )
                    has_creases = True
        for perf in layout.perforation_lines:
            limit = sheet_w if perf.orientation == "longitudinal" else sheet_h
            if 0.0 <= perf.position_pt <= limit:
                lines.append(
                    {
                        "kind": "perforation",
                        "orientation": perf.orientation,
                        "position_pt": round(float(perf.position_pt), 4),
                    }
                )
                has_perforations = True

        if not lines and bleed_pt <= 0:
            return None
    elif not cells:
        return None

    return {
        "cut_w_pt": round(float(geometry.cut_width), 4),
        "cut_h_pt": round(float(geometry.cut_height), 4),
        "sheet_w_pt": round(sheet_w, 4),
        "sheet_h_pt": round(sheet_h, 4),
        "bleed_pt": round(bleed_pt, 4),
        "columns": int(geometry.columns),
        "rows": int(geometry.rows),
        "margin_top_pt": round(float(geometry.margin_top), 4),
        "margin_right_pt": round(float(geometry.margin_right), 4),
        "margin_bottom_pt": round(float(geometry.margin_bottom), 4),
        "margin_left_pt": round(float(geometry.margin_left), 4),
        "gutter_h_pt": round(float(geometry.gutter_horizontal), 4),
        "gutter_v_pt": round(float(geometry.gutter_vertical), 4),
        "cells": cells,
        "lines": lines,
        "has_slitters": has_slitters,
        "has_cuts": has_cuts,
        "has_creases": has_creases,
        "has_perforations": has_perforations,
    }


def _preview_grid_for_job(job) -> dict | None:
    """Cut/crease overlay geometry from the job's active CutterProfile.

    Returns ``None`` for no-cutter (sheet-only) products so Page Preview omits
    cut and crease lines cleanly when no cutter profile applies.
    """
    profile = job.effective_cutter_profile
    if profile is not None:
        return _preview_grid_for_profile(profile)

    if job.product_id and job.product is not None:
        from apps.impose.options import sheet_only_product_stock

        if sheet_only_product_stock(job.product) is not None:
            return None

    geometry = job._spec_geometry()
    if (
        geometry is not None
        and geometry.get("cut_width")
        and geometry.get("cut_height")
        and geometry.get("sheet_width")
        and geometry.get("sheet_height")
        and (
            str(geometry.get("duplo_code") or "").strip()
            or geometry.get("crease_lines")
            or geometry.get("slit_lines")
            or geometry.get("perforation_lines")
        )
    ):
        from decimal import Decimal
        from types import SimpleNamespace

        def _dec(key, default="0"):
            val = geometry.get(key)
            return Decimal(str(default if val is None else val))

        snapshot_profile = SimpleNamespace(
            pk=None,
            name=str(getattr(job, "name", "") or "Job snapshot"),
            duplo_code=str(geometry.get("duplo_code") or ""),
            sheet_width=_dec("sheet_width"),
            sheet_height=_dec("sheet_height"),
            cut_width=_dec("cut_width"),
            cut_height=_dec("cut_height"),
            bleed=_dec("bleed"),
            margin_top=_dec("margin_top"),
            margin_right=_dec("margin_right"),
            margin_bottom=_dec("margin_bottom"),
            margin_left=_dec("margin_left"),
            gutter_horizontal=_dec("gutter_horizontal"),
            gutter_vertical=_dec("gutter_vertical"),
            columns=int(geometry.get("columns") or 1),
            rows=int(geometry.get("rows") or 1),
            barcode_x=geometry.get("barcode_x"),
            barcode_y=geometry.get("barcode_y"),
            barcode_width=_dec("barcode_width", "90"),
            barcode_height=_dec("barcode_height", "25.2"),
            print_barcode=bool(geometry.get("print_barcode", False)),
            crease_lines=list(geometry.get("crease_lines") or []),
            slit_lines=list(geometry.get("slit_lines") or []),
            perforation_lines=list(geometry.get("perforation_lines") or []),
            duplo_settings={},
        )
        return _preview_grid_for_profile(snapshot_profile)

    return None


def _per_sheet_for_job(job, *, preview_grid: dict | None = None) -> int:
    """Return pieces per press sheet for both cutter-backed and sheet-only jobs."""
    if preview_grid is not None:
        return max(
            1,
            int(preview_grid.get("columns") or 1) * int(preview_grid.get("rows") or 1),
        )
    profile = job.effective_cutter_profile
    if profile is not None:
        from apps.impose.jobspec import JobSpecError, resolve_profile_geometry

        try:
            geometry, _warnings = resolve_profile_geometry(
                profile, validate_fit=False, warn=False
            )
            return max(1, int(geometry.columns) * int(geometry.rows))
        except JobSpecError:
            pass
    geometry = job._spec_geometry()
    if geometry is not None and geometry.get("columns") and geometry.get("rows"):
        return max(1, int(geometry["columns"]) * int(geometry["rows"]))
    if job.product_id and job.paper_stock_id and job.product and job.paper_stock:
        from apps.impose.options import sheet_only_imposition_target

        try:
            target = sheet_only_imposition_target(job.product, job.paper_stock)
            return max(1, int(target.columns) * int(target.rows))
        except JobSpecError:
            pass
    return 1


def _resolve_product_submission(product: Product, option_raw: str):
    """Resolve a user-submitted product (+ optional layout) to a single option.

    Jobs always use the product's default paper stock when configured and valid
    for the chosen cutter profile. Accepts an empty *option_raw* when the
    product resolves to a single layout (e.g. ``default_cutter_profile`` set or
    only one matching profile), a bare ``"<cutter_id>"``, or a legacy
    ``"<cutter_id>:<stock_id>"`` value.
    """
    from apps.impose.options import (
        default_paper_option_for_group,
        derive_option_groups,
        product_layout_options,
    )

    raw_groups = derive_option_groups(product)
    layout_opts = product_layout_options(product, groups=raw_groups)
    if not layout_opts:
        return None, "No options are available for the selected product."

    # Sheet-only (no-cutter) products always resolve directly to their default
    # paper stock without any cutter profile or layout selection.
    if len(layout_opts) == 1 and layout_opts[0][1].cutter_profile_id is None:
        return layout_opts[0][1], ""

    raw = (option_raw or "").strip()
    if not raw:
        if len(layout_opts) == 1:
            return layout_opts[0][1], ""
        return None, "Please select a layout for this product."

    stock_id = None
    try:
        if ":" in raw:
            cutter_raw, stock_raw = raw.split(":", 1)
            cutter_id = int(cutter_raw)
            stock_id = int(stock_raw) if stock_raw.strip() else None
        else:
            cutter_id = int(raw)
    except ValueError:
        return None, "Please select a valid layout for this product."

    group = next(
        (g for g in raw_groups if g.cutter_profile.pk == cutter_id),
        None,
    )
    if group is None:
        return None, "That option is not available for the selected product."

    # Always enforce the product's default paper stock when valid for this sheet.
    if product.default_paper_stock_id:
        default_match = next(
            (
                opt
                for opt in group.options
                if opt.paper_stock_id == product.default_paper_stock_id
            ),
            None,
        )
        if default_match is not None:
            return default_match, ""

    # When no product default paper stock matches this sheet, validate any
    # explicitly supplied stock_id against the group's sheet size, else pick
    # the deterministic default stock for the group.
    if stock_id is not None:
        matched = next(
            (opt for opt in group.options if opt.paper_stock_id == stock_id),
            None,
        )
        if matched is None:
            return None, "That option is not available for the selected product."
        return matched, ""

    chosen = default_paper_option_for_group(product, group)
    if chosen is None:
        return None, "That option is not available for the selected product."
    return chosen, ""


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
                "paper_stock",
                "product",
                "product__default_paper_stock",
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
        from apps.routing.fiery_readback import (
            attach_fiery_readback,
            fiery_api_configured,
        )

        ctx = super().get_context_data(**kwargs)
        query = self.get_search_query()
        if self.request.user.is_staff:
            saved_qs = PrintJob.objects.filter(is_saved=True)
        else:
            saved_qs = PrintJob.objects.filter(is_saved=True).filter(
                models.Q(owner=self.request.user) | models.Q(is_global=True)
            )
        saved_jobs = list(
            _apply_job_search(
                saved_qs.select_related(
                    "paper_stock",
                    "product",
                    "product__default_paper_stock",
                    "cutter_profile",
                ).defer(
                    "preflight_rules_triggered",
                    "preflight_messages",
                    "preflight_images",
                    "preflight_notes",
                ),
                query,
            )
        )
        page_jobs = list(ctx.get("jobs") or [])
        fiery_available = attach_fiery_readback(saved_jobs + page_jobs)
        ctx["saved_jobs"] = saved_jobs
        ctx["jobs"] = page_jobs
        ctx["search_query"] = query
        ctx["fiery_available"] = fiery_available
        ctx["fiery_configured"] = fiery_api_configured()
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
                "paper_stock",
                "product",
                "product__default_paper_stock",
                "cutter_profile",
            )
        )
        if not self.request.user.is_staff:
            qs = qs.filter(
                models.Q(owner=self.request.user)
                | models.Q(is_global=True, is_saved=True)
            )
        return qs

    def get_context_data(self, **kwargs):
        from apps.routing.fiery_readback import (
            TrayCheckResult,
            check_job_paper_in_trays,
            fiery_api_configured,
        )

        ctx = super().get_context_data(**kwargs)
        ctx.update(JobUploadView._product_context())
        job = self.object
        grid = _preview_grid_for_job(job)
        ctx["preview_grid"] = grid
        if job.has_imposition_source:
            per_sheet = _per_sheet_for_job(job, preview_grid=grid)
            ctx["per_sheet"] = per_sheet
            if job.pages_are_unique and job.page_count and per_sheet:
                sheets_needed = math.ceil(job.page_count / per_sheet)
                ctx["sheets_needed"] = sheets_needed
                ctx["sheets_remaining"] = max(sheets_needed - 1, 0)
        spec = None
        try:
            spec = job_spec_from_job(job, use_snapshot=True)
        except JobSpecError:
            spec = None
        ctx["job_spec"] = spec
        ctx["fiery_name"] = compute_fiery_name(job)
        if fiery_api_configured() and (job.imposed_file or job.has_printer_target):
            ctx["tray_check"] = check_job_paper_in_trays(
                job, job_spec=spec, use_cache=True
            )
        else:
            ctx["tray_check"] = TrayCheckResult(status="skipped")
        return ctx


class JobUploadView(LoginRequiredMixin, View):
    template_name = "jobs/job_upload.html"

    @staticmethod
    def _product_context(category_id=None, selected_product="", selected_option=""):
        """Products (final cut sizes) with default-paper pricing and layout options."""
        from types import SimpleNamespace

        from apps.impose.options import (
            derive_option_groups,
            product_cost_per_thousand,
            product_layout_options,
        )
        from apps.impose.product_shape import product_shape_svg

        def _layout_view(group, opt):
            if group is None or opt.cutter_profile_id is None:
                return SimpleNamespace(
                    key="",
                    full_key="",
                    label=opt.label,
                    cutter_profile_id=None,
                    cutter_profile_name="",
                    paper_stock_name=opt.paper_stock_name,
                    crease_label=opt.crease_label,
                    sheet_label=opt.sheet_label,
                )
            return SimpleNamespace(
                key=str(opt.cutter_profile_id),
                full_key=f"{opt.cutter_profile_id}:{opt.paper_stock_id}",
                label=f"{opt.cutter_profile_name} — {opt.crease_label}, {opt.sheet_label} sheet",
                cutter_profile_id=opt.cutter_profile_id,
                cutter_profile_name=opt.cutter_profile_name,
                paper_stock_name=opt.paper_stock_name,
                crease_label=group.crease_label,
                sheet_label=group.sheet_label,
            )

        products = (
            Product.objects.filter(is_active=True)
            .select_related("category", "default_cutter_profile", "default_paper_stock")
            .in_size_order("-is_featured")
        )
        items = []
        category_ids: set[int] = set()
        for product in products:
            raw_groups = derive_option_groups(product)
            layout_pairs = product_layout_options(product, groups=raw_groups)
            # Zero-option products are not selectable: exclude them from the
            # upload picker and the job-detail apply-option picker. Admins
            # still see them (with a warning) on the Product admin.
            if not layout_pairs:
                continue
            layouts = [_layout_view(group, opt) for group, opt in layout_pairs]
            pricing = product_cost_per_thousand(product, groups=raw_groups)
            items.append(
                {
                    "product": product,
                    "layouts": layouts,
                    "has_multiple_layouts": len(layouts) > 1,
                    "default_key": layouts[0].key,
                    "pricing": pricing,
                }
            )
            if product.category_id:
                category_ids.add(product.category_id)
        max_area = max(
            (
                float(item["product"].final_width) * float(item["product"].final_height)
                for item in items
            ),
            default=0,
        )
        representatives = {}
        for item in items:
            product = item["product"]
            product.shape_svg = product_shape_svg(product, max_area=max_area or None)
            if product.category_id and product.category_id not in representatives:
                representatives[product.category_id] = product
        categories = list(
            ProductCategory.objects.filter(pk__in=category_ids).order_by("name")
        )
        categories.sort(
            key=lambda category: (category.name.lower() == "other", category.name)
        )
        for category in categories:
            product = representatives.get(category.pk)
            category.shape_svg = (
                product_shape_svg(product, longest=22) if product is not None else ""
            )
        has_featured = any(item["product"].is_featured for item in items)
        category_total = len(categories) + 1
        selected = str(category_id) if category_id else "featured"
        return {
            "product_items": items,
            "product_categories": categories,
            "has_featured_products": has_featured,
            "category_columns": max(1, (category_total + 1) // 2),
            "selected_category": selected,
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
        messages.error(request, "Please select a product.")
        return render(request, self.template_name, _error_ctx(), status=400)

    def _post_product_option(self, request, file, product_id, option_raw, _error_ctx):
        """Create a job from a Product + its default paper option."""
        from apps.cutter.models import CutterProfile
        from apps.impose.options import resolve_product_job_spec

        try:
            product = Product.objects.select_related(
                "default_cutter_profile", "default_paper_stock"
            ).get(pk=int(product_id), is_active=True)
        except (Product.DoesNotExist, ValueError):
            messages.error(request, "Selected product not found.")
            return render(request, self.template_name, _error_ctx(), status=400)

        option, error = _resolve_product_submission(product, option_raw)
        if option is None:
            messages.error(request, error)
            return render(request, self.template_name, _error_ctx(), status=400)

        cutter_profile = (
            CutterProfile.objects.filter(pk=option.cutter_profile_id).first()
            if option.cutter_profile_id is not None
            else None
        )
        stock = PaperStock.objects.filter(pk=option.paper_stock_id).first()
        if (
            option.cutter_profile_id is not None and cutter_profile is None
        ) or stock is None:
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
            job_spec=spec.to_dict(),
        )
        return self._finish_upload(request, job, file, repaired_bytes, pdf_warnings)

    def _create_job(self, request, file, meta, **fields):
        """Create the PrintJob with the shared upload options captured."""
        pages_are_unique = request.POST.get("pages_are_unique") == "on"
        is_double_sided = request.POST.get("is_double_sided") == "on"
        if not is_double_sided:
            product = fields.get("product")
            product_opts = getattr(product, "fiery_options", None) or {}
            if str(product_opts.get("EFDuplex") or "").strip().lower() in (
                "toptop",
                "topbottom",
            ):
                is_double_sided = True
        fit_mode = request.POST.get("fit_mode", "")
        if fit_mode not in PrintJob.FitMode.values:
            fit_mode = PrintJob.FitMode.STRETCH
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


class JobApplyOptionView(LoginRequiredMixin, View):
    """Apply a product option to a job and immediately re-process it."""

    def post(self, request, pk):
        if request.user.is_staff:
            job = get_object_or_404(PrintJob, pk=pk)
        else:
            job = get_object_or_404(PrintJob, pk=pk, owner=request.user)

        from apps.cutter.models import CutterProfile
        from apps.impose.options import resolve_product_job_spec

        product_id = request.POST.get("product_id", "").strip()
        option_raw = request.POST.get("option", "").strip()
        try:
            product = Product.objects.select_related(
                "default_cutter_profile", "default_paper_stock"
            ).get(pk=int(product_id), is_active=True)
        except (Product.DoesNotExist, ValueError):
            messages.error(request, "Selected product not found.")
            return redirect("jobs:detail", pk=pk)

        option, error = _resolve_product_submission(product, option_raw)
        if option is None:
            messages.error(request, error)
            return redirect("jobs:detail", pk=pk)

        cutter_profile = (
            CutterProfile.objects.filter(pk=option.cutter_profile_id).first()
            if option.cutter_profile_id is not None
            else None
        )
        stock = PaperStock.objects.filter(pk=option.paper_stock_id).first()
        if (
            option.cutter_profile_id is not None and cutter_profile is None
        ) or stock is None:
            messages.error(request, "Selected option is no longer available.")
            return redirect("jobs:detail", pk=pk)

        try:
            spec = resolve_product_job_spec(product, cutter_profile, stock)
        except JobSpecError as exc:
            messages.error(request, str(exc))
            return redirect("jobs:detail", pk=pk)

        job.product = product
        job.cutter_profile = cutter_profile
        job.paper_stock = stock
        job.uses_product_option = True
        job.product_option_label = option.label
        fit_mode = request.POST.get("fit_mode", "")
        if fit_mode in PrintJob.FitMode.values:
            job.fit_mode = fit_mode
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
                "product",
                "cutter_profile",
                "paper_stock",
                "uses_product_option",
                "product_option_label",
                "fit_mode",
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
            request, f"Option '{option.label}' applied — job is being re-processed."
        )
        return redirect("jobs:detail", pk=pk)


class JobFitModeView(LoginRequiredMixin, View):
    """Update a job's artwork placement mode and re-impose synchronously for Page Preview."""

    def post(self, request, pk):
        from .services import impose_job_to_storage

        if request.user.is_staff:
            job = get_object_or_404(PrintJob, pk=pk)
        else:
            job = get_object_or_404(PrintJob, pk=pk, owner=request.user)

        fit_mode = ""
        content_type = (request.content_type or "").lower()
        if "application/json" in content_type:
            try:
                payload = json.loads(request.body.decode("utf-8") or "{}")
            except (UnicodeDecodeError, ValueError):
                return JsonResponse(
                    {"ok": False, "error": "Invalid JSON body."}, status=400
                )
            if isinstance(payload, dict):
                fit_mode = str(payload.get("fit_mode") or "").strip()
        else:
            fit_mode = request.POST.get("fit_mode", "").strip()

        if fit_mode not in PrintJob.FitMode.values:
            return JsonResponse(
                {"ok": False, "error": "Invalid artwork placement mode."}, status=400
            )

        if not job.has_imposition_source or not job.file:
            return JsonResponse(
                {"ok": False, "error": "Job cannot be re-imposed."}, status=400
            )

        previous_mode = job.fit_mode
        job.fit_mode = fit_mode
        job.save(update_fields=["fit_mode", "updated_at"])

        try:
            impose_job_to_storage(job)
        except Exception as exc:
            logger.exception(
                "Failed to re-impose job %s with fit_mode=%s", job.pk, fit_mode
            )
            job.fit_mode = previous_mode
            job.save(update_fields=["fit_mode", "updated_at"])
            return JsonResponse(
                {"ok": False, "error": f"Could not update preview: {exc}"},
                status=500,
            )

        if job.status in (
            PrintJob.Status.PENDING,
            PrintJob.Status.PROCESSING,
            PrintJob.Status.ERROR,
        ):
            job.status = PrintJob.Status.IMPOSED
            job.error_message = ""
            job.save(update_fields=["status", "error_message", "updated_at"])

        job.refresh_from_db(fields=["fit_mode", "updated_at", "imposed_file"])
        ts_sec = int(job.updated_at.timestamp())
        ts_usec = job.updated_at.microsecond
        preview_url = (
            f"{reverse('jobs:preview', kwargs={'pk': job.pk})}?v={ts_sec}-{ts_usec}"
        )
        return JsonResponse(
            {
                "ok": True,
                "fit_mode": job.fit_mode,
                "fit_mode_label": job.get_fit_mode_display(),
                "preview_url": preview_url,
            }
        )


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
            messages.error(request, "Assign a product option first.")
            return redirect("jobs:detail", pk=pk)
        try:
            spec = job_spec_from_job(job, use_snapshot=True)
        except JobSpecError as exc:
            # Product-option jobs without a persisted snapshot resolve through
            # their derived option.
            try:
                spec = resolve_job_spec_for_job(job)
            except (JobSpecError, ValueError):
                messages.error(request, f"Could not resolve job specification: {exc}")
                return redirect("jobs:detail", pk=pk)
        if not (spec.print.has_target or spec.print.source == "paper_stock"):
            messages.error(
                request,
                "No print preset is available for this product option.",
            )
            return redirect("jobs:detail", pk=pk)
        use_spec = True

        # Check Fiery trays for the job's requested paper before sending.
        # Non-blocking: warns the operator clearly when paper is missing/empty
        # or when Fiery trays cannot be confirmed, without breaking send.
        from apps.routing.fiery_readback import (
            check_job_paper_in_trays,
            fiery_api_configured,
        )

        tray_check = (
            check_job_paper_in_trays(job, job_spec=spec, use_cache=False)
            if fiery_api_configured()
            else None
        )

        # Allow per-send duplex override (preserve duplex_short when configured)
        is_double_sided = request.POST.get("is_double_sided") == "1"
        if is_double_sided:
            duplex_override = (
                "duplex_short" if spec.print.duplex == "duplex_short" else "duplex_long"
            )
        else:
            duplex_override = "simplex"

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
            if tray_check is not None and tray_check.has_warning:
                messages.warning(request, tray_check.warning)
            if request.user.is_staff:
                from apps.routing.fiery_console import _invalidate_console_caches

                _invalidate_console_caches()
                return redirect("routing:fiery_console")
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
    per_sheet = _per_sheet_for_job(job, preview_grid=grid)
    sheets_needed = math.ceil(finished_qty / per_sheet) if per_sheet else 1

    ctx = {
        "job": job,
        "finished_qty": finished_qty,
        "sheets_needed": sheets_needed,
        "per_sheet": per_sheet,
        "sheets_remaining": max(sheets_needed - 1, 0),
        "preview_grid": grid,
        "fiery_name": compute_fiery_name(job),
    }
    ctx.update(JobUploadView._product_context())
    return render(request, "jobs/job_detail.html", ctx)
