"""Cutter profile admin: upload-only Duplo geometry.

CutterProfiles are created and re-populated by uploading Duplo PC Controller
``.Jm646`` / ``.Am646`` job files — geometry is never edited by hand here.
The change form keeps name/active/notes editable and shows the geometry,
crease/fold profile, derived Duplo layout, and preview read-only.
"""

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import path, reverse
from django.utils.html import format_html_join

from apps.impose.forms import points_to_inches_text
from apps.impose.models import Product
from apps.impose.options import (
    crease_label,
    cutter_cut_dims,
    cutter_sheet_dims,
    dims_label,
)

from .duplo import (
    DuploFormatError,
    apply_duplo_job_to_profile,
    duplo_filename,
    duplo_job_to_profile_fields,
    parse_duplo_file,
    write_duplo_file,
)
from .duplo_geometry import DuploGeometryError
from .models import CutterProfile
from .preview import build_cutter_preview_payload


def _dimension_column_values(profile):
    """Dimension column values mirroring the Size FKs.

    The FKs stay authoritative until the runtime cutover lane; the columns
    are what option pairing reads first, so they must never go stale.
    """
    values = {
        "cut_width": None,
        "cut_height": None,
        "sheet_width": None,
        "sheet_height": None,
    }
    if profile.cut_size_id:
        values["cut_width"] = profile.cut_size.width
        values["cut_height"] = profile.cut_size.height
    if profile.sheet_size_id:
        values["sheet_width"] = profile.sheet_size.width
        values["sheet_height"] = profile.sheet_size.height
    return values


def _sync_dimension_columns(profile):
    """Write the mirrored dimension columns to an already-saved profile."""
    values = _dimension_column_values(profile)
    changed = [
        name for name, value in values.items() if getattr(profile, name) != value
    ]
    if not changed:
        return False
    for name in changed:
        setattr(profile, name, values[name])
    profile.save(update_fields=changed + ["updated_at"])
    return True


@admin.action(description="Import a .Jm646/.Am646 job file")
def import_duplo_action(modeladmin, request, queryset):
    return HttpResponseRedirect(reverse("admin:cutter_cutterprofile_import_jm646"))


