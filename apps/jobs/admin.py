from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.urls import reverse
from django.utils.html import format_html

from .models import PrintJob


def status_badge(job):
    """Status pill. Colors live in static/css/admin.css."""
    return format_html(
        '<span class="ember-status ember-status-{}">{}</span>',
        job.status,
        job.get_status_display(),
    )


def _copy_field(value):
    """Value plus a Copy button. The admin navbar handles the click."""
    return format_html(
        '<span class="ember-copy"><code>{}</code>'
        '<button type="button" data-copy="{}">Copy</button></span>',
        value,
        value,
    )


@admin.action(description="Reprocess and reroute selected jobs")
def reprocess_and_reroute(modeladmin, request, queryset):
    """Bulk-change the paper stock (print preset follows the stock), reset to
    PENDING, and re-queue jobs. Jobs whose product option does not fit the
    chosen stock are skipped with a warning."""
    from apps.estimates.models import PaperStock
    from apps.impose.jobspec import JobSpecError
    from apps.impose.options import resolve_product_job_spec
    from apps.jobs.tasks import process_job_task

    if not modeladmin.has_change_permission(request):
        raise PermissionDenied

    if request.POST.get("apply") == "1":
        if request.method != "POST":
            return None
        stock_id = request.POST.get("paper_stock")
        try:
            stock = PaperStock.objects.get(pk=stock_id)
        except PaperStock.DoesNotExist:
            modeladmin.message_user(
                request, "Invalid paper stock selected.", level="error"
            )
            return None

        count = 0
        skipped = 0
        errors = 0
        for job in queryset:
            if not (job.product_id and job.cutter_profile_id):
                skipped += 1
                continue
            try:
                spec = resolve_product_job_spec(
                    job.product, job.cutter_profile, stock, validate_fiery=False
                )
            except JobSpecError:
                skipped += 1
                continue
            job.paper_stock = stock
            job.job_spec = spec.to_dict()
            job.status = PrintJob.Status.PENDING
            job.save(update_fields=["paper_stock", "job_spec", "status"])
            try:
                process_job_task.delay(str(job.pk))
                count += 1
            except Exception:
                errors += 1
        if count:
            modeladmin.message_user(
                request,
                f'Reprocessing {count} job(s) on stock "{stock.name}".',
            )
        if skipped:
            modeladmin.message_user(
                request,
                f"{skipped} job(s) skipped (no product option, or the stock "
                "does not fit the option's sheet size).",
                level="warning",
            )
        if errors:
            modeladmin.message_user(
                request,
                f"{errors} job(s) could not be queued (broker unavailable?).",
                level="warning",
            )
        return None

    stocks = (
        PaperStock.objects.filter(active=True).exclude(fiery_pcmid="").order_by("name")
    )
    return render(
        request,
        "admin/jobs/printjob/reroute_action.html",
        {
            "queryset": queryset,
            "stocks": stocks,
            "opts": modeladmin.model._meta,
            "action_checkbox_name": admin.helpers.ACTION_CHECKBOX_NAME,
            "current_action": "reprocess_and_reroute",
        },
    )


