import json
from decimal import Decimal

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from apps.impose.options import dims_label, stock_sheet_dims

from .forms import PaperStockAdminForm
from .models import Estimate, PaperStock
from .paper_catalog import (
    catalog_entry_collisions,
    catalog_entry_fields,
    find_catalog_entry,
    load_catalog_entries,
    search_catalog_entries,
    suggest_stock_key,
)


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
            ("needs_manual", "Needs manual mapping"),
            ("no_match", "No catalog match"),
            ("never", "Never synced"),
            ("inactive", "Inactive"),
        )

    def queryset(self, request, queryset):
        value = self.value()
        if value == "synced":
            return queryset.exclude(fiery_pcmid="").filter(active=True)
        if value == "needs_manual":
            return queryset.filter(fiery_pcmid="", needs_manual_mapping=True)
        if value == "no_match":
            return queryset.filter(
                fiery_pcmid="",
                needs_manual_mapping=False,
                fiery_synced_at__isnull=False,
            )
        if value == "never":
            return queryset.filter(
                fiery_pcmid="",
                needs_manual_mapping=False,
                fiery_synced_at__isnull=True,
            )
        if value == "inactive":
            return queryset.filter(active=False)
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


def _catalog_initial_data(entry):
    """Initial values for creating a new PaperStock from a catalog entry."""
    fields = catalog_entry_fields(entry)
    existing_keys = PaperStock.objects.values_list("key", flat=True)
    key = suggest_stock_key(entry, existing_keys=list(existing_keys))
    return {
        "key": key,
        "name": entry.name[:200] or key,
        "kind": entry.kind,
        "active": True,
        "core": False,
        "catalog_entry": entry.pcmid or entry.id,
        **fields,
    }


