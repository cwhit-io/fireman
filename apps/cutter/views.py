from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404
from django.views import View

from .models import CutterProfile
from .services import get_barcode_tif_preview


class ProfileBarcodeView(View):
    """Return the pre-generated barcode TIF as an image for a cutter profile."""

    def get(self, request, pk):
        profile = get_object_or_404(CutterProfile, pk=pk)
        png_bytes = get_barcode_tif_preview(profile.duplo_code)
        if png_bytes is None:
            raise Http404("No barcode TIF found for this cutter profile.")
        return HttpResponse(png_bytes, content_type="image/png")
