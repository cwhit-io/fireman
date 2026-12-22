import json
import mimetypes

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count
from django.http import (
    FileResponse,
    Http404,
    HttpResponse,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import get_object_or_404
from django.urls import path, reverse
from django.utils.html import format_html, mark_safe

from apps.jobs.admin import status_badge
from apps.jobs.models import PrintJob
from core.admin_mixins import ImportExportAdminMixin

from .forms import ImpositionTemplateAdminForm, points_to_inches_text
from .models import (
    POINTS_PER_INCH,
    ImpositionTemplate,
    PrintSize,
    ProductCategory,
    Size,
)
from .preview import build_preview_payload, preview_payload_from_form
from .serialization import (
    EXPORT_VERSION,
    import_template_entry,
    template_fields_from_dict,
    template_to_dict,
)


def _published_icon(published: bool):
    # Constant markup. format_html() rejects a call with no placeholders.
    if published:
        return mark_safe('<span class="ember-flag-on">Published</span>')
    return mark_safe('<span class="ember-flag-off">Draft</span>')


@admin.action(description="Publish selected")
def publish_selected(modeladmin, request, queryset):
    updated = queryset.update(is_published=True)
    modeladmin.message_user(request, f"{updated} item(s) published.", messages.SUCCESS)


@admin.action(description="Unpublish selected")
def unpublish_selected(modeladmin, request, queryset):
    updated = queryset.update(is_published=False)
    modeladmin.message_user(
        request, f"{updated} item(s) unpublished.", messages.SUCCESS
    )


class RecentPrintJobInline(admin.TabularInline):
    """Shows up to 10 most-recent PrintJobs that used this template."""

    model = PrintJob
    fk_name = "imposition_template"
    fields = ["job_link", "colored_status", "created_at"]
    readonly_fields = ["job_link", "colored_status", "created_at"]
    extra = 0
    max_num = 0
    can_delete = False
    verbose_name = "Recent Job"
    verbose_name_plural = "Recent Jobs (last 10)"
    ordering = ["-created_at"]

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        parent_pk = request.resolver_match.kwargs.get("object_id")
        if parent_pk:
            recent_ids = list(
                PrintJob.objects.filter(imposition_template_id=parent_pk)
                .order_by("-created_at")
                .values_list("id", flat=True)[:10]
            )
            return qs.filter(pk__in=recent_ids).order_by("-created_at")
        return qs.none()

    @admin.display(description="Job")
    def job_link(self, obj):
        url = reverse("admin:jobs_printjob_change", args=[obj.pk])
        return format_html('<a href="{}">{}</a>', url, obj.name or str(obj.pk))

    @admin.display(description="Status")
    def colored_status(self, obj):
        return status_badge(obj)


@admin.register(ProductCategory)
class ProductCategoryAdmin(ImportExportAdminMixin, admin.ModelAdmin):
    list_display = ["name", "description"]
    search_fields = ["name"]
    import_label = "Product Categories"
    export_filename = "product_categories.json"
    export_key = "product_categories"

    def obj_to_dict(self, obj):
        return {"name": obj.name, "description": obj.description}

    def dict_to_obj(self, d, overwrite):
        name = (d.get("name") or "").strip()
        if not name:
            return ("error", "Skipped entry with missing name.")
        existing = ProductCategory.objects.filter(name=name).first()
        if existing:
            if overwrite:
                existing.description = d.get("description", "")
                existing.save()
                return ("updated", None)
            return ("skipped", None)
        ProductCategory.objects.create(name=name, description=d.get("description", ""))
        return ("created", None)


@admin.register(Size)
class SizeAdmin(admin.ModelAdmin):
    list_display = ["name", "width", "height", "label", "print_size_count"]
    search_fields = ["name"]
    ordering = ["name"]
    readonly_fields = ["created_at", "updated_at"]
    fieldsets = [
        (None, {"fields": ["name", ("width", "height")]}),
        (
            "Timestamps",
            {"fields": [("created_at", "updated_at")], "classes": ["collapse"]},
        ),
    ]

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .annotate(_print_size_count=Count("print_sizes"))
        )

    @admin.display(description="Dimensions")
    def label(self, obj):
        return obj.label

    @admin.display(description="Print sizes")
    def print_size_count(self, obj):
        return getattr(obj, "_print_size_count", 0)


_PT = POINTS_PER_INCH


