"""Ember's admin home: the same shop, with the records behind the pages."""

from django.db.models import Count
from django.urls import reverse
from django_daisy.admin import DaisyAdminSite

# Statuses worth a number on the desk. The query string filters the changelist.
_JOB_STATS = (
    ("pending", "Waiting", "status__exact=pending"),
    ("imposed", "Imposed", "status__exact=imposed"),
    ("sent", "Sent", "status__exact=sent"),
    ("error", "Needs a look", "status__exact=error"),
)

_SHORTCUTS = (
    (
        "jobs.view_printjob",
        "admin:jobs_printjob_changelist",
        "Print jobs",
        "Files in the shop",
    ),
    (
        "impose.view_impositiontemplate",
        "admin:impose_impositiontemplate_changelist",
        "Templates",
        "How a file lands on a sheet",
    ),
    (
        "impose.view_size",
        "admin:impose_size_changelist",
        "Sizes",
        "Published product sizes and Canva links",
    ),
    (
        "brand_assets.view_brandcolor",
        "admin:brand_assets_brandcolor_changelist",
        "Brand colors",
        "Main and athletic palettes",
    ),
    (
        "routing.view_printerprofile",
        "admin:routing_printerprofile_changelist",
        "Printer profiles",
        "Paper, print settings, and queues",
    ),
    ("core.view_user", "admin:core_user_changelist", "People", "Who can sign in"),
)


class EmberAdminSite(DaisyAdminSite):
    # Daisy reads SITE_HEADER into index_title. The desk has its own heading.
    index_title = "Admin"

    def index(self, request, extra_context=None):
        extra = dict(extra_context or {})
        extra.update(self._desk(request))
        return super().index(request, extra)

    def _desk(self, request):
        shortcuts = []
        for perm, url_name, label, detail in _SHORTCUTS:
            if request.user.has_perm(perm):
                shortcuts.append(
                    {"url": reverse(url_name), "label": label, "detail": detail}
                )
        return {
            "job_stats": self._job_stats(request),
            "recent_jobs": self._recent_jobs(request),
            "desk_shortcuts": shortcuts,
        }

    def _job_stats(self, request):
        if not request.user.has_perm("jobs.view_printjob"):
            return []
        from apps.jobs.models import PrintJob

        grouped = {
            row["status"]: row["n"]
            for row in PrintJob.objects.values("status").annotate(n=Count("pk"))
        }
        base = reverse("admin:jobs_printjob_changelist")
        return [
            {
                "key": key,
                "label": label,
                "count": grouped.get(key, 0),
                "url": f"{base}?{query}",
            }
            for key, label, query in _JOB_STATS
        ]

    def _recent_jobs(self, request):
        if not request.user.has_perm("jobs.view_printjob"):
            return []
        from apps.jobs.models import PrintJob

        return list(PrintJob.objects.order_by("-updated_at")[:6])
