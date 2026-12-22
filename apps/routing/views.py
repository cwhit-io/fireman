import copy

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.views import View

from .models import PrinterProfile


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
    """POST to this view to test connectivity to a printer profile's queue."""

    def post(self, request, pk):
        profile = get_object_or_404(PrinterProfile, pk=pk)
        from .services import test_printer_connection

        result = test_printer_connection(profile)
        return JsonResponse(result)


class PresetDuplicateView(View):
    """Duplicate an existing printer profile with a new name."""

    def post(self, request, pk):
        source = get_object_or_404(PrinterProfile, pk=pk)
        new_name = f"{source.name} (copy)"
        counter = 2
        candidate = new_name
        while PrinterProfile.objects.filter(name=candidate).exists():
            candidate = f"{source.name} (copy {counter})"
            counter += 1

        profile = PrinterProfile(
            name=candidate,
            paper_stock=source.paper_stock,
            copies=source.copies,
            duplex=source.duplex,
            color_mode=source.color_mode,
            finishing=source.finishing,
            fiery_options=copy.deepcopy(source.fiery_options),
            extra_lpr_options=source.extra_lpr_options,
            fiery_preset_id=source.fiery_preset_id,
            printer_queue=source.printer_queue,
            hold=source.hold,
            needs_review=source.needs_review,
            active=source.active,
            notes=source.notes,
        )
        profile.save()
        messages.success(
            request,
            f"Printer profile '{source.name}' duplicated as '{profile.name}'.",
        )
        next_url = _get_next_url(request)
        if next_url:
            return redirect(next_url)
        return redirect("admin:routing_printerprofile_change", profile.pk)
