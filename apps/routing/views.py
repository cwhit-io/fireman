import copy

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.views import View

from .models import RoutingPreset


def _get_next_url(request):
    """Return the validated `next` redirect URL from GET/POST, or None."""
    next_url = request.GET.get("next") or request.POST.get("next") or ""
    from django.utils.http import url_has_allowed_host_and_scheme

    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}
    ):
        return next_url
    return None


class PresetTestConnectionView(View):
    """POST to this view to test connectivity to the preset's printer queue."""

    def post(self, request, pk):
        preset = get_object_or_404(RoutingPreset, pk=pk)
        from .services import test_printer_connection

        result = test_printer_connection(preset)
        return JsonResponse(result)


class PresetDuplicateView(View):
    """Duplicate an existing preset with a new name."""

    def post(self, request, pk):
        preset = get_object_or_404(RoutingPreset, pk=pk)
        new_name = f"{preset.name} (copy)"
        # If that name already exists, keep appending until unique
        counter = 2
        candidate = new_name
        while RoutingPreset.objects.filter(name=candidate).exists():
            candidate = f"{preset.name} (copy {counter})"
            counter += 1

        new_preset = RoutingPreset(
            name=candidate,
            printer_queue=preset.printer_queue,
            media_type=preset.media_type,
            media_size=preset.media_size,
            duplex=preset.duplex,
            color_mode=preset.color_mode,
            tray=preset.tray,
            copies=preset.copies,
            fiery_options=copy.deepcopy(preset.fiery_options),
            extra_lpr_options=preset.extra_lpr_options,
            active=preset.active,
        )
        new_preset.save()
        messages.success(
            request,
            f"Preset '{preset.name}' duplicated as '{new_preset.name}'.",
        )
        next_url = _get_next_url(request)
        if next_url:
            return redirect(next_url)
        return redirect("routing:edit", pk=new_preset.pk)