@admin.register(PrintSize)
class PrintSizeAdmin(ImportExportAdminMixin, admin.ModelAdmin):
    list_display = [
        "name",
        "category",
        "size_type",
        "width",
        "height",
        "published_status",
        "thumbnail_preview",
    ]
    list_filter = ["is_published", "size_type", "category"]
    search_fields = ["name"]
    import_label = "Print Sizes"
    export_filename = "print_sizes.json"
    export_key = "print_sizes"
    actions = [publish_selected, unpublish_selected]
    fieldsets = [
        (
            None,
            {
                "fields": [
                    "name",
                    "category",
                    "size_type",
                    ("width", "height"),
                    "is_published",
                ]
            },
        ),
        ("Design Resources", {"fields": ["thumbnail", "canva_template_url"]}),
    ]

    @admin.display(description="Status")
    def published_status(self, obj):
        return _published_icon(obj.is_published)

    def get_urls(self):
        custom = [
            path(
                "<int:pk>/thumbnail/",
                self.admin_site.admin_view(self.thumbnail_view),
                name="impose_printsize_thumbnail",
            ),
        ]
        return custom + super().get_urls()

    def thumbnail_view(self, request, pk):
        obj = get_object_or_404(PrintSize, pk=pk)
        if not obj.thumbnail:
            raise Http404("Thumbnail not found.")
        try:
            fh = obj.thumbnail.open("rb")
        except OSError as exc:
            raise Http404("Thumbnail file missing.") from exc
        content_type, _ = mimetypes.guess_type(obj.thumbnail.name)
        response = FileResponse(
            fh, content_type=content_type or "application/octet-stream"
        )
        response["Cache-Control"] = "private, max-age=3600"
        return response

    @admin.display(description="Thumbnail")
    def thumbnail_preview(self, obj):
        if obj.thumbnail:
            return format_html(
                '<img class="ember-thumb" src="{}" alt="">',
                reverse("admin:impose_printsize_thumbnail", args=[obj.pk]),
            )
        return "—"

    def obj_to_dict(self, obj):
        return {
            "name": obj.name,
            "width": round(float(obj.width) / _PT, 6),
            "height": round(float(obj.height) / _PT, 6),
            "size_type": obj.size_type,
        }

    def dict_to_obj(self, d, overwrite):
        name = (d.get("name") or "").strip()
        if not name:
            return ("error", "Skipped entry with missing name.")
        try:
            width_pts = round(float(d["width"]) * _PT, 3)
            height_pts = round(float(d["height"]) * _PT, 3)
        except (KeyError, TypeError, ValueError) as exc:
            return ("error", f"Skipped '{name}': invalid width/height — {exc}")
        size_type = d.get("size_type", "both")
        existing = PrintSize.objects.filter(name=name).first()
        if existing:
            if overwrite:
                existing.width = width_pts
                existing.height = height_pts
                existing.size_type = size_type
                try:
                    existing.save()
                except ValidationError as exc:
                    return ("error", f"Skipped '{name}': {exc}")
                return ("updated", None)
            return ("skipped", None)
        PrintSize.objects.create(
            name=name, width=width_pts, height=height_pts, size_type=size_type
        )
        return ("created", None)


def _make_set_category_action(category):
    """Factory that creates a bulk-set-category admin action for a given category."""

    def action(modeladmin, request, queryset):
        updated = queryset.update(product_category=category)
        modeladmin.message_user(
            request,
            f"Set category to '{category.name}' for {updated} template(s).",
        )

    action.short_description = f"Set category → {category.name}"
    action.__name__ = f"set_category_{category.pk}"
    return action


# ── Shared JSON serialisation helpers ─────────────────────────────────────────

_EXPORT_VERSION = EXPORT_VERSION


def _tmpl_to_dict(tmpl):
    return template_to_dict(tmpl)


def _dict_to_fields(d):
    return template_fields_from_dict(d)


# ── Bulk action: export selected templates as JSON ─────────────────────────────


def export_templates_as_json(modeladmin, request, queryset):
    payload = {
        "version": _EXPORT_VERSION,
        "templates": [_tmpl_to_dict(t) for t in queryset.order_by("name")],
    }
    resp = HttpResponse(json.dumps(payload, indent=2), content_type="application/json")
    resp["Content-Disposition"] = 'attachment; filename="imposition_templates.json"'
    return resp


export_templates_as_json.short_description = "Export selected templates as JSON"


@admin.action(description="Duplicate selected template")
def duplicate_selected(modeladmin, request, queryset):
    """Open the add form pre-filled from one selected template."""
    if queryset.count() != 1:
        modeladmin.message_user(
            request,
            "Select exactly one template to duplicate.",
            level=messages.WARNING,
        )
        return None
    source = queryset.first()
    add_url = reverse("admin:impose_impositiontemplate_add")
    return HttpResponseRedirect(f"{add_url}?duplicate={source.pk}")


