from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.urls import path, reverse
from django.utils.html import format_html

from .forms import PrinterProfileAdminForm
from .models import PrinterProfile


@admin.action(description="Duplicate selected printer profile")
def duplicate_printer_profile_selected(modeladmin, request, queryset):
    if queryset.count() != 1:
        modeladmin.message_user(
            request,
            "Select exactly one printer profile to duplicate.",
            level=messages.WARNING,
        )
        return None
    source = queryset.first()
    add_url = reverse("admin:routing_printerprofile_add")
    return HttpResponseRedirect(f"{add_url}?duplicate={source.pk}")


@admin.register(PrinterProfile)
class PrinterProfileAdmin(admin.ModelAdmin):
    form = PrinterProfileAdminForm
    change_form_template = "admin/routing/printerprofile/change_form.html"
    list_display = [
        "name",
        "paper_stock",
        "copies",
        "duplex",
        "color_mode",
        "hold",
        "active",
        "needs_review",
    ]
    list_filter = [
        "active",
        "needs_review",
        "duplex",
        "color_mode",
        "hold",
        "paper_stock",
    ]
    search_fields = ["name", "paper_stock__key", "paper_stock__name", "notes"]
    list_select_related = ["paper_stock"]
    ordering = ["name"]
    actions = [duplicate_printer_profile_selected]
    readonly_fields = [
        "paper_stock_identity",
        "created_at",
        "updated_at",
    ]
    fieldsets = [
        (
            "Basics",
            {
                "fields": [
                    "name",
                    ("active", "needs_review"),
                    "paper_stock",
                    "paper_stock_identity",
                    "copies",
                    "notes",
                ]
            },
        ),
        (
            "Print settings",
            {
                "fields": [
                    ("duplex", "color_mode"),
                    "finishing",
                ],
                "description": (
                    "Media type/weight/color/size come from the linked PaperStock. "
                    "No geometry or tray numbers live on a PrinterProfile."
                ),
            },
        ),
        (
            "Fiery options",
            {
                "fields": [
                    ("fiery_preset_id", "printer_queue"),
                    "hold",
                    "fiery_options",
                ],
                "classes": ["wide"],
                "description": (
                    "Optional Fiery server preset id, queue/Hold behaviour, and "
                    "validated Fiery PPD options."
                ),
            },
        ),
        (
            "Additional raw options",
            {
                "fields": ["extra_lpr_options"],
                "classes": ["collapse"],
                "description": (
                    "Extra -o key=value options appended verbatim to the lpr "
                    "command, one per line."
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

    @admin.display(description="Linked paper identity")
    def paper_stock_identity(self, obj):
        if not obj or not obj.paper_stock_id:
            return "No paper stock linked"
        stock = obj.paper_stock
        stock_url = reverse("admin:estimates_paperstock_change", args=[stock.pk])
        if stock.fiery_pcmid:
            return format_html(
                '<span class="press-badge press-sync-synced">pcmid {}</span> '
                '<a href="{}">{}</a>',
                stock.fiery_pcmid,
                stock_url,
                stock.name,
            )
        return format_html(
            '<span class="press-badge press-sync-not-synced">No catalog match</span> '
            '<a href="{}">{}</a>',
            stock_url,
            stock.name,
        )

    def get_urls(self):
        custom = [
            path(
                "<int:pk>/duplicate/",
                self.admin_site.admin_view(self.duplicate_view),
                name="routing_printerprofile_duplicate",
            ),
        ]
        return custom + super().get_urls()

    def duplicate_view(self, request, pk):
        if not self.has_add_permission(request):
            raise PermissionDenied
        source = get_object_or_404(PrinterProfile, pk=pk)
        add_url = reverse("admin:routing_printerprofile_add")
        return HttpResponseRedirect(f"{add_url}?duplicate={source.pk}")

    def get_changeform_initial_data(self, request):
        duplicate = request.GET.get("duplicate")
        if duplicate:
            source = PrinterProfile.objects.filter(pk=duplicate).first()
            if source is not None:
                base = (source.name or "Printer profile").strip() or "Printer profile"
                suffix = " (copy)"
                name = f"{base[: 100 - len(suffix)]}{suffix}"
                counter = 2
                while PrinterProfile.objects.filter(name=name).exists():
                    suffix = f" (copy {counter})"
                    name = f"{base[: 100 - len(suffix)]}{suffix}"
                    counter += 1
                return {
                    "name": name,
                    "active": source.active,
                    "notes": source.notes,
                    "paper_stock": source.paper_stock_id,
                    "copies": source.copies,
                    "duplex": source.duplex,
                    "color_mode": source.color_mode,
                    "finishing": source.finishing,
                    "fiery_options": source.fiery_options,
                    "extra_lpr_options": source.extra_lpr_options,
                    "fiery_preset_id": source.fiery_preset_id,
                    "printer_queue": source.printer_queue,
                    "hold": source.hold,
                    "needs_review": source.needs_review,
                }
        return super().get_changeform_initial_data(request)
