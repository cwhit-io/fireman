"""Ember's admin home: the same shop, with the records behind the pages."""

from django.db.models import Count
from django.http import Http404
from django.template.response import TemplateResponse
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
        "Pairings: cutter geometry + printer settings",
    ),
    (
        "cutter.view_cutterprofile",
        "admin:cutter_cutterprofile_changelist",
        "Cutter profiles",
        "Sheet/cut geometry, barcode, Duplo layout",
    ),
    (
        "routing.view_printerprofile",
        "admin:routing_printerprofile_changelist",
        "Printer profiles",
        "Print settings and Fiery options",
    ),
    (
        "estimates.view_paperstock",
        "admin:estimates_paperstock_changelist",
        "Paper stocks",
        "Paper identity, local pricing, Fiery pcmid",
    ),
    (
        "impose.view_size",
        "admin:impose_size_changelist",
        "Sizes",
        "Sheet/cut dimensions and presentation metadata",
    ),
    (
        "brand_assets.view_brandcolor",
        "admin:brand_assets_brandcolor_changelist",
        "Brand colors",
        "Main and athletic palettes",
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

    def app_index(self, request, app_label, extra_context=None):
        """Render an app index, including the hidden LogEntry app breadcrumb."""
        from django.contrib.admin.models import LogEntry

        app_list = self.get_app_list(request, app_label)
        if not app_list and app_label == "admin":
            model_admin = self._registry.get(LogEntry)
            if model_admin is not None and model_admin.has_view_permission(request):
                opts = LogEntry._meta
                app_list = [
                    {
                        "name": opts.app_config.verbose_name,
                        "app_label": app_label,
                        "app_url": reverse(
                            "admin:app_list", kwargs={"app_label": app_label}
                        ),
                        "models": [
                            {
                                "name": "Log entries",
                                "object_name": opts.object_name,
                                "admin_url": reverse("admin:admin_logentry_changelist"),
                                "add_url": None,
                            }
                        ],
                    }
                ]
        if not app_list:
            raise Http404("App not found")
        context = {
            **self.each_context(request),
            "title": app_list[0]["name"],
            "app_list": app_list,
            **(extra_context or {}),
        }
        request.current_app = self.name
        return TemplateResponse(request, "admin/app_index.html", context)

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
            "recent_history": self._recent_history(request),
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

    def _recent_history(self, request):
        """Log entries that still resolve to a model this account can open."""
        history = []
        for entry in self.get_log_entries(request)[:15]:
            content_type = entry.content_type
            if content_type is None:
                # Retired models leave the log entry behind with a null FK.
                continue
            model = content_type.model_class()
            model_admin = self._registry.get(model) if model is not None else None
            if model_admin is None:
                # No live admin screen for this model; never show a dead link.
                continue
            url = None
            if request.user.has_perm(
                f"{content_type.app_label}.view_{content_type.model}"
            ):
                try:
                    exists = model._default_manager.filter(pk=entry.object_id).exists()
                except (TypeError, ValueError):
                    exists = False
                if exists:
                    url = reverse(
                        f"admin:{content_type.app_label}_{content_type.model}_change",
                        args=[entry.object_id],
                    )
                else:
                    url = reverse(
                        f"admin:{content_type.app_label}_{content_type.model}_changelist"
                    )
            history.append({"history": entry, "url": url})
        return history
