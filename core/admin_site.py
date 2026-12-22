"""Ember's admin home: the same shop, with the records behind the pages."""

from django.db.models import Count
from django.http import Http404, HttpResponseRedirect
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
        "impose.view_product",
        "admin:impose_product_changelist",
        "Products",
        "Final cut sizes and their derived options",
    ),
    (
        "estimates.view_paperstock",
        "admin:estimates_paperstock_changelist",
        "Paper stocks",
        "Paper, pricing, Fiery identity, print preset",
    ),
    (
        "impose.view_productcategory",
        "admin:impose_productcategory_changelist",
        "Categories",
        "Product groupings",
    ),
    (
        "cutter.view_cutterprofile",
        "admin:cutter_cutterprofile_changelist",
        "Cutter profiles",
        "Uploaded Duplo geometry (technical)",
    ),
    (
        "brand_assets.view_brandcolor",
        "admin:brand_assets_brandcolor_changelist",
        "Brand colors",
        "Main and athletic palettes",
    ),
    ("core.view_user", "admin:core_user_changelist", "People", "Who can sign in"),
)

# Option A admin structure: the Daily section holds the screens staff use to
# run the shop; everything else lives under Technical.
_DAILY_MODELS = {
    ("impose", "Product"),
    ("impose", "ProductCategory"),
    ("estimates", "PaperStock"),
}

# Display order inside the Daily section.
_DAILY_ORDER = [
    ("impose", "Product"),
    ("estimates", "PaperStock"),
    ("impose", "ProductCategory"),
]

# Display relabels that must not touch model Meta (no migrations).
_MODEL_LABELS = {
    ("impose", "ProductCategory"): "Categories",
}
_APP_LABELS = {
    "impose": "Products",
}

# Retired admin screens (ImpositionTemplate, Size, and PrinterProfile models
# are dropped; lane G complete). Bookmarked URLs and older {% url %}
# references keep resolving here and redirect to the Option A screens.
_RETIRED_REDIRECTS = (
    # (pattern, url name, changelist target, add target)
    (
        r"^impose/impositiontemplate/$",
        "impose_impositiontemplate_changelist",
        "admin:impose_product_changelist",
        None,
    ),
    (
        r"^impose/impositiontemplate/add/$",
        "impose_impositiontemplate_add",
        "admin:impose_product_changelist",
        "admin:impose_product_add",
    ),
    (
        r"^impose/impositiontemplate/(?P<object_id>.+)/change/$",
        "impose_impositiontemplate_change",
        "admin:impose_product_changelist",
        None,
    ),
    (
        r"^impose/impositiontemplate(?:/.*)?$",
        None,
        "admin:impose_product_changelist",
        "admin:impose_product_add",
    ),
    (
        r"^impose/size/$",
        "impose_size_changelist",
        "admin:impose_product_changelist",
        None,
    ),
    (
        r"^impose/size/add/$",
        "impose_size_add",
        "admin:impose_product_changelist",
        "admin:impose_product_add",
    ),
    (
        r"^impose/size/(?P<object_id>.+)/change/$",
        "impose_size_change",
        "admin:impose_product_changelist",
        None,
    ),
    (
        r"^impose/size(?:/.*)?$",
        None,
        "admin:impose_product_changelist",
        "admin:impose_product_add",
    ),
    (
        r"^routing/printerprofile/$",
        "routing_printerprofile_changelist",
        "admin:estimates_paperstock_changelist",
        None,
    ),
    (
        r"^routing/printerprofile/add/$",
        "routing_printerprofile_add",
        "admin:estimates_paperstock_changelist",
        "admin:estimates_paperstock_add",
    ),
    (
        r"^routing/printerprofile/(?P<object_id>.+)/change/$",
        "routing_printerprofile_change",
        "admin:estimates_paperstock_changelist",
        None,
    ),
    (
        r"^routing/printerprofile(?:/.*)?$",
        None,
        "admin:estimates_paperstock_changelist",
        "admin:estimates_paperstock_add",
    ),
    # The routing app has no registered models left; send its root too.
    (r"^routing/$", None, "admin:estimates_paperstock_changelist", None),
)


class EmberAdminSite(DaisyAdminSite):
    # Daisy reads SITE_HEADER into index_title. The desk has its own heading.
    index_title = "Admin"

    def get_urls(self):
        from django.urls import re_path

        patterns = []
        for pattern, name, target, add_target in _RETIRED_REDIRECTS:
            patterns.append(
                re_path(
                    pattern,
                    self.admin_view(self._retired_redirect(target, add_target)),
                    name=name,
                )
            )
        return patterns + super().get_urls()

    @staticmethod
    def _retired_redirect(target, add_target=None):
        """Send a retired admin URL to its Option A replacement screen."""

        def view(request, *args, **kwargs):
            if add_target and request.path.rstrip("/").endswith("/add"):
                url = reverse(add_target)
            else:
                url = reverse(target)
            query = request.META.get("QUERY_STRING")
            if query:
                url = f"{url}?{query}"
            return HttpResponseRedirect(url)

        return view

    # ── Sidebar grouping: Daily vs Technical ────────────────────────────────

    def get_app_list(self, request, app_label=None):
        app_list = super().get_app_list(request, app_label)
        if app_label is not None:
            # App index pages keep the real app, with relabelled models.
            return [self._relabel_app(app, relabel_models=True) for app in app_list]
        daily_models = []
        technical_apps = []
        for app in app_list:
            models = []
            for model in app["models"]:
                key = (app["app_label"], model["object_name"])
                model = self._relabel_model(key, model)
                if key in _DAILY_MODELS:
                    daily_models.append({**model, "app_label": app["app_label"]})
                else:
                    models.append(model)
            if models:
                technical_apps.append({**app, "models": models})
        grouped = []
        if daily_models:
            grouped.append(
                {
                    "name": "Daily",
                    "app_label": "daily",
                    "app_url": "",
                    "divider_title": "Daily",
                    "icon": "",
                    "models": daily_models,
                }
            )
        for index, app in enumerate(technical_apps):
            app = self._relabel_app(app, relabel_models=False)
            # One "Technical" section header; drop the old per-app dividers.
            app["divider_title"] = "Technical" if index == 0 else None
            grouped.append(app)
        order = {key: position for position, key in enumerate(_DAILY_ORDER)}
        daily_models.sort(
            key=lambda model: order.get(
                (model.get("app_label"), model["object_name"]), len(order)
            )
        )
        return grouped

    @staticmethod
    def _relabel_model(key, model):
        label = _MODEL_LABELS.get(key)
        if label:
            model = {**model, "name": label}
        return model

    def _relabel_app(self, app, *, relabel_models):
        label = _APP_LABELS.get(app["app_label"])
        if label:
            app = {**app, "name": label}
        if relabel_models:
            app = {
                **app,
                "models": [
                    self._relabel_model((app["app_label"], m["object_name"]), m)
                    for m in app["models"]
                ],
            }
        return app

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
