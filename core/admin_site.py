"""Ember's admin home: the same shop, with the records behind the pages."""

from django.db.models import Count
from django.http import Http404, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import NoReverseMatch, reverse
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
        "Uploaded Duplo geometry",
    ),
    (
        "brand_assets.view_brandcolor",
        "admin:brand_assets_brandcolor_changelist",
        "Brand colors",
        "Main and athletic palettes",
    ),
    ("core.view_user", "admin:core_user_changelist", "People", "Who can sign in"),
)

# Sidebar navigation (owner approved): five groups, Catalog first. Items are
# (app_label, object_name); object_name None means the whole app stays
# together (Brand keeps its three screens). Labels come from _MODEL_LABELS,
# icons from _SIDEBAR_ICONS (else the app label — see
# templates/admin/parts/_icon.html). Models Django/Daisy hides from the app
# list (LogEntry) are added back for accounts that can view them; any model
# that is still unlisted falls under the named "Other" group rather than
# silently disappearing.
_SIDEBAR_GROUPS = (
    (
        "Catalog",
        (
            ("impose", "Product"),
            ("impose", "ProductCategory"),
            ("estimates", "PaperStock"),
        ),
    ),
    (
        "Jobs",
        (
            ("jobs", "PrintJob"),
            ("mailmerge", "MailMergeJob"),
            ("tracking", "PrintLog"),
        ),
    ),
    (
        "Tools",
        (
            ("estimates", "Estimate"),
            ("brand_assets", None),
            ("core", "ShortLink"),
        ),
    ),
    (
        "Setup",
        (
            ("cutter", "CutterProfile"),
            ("mailmerge", "AddressBlockConfig"),
        ),
    ),
    (
        "Admin",
        (
            ("core", "User"),
            ("tracking", "CostRate"),
            ("core", "AskEmberConversation"),
            ("admin", "LogEntry"),
            ("auth", "Group"),
        ),
    ),
)
_SIDEBAR_FALLBACK_TITLE = "Other"

# Display relabels that must not touch model Meta (no migrations).
_MODEL_LABELS = {
    ("impose", "Product"): "Products",
    ("impose", "ProductCategory"): "Categories",
    ("estimates", "PaperStock"): "Paper stocks",
    ("jobs", "PrintJob"): "Print jobs",
    ("mailmerge", "MailMergeJob"): "Mail merge",
    ("tracking", "PrintLog"): "Print log",
    ("estimates", "Estimate"): "Estimates",
    ("core", "ShortLink"): "Short links",
    ("cutter", "CutterProfile"): "Cutter profiles",
    ("mailmerge", "AddressBlockConfig"): "Address block config",
    ("core", "User"): "People",
    ("tracking", "CostRate"): "Cost rates",
    ("core", "AskEmberConversation"): "Ask Ember",
    ("admin", "LogEntry"): "Log entries",
}
_APP_LABELS = {
    "impose": "Products",
    "jobs": "Print jobs",
    "mailmerge": "Mail merge",
    "brand_assets": "Brand",
    "core": "People",
    "estimates": "Estimates",
    "cutter": "Cutter profiles",
    "tracking": "Tracking",
    "auth": "Groups",
    "admin": "Admin",
}

# Sidebar icons that are not named after an app label.
_SIDEBAR_ICONS = {
    ("core", "ShortLink"): "link",
    ("jobs", "PrintJob"): "printer",
    ("mailmerge", "AddressBlockConfig"): "pin",
    ("impose", "ProductCategory"): "tag",
    ("estimates", "PaperStock"): "layers",
}


def model_label(app_label, object_name, fallback=None):
    """Display label for one model screen, for sidebar/breadcrumbs."""
    label = _MODEL_LABELS.get((app_label, object_name))
    return label or fallback or object_name


def app_label_display(app_label, fallback=None):
    """Display label for an app, for app indexes and breadcrumbs."""
    return _APP_LABELS.get(app_label) or fallback or app_label


def model_group(app_label, object_name):
    """The sidebar group that owns a model screen."""
    for title, items in _SIDEBAR_GROUPS:
        for item_app, item_model in items:
            if item_model is None:
                if item_app == app_label:
                    return title
            elif (item_app, item_model) == (app_label, object_name):
                return title
    return _SIDEBAR_FALLBACK_TITLE


