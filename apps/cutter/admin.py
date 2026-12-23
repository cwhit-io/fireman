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

from apps.impose.barcode import (
    BARCODE_BLOCK_HEIGHT_MM,
    BARCODE_BLOCK_WIDTH_MM,
    encode_job_number,
    resolve_geometry_barcode_placement,
)
from apps.impose.forms import points_to_inches_text
from apps.impose.models import Product
from apps.impose.options import (
    crease_label,
    cutter_cut_dims,
    cutter_sheet_dims,
    dims_label,
    dims_match,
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
from .preview import (
    build_cutter_preview_payload,
    geometry_values_changed,
    profile_preview_values,
)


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
    list_filter = ["active"]
    search_fields = ["name", "duplo_code", "notes"]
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
                    "import a new .Jm646/.Am646 job file into this profile. "
                    "Barcode overlay placement uses the fixed Ember Code 39 "
                    "spec and Duplo zone (bars 3–20 mm from lead/top and "
                    "25–60 mm from right); stored barcode_x/barcode_y values "
                    "are optional overrides only when they land inside that "
                    "zone and clear of artwork, otherwise placement is "
                    "auto-computed or refused. Set the DC-646 BC reader to "
                    "3 Digits with check digit enabled."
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
        encoded = encode_job_number(obj.duplo_code)
        spec = (
            f"{BARCODE_BLOCK_WIDTH_MM:g} × {BARCODE_BLOCK_HEIGHT_MM:g} mm "
            "block incl. 3 mm quiet zones"
        )
        if encoded is None:
            return (
                f"overlay on · invalid job number {obj.duplo_code!r} "
                f"(no stamp) · {spec}"
            )
        placement = None
        try:
            from apps.impose.jobspec import resolve_profile_geometry

            geometry, _warnings = resolve_profile_geometry(
                obj, validate_fit=False, warn=False
            )
            placement = resolve_geometry_barcode_placement(
                geometry,
                stored_x=obj.barcode_x,
                stored_y=obj.barcode_y,
            )
        except Exception:
            placement = None
        if placement is not None and placement.available:
            source = "stored" if placement.source == "stored" else "auto"
            text = (
                f"overlay on · Code 39 {encoded} · {source} block "
                f"@({placement.block_x / 72:g}in, "
                f"{placement.block_y / 72:g}in) · {spec}"
            )
            if placement.warnings:
                text += " · " + " ".join(placement.warnings)
            return text
        if placement is not None:
            return (
                f"overlay on · Code 39 {encoded} · REFUSED: "
                + " ".join(placement.reasons)
                + f" · {spec}"
            )
        if obj.barcode_x is not None and obj.barcode_y is not None:
            position = (
                f"stored @({points_to_inches_text(obj.barcode_x)}in, "
                f"{points_to_inches_text(obj.barcode_y)}in)"
            )
        else:
            position = "auto"
        return f"overlay on · Code 39 {encoded} · {position} · {spec}"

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
        # Orientation-normalized matching: a profile cutting W×H belongs to
        # the Product whose final size is W×H or H×W.
        products = [
            product
            for product in Product.objects.order_by("name")
            if dims_match((product.final_width, product.final_height), dims)
        ]
        if not products:
            return "No products match this cut size."
        return format_html_join(
            ", ",
            '<a href="{}">{}</a>',
            (
                (
                    reverse("admin:impose_product_change", args=[p.pk]),
                    p.name if p.is_active else f"{p.name} (inactive)",
                )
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
                "<int:pk>/layout-preview/",
                self.admin_site.admin_view(self.layout_preview_view),
                name="cutter_cutterprofile_layout_preview_profile",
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

    def _preview_profile(self, values, pk=None):
        if pk is not None:
            return get_object_or_404(CutterProfile, pk=pk)
        raw = None
        for key in (
            "profile_id",
            "profile",
            "cutter_profile",
            "cutter_profile_id",
        ):
            if values.get(key):
                raw = values.get(key)
                break
        if raw is None:
            return None
        try:
            profile_pk = int(str(raw).strip())
        except (TypeError, ValueError):
            return None
        return CutterProfile.objects.filter(pk=profile_pk).first()

    def layout_preview_view(self, request, pk=None):
        if not self.has_view_permission(request):
            raise PermissionDenied
        values = request.POST.copy() if request.method == "POST" else request.GET.copy()
        profile = self._preview_profile(values, pk)
        if request.method == "POST":
            if "print_barcode" in request.POST:
                values["print_barcode"] = (
                    "1" if request.POST.get("print_barcode") else "0"
                )
            elif profile is None:
                values["print_barcode"] = "0"
        elif "print_barcode" not in values and profile is None:
            values["print_barcode"] = "1"
        geometry_changed = str(values.get("geometry_changed", "")).strip().lower() in {
            "1",
            "true",
            "on",
            "yes",
        } or geometry_values_changed(profile, values)
        return JsonResponse(
            build_cutter_preview_payload(
                values, geometry_changed=geometry_changed, profile=profile
            )
        )

    def export_jm646_view(self, request, pk):
        """Download a generated .Jm646 file (read-only, never sent to hardware)."""
        if not self.has_view_permission(request):
            raise PermissionDenied
        profile = get_object_or_404(CutterProfile, pk=pk)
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
            target = get_object_or_404(CutterProfile, pk=pk)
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
        return profile_preview_values(profile)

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
                context["preview_line_source"] = payload.get("line_source")
        return response
