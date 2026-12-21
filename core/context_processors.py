import shutil
import time

from django.conf import settings
from django.utils.deprecation import MiddlewareMixin

from .ask_ember import (
    avatar_url,
    is_configured,
    job_on_page,
    section_for,
    visible_job_label,
)

_disk_cache: tuple[float, dict] = (0.0, {})
_DISK_CACHE_TTL_S = 30.0


def _ask_ember_file_for_request(request, match) -> str:
    """Return the display label for the open PrintJob on /jobs/<pk>/, if any.

    Reuses a job already attached to ``request`` when available and skips URL
    re-resolution and DB queries altogether on non-detail routes.
    """
    cached = getattr(request, "_ask_ember_file", None)
    if cached is not None:
        return cached

    if match is None:
        job = job_on_page(request.user, request.path)
        label = job.name if job and job.name else (str(job.pk) if job else "")
        request._ask_ember_file = label
        return label

    if match.view_name != "jobs:detail":
        request._ask_ember_file = ""
        return ""

    job_id = match.kwargs.get("pk")
    preloaded = getattr(request, "_ask_ember_job", None) or getattr(
        request, "job", None
    )
    if (
        preloaded is not None
        and str(getattr(preloaded, "pk", "")) == str(job_id)
        and (
            request.user.is_staff
            or getattr(preloaded, "owner_id", None) == request.user.pk
        )
    ):
        label = preloaded.name or str(preloaded.pk)
        request._ask_ember_file = label
        return label

    label = visible_job_label(request.user, job_id)
    request._ask_ember_file = label
    return label


def ask_ember(request):
    if not (request.user.is_authenticated and is_configured()):
        return {"ask_ember_enabled": False}
    match = getattr(request, "resolver_match", None)
    section, suggestions = section_for(match.app_name if match else "")
    return {
        "ask_ember_enabled": True,
        "ask_ember_avatar_url": avatar_url(),
        "ask_ember_section": section,
        "ask_ember_suggestions": suggestions,
        "ask_ember_file": _ask_ember_file_for_request(request, match),
    }


def disk_usage(request):
    """Inject disk usage stats for the sidebar widget (cached for 30 s)."""
    global _disk_cache
    now = time.monotonic()
    cached_at, cached_data = _disk_cache
    if cached_data and (now - cached_at) < _DISK_CACHE_TTL_S:
        return cached_data

    try:
        path = getattr(settings, "MEDIA_MOUNT_POINT", settings.MEDIA_ROOT)
        usage = shutil.disk_usage(path)
        total = usage.total
        used = usage.used
        pct = round(used / total * 100, 1) if total else 0

        def _humanize(n):
            for unit in ("B", "KB", "MB", "GB", "TB"):
                if n < 1024.0:
                    return f"{n:.1f}\u00a0{unit}"
                n /= 1024.0
            return f"{n:.1f}\u00a0PB"

        data = {
            "disk_total": total,
            "disk_used": used,
            "disk_free": usage.free,
            "disk_pct": pct,
            "disk_used_human": _humanize(used),
            "disk_total_human": _humanize(total),
        }
        _disk_cache = (now, data)
        return data
    except OSError:
        return {}


def toner_levels(request):
    """Inject cached Fiery toner levels for the sidebar meters."""
    from apps.routing.toner import get_sidebar_toners

    try:
        levels = get_sidebar_toners()
    except Exception:
        levels = []
    return {"toner_levels": levels}


class AskEmberJobMiddleware(MiddlewareMixin):
    """Expose the detail view's job before Django runs context processors."""

    def process_template_response(self, request, response):
        match = request.resolver_match
        if match and match.view_name == "jobs:detail" and response.context_data:
            request._ask_ember_job = response.context_data.get("job")
        return response
