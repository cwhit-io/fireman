from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.urls import path, reverse
from django.utils.html import format_html

from apps.impose.options import dims_label, stock_sheet_dims

from .forms import PaperStockAdminForm
from .models import Estimate, PaperStock


@admin.register(Estimate)
class EstimateAdmin(admin.ModelAdmin):
    list_display = (
        "title",
        "total",
        "ministry",
        "gl_number",
        "paper_unknown",
        "updated_at",
    )
    list_filter = ("paper_unknown",)
    search_fields = ("title", "ministry", "gl_number", "account_name", "notes")
    readonly_fields = ("result", "created_at", "updated_at")
    ordering = ("-updated_at",)


class SyncStatusFilter(admin.SimpleListFilter):
    title = "Fiery sync"
    parameter_name = "sync"

    def lookups(self, request, model_admin):
        return (
            ("synced", "Synced with catalog"),
            ("no_match", "No catalog match"),
            ("never", "Never synced"),
        )

    def queryset(self, request, queryset):
        value = self.value()
        if value == "synced":
            return queryset.exclude(fiery_pcmid="")
        if value == "no_match":
            return queryset.filter(fiery_pcmid="", fiery_synced_at__isnull=False)
        if value == "never":
            return queryset.filter(fiery_pcmid="", fiery_synced_at__isnull=True)
        return queryset


def _unique_stock_identity(source):
    base_key = (source.key or "stock").strip() or "stock"
    suffix = "-copy"
    key = f"{base_key[: 100 - len(suffix)]}{suffix}"
    counter = 2
    while PaperStock.objects.filter(key=key).exists():
        suffix = f"-copy-{counter}"
        key = f"{base_key[: 100 - len(suffix)]}{suffix}"
        counter += 1
    base_name = (source.name or "Paper stock").strip() or "Paper stock"
    name = f"{base_name[: 200 - 7]} (copy)"
    counter = 2
    while PaperStock.objects.filter(name=name).exists():
        suffix = f" (copy {counter})"
        name = f"{base_name[: 200 - len(suffix)]}{suffix}"
        counter += 1
    return key, name


@admin.action(description="Duplicate selected paper stock")
def duplicate_paper_stock_selected(modeladmin, request, queryset):
    if queryset.count() != 1:
        modeladmin.message_user(
            request,
            "Select exactly one paper stock to duplicate.",
            level=messages.WARNING,
        )
        return None
    source = queryset.first()
    add_url = reverse("admin:estimates_paperstock_add")
    return HttpResponseRedirect(f"{add_url}?duplicate={source.pk}")


