from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import path, reverse
from django.utils.html import format_html_join

from apps.impose.forms import points_to_inches_text
from apps.impose.models import ImpositionTemplate, Size
from core.admin_mixins import ImportExportAdminMixin

from .forms import INCH_FIELDS, CutterProfileAdminForm
from .models import CutterProfile, CutterProgram
from .preview import build_cutter_preview_payload, preview_payload_from_cutter_form

_PT = 72.0  # points per inch


def _pts_to_in(val):
    return round(float(val) / _PT, 6) if val is not None else None


def _in_to_pts(val, default=None):
    return round(float(val) * _PT, 3) if val is not None else default


@admin.register(CutterProgram)
class CutterProgramAdmin(ImportExportAdminMixin, admin.ModelAdmin):
    list_display = [
        "name",
        "duplo_code",
        "active",
        "barcode_x",
        "barcode_y",
        "barcode_width",
        "barcode_height",
    ]
    list_filter = ["active"]
    search_fields = ["name", "duplo_code"]
    fieldsets = [
        (None, {"fields": ["name", "duplo_code", "description", "active"]}),
        (
            "Barcode placement",
            {"fields": ["barcode_x", "barcode_y", "barcode_width", "barcode_height"]},
        ),
    ]
    import_label = "Cutter Programs"
    export_filename = "cutter_programs.json"
    export_key = "cutter_programs"

    def obj_to_dict(self, obj):
        return {
            "name": obj.name,
            "duplo_code": obj.duplo_code,
            "description": obj.description,
            "active": obj.active,
            "barcode_x": _pts_to_in(obj.barcode_x),
            "barcode_y": _pts_to_in(obj.barcode_y),
            "barcode_width": _pts_to_in(obj.barcode_width),
            "barcode_height": _pts_to_in(obj.barcode_height),
        }

    def dict_to_obj(self, d, overwrite):
        name = (d.get("name") or "").strip()
        if not name:
            return ("error", "Skipped entry with missing name.")
        fields = {
            "duplo_code": d.get("duplo_code", ""),
            "description": d.get("description", ""),
            "active": bool(d.get("active", True)),
            "barcode_x": _in_to_pts(d.get("barcode_x")),
            "barcode_y": _in_to_pts(d.get("barcode_y")),
            "barcode_width": _in_to_pts(d.get("barcode_width"), default=90.0),
            "barcode_height": _in_to_pts(d.get("barcode_height"), default=25.2),
        }
        existing = CutterProgram.objects.filter(name=name).first()
        if existing:
            if overwrite:
                for k, v in fields.items():
                    setattr(existing, k, v)
                existing.save()
                return ("updated", None)
            return ("skipped", None)
        CutterProgram.objects.create(name=name, **fields)
        return ("created", None)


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


def _size_for_dims(width, height):
    if width is None or height is None:
        return None
    return Size.objects.filter(width=width, height=height).first()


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


