from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import path, reverse
from django.utils.html import format_html_join

from apps.impose.forms import points_to_inches_text
from apps.impose.models import ImpositionTemplate, Size

from .duplo import (
    DuploFormatError,
    apply_duplo_job_to_profile,
    duplo_filename,
    duplo_job_to_profile_fields,
    parse_duplo_file,
    write_duplo_file,
)
from .duplo_geometry import DuploGeometryError
from .forms import GEOMETRY_FIELDS, INCH_FIELDS, CutterProfileAdminForm
from .models import CutterProfile
from .preview import build_cutter_preview_payload, preview_payload_from_cutter_form

_PT = 72.0  # points per inch


def _pts_to_in(val):
    return round(float(val) / _PT, 6) if val is not None else None


def _in_to_pts(val, default=None):
    return round(float(val) * _PT, 3) if val is not None else default


def _unique_profile_name(base, *, suffix=" (copy)"):
    base = (base or "Cutter profile").strip() or "Cutter profile"
    candidate = f"{base[: 100 - len(suffix)]}{suffix}"
    if not CutterProfile.objects.filter(name=candidate).exists():
        return candidate
    counter = 2
    while True:
        suffix = f" (copy {counter})"
        candidate = f"{base[: 100 - len(suffix)]}{suffix}"
        if not CutterProfile.objects.filter(name=candidate).exists():
            return candidate
        counter += 1


def _available_profile_name(base):
    """Use *base* when free, otherwise append a unique copy suffix."""
    base = (base or "Cutter profile").strip() or "Cutter profile"
    if not CutterProfile.objects.filter(name=base).exists():
        return base
    return _unique_profile_name(base)


@admin.action(description="Duplicate selected cutter profile")
def duplicate_profile_selected(modeladmin, request, queryset):
    if queryset.count() != 1:
        modeladmin.message_user(
            request,
            "Select exactly one cutter profile to duplicate.",
            level=messages.WARNING,
        )
        return None
    source = queryset.first()
    add_url = reverse("admin:cutter_cutterprofile_add")
    return HttpResponseRedirect(f"{add_url}?duplicate={source.pk}")


@admin.action(description="Import a .Jm646 job file")
def import_jm646_action(modeladmin, request, queryset):
    return HttpResponseRedirect(reverse("admin:cutter_cutterprofile_import_jm646"))