@admin.register(PaperStock)
class PaperStockAdmin(admin.ModelAdmin):
    form = PaperStockAdminForm
    actions = [duplicate_paper_stock_selected]
    list_display = [
        "key",
        "name",
        "kind",
        "sheet_column",
        "price_column",
        "preset_column",
        "core",
        "sync_badge",
        "updated_at",
    ]
    list_display_links = ["key", "name"]
    list_filter = ["kind", "active", "core", SyncStatusFilter]
    search_fields = [
        "key",
        "name",
        "cmp_item",
        "fiery_pcmid",
        "fiery_catalog_name",
    ]
    list_select_related = ["sheet_size"]
    ordering = ["name"]
    readonly_fields = [
        "sync_badge",
        "sheet_dimensions",
        "fiery_pcmid",
        "fiery_catalog_name",
        "fiery_media_type",
        "fiery_media_weight",
        "fiery_weight_gsm",
        "fiery_media_color",
        "fiery_print_size",
        "fiery_dimension",
        "fiery_synced_at",
        "created_at",
        "updated_at",
    ]
    fieldsets = [
        (
            "Paper identity & local pricing",
            {
                "fields": [
                    "key",
                    "name",
                    ("kind", "active", "core"),
                    "sheet_size",
                    "sheet_dimensions",
                    ("cmp_item", "carton"),
                    "price_per_m",
                    "notes",
                ],
                "description": (
                    "PaperStock is the paper record: stable key, local pricing, "
                    "sheet size, and read-only Fiery media identity. Cutter "
                    "geometry lives on CutterProfile; print settings live in "
                    "this stock's own print preset below."
                ),
            },
        ),
        (
            "Fiery press identity (read-only)",
            {
                "fields": [
                    "sync_badge",
                    ("fiery_pcmid", "fiery_catalog_name"),
                    ("fiery_media_type", "fiery_media_weight", "fiery_weight_gsm"),
                    ("fiery_media_color", "fiery_print_size"),
                    "fiery_dimension",
                    "fiery_synced_at",
                ],
                "description": (
                    "Synced read-only from the Fiery paper catalog via "
                    "<code>manage.py sync_fiery_paper_catalog</code>. "
                    "Local pricing is never overwritten by the sync."
                ),
            },
        ),
        (
            "Print preset",
            {
                "fields": [
                    ("duplex", "color_mode"),
                    "finishing",
                    ("fiery_preset_id", "printer_queue"),
                    "hold",
                    "fiery_options",
                    "extra_lpr_options",
                ],
                "description": (
                    "Print settings applied when a job prints on this stock. "
                    "These fields were folded from the stock's old "
                    "PrinterProfile — that screen is retired, so edit the "
                    "preset here. Duplex and color mode default to the printer "
                    "default. Hold submits to the Fiery Hold queue (required "
                    "by the API transport). Fiery options are PPD attributes "
                    "sent as job attributes (JSON object); extra LPR options "
                    "are appended verbatim to the lpr command, one per line."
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
        dims = stock_sheet_dims(obj)
        if dims is None:
            return "—"
        return dims_label(*dims)

    @admin.display(description="Sheet dimensions")
    def sheet_dimensions(self, obj):
        dims = stock_sheet_dims(obj)
        if dims is None:
            return "—"
        return dims_label(*dims)

    @admin.display(description="Price / 1,000")
    def price_column(self, obj):
        if obj.price_per_m is None:
            return "Unknown"
        return f"${obj.price_per_m}"

    @admin.display(description="Print preset")
    def preset_column(self, obj):
        return f"{obj.duplex} · {obj.color_mode} · {obj.printer_queue}"

    @admin.display(description="Sync status")
    def sync_badge(self, obj):
        status = obj.sync_status
        slug = status.lower().replace(" ", "-")
        return format_html(
            '<span class="press-badge press-sync-{}">{}</span>', slug, status
        )

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        field = super().formfield_for_dbfield(db_field, request, **kwargs)
        if field is None:
            return field
        labels = {
            "duplex": "Duplex",
            "color_mode": "Color mode",
            "finishing": "Finishing",
            "fiery_preset_id": "Fiery preset ID",
            "printer_queue": "Printer queue",
            "hold": "Hold on Fiery",
            "fiery_options": "Fiery options (JSON object)",
            "extra_lpr_options": "Extra LPR options",
        }
        if db_field.name in labels:
            field.label = labels[db_field.name]
        return field

    def save_model(self, request, obj, form, change):
        # Keep the denormalized sheet dimension columns mirroring the
        # sheet_size FK (the FK stays authoritative until the runtime
        # cutover lane; the columns are what option pairing reads first).
        if obj.sheet_size_id:
            obj.sheet_width = obj.sheet_size.width
            obj.sheet_height = obj.sheet_size.height
        else:
            obj.sheet_width = None
            obj.sheet_height = None
        super().save_model(request, obj, form, change)

    def get_urls(self):
        custom = [
            path(
                "<int:pk>/duplicate/",
                self.admin_site.admin_view(self.duplicate_view),
                name="estimates_paperstock_duplicate",
            ),
        ]
        return custom + super().get_urls()

    def duplicate_view(self, request, pk):
        if not self.has_add_permission(request):
            raise PermissionDenied
        source = get_object_or_404(PaperStock, pk=pk)
        add_url = reverse("admin:estimates_paperstock_add")
        return HttpResponseRedirect(f"{add_url}?duplicate={source.pk}")

    def get_changeform_initial_data(self, request):
        duplicate = request.GET.get("duplicate")
        if duplicate:
            source = PaperStock.objects.filter(pk=duplicate).first()
            if source is not None:
                key, name = _unique_stock_identity(source)
                return {
                    "key": key,
                    "name": name,
                    "kind": source.kind,
                    "active": source.active,
                    "sheet_size": source.sheet_size_id,
                    "core": source.core,
                    "cmp_item": source.cmp_item,
                    "carton": source.carton,
                    "price_per_m": source.price_per_m,
                    "notes": source.notes,
                    "duplex": source.duplex,
                    "color_mode": source.color_mode,
                    "finishing": source.finishing,
                    "fiery_options": source.fiery_options,
                    "extra_lpr_options": source.extra_lpr_options,
                    "fiery_preset_id": source.fiery_preset_id,
                    "printer_queue": source.printer_queue,
                    "hold": source.hold,
                }
        initial = super().get_changeform_initial_data(request)
        initial.setdefault("kind", PaperStock.Kind.SHEET)
        initial.setdefault("active", True)
        if "sheet_size" not in initial:
            from apps.impose.models import Size

            sheet = Size.objects.filter(width=936, height=1368).first()
            if sheet is not None:
                initial["sheet_size"] = sheet.pk
        return initial