@admin.register(CutterProfile)
class CutterProfileAdmin(admin.ModelAdmin):
    change_form_template = "admin/cutter/cutterprofile/change_form.html"
    change_list_template = "admin/cutter/cutterprofile/change_list.html"
    list_display = [
        "name",
        "duplo_code",
        "sheet_column",
        "cut_column",
        "grid_column",
        "crease_column",
        "active",
    ]
    list_filter = ["active", "sheet_size"]
    search_fields = ["name", "duplo_code", "notes"]
    list_select_related = ["sheet_size", "cut_size"]
    ordering = ["name"]
    actions = [import_duplo_action]
    readonly_fields = [
        "duplo_code",
        "sheet_display",
        "cut_display",
        "grid_display",
        "measures_display",
        "barcode_display",
        "crease_display",
        "duplo_settings",
        "products_display",
        "created_at",
        "updated_at",
    ]
    fieldsets = [
        (
            "Profile",
            {
                "fields": ["name", "duplo_code", "active", "notes"],
                "description": (
                    "Only the name, active flag, and notes are edited here. "
                    "Geometry comes from uploaded Duplo .Jm646/.Am646 job "
                    "files — use Import to create or re-populate a profile."
                ),
            },
        ),
        (
            "Geometry (read-only)",
            {
                "fields": [
                    ("sheet_display", "cut_display"),
                    "grid_display",
                    "measures_display",
                    "barcode_display",
                ],
                "description": (
                    "Uploaded Duplo geometry, shown in inches. To change it, "
                    "import a new .Jm646/.Am646 job file into this profile."
                ),
            },
        ),
        (
            "Crease / fold profile (read-only)",
            {
                "fields": ["crease_display"],
                "description": (
                    "Derived from the uploaded crease lines and Duplo fold "
                    "settings; this label appears on the product's derived "
                    "options."
                ),
            },
        ),
        (
            "Duplo DC-646 job settings (read-only)",
            {
                "fields": ["duplo_settings"],
                "classes": ["collapse"],
                "description": (
                    "Validated JSON snapshot of the uploaded PC Controller job "
                    "settings. Re-import a job file to change it."
                ),
            },
        ),
        (
            "Used by products",
            {
                "fields": ["products_display"],
                "description": (
                    "Products whose final size equals this profile's cut size; "
                    "this profile is one of their derived options."
                ),
            },
        ),
        (
            "Timestamps",
            {"fields": [("created_at", "updated_at")], "classes": ["collapse"]},
        ),
    ]

    @admin.display(description="Sheet")
    def sheet_column(self, obj):
        dims = cutter_sheet_dims(obj)
        return dims_label(*dims) if dims else "—"

    @admin.display(description="Cut")
    def cut_column(self, obj):
        dims = cutter_cut_dims(obj)
        return dims_label(*dims) if dims else "—"

    @admin.display(description="Grid")
    def grid_column(self, obj):
        return f"{obj.columns} × {obj.rows}"

    @admin.display(description="Crease / fold")
    def crease_column(self, obj):
        return crease_label(obj)

    @admin.display(description="Sheet")
    def sheet_display(self, obj):
        return self.sheet_column(obj)

    @admin.display(description="Cut")
    def cut_display(self, obj):
        return self.cut_column(obj)

    @admin.display(description="Grid")
    def grid_display(self, obj):
        return f"{obj.columns} × {obj.rows} ({obj.columns * obj.rows} cells)"

    @admin.display(description="Bleed, margins & gutters")
    def measures_display(self, obj):
        def inches(value):
            return points_to_inches_text(value) or "0"

        return (
            f"bleed {inches(obj.bleed)} in · margins "
            f"T {inches(obj.margin_top)} / R {inches(obj.margin_right)} / "
            f"B {inches(obj.margin_bottom)} / L {inches(obj.margin_left)} in · "
            f"gutters H {inches(obj.gutter_horizontal)} / "
            f"V {inches(obj.gutter_vertical)} in"
        )

    @admin.display(description="Barcode")
    def barcode_display(self, obj):
        if not obj.print_barcode:
            return "Overlay off"
        bits = ["overlay on"]
        if obj.barcode_x is not None and obj.barcode_y is not None:
            bits.append(
                f"@{points_to_inches_text(obj.barcode_x)}in, "
                f"{points_to_inches_text(obj.barcode_y)}in"
            )
        bits.append(
            f"{points_to_inches_text(obj.barcode_width) or '0'} × "
            f"{points_to_inches_text(obj.barcode_height) or '0'} in"
        )
        return " ".join(bits)

    @admin.display(description="Crease / fold profile")
    def crease_display(self, obj):
        parts = [crease_label(obj)]
        for name, lines in (
            ("crease", obj.crease_lines),
            ("slit", obj.slit_lines),
            ("perforation", obj.perforation_lines),
        ):
            count = len(lines or [])
            if count:
                parts.append(f"{count} {name} line" + ("s" if count != 1 else ""))
        return "; ".join(parts)

    @admin.display(description="Products using this profile")
    def products_display(self, obj):
        if not obj.pk:
            return "—"
        dims = cutter_cut_dims(obj)
        if dims is None:
            return "—"
        products = Product.objects.filter(
            final_width=dims[0], final_height=dims[1]
        ).order_by("name")
        if not products:
            return "No products match this cut size."
        return format_html_join(
            ", ",
            '<a href="{}">{}</a>',
            (
                (reverse("admin:impose_product_change", args=[p.pk]), p.name)
                for p in products
            ),
        )

    # ── Upload-only workflow ────────────────────────────────────────────────

    def add_view(self, request, form_url="", extra_context=None):
        # Profiles are created by uploading a Duplo job file, never by hand.
        if not self.has_add_permission(request):
            raise PermissionDenied
        self.message_user(
            request,
            "Cutter profiles are created from uploaded Duplo .Jm646/.Am646 "
            "job files. Upload a job file below to create a profile.",
            level=messages.INFO,
        )
        return HttpResponseRedirect(reverse("admin:cutter_cutterprofile_import_jm646"))

    def get_urls(self):
        custom = [
            path(
                "layout-preview/",
                self.admin_site.admin_view(self.layout_preview_view),
                name="cutter_cutterprofile_layout_preview",
            ),
            path(
                "import-jm646/",
                self.admin_site.admin_view(self.import_jm646_view),
                name="cutter_cutterprofile_import_jm646",
            ),
            path(
                "<int:pk>/export-jm646/",
                self.admin_site.admin_view(self.export_jm646_view),
                name="cutter_cutterprofile_export_jm646",
            ),
            path(
                "<int:pk>/import-jm646/",
                self.admin_site.admin_view(self.import_jm646_view),
                name="cutter_cutterprofile_import_jm646_profile",
            ),
        ]
        return custom + super().get_urls()

    def layout_preview_view(self, request):
        if not self.has_view_permission(request):
            raise PermissionDenied
        values = request.POST.copy() if request.method == "POST" else request.GET.copy()
        if request.method == "POST":
            values["print_barcode"] = "1" if request.POST.get("print_barcode") else "0"
        elif "print_barcode" not in values:
            values["print_barcode"] = "1"
        geometry_changed = str(values.get("geometry_changed", "")).strip().lower() in {
            "1",
            "true",
            "on",
            "yes",
        }
        return JsonResponse(
            build_cutter_preview_payload(values, geometry_changed=geometry_changed)
        )

    def export_jm646_view(self, request, pk):
        """Download a generated .Jm646 file (read-only, never sent to hardware)."""
        if not self.has_view_permission(request):
            raise PermissionDenied
        profile = get_object_or_404(
            CutterProfile.objects.select_related("sheet_size", "cut_size"), pk=pk
        )
        try:
            payload = write_duplo_file(profile)
        except DuploGeometryError as exc:
            self.message_user(
                request,
                f"Cannot generate .Jm646 for {profile.name}: {exc}",
                level=messages.ERROR,
            )
            return HttpResponseRedirect(
                reverse("admin:cutter_cutterprofile_change", args=[profile.pk])
            )
        response = HttpResponse(payload, content_type="application/octet-stream")
        response["Content-Disposition"] = (
            f'attachment; filename="{duplo_filename(profile)}"'
        )
        response["X-Content-Type-Options"] = "nosniff"
        self.message_user(
            request,
            "Generated .Jm646 download only. Open it in PC Controller and "
            "validate on the DC-646 before relying on it on the press/cutter.",
            level=messages.WARNING,
        )
        return response

    def import_jm646_view(self, request, pk=None):
        """Parse an uploaded .Jm646/.Am646 and create/populate a CutterProfile.

        Read-only parsing: no PC Controller or DC-646 network/serial action.
        """
        target = None
        if pk is not None:
            target = get_object_or_404(
                CutterProfile.objects.select_related("sheet_size", "cut_size"), pk=pk
            )
            if not self.has_change_permission(request, target):
                raise PermissionDenied
        elif not self.has_add_permission(request):
            raise PermissionDenied

        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": (
                f"Import .Jm646/.Am646 into {target.name}"
                if target is not None
                else "Upload Duplo job file (.Jm646/.Am646)"
            ),
            "target_profile": target,
            "errors": [],
            "warnings": [],
            "parsed": None,
        }

        if request.method == "POST":
            upload = request.FILES.get("jm646_file")
            if upload is None:
                context["errors"] = ["Choose a .Jm646 or .Am646 file to import."]
                return render(
                    request,
                    "admin/cutter/cutterprofile/import_jm646.html",
                    context,
                    status=400,
                )
            if upload.size > 1_000_000:
                context["errors"] = [
                    "File is too large for a .Jm646/.Am646 single-job file."
                ]
                return render(
                    request,
                    "admin/cutter/cutterprofile/import_jm646.html",
                    context,
                    status=400,
                )
            try:
                data = upload.read()
                job = parse_duplo_file(data)
                fields = duplo_job_to_profile_fields(job)
                profile = apply_duplo_job_to_profile(job, profile=target)
            except (DuploFormatError, DuploGeometryError) as exc:
                context["errors"] = [str(exc)]
                return render(
                    request,
                    "admin/cutter/cutterprofile/import_jm646.html",
                    context,
                    status=400,
                )
            _sync_dimension_columns(profile)
            context["parsed"] = job.to_dict()
            context["warnings"] = fields.get("warnings", [])
            action = "Updated" if target is not None else "Created"
            self.message_user(
                request,
                f"{action} cutter profile '{profile.name}' from {upload.name}. "
                "Parsed read-only; nothing was sent to the cutter. Validate any "
                "exported .Jm646 on PC Controller/DC-646 hardware first.",
                level=messages.SUCCESS,
            )
            for warning in context["warnings"]:
                self.message_user(request, warning, level=messages.WARNING)
            return HttpResponseRedirect(
                reverse("admin:cutter_cutterprofile_change", args=[profile.pk])
            )

        return render(
            request,
            "admin/cutter/cutterprofile/import_jm646.html",
            context,
        )

    # ── Read-only change form with server-rendered preview ──────────────────

    def _preview_values_from_profile(self, profile):
        """Form-style values dict so the preview builders read the instance."""
        return {
            "name": profile.name,
            "duplo_code": profile.duplo_code or "",
            "sheet_size": profile.sheet_size_id,
            "cut_size": profile.cut_size_id,
            "bleed": points_to_inches_text(profile.bleed),
            "margin_top": points_to_inches_text(profile.margin_top),
            "margin_right": points_to_inches_text(profile.margin_right),
            "margin_bottom": points_to_inches_text(profile.margin_bottom),
            "margin_left": points_to_inches_text(profile.margin_left),
            "gutter_horizontal": points_to_inches_text(profile.gutter_horizontal),
            "gutter_vertical": points_to_inches_text(profile.gutter_vertical),
            "columns": profile.columns,
            "rows": profile.rows,
            "print_barcode": "1" if profile.print_barcode else "0",
            "barcode_x": points_to_inches_text(profile.barcode_x),
            "barcode_y": points_to_inches_text(profile.barcode_y),
            "barcode_width": points_to_inches_text(profile.barcode_width),
            "barcode_height": points_to_inches_text(profile.barcode_height),
            "crease_lines": profile.crease_lines,
            "slit_lines": profile.slit_lines,
            "perforation_lines": profile.perforation_lines,
            "duplo_settings": profile.duplo_settings,
        }

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        extra_context = extra_context or {}
        extra_context["layout_preview_url"] = reverse(
            "admin:cutter_cutterprofile_layout_preview"
        )
        response = super().changeform_view(request, object_id, form_url, extra_context)
        context = getattr(response, "context_data", None)
        if context is not None:
            original = context.get("original")
            if original is not None:
                payload = build_cutter_preview_payload(
                    self._preview_values_from_profile(original)
                )
                context["preview_payload"] = payload
                context["preview_svg"] = payload["svg"]
                context["preview_metrics"] = payload["metrics"]
                context["preview_warnings"] = payload["warnings"]
                context["preview_duplo"] = payload.get("duplo")
        return response

    def save_model(self, request, obj, form, change):
        for name, value in _dimension_column_values(obj).items():
            setattr(obj, name, value)
        super().save_model(request, obj, form, change)