@admin.register(PrintJob)
class PrintJobAdmin(admin.ModelAdmin):
    list_display = [
        "name",
        "owner",
        "colored_status",
        "page_count",
        "page_size_label",
        "product_type",
        "is_saved",
        "is_global",
        "created_at",
    ]
    list_filter = ["status", "product_type", "is_saved", "is_global"]
    search_fields = ["name", "product_type"]
    readonly_fields = [
        "job_id_with_copy",
        "colored_status",
        "page_count",
        "page_width",
        "page_height",
        "page_size_label",
        "file_path_with_copy",
        "imposed_file_path_with_copy",
        "original_file_preview",
        "imposed_file_preview",
        "job_spec",
        "created_at",
        "updated_at",
    ]
    date_hierarchy = "created_at"
    actions = [reprocess_and_reroute]
    fieldsets = [
        (
            "Job",
            {
                "fields": [
                    "job_id_with_copy",
                    "name",
                    "owner",
                    ("status", "colored_status"),
                    "product_type",
                    "is_saved",
                    "is_global",
                    "notes",
                    "error_message",
                ],
            },
        ),
        (
            "Source file & previews",
            {
                "fields": [
                    "file",
                    "imposed_file",
                    "thumbnail",
                    "file_path_with_copy",
                    "imposed_file_path_with_copy",
                    "page_count",
                    ("page_width", "page_height"),
                    "page_size_label",
                    "original_file_preview",
                    "imposed_file_preview",
                ],
                "description": (
                    "The uploaded original and the imposed output PDF. Page "
                    "width/height are stored in points."
                ),
            },
        ),
        (
            "Product option & print options",
            {
                "fields": [
                    "product",
                    "cutter_profile",
                    "paper_stock",
                    "uses_product_option",
                    "product_option_label",
                    "is_double_sided",
                    "pages_are_unique",
                    "fit_mode",
                ],
                "description": (
                    "The product option pairs a Product (final cut size) with a "
                    "CutterProfile (geometry) and a PaperStock (paper identity + "
                    "print preset). Print settings come from the stock's preset."
                ),
            },
        ),
        (
            "Resolved JobSpec (read-only)",
            {
                "fields": ["job_spec"],
                "classes": ["collapse"],
                "description": (
                    "Immutable snapshot resolved from the pairing for impose/send/"
                    "resend. Use the Reprocess and reroute action to clear it."
                ),
            },
        ),
        (
            "Preflight",
            {
                "fields": [
                    "preflight_status",
                    "preflight_rules_triggered",
                    "preflight_messages",
                    "preflight_images",
                    "preflight_notes",
                    "preflight_acknowledged",
                ],
                "classes": ["collapse"],
            },
        ),
        (
            "Printer confirmation",
            {
                "fields": [
                    "sent_at",
                    "printer_job_name",
                    "fiery_job_id",
                    "printer_job_id",
                    "printer_state",
                    "printer_reasons",
                    "printed_at",
                    "impressions",
                ],
                "classes": ["collapse"],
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

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        field = super().formfield_for_dbfield(db_field, request, **kwargs)
        if field is None:
            return field
        if db_field.name == "sent_at":
            field.help_text = "When Ember handed the job to CUPS/the printer."
        elif db_field.name == "is_double_sided":
            field.label = "Print double-sided"
        elif db_field.name == "is_saved":
            field.label = "Saved (keep beyond 30 days)"
        elif db_field.name == "is_global":
            field.label = "Visible to all users"
        elif db_field.name == "fit_mode":
            field.label = "Artwork fit"
        return field

    @admin.display(description="Status", ordering="status")
    def colored_status(self, obj):
        return status_badge(obj)

    @admin.display(description="Job ID")
    def job_id_with_copy(self, obj):
        return _copy_field(str(obj.pk))

    @admin.display(description="File path")
    def file_path_with_copy(self, obj):
        if not obj.file:
            return "—"
        return _copy_field(obj.file.name)

    @admin.display(description="Imposed file path")
    def imposed_file_path_with_copy(self, obj):
        if not obj.imposed_file:
            return "—"
        return _copy_field(obj.imposed_file.name)

    @admin.display(description="Original PDF preview")
    def original_file_preview(self, obj):
        if not obj.file:
            return "—"
        url = reverse("jobs:source_preview", kwargs={"pk": obj.pk})
        return format_html(
            '<iframe class="ember-preview" src="{}" title="Original PDF"></iframe>',
            url,
        )

    @admin.display(description="Imposed PDF preview")
    def imposed_file_preview(self, obj):
        if not obj.imposed_file:
            return "—"
        url = reverse("jobs:preview", kwargs={"pk": obj.pk})
        return format_html(
            '<iframe class="ember-preview" src="{}" title="Imposed PDF"></iframe>',
            url,
        )