@admin.register(CutterProfile)
class CutterProfileAdmin(admin.ModelAdmin):
    form = CutterProfileAdminForm
    change_form_template = "admin/cutter/cutterprofile/change_form.html"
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
    actions = [duplicate_profile_selected]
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
                    "Paper-agnostic cutter geometry in points/inches. "
                    "Sheet size must match the paired PaperStock sheet size."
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
                    "Barcode X/Y are measured from the bottom-left of the sheet. "
                    "When a legacy cutter program is linked, its placement wins."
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
                    "Structured JSON line lists for future Duplo .Jm646 "
                    "generation. Leave as [] when not used."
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
                "<int:pk>/duplicate/",
                self.admin_site.admin_view(self.duplicate_view),
                name="cutter_cutterprofile_duplicate",
            ),
        ]
        return custom + super().get_urls()

    def layout_preview_view(self, request):
        values = request.POST.copy() if request.method == "POST" else request.GET.copy()
        if request.method == "POST":
            values["print_barcode"] = "1" if request.POST.get("print_barcode") else "0"
        elif "print_barcode" not in values:
            values["print_barcode"] = "1"
        return JsonResponse(build_cutter_preview_payload(values))

    def duplicate_view(self, request, pk):
        if not self.has_add_permission(request):
            raise PermissionDenied
        source = get_object_or_404(CutterProfile, pk=pk)
        add_url = reverse("admin:cutter_cutterprofile_add")
        return HttpResponseRedirect(f"{add_url}?duplicate={source.pk}")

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
        }
        for name in INCH_FIELDS:
            data[name] = points_to_inches_text(getattr(source, name)) or ""
        return data

    def _initial_from_template(self, template):
        profile = template.cutter_profile
        cutter_program = template.cutter_program
        sheet_dims = template.effective_sheet_dims
        cut_dims = template.effective_cut_dims
        sheet = (
            template.sheet_size.size
            if template.sheet_size_id and template.sheet_size.size_id
            else _size_for_dims(*(sheet_dims or (None, None)))
        )
        cut = (
            template.cut_size.size
            if template.cut_size_id and template.cut_size.size_id
            else _size_for_dims(*(cut_dims or (None, None)))
        )
        if cutter_program is not None:
            barcode_x = (
                cutter_program.barcode_x
                if cutter_program.barcode_x is not None
                else template.barcode_x
            )
            barcode_y = (
                cutter_program.barcode_y
                if cutter_program.barcode_y is not None
                else template.barcode_y
            )
            barcode_width = cutter_program.barcode_width or template.barcode_width
            barcode_height = cutter_program.barcode_height or template.barcode_height
            duplo_code = cutter_program.duplo_code
        elif profile is not None:
            barcode_x = profile.barcode_x
            barcode_y = profile.barcode_y
            barcode_width = profile.barcode_width
            barcode_height = profile.barcode_height
            duplo_code = profile.duplo_code
        else:
            barcode_x = template.barcode_x
            barcode_y = template.barcode_y
            barcode_width = template.barcode_width
            barcode_height = template.barcode_height
            duplo_code = ""
        data = {
            "name": _unique_profile_name(template.name),
            "duplo_code": duplo_code,
            "active": True,
            "notes": template.notes,
            "sheet_size": sheet.pk if sheet else None,
            "cut_size": cut.pk if cut else None,
            "columns": template.columns,
            "rows": template.rows,
            "print_barcode": template.print_barcode,
            "barcode_x": points_to_inches_text(barcode_x) or "",
            "barcode_y": points_to_inches_text(barcode_y) or "",
            "barcode_width": points_to_inches_text(barcode_width) or "",
            "barcode_height": points_to_inches_text(barcode_height) or "",
            "bleed": points_to_inches_text(template.bleed) or "",
            "margin_top": points_to_inches_text(template.margin_top) or "",
            "margin_right": points_to_inches_text(template.margin_right) or "",
            "margin_bottom": points_to_inches_text(template.margin_bottom) or "",
            "margin_left": points_to_inches_text(template.margin_left) or "",
            "gutter_horizontal": "0",
            "gutter_vertical": "0",
            "pair_template": template.pk,
        }
        if profile is not None:
            data["crease_lines"] = profile.crease_lines
            data["slit_lines"] = profile.slit_lines
            data["perforation_lines"] = profile.perforation_lines
        return data

    def get_changeform_initial_data(self, request):
        duplicate = request.GET.get("duplicate")
        if duplicate:
            source = CutterProfile.objects.filter(pk=duplicate).first()
            if source is not None:
                return self._initial_from_profile(source)
        template_id = request.GET.get("template")
        if template_id:
            template = (
                ImpositionTemplate.objects.select_related(
                    "sheet_size__size",
                    "cut_size__size",
                    "cutter_program",
                    "cutter_profile",
                )
                .filter(pk=template_id)
                .first()
            )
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
        return response

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        template = form.cleaned_data.get("pair_template")
        if template is not None and template.cutter_profile_id != obj.pk:
            template.cutter_profile = obj
            template.save(update_fields=["cutter_profile"])
            self.message_user(
                request,
                f"Paired cutter profile '{obj.name}' into template '{template.name}'.",
                level=messages.SUCCESS,
            )