@admin.register(ImpositionTemplate)
class ImpositionTemplateAdmin(admin.ModelAdmin):
    form = ImpositionTemplateAdminForm
    list_display = [
        "name",
        "product_category",
        "cut_size",
        "sheet_size",
        "cutter_program",
        "duplo_code",
        "columns",
        "rows",
        "published_status",
    ]
    list_filter = ["is_published", "product_category", "cut_size", "sheet_size"]
    search_fields = ["name"]
    readonly_fields = ["created_at", "updated_at"]
    inlines = [RecentPrintJobInline]
    change_list_template = "admin/impose/impositiontemplate/change_list.html"
    actions = [
        export_templates_as_json,
        duplicate_selected,
        publish_selected,
        unpublish_selected,
    ]
    fieldsets = [
        (
            "Basics",
            {
                "fields": ["name", "product_category", "notes"],
            },
        ),
        (
            "Sizes & bleed",
            {
                "fields": [("cut_size", "sheet_size"), "bleed"],
                "classes": ["tpl-sizes"],
                "description": (
                    "When a CutterProfile is paired below it is authoritative and "
                    "these legacy duplicates are kept in sync from it. Otherwise "
                    "named Print Sizes drive the geometry."
                ),
            },
        ),
        (
            "Grid",
            {
                "fields": [("columns", "rows")],
                "classes": ["tpl-grid"],
                "description": (
                    "Cells are cut size + bleed on each side and are centred "
                    "on the sheet. Use Fit grid to fill the sheet."
                ),
            },
        ),
        (
            "Barcode & cutter",
            {
                "fields": [
                    "cutter_program",
                    "print_barcode",
                    ("barcode_x", "barcode_y"),
                    ("barcode_width", "barcode_height"),
                ],
                "classes": ["tpl-barcode"],
                "description": (
                    "A paired CutterProfile supplies the DC-646 duplo code, "
                    "barcode rectangle, and print-barcode flag. The legacy "
                    "cutter program / fallback fields are kept in sync only when "
                    "no CutterProfile is paired."
                ),
            },
        ),
        (
            "Print routing",
            {
                "fields": ["routing_preset"],
                "description": (
                    "Jobs created from this template use this printer preset "
                    "for paper and Fiery options."
                ),
            },
        ),
        (
            "Print engine pairing",
            {
                "fields": ["cutter_profile", "printer_profile", "paper_stock"],
                "description": (
                    "Stage 2a authoritative pairing: geometry comes from the "
                    "CutterProfile and media/print settings from the PrinterProfile "
                    "+ PaperStock. Legacy fields remain as a fallback until the "
                    "Stage 2b retirement migration."
                ),
            },
        ),
        (
            "Publishing & options",
            {
                "fields": [("is_published", "allow_mailmerge")],
                "description": (
                    "Published templates are available to staff. Mail merge "
                    "templates appear in the mail merge picker."
                ),
            },
        ),
        (
            "Manual cut size (fallback)",
            {
                "fields": [("cut_width", "cut_height")],
                "classes": ["tpl-manual-cut"],
                "description": (
                    "Only used when no named Cut Size is selected (legacy or "
                    "custom dimensions), in inches."
                ),
            },
        ),
        (
            "Manual sheet size (fallback)",
            {
                "fields": [("sheet_width", "sheet_height")],
                "classes": ["tpl-manual-sheet"],
                "description": (
                    "Only used when no named Sheet Size is selected, in inches."
                ),
            },
        ),
        (
            "Manual margins (fallback)",
            {
                "fields": [
                    ("margin_top", "margin_bottom"),
                    ("margin_right", "margin_left"),
                ],
                "classes": ["collapse", "tpl-manual-margins"],
                "description": (
                    "Fallback margins used only when a template has no cut "
                    "dimensions at all. Leave at 0 — the grid centres itself."
                ),
            },
        ),
        (
            "Timestamps",
            {
                "fields": [("created_at", "updated_at")],
                "classes": ["collapse"],
            },
        ),
    ]

    @admin.display(description="Status")
    def published_status(self, obj):
        return _published_icon(obj.is_published)

    @admin.display(description="Duplo Code")
    def duplo_code(self, obj):
        if obj.cutter_profile_id and obj.cutter_profile.duplo_code:
            return obj.cutter_profile.duplo_code
        return obj.cutter_program.duplo_code if obj.cutter_program else None

    def get_urls(self):
        custom = [
            path(
                "layout-preview/",
                self.admin_site.admin_view(self.layout_preview_view),
                name="impose_impositiontemplate_layout_preview",
            ),
            path(
                "<int:pk>/duplicate/",
                self.admin_site.admin_view(self.duplicate_view),
                name="impose_impositiontemplate_duplicate",
            ),
        ]
        return custom + super().get_urls()

    def layout_preview_view(self, request):
        """Return JSON with the SVG preview, layout metrics and warnings."""
        values = request.POST if request.method == "POST" else request.GET
        return JsonResponse(build_preview_payload(values))

    def duplicate_view(self, request, pk):
        """Redirect to the add form pre-filled from an existing template."""
        if not self.has_add_permission(request):
            raise PermissionDenied
        source = get_object_or_404(ImpositionTemplate, pk=pk)
        add_url = reverse("admin:impose_impositiontemplate_add")
        return HttpResponseRedirect(f"{add_url}?duplicate={source.pk}")

    def _duplicate_source(self, request):
        raw = request.GET.get("duplicate")
        if not raw:
            return None
        try:
            pk = int(raw)
        except (TypeError, ValueError):
            return None
        return ImpositionTemplate.objects.filter(pk=pk).first()

    @staticmethod
    def _unique_copy_name(name):
        base = (name or "Template").strip() or "Template"
        suffix = " (copy)"
        candidate = f"{base[: 100 - len(suffix)]}{suffix}"
        if not ImpositionTemplate.objects.filter(name=candidate).exists():
            return candidate
        counter = 2
        while True:
            suffix = f" (copy {counter})"
            candidate = f"{base[: 100 - len(suffix)]}{suffix}"
            if not ImpositionTemplate.objects.filter(name=candidate).exists():
                return candidate
            counter += 1

    def _duplicate_initial_data(self, source):
        cut_dims = source.effective_cut_dims
        sheet_dims = source.effective_sheet_dims
        profile = source.cutter_profile if source.cutter_profile_id else None

        def _in(points):
            return points_to_inches_text(points)

        bleed = profile.bleed if profile else source.bleed
        margin_top = profile.margin_top if profile else source.margin_top
        margin_right = profile.margin_right if profile else source.margin_right
        margin_bottom = profile.margin_bottom if profile else source.margin_bottom
        margin_left = profile.margin_left if profile else source.margin_left
        columns = profile.columns if profile else source.columns
        rows = profile.rows if profile else source.rows
        barcode_x = profile.barcode_x if profile else source.barcode_x
        barcode_y = profile.barcode_y if profile else source.barcode_y
        barcode_width = profile.barcode_width if profile else source.barcode_width
        barcode_height = profile.barcode_height if profile else source.barcode_height
        print_barcode = profile.print_barcode if profile else source.print_barcode

        return {
            "name": self._unique_copy_name(source.name),
            "product_category": source.product_category_id,
            "cut_size": source.cut_size_id,
            "sheet_size": source.sheet_size_id,
            "cut_width": _in(cut_dims[0]) if cut_dims else "",
            "cut_height": _in(cut_dims[1]) if cut_dims else "",
            "sheet_width": _in(sheet_dims[0]) if sheet_dims else "",
            "sheet_height": _in(sheet_dims[1]) if sheet_dims else "",
            "bleed": _in(bleed),
            "margin_top": _in(margin_top),
            "margin_right": _in(margin_right),
            "margin_bottom": _in(margin_bottom),
            "margin_left": _in(margin_left),
            "columns": columns,
            "rows": rows,
            "cutter_program": source.cutter_program_id,
            "print_barcode": print_barcode,
            "barcode_x": _in(barcode_x),
            "barcode_y": _in(barcode_y),
            "barcode_width": _in(barcode_width),
            "barcode_height": _in(barcode_height),
            "routing_preset": source.routing_preset_id,
            "cutter_profile": source.cutter_profile_id,
            "printer_profile": source.printer_profile_id,
            "paper_stock": source.paper_stock_id,
            "allow_mailmerge": source.allow_mailmerge,
            "notes": source.notes,
            "is_published": source.is_published,
        }

    def _most_common_fk(self, field_name):
        row = (
            ImpositionTemplate.objects.exclude(**{f"{field_name}__isnull": True})
            .values(field_name)
            .annotate(total=Count(field_name))
            .order_by("-total", field_name)
            .first()
        )
        return row[field_name] if row else None

    def get_changeform_initial_data(self, request):
        source = self._duplicate_source(request)
        if source is not None:
            return self._duplicate_initial_data(source)

        initial = super().get_changeform_initial_data(request)
        initial.setdefault("bleed", "0.125")
        initial.setdefault("columns", 1)
        initial.setdefault("rows", 1)
        initial.setdefault("print_barcode", True)
        initial.setdefault("is_published", True)
        if "sheet_size" not in initial:
            sheet_id = self._most_common_fk("sheet_size")
            if sheet_id is not None:
                initial["sheet_size"] = sheet_id
        if "routing_preset" not in initial:
            preset_id = self._most_common_fk("routing_preset")
            if preset_id is not None:
                initial["routing_preset"] = preset_id
        return initial

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        extra_context = extra_context or {}
        extra_context["layout_preview_url"] = reverse(
            "admin:impose_impositiontemplate_layout_preview"
        )
        if object_id is None:
            source = self._duplicate_source(request)
            if source is not None:
                extra_context["duplicate_source"] = source
            else:
                extra_context["start_from_templates"] = list(
                    ImpositionTemplate.objects.only("id", "name").order_by("name")
                )
        response = super().changeform_view(request, object_id, form_url, extra_context)
        context = getattr(response, "context_data", None)
        if context is not None:
            adminform = context.get("adminform")
            if adminform is not None:
                payload = preview_payload_from_form(adminform.form)
                context["preview_payload"] = payload
                context["preview_svg"] = payload["svg"]
                context["preview_metrics"] = payload["metrics"]
                context["preview_warnings"] = payload["warnings"]
        return response

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "cut_size":
            kwargs["queryset"] = PrintSize.objects.filter(
                size_type__in=[PrintSize.SizeType.CUT, PrintSize.SizeType.BOTH]
            ).order_by("name")
        elif db_field.name == "sheet_size":
            kwargs["queryset"] = PrintSize.objects.filter(
                size_type__in=[PrintSize.SizeType.SHEET, PrintSize.SizeType.BOTH]
            ).order_by("name")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_actions(self, request):
        actions = super().get_actions(request)
        for category in ProductCategory.objects.order_by("name"):
            action_fn = _make_set_category_action(category)
            actions[action_fn.__name__] = (
                action_fn,
                action_fn.__name__,
                action_fn.short_description,
            )
        return actions

    def changelist_view(self, request, extra_context=None):
        """Handle the import-JSON POST and export-all GET from the changelist toolbar."""
        # Export All — triggered by a GET param so it doesn't interfere with filters
        if request.method == "GET" and "export_all_json" in request.GET:
            templates = ImpositionTemplate.objects.all().order_by("name")
            payload = {
                "version": _EXPORT_VERSION,
                "templates": [_tmpl_to_dict(t) for t in templates],
            }
            resp = HttpResponse(
                json.dumps(payload, indent=2), content_type="application/json"
            )
            resp["Content-Disposition"] = (
                'attachment; filename="imposition_templates.json"'
            )
            return resp

        # Import — triggered by a hidden POST field
        if request.method == "POST" and "import_json" in request.POST:
            upload = request.FILES.get("import_file")
            if not upload:
                self.message_user(request, "No file selected.", level=messages.ERROR)
            else:
                overwrite = request.POST.get("overwrite_import") == "on"
                try:
                    payload = json.loads(upload.read())
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    self.message_user(
                        request, f"Invalid JSON: {exc}", level=messages.ERROR
                    )
                    payload = None

                if payload is not None:
                    entries = (
                        payload
                        if isinstance(payload, list)
                        else (
                            payload.get("templates", [])
                            if isinstance(payload, dict)
                            else []
                        )
                    )
                    counts = {"created": 0, "updated": 0, "skipped": 0, "error": 0}
                    for d in entries:
                        try:
                            action, warning = import_template_entry(d, overwrite)
                        except Exception as exc:
                            action, warning = (
                                "error",
                                f"Skipped entry: {exc}",
                            )
                        counts[action] = counts.get(action, 0) + 1
                        if warning:
                            self.message_user(request, warning, level=messages.WARNING)

                    parts = []
                    if counts["created"]:
                        parts.append(f"{counts['created']} created")
                    if counts["updated"]:
                        parts.append(f"{counts['updated']} updated")
                    if counts["skipped"]:
                        parts.append(
                            f"{counts['skipped']} skipped (use Overwrite to replace)"
                        )
                    if counts["error"]:
                        parts.append(f"{counts['error']} invalid entries ignored")
                    self.message_user(
                        request,
                        "Import complete: "
                        + (", ".join(parts) or "nothing to do")
                        + ".",
                        level=messages.SUCCESS,
                    )

        return super().changelist_view(request, extra_context=extra_context)
