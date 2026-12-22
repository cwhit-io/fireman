from django.contrib import admin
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


def _reprocess_and_reroute(modeladmin, request, queryset):
    """Bulk-change printer profile override, reset to PENDING, and re-queue jobs."""
    from apps.jobs.tasks import process_job_task
    from apps.routing.models import PrinterProfile

    if "apply" in request.POST:
        profile_id = request.POST.get("printer_profile")
        try:
            profile = PrinterProfile.objects.get(pk=profile_id)
        except PrinterProfile.DoesNotExist:
            modeladmin.message_user(
                request, "Invalid printer profile selected.", level="error"
            )
            return None

        count = 0
        errors = 0
        for job in queryset:
            job.printer_profile = profile
            job.job_spec = {}
            job.status = PrintJob.Status.PENDING
            job.save(update_fields=["printer_profile", "job_spec", "status"])
            try:
                process_job_task.delay(str(job.pk))
                count += 1
            except Exception:
                errors += 1
        if count:
            modeladmin.message_user(
                request,
                f'Reprocessing {count} job(s) with profile "{profile.name}".',
            )
        if errors:
            modeladmin.message_user(
                request,
                f"{errors} job(s) could not be queued (broker unavailable?).",
                level="warning",
            )
        return None

    profiles = PrinterProfile.objects.filter(active=True).order_by("name")
    return render(
        request,
        "admin/jobs/printjob/reroute_action.html",
        {
            "queryset": queryset,
            "profiles": profiles,
            "opts": modeladmin.model._meta,
            "action_checkbox_name": admin.helpers.ACTION_CHECKBOX_NAME,
        },
    )


_reprocess_and_reroute.short_description = "Reprocess and Reroute Selected Jobs"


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
    actions = [_reprocess_and_reroute]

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