@admin.register(PaperStock)
class PaperStockAdmin(admin.ModelAdmin):
    form = PaperStockAdminForm
    change_list_template = "admin/estimates/paperstock/change_list.html"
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
    ordering = ["name"]
    readonly_fields = [
        "sync_badge",
        "catalog_mapping",
        "sheet_dimensions",
        "fiery_pcmid",
        "fiery_catalog_name",
        "fiery_media_type",
        "fiery_media_weight",
        "fiery_weight_gsm",
        "fiery_media_color",
        "fiery_print_size",
        "fiery_dimension",
        "fiery_ppd_settings_display",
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
                    ("cmp_item", "carton"),
                    "price_per_m",
                    "notes",
                ],
                "description": (
                    "PaperStock is the paper record: stable key, local pricing, "
                    "notes, and active flag. Press sheet dimensions come from "
                    "the linked Fiery catalog entry below. Cutter geometry "
                    "lives on CutterProfile; print settings live in this "
                    "stock's own print preset below."
                ),
            },
        ),
        (
            "Fiery press identity (read-only)",
            {
                "fields": [
                    "sync_badge",
                    "catalog_mapping",
                    "catalog_entry",
                    ("fiery_pcmid", "fiery_catalog_name"),
                    ("fiery_media_type", "fiery_media_weight", "fiery_weight_gsm"),
                    ("fiery_media_color", "fiery_print_size"),
                    "fiery_dimension",
                    "sheet_dimensions",
                    "fiery_ppd_settings_display",
                    "fiery_synced_at",
                ],
                "description": (
                    "Choose a Fiery catalog entry above to link or relink this "
                    "stock. Selection populates every press-derived field from "
                    "the catalog (pcmid, media attrs, ppd_settings, and "
                    "authoritative sheet dimensions). Local identity, pricing, "
                    "active flag, and print preset are never overwritten. "
                    "The same fields are kept current by "
                    "<code>manage.py sync_fiery_paper_catalog</code>."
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
        return format_html(
            '{} <span class="tpl-muted">({} × {} pt)</span>',
            dims_label(*dims),
            f"{float(dims[0]):g}",
            f"{float(dims[1]):g}",
        )

    @admin.display(description="Current Fiery mapping")
    def catalog_mapping(self, obj):
        if not obj.fiery_pcmid:
            if obj.needs_manual_mapping:
                return mark_safe(
                    '<span class="press-badge press-sync-needs-manual-mapping">'
                    "Needs manual mapping</span> "
                    "No Fiery catalog entry is linked. Choose one below."
                )
            return mark_safe(
                "No Fiery catalog entry is linked. Choose a catalog entry below "
                "and activate the stock."
            )
        base = format_html(
            "<div><strong>pcmid:</strong> <code>{}</code> &nbsp; "
            "<strong>Catalog:</strong> {} &nbsp; "
            "<strong>Sheet:</strong> {} &nbsp; "
            "<strong>Synced:</strong> {}</div>",
            obj.fiery_pcmid,
            obj.fiery_catalog_name or "—",
            dims_label(*stock_sheet_dims(obj))
            if stock_sheet_dims(obj) is not None
            else "—",
            obj.fiery_synced_at or "—",
        )
        collisions = catalog_entry_collisions(obj.fiery_pcmid, exclude_pk=obj.pk)
        if not collisions:
            return base
        names = ", ".join(f"{stock.name} ({stock.key})" for stock in collisions)
        return format_html(
            '{}<div class="alert alert-warning" style="margin-top:.5rem">'
            "<strong>Collision warning:</strong> pcmid {} is already linked to "
            "{}. Relinking is allowed, but multiple stocks share one Fiery "
            "catalog entry.</div>",
            base,
            obj.fiery_pcmid,
            names,
        )

    @admin.display(description="Raw Fiery ppd_settings")
    def fiery_ppd_settings_display(self, obj):
        if not obj.fiery_ppd_settings:
            return "—"
        text = json.dumps(obj.fiery_ppd_settings, indent=2, sort_keys=True)
        return format_html('<pre style="white-space:pre-wrap;margin:0">{}</pre>', text)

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

    def get_urls(self):
        custom = [
            path(
                "catalog/",
                self.admin_site.admin_view(self.catalog_lookup_view),
                name="estimates_paperstock_catalog_lookup",
            ),
            path(
                "catalog/search/",
                self.admin_site.admin_view(self.catalog_search_view),
                name="estimates_paperstock_catalog_search",
            ),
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

    def _require_catalog_permission(self, request):
        if not (
            self.has_view_permission(request)
            or self.has_add_permission(request)
            or self.has_change_permission(request)
        ):
            raise PermissionDenied

    def _search_kwargs(self, request):
        return {
            "query": request.GET.get("q", ""),
            "pcmid": request.GET.get("pcmid", ""),
            "name": request.GET.get("name", ""),
            "dimension": request.GET.get("dimension", ""),
            "weight": request.GET.get("weight", ""),
            "media_type": request.GET.get("media_type", ""),
            "media_color": request.GET.get("media_color", ""),
        }

    def catalog_lookup_view(self, request):
        self._require_catalog_permission(request)
        error = ""
        entries = []
        try:
            entries = load_catalog_entries()
        except Exception as exc:  # noqa: BLE001 - admin must degrade gracefully
            error = str(exc)
        search = self._search_kwargs(request)
        if entries:
            entries = search_catalog_entries(entries=entries, **search)
        existing_by_pcmid: dict[str, list[PaperStock]] = {}
        for stock in PaperStock.objects.order_by("key"):
            if stock.fiery_pcmid:
                existing_by_pcmid.setdefault(stock.fiery_pcmid, []).append(stock)
        rows = []
        for entry in entries:
            linked = existing_by_pcmid.get(entry.pcmid or entry.id, [])
            rows.append(
                {
                    "entry": entry,
                    "linked_stocks": linked,
                    "collision": len(linked) > 1,
                    "label": entry.summary(),
                }
            )
        context = {
            **self.admin_site.each_context(request),
            "title": "Create from Fiery catalog",
            "opts": self.model._meta,
            "rows": rows,
            "query": search["query"],
            "filters": search,
            "catalog_error": error,
            "add_url": reverse("admin:estimates_paperstock_add"),
        }
        return TemplateResponse(
            request,
            "admin/estimates/paperstock/catalog_lookup.html",
            context,
        )

    def catalog_search_view(self, request):
        self._require_catalog_permission(request)
        search = self._search_kwargs(request)
        try:
            entries = load_catalog_entries()
        except Exception as exc:  # noqa: BLE001 - admin must degrade gracefully
            return JsonResponse({"ok": False, "error": str(exc)}, status=503)
        matches = search_catalog_entries(entries=entries, **search)
        return JsonResponse(
            {
                "ok": True,
                "count": len(matches),
                "entries": [
                    {
                        **entry.summary(),
                        "search": "",
                        "label": entry.name,
                    }
                    for entry in matches
                ],
            }
        )

    def render_change_form(
        self, request, context, add=False, change=False, form_url="", obj=None
    ):
        collisions: dict[str, list[str]] = {}
        for stock in PaperStock.objects.exclude(fiery_pcmid="").order_by("key"):
            collisions.setdefault(stock.fiery_pcmid, []).append(
                f"{stock.name} ({stock.key})"
            )
        context["catalog_collisions"] = collisions
        adminform = context.get("adminform")
        form = getattr(adminform, "form", None)
        if add and form is not None:
            prefill_key = (
                request.GET.get("catalog") or request.GET.get("from_catalog") or ""
            )
            context["catalog_prefill"] = form.catalog_entries_by_key.get(
                str(prefill_key).strip()
            )
        return super().render_change_form(
            request, context, add=add, change=change, form_url=form_url, obj=obj
        )

    def get_changeform_initial_data(self, request):
        duplicate = request.GET.get("duplicate")
        if duplicate:
            source = PaperStock.objects.filter(pk=duplicate).first()
            if source is not None:
                key, name = _unique_stock_identity(source)
                initial = {
                    "key": key,
                    "name": name,
                    "kind": source.kind,
                    "active": source.active,
                    "sheet_width": source.sheet_width,
                    "sheet_height": source.sheet_height,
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
                    "fiery_pcmid": source.fiery_pcmid,
                    "fiery_catalog_name": source.fiery_catalog_name,
                    "fiery_media_type": source.fiery_media_type,
                    "fiery_media_weight": source.fiery_media_weight,
                    "fiery_weight_gsm": source.fiery_weight_gsm,
                    "fiery_media_color": source.fiery_media_color,
                    "fiery_print_size": source.fiery_print_size,
                    "fiery_dimension": source.fiery_dimension,
                    "fiery_ppd_settings": source.fiery_ppd_settings,
                    "fiery_synced_at": source.fiery_synced_at,
                    "catalog_entry": source.fiery_pcmid,
                }
                return initial
        catalog_key = (
            request.GET.get("catalog") or request.GET.get("from_catalog") or ""
        ).strip()
        if catalog_key:
            try:
                entries = load_catalog_entries()
                entry = find_catalog_entry(catalog_key, entries=entries)
            except Exception as exc:  # noqa: BLE001 - admin must degrade gracefully
                entry = None
                messages.warning(request, str(exc))
            if entry is None:
                messages.warning(
                    request,
                    f"Unknown Fiery catalog entry {catalog_key!r}; "
                    "choose an entry in the lookup below.",
                )
            else:
                initial = super().get_changeform_initial_data(request)
                initial.update(_catalog_initial_data(entry))
                return initial
        initial = super().get_changeform_initial_data(request)
        initial.setdefault("kind", PaperStock.Kind.SHEET)
        initial.setdefault("active", True)
        initial.setdefault("sheet_width", Decimal("936"))
        initial.setdefault("sheet_height", Decimal("1368"))
        return initial

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if obj.fiery_pcmid:
            collisions = catalog_entry_collisions(obj.fiery_pcmid, exclude_pk=obj.pk)
            if collisions:
                names = ", ".join(f"{stock.name} ({stock.key})" for stock in collisions)
                messages.warning(
                    request,
                    f"Collision warning: pcmid {obj.fiery_pcmid} is already "
                    f"linked to {names}. Multiple stocks can share one "
                    "catalog entry, but verify this is intentional.",
                )
            if form.selected_catalog_entry is not None:
                messages.success(
                    request,
                    f"Linked to Fiery catalog entry [{obj.fiery_pcmid}] "
                    f"{obj.fiery_catalog_name}.",
                )