def _sidebar_step(app_label, object_name):
    """Position of a model in the global sidebar order (stable for ties)."""
    step = 0
    for _, items in _SIDEBAR_GROUPS:
        for item_app, item_model in items:
            if item_model is None:
                if item_app == app_label:
                    return step
            elif (item_app, item_model) == (app_label, object_name):
                return step
            step += 1
    return 1000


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

    # ── Sidebar grouping: Catalog / Jobs / Tools / Setup / Admin ────────────

    def _supplement_hidden_models(self, request, app_list, app_label=None):
        """Add registered screens Django/Daisy hides via empty get_model_perms.

        LogEntry is the current case: Django's log admin returns no perms so it
        stays out of the default app list. We still show it when the account
        can view it, so nothing registered is silently hidden.
        """
        apps_by_label = {app["app_label"]: app for app in app_list}
        present = {
            (app["app_label"], model["object_name"])
            for app in app_list
            for model in app["models"]
        }
        result = list(app_list)
        for model, model_admin in self._registry.items():
            opts = model._meta
            if app_label is not None and opts.app_label != app_label:
                continue
            key = (opts.app_label, opts.object_name)
            if key in present:
                continue
            if not model_admin.has_module_permission(request):
                continue
            perms = model_admin.get_model_perms(request)
            if True not in perms.values():
                perms = {
                    "add": model_admin.has_add_permission(request),
                    "change": model_admin.has_change_permission(request),
                    "delete": model_admin.has_delete_permission(request),
                    "view": model_admin.has_view_permission(request),
                }
            if True not in perms.values():
                continue

            info = f"{opts.app_label}_{opts.model_name}"
            admin_url = None
            add_url = None
            if perms.get("change") or perms.get("view"):
                try:
                    admin_url = reverse(f"admin:{info}_changelist")
                except NoReverseMatch:
                    pass
            if perms.get("add"):
                try:
                    add_url = reverse(f"admin:{info}_add")
                except NoReverseMatch:
                    pass
            model_dict = {
                "model": model,
                "name": opts.verbose_name_plural.capitalize(),
                "object_name": opts.object_name,
                "perms": perms,
                "admin_url": admin_url,
                "add_url": add_url,
                "view_only": not perms.get("change"),
            }
            app = apps_by_label.get(opts.app_label)
            if app is None:
                app = {
                    "name": opts.app_config.verbose_name,
                    "app_label": opts.app_label,
                    "app_url": reverse(
                        "admin:app_list", kwargs={"app_label": opts.app_label}
                    ),
                    "has_module_perms": True,
                    "models": [],
                }
                apps_by_label[opts.app_label] = app
                result.append(app)
            else:
                app = {**app, "models": list(app["models"])}
                apps_by_label[opts.app_label] = app
                for position, existing in enumerate(result):
                    if existing.get("app_label") == opts.app_label:
                        result[position] = app
                        break
            app["models"].append(model_dict)
            present.add(key)
        return result

    def get_app_list(self, request, app_label=None):
        app_list = self._supplement_hidden_models(
            request, super().get_app_list(request, app_label), app_label
        )
        if app_label is not None:
            # App index pages keep the real app, with relabelled models
            # ordered by their place in the new sidebar groups.
            result = []
            for app in app_list:
                app = self._relabel_app(app, relabel_models=True)
                models = [
                    {
                        **model,
                        "group": model_group(app["app_label"], model["object_name"]),
                    }
                    for model in app["models"]
                ]
                models.sort(
                    key=lambda model: _sidebar_step(
                        app["app_label"], model["object_name"]
                    )
                )
                result.append({**app, "models": models})
            return result

        # The sidebar rebuilds the permission-filtered list into the shop's
        # groups, so access rules still decide what appears and empty groups
        # never render a header.
        apps_by_label = {app["app_label"]: app for app in app_list}
        models_by_key = {
            (app["app_label"], model["object_name"]): model
            for app in app_list
            for model in app["models"]
        }

        def link_entry(key, divider=None):
            """One model as a direct sidebar link."""
            model = models_by_key.get(key)
            if model is None:
                return None
            app_label, object_name = key
            model = self._relabel_model(key, model)
            group = model_group(app_label, object_name)
            return {
                "name": model["name"],
                "app_label": app_label,
                "app_url": "",
                "divider_title": divider,
                "icon": _SIDEBAR_ICONS.get(key, app_label),
                "group": group,
                "models": [{**model, "app_label": app_label, "group": group}],
            }

        def app_entry(app_label, divider=None, exclude=frozenset()):
            """A whole app, minus models already placed in another group."""
            app = apps_by_label.get(app_label)
            if app is None:
                return None
            models = [
                model
                for model in app["models"]
                if (app_label, model["object_name"]) not in exclude
            ]
            if not models:
                return None
            app = self._relabel_app({**app, "models": models}, relabel_models=True)
            models = [
                {
                    **model,
                    "app_label": app_label,
                    "group": model_group(app_label, model["object_name"]),
                }
                for model in app["models"]
            ]
            models.sort(
                key=lambda model: _sidebar_step(app_label, model["object_name"])
            )
            return {
                **app,
                "divider_title": divider,
                "icon": app_label,
                "models": models,
            }

        entries = []
        placed = set()

        def add(entry, keys):
            if entry is None:
                return False
            entries.append(entry)
            placed.update(keys)
            return True

        for title, items in _SIDEBAR_GROUPS:
            divider = title
            for app_label, object_name in items:
                if object_name is None:
                    entry = app_entry(app_label, divider=divider)
                    keys = {
                        (app_label, model["object_name"])
                        for model in (entry or {"models": []})["models"]
                    }
                else:
                    key = (app_label, object_name)
                    entry = link_entry(key, divider=divider)
                    keys = {key}
                if add(entry, keys):
                    # Only the first rendered item carries the section header.
                    divider = None

        rest_divider = _SIDEBAR_FALLBACK_TITLE
        for app in app_list:
            app_label = app["app_label"]
            leftover = [
                (app_label, model["object_name"])
                for model in app["models"]
                if (app_label, model["object_name"]) not in placed
            ]
            if len(leftover) == 1:
                key = leftover[0]
                if add(link_entry(key, divider=rest_divider), {key}):
                    rest_divider = None
            elif leftover:
                entry = app_entry(app_label, divider=rest_divider, exclude=placed)
                if add(entry, set()):
                    rest_divider = None
        return entries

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
        """Render an app index, grouped/ordered like the sidebar."""
        app_list = self.get_app_list(request, app_label)
        if not app_list:
            raise Http404("App not found")
        # Consecutive models in the same sidebar group become one section on
        # the app index page, so an app that spans groups still mirrors them.
        grouped_apps = []
        for app in app_list:
            groups = []
            for model in app["models"]:
                title = model.get("group", _SIDEBAR_FALLBACK_TITLE)
                if not groups or groups[-1]["name"] != title:
                    groups.append({"name": title, "models": []})
                groups[-1]["models"].append(model)
            grouped_apps.append({**app, "model_groups": groups})
        context = {
            **self.each_context(request),
            "title": grouped_apps[0]["name"],
            "app_list": grouped_apps,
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