@admin.register(CutterProfile)
class CutterProfileAdmin(admin.ModelAdmin):
    form = CutterProfileAdminForm
    change_form_template = "admin/cutter/cutterprofile/change_form.html"
    change_list_template = "admin/cutter/cutterprofile/change_list.html"
    list_display = [
        "name",
        "duplo_code",
        "sheet_column",
        "cut_column",
        "grid_column",
        "barcode_column",
        "active",
        "template_count",
    ]
    list_filter = ["active", "sheet_size"]
    search_fields = ["name", "duplo_code", "notes"]
    list_select_related = ["sheet_size", "cut_size"]
    ordering = ["name"]
    actions = [duplicate_profile_selected, import_jm646_action]
    readonly_fields = ["paired_templates", "created_at", "updated_at"]
    fieldsets = [
        (
            "Profile",
            {
                "fields": [
                    "name",
                    "duplo_code",
                    "active",
                    "pair_template",
                    "paired_templates",
                    "notes",
                ]
            },
        ),
        (
            "Geometry",
            {
                "fields": [
                    ("sheet_size", "cut_size"),
                    "bleed",
                    ("margin_top", "margin_bottom"),
                    ("margin_right", "margin_left"),
                    ("gutter_horizontal", "gutter_vertical"),
                    ("columns", "rows"),
                ],
                "description": (
                    "Paper-agnostic cutter geometry, entered in inches and stored "
                    "in points. A paired PaperStock must share this sheet size."
                ),
            },
        ),
        (
            "Barcode placement",
            {
                "fields": [
                    "print_barcode",
                    ("barcode_x", "barcode_y"),
                    ("barcode_width", "barcode_height"),
                ],
                "description": (
                    "Barcode X/Y are measured from the bottom-left of the sheet."
                ),
            },
        ),
        (
            "Crease / slit / perforation lines",
            {
                "fields": [
                    "crease_lines",
                    "slit_lines",
                    "perforation_lines",
                ],
                "classes": ["collapse"],
                "description": (
                    "Optional structured JSON line lists read and written by "
                    "Duplo .Jm646 export/import. Leave as [] when not used."
                ),
            },
        ),
        (
            "Duplo DC-646 job settings",
            {
                "fields": ["duplo_settings"],
                "classes": ["collapse"],
                "description": (
                    "Validated JSON snapshot of PC Controller job settings: "
                    "marks, slot modules/tools/pattern X/Y units, machine flags, "
                    "exact 0.1 mm Slitter/Cut/Crease arrays and opaque bytes. "
                    "Imported .Jm646/.Am646 jobs fill this automatically; leave "
                    "as {} to derive defaults from the geometry fields."
                ),
            },
        ),
        (
            "Timestamps",
            {"fields": [("created_at", "updated_at")], "classes": ["collapse"]},
        ),
    ]

    def get_queryset(self, request):
        return (
            super()
            .get_queryset(request)
            .annotate(_template_count=Count("imposition_templates"))
        )

    @admin.display(description="Sheet")
    def sheet_column(self, obj):
        return obj.sheet_size.label if obj.sheet_size_id else "—"

    @admin.display(description="Cut")
    def cut_column(self, obj):
        return obj.cut_size.label if obj.cut_size_id else "—"

    @admin.display(description="Grid")
    def grid_column(self, obj):
        return f"{obj.columns} × {obj.rows}"

    @admin.display(description="Barcode")
    def barcode_column(self, obj):
        bits = []
        if obj.barcode_x is not None and obj.barcode_y is not None:
            bits.append(
                f"@{points_to_inches_text(obj.barcode_x)}in,"
                f"{points_to_inches_text(obj.barcode_y)}in"
            )
        if not obj.print_barcode:
            bits.append("overlay off")
        return " ".join(bits) or "—"

    @admin.display(description="Templates")
    def template_count(self, obj):
        return getattr(obj, "_template_count", 0)

    @admin.display(description="Paired templates")
    def paired_templates(self, obj):
        if not obj.pk:
            return "—"
        templates = obj.imposition_templates.order_by("name")
        if not templates:
            return "Not paired yet"
        return format_html_join(
            ", ",
            '<a href="{}">{}</a>',
            (
                (reverse("admin:impose_impositiontemplate_change", args=[t.pk]), t.name)
                for t in templates
            ),
        )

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
            path(
                "<int:pk>/duplicate/",
                self.admin_site.admin_view(self.duplicate_view),
                name="cutter_cutterprofile_duplicate",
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

    def duplicate_view(self, request, pk):
        if not self.has_add_permission(request):
            raise PermissionDenied
        source = get_object_or_404(CutterProfile, pk=pk)
        add_url = reverse("admin:cutter_cutterprofile_add")
        return HttpResponseRedirect(f"{add_url}?duplicate={source.pk}")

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
        """Parse an existing .Jm646 and create/populate a CutterProfile.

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
                f"Import .Jm646 into {target.name}"
                if target is not None
                else "Import .Jm646"
            ),
            "target_profile": target,
            "errors": [],
            "warnings": [],
            "parsed": None,
        }

        if request.method == "POST":
            upload = request.FILES.get("jm646_file")
            if upload is None:
                context["errors"] = ["Choose a .Jm646 file to import."]
                return render(
                    request,
                    "admin/cutter/cutterprofile/import_jm646.html",
                    context,
                    status=400,
                )
            if upload.size > 1_000_000:
                context["errors"] = ["File is too large for a .Jm646 single-job file."]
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

    def _initial_from_profile(self, source):
        data = {
            "name": _unique_profile_name(source.name),
            "duplo_code": source.duplo_code,
            "active": source.active,
            "notes": source.notes,
            "sheet_size": source.sheet_size_id,
            "cut_size": source.cut_size_id,
            "columns": source.columns,
            "rows": source.rows,
            "print_barcode": source.print_barcode,
            "crease_lines": source.crease_lines,
            "slit_lines": source.slit_lines,
            "perforation_lines": source.perforation_lines,
            "duplo_settings": source.duplo_settings,
        }
        for name in INCH_FIELDS:
            data[name] = points_to_inches_text(getattr(source, name)) or ""
        return data

    def _initial_from_template(self, template):
        profile = template.cutter_profile if template.cutter_profile_id else None
        if profile is not None:
            data = self._initial_from_profile(profile)
            data["name"] = _available_profile_name(template.name)
            data["notes"] = template.notes or profile.notes
            data["pair_template"] = template.pk
            return data
        return {
            "name": _available_profile_name(template.name),
            "duplo_code": "",
            "active": True,
            "notes": template.notes,
            "sheet_size": None,
            "cut_size": None,
            "columns": 1,
            "rows": 1,
            "print_barcode": True,
            "barcode_x": "",
            "barcode_y": "",
            "barcode_width": "1.25",
            "barcode_height": "0.35",
            "bleed": "0",
            "margin_top": "0",
            "margin_right": "0",
            "margin_bottom": "0",
            "margin_left": "0",
            "gutter_horizontal": "0",
            "gutter_vertical": "0",
            "crease_lines": [],
            "slit_lines": [],
            "perforation_lines": [],
            "duplo_settings": {},
            "pair_template": template.pk,
        }

    def get_changeform_initial_data(self, request):
        template_id = request.GET.get("template")
        template = None
        if template_id:
            template = (
                ImpositionTemplate.objects.select_related(
                    "cutter_profile__sheet_size",
                    "cutter_profile__cut_size",
                )
                .filter(pk=template_id)
                .first()
            )
        duplicate = request.GET.get("duplicate")
        if duplicate:
            source = CutterProfile.objects.filter(pk=duplicate).first()
            if source is not None:
                data = self._initial_from_profile(source)
                if template is not None:
                    data["pair_template"] = template.pk
                return data
        if template is not None:
            return self._initial_from_template(template)
        initial = super().get_changeform_initial_data(request)
        initial.setdefault("active", True)
        initial.setdefault("print_barcode", True)
        initial.setdefault("columns", 1)
        initial.setdefault("rows", 1)
        initial.setdefault("bleed", "0")
        initial.setdefault("margin_top", "0")
        initial.setdefault("margin_right", "0")
        initial.setdefault("margin_bottom", "0")
        initial.setdefault("margin_left", "0")
        initial.setdefault("gutter_horizontal", "0")
        initial.setdefault("gutter_vertical", "0")
        initial.setdefault("barcode_width", "1.25")
        initial.setdefault("barcode_height", "0.35")
        if "sheet_size" not in initial:
            sheet = Size.objects.filter(width=936, height=1368).first()
            if sheet is not None:
                initial["sheet_size"] = sheet.pk
        return initial

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        extra_context = extra_context or {}
        extra_context["layout_preview_url"] = reverse(
            "admin:cutter_cutterprofile_layout_preview"
        )
        if object_id is None:
            duplicate = request.GET.get("duplicate")
            if duplicate:
                source = CutterProfile.objects.filter(pk=duplicate).first()
                if source is not None:
                    extra_context["duplicate_source"] = source
            template_id = request.GET.get("template")
            if template_id:
                template = ImpositionTemplate.objects.filter(pk=template_id).first()
                if template is not None:
                    extra_context["pair_template_source"] = template
            if not duplicate and not template_id:
                extra_context["start_from_templates"] = list(
                    ImpositionTemplate.objects.only("id", "name").order_by("name")
                )
                extra_context["start_from_profiles"] = list(
                    CutterProfile.objects.only("id", "name").order_by("name")
                )
        response = super().changeform_view(request, object_id, form_url, extra_context)
        context = getattr(response, "context_data", None)
        if context is not None:
            adminform = context.get("adminform")
            if adminform is not None:
                payload = preview_payload_from_cutter_form(adminform.form)
                context["preview_payload"] = payload
                context["preview_svg"] = payload["svg"]
                context["preview_metrics"] = payload["metrics"]
                context["preview_warnings"] = payload["warnings"]
                context["preview_duplo"] = payload.get("duplo")
        return response

    def save_model(self, request, obj, form, change):
        if (
            any(field in form.changed_data for field in GEOMETRY_FIELDS)
            and isinstance(obj.duplo_settings, dict)
            and obj.duplo_settings
        ):
            # Let the codec re-derive exact line arrays from the edited
            # geometry while keeping marks/module/machine settings.
            obj.duplo_settings = {
                key: value
                for key, value in obj.duplo_settings.items()
                if key not in {"slitters", "cuts", "creases"}
            }
        super().save_model(request, obj, form, change)
        template = form.cleaned_data.get("pair_template")
        if template is not None and template.cutter_profile_id != obj.pk:
            template.cutter_profile = obj
            try:
                template.full_clean()
            except ValidationError as exc:
                self.message_user(
                    request,
                    f"Could not pair cutter profile '{obj.name}' into template "
                    f"'{template.name}': " + "; ".join(exc.messages),
                    level=messages.ERROR,
                )
            else:
                template.save(update_fields=["cutter_profile", "updated_at"])
                self.message_user(
                    request,
                    f"Paired cutter profile '{obj.name}' into template '{template.name}'.",
                    level=messages.SUCCESS,
                )
