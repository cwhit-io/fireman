import json
import logging
import os
import shutil
import tempfile
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View
from django.views.generic import DeleteView, DetailView, ListView

from apps.impose.image_utils import image_to_contentfile

from .models import MailMergeJob
from .services import (
    inspect_artwork_pdf,
    interleave_blank_pages,
)
from .tasks import process_mail_merge_task


class MailMergeAccessMixin(LoginRequiredMixin):
    """Allow access only to staff or users with the can_use_mail_merge flag."""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not getattr(request.user, "can_use_mail_merge", False):
            from django.core.exceptions import PermissionDenied

            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


logger = logging.getLogger(__name__)

# Default address block anchor values (inches)
_ADDR_X_DEFAULT_IN = None  # card_width - 4.5 in
_ADDR_Y_DEFAULT_IN = 2.5


class MailMergeJobListView(MailMergeAccessMixin, ListView):
    model = MailMergeJob
    template_name = "mailmerge/job_list.html"
    context_object_name = "jobs"
    paginate_by = 25

    def get_queryset(self):
        qs = super().get_queryset()
        if not self.request.user.is_staff:
            qs = qs.filter(owner=self.request.user)
        return qs


class MailMergeThumbnailView(MailMergeAccessMixin, View):
    """Serve (and lazily generate) a small first-page JPEG for the job list."""

    def get(self, request, pk):
        qs = MailMergeJob.objects.all()
        if not request.user.is_staff:
            qs = qs.filter(owner=request.user)
        job = get_object_or_404(qs, pk=pk)
        missing = not job.thumbnail or not job.thumbnail.storage.exists(
            job.thumbnail.name
        )
        if missing:
            from apps.jobs.tasks import queue_thumbnail

            queue_thumbnail("mailmerge", str(job.pk))
            raise Http404("Thumbnail pending")
        if not job.thumbnail:
            raise Http404("No thumbnail available for this job.")
        try:
            fh = job.thumbnail.open("rb")
        except FileNotFoundError as exc:
            raise Http404("Thumbnail file not found on disk.") from exc
        response = FileResponse(fh, content_type="image/jpeg")
        response["Cache-Control"] = "private, max-age=86400"
        return response


class MailMergeJobDetailView(MailMergeAccessMixin, DetailView):
    model = MailMergeJob
    template_name = "mailmerge/job_detail.html"
    context_object_name = "job"

    def get_queryset(self):
        qs = super().get_queryset()
        if not self.request.user.is_staff:
            qs = qs.filter(owner=self.request.user)
        return qs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        from .models import DEFAULT_CSV_FIELDS, AddressBlockConfig

        config = AddressBlockConfig.get_solo()
        ctx["addr_config"] = config
        ctx["csv_fields_json"] = json.dumps(config.csv_fields or DEFAULT_CSV_FIELDS)
        return ctx


class MailMergeArtworkInspectView(MailMergeAccessMixin, View):
    """HTMX/JSON endpoint: inspect an uploaded artwork PDF and return page info."""

    def post(self, request):
        artwork = request.FILES.get("artwork_file")
        if not artwork:
            return JsonResponse({"error": "No file uploaded."}, status=400)
        if artwork.size > settings.MAX_PDF_UPLOAD_BYTES:
            return JsonResponse({"error": "File is too large."}, status=400)
        # Accept image uploads (JPG/PNG) and convert to single-page PDF
        if not artwork.name.lower().endswith(".pdf"):
            content_type = getattr(artwork, "content_type", "").lower()
            if content_type in (
                "image/jpeg",
                "image/jpg",
                "image/png",
            ) or artwork.name.lower().endswith((".jpg", ".jpeg", ".png")):
                try:
                    artwork = image_to_contentfile(
                        artwork, name=artwork.name.rsplit(".", 1)[0] + ".pdf"
                    )
                except Exception:
                    pass
        if not artwork.name.lower().endswith(".pdf"):
            return JsonResponse({"error": "File must be a PDF."}, status=400)

        data = inspect_artwork_pdf(artwork)
        return JsonResponse(data)


class MailMergeJobUploadView(MailMergeAccessMixin, View):
    template_name = "mailmerge/job_upload.html"

    def _get_context(self):
        from apps.impose.models import ImpositionTemplate

        from .models import DEFAULT_CSV_FIELDS, AddressBlockConfig
        from .options import mailmerge_option_rows

        templates = ImpositionTemplate.objects.filter(allow_mailmerge=True).order_by(
            "name"
        )
        products, product_options = mailmerge_option_rows()
        config = AddressBlockConfig.get_solo()
        return {
            "impose_templates": templates,
            "products": products,
            "product_options": product_options,
            "addr_config": config,
            "csv_fields_json": json.dumps(config.csv_fields or DEFAULT_CSV_FIELDS),
        }

    def get(self, request):
        return render(request, self.template_name, self._get_context())

    def post(self, request):
        artwork = request.FILES.get("artwork_file")
        csv_file = request.FILES.get("csv_file")
        name = request.POST.get("name", "").strip()

        errors = []
        if not artwork:
            errors.append("Artwork PDF is required.")
        elif not artwork.name.lower().endswith(".pdf"):
            errors.append("Artwork file must be a PDF.")
        if not csv_file:
            errors.append("Address CSV file is required.")
        elif not csv_file.name.lower().endswith(".csv"):
            errors.append("Address file must be a CSV.")

        if errors:
            for msg in errors:
                messages.error(request, msg)
            ctx = self._get_context()
            return render(request, self.template_name, ctx, status=400)

        # Inspect the artwork to capture page count and dimensions without copying
        pdf_info = inspect_artwork_pdf(artwork)
        artwork.seek(0)

        page_count = pdf_info.get("page_count", 1)
        pages = pdf_info.get("pages", [])

        # merge_page: which page gets the address (1-based, default 1)
        try:
            merge_page = int(request.POST.get("merge_page", 1))
        except (TypeError, ValueError):
            merge_page = 1
        merge_page = max(1, min(merge_page, max(page_count, 1)))

        # Card dimensions from the chosen merge page
        card_width = None
        card_height = None
        if pages and merge_page <= len(pages):
            p = pages[merge_page - 1]
            card_width = p["width_pt"]
            card_height = p["height_pt"]

        # Product + derived option selection (Option A). Legacy
        # impose_template_id posts still resolve through the template path.
        product = None
        cutter_profile = None
        paper_stock = None
        impose_template = None
        product_id = request.POST.get("product_id", "").strip()
        option_value = request.POST.get("option", "").strip()
        if product_id and option_value:
            from .options import resolve_option_choice

            resolved = resolve_option_choice(product_id, option_value)
            if resolved is None:
                errors.append("That product option is not available for mail merge.")
            else:
                product, cutter_profile, paper_stock = resolved
        elif product_id or option_value:
            errors.append("Pick both a product and a layout option.")
        if not errors and product is None:
            impose_template_id = request.POST.get("impose_template_id", "").strip()
            if impose_template_id:
                from apps.impose.models import ImpositionTemplate

                try:
                    impose_template = ImpositionTemplate.objects.get(
                        pk=int(impose_template_id), allow_mailmerge=True
                    )
                except (ImpositionTemplate.DoesNotExist, ValueError, TypeError):
                    impose_template = None
                # Map the legacy template through the product options when the
                # pairing fully resolves; otherwise keep the template fallback.
                if impose_template is not None and product is None:
                    from .options import map_template_to_option

                    mapped = map_template_to_option(impose_template)
                    if (
                        mapped is not None
                        and mapped[0] is not None
                        and mapped[2] is not None
                    ):
                        product, cutter_profile, paper_stock = mapped
                        impose_template = None

        if errors:
            for msg in errors:
                messages.error(request, msg)
            ctx = self._get_context()
            return render(request, self.template_name, ctx, status=400)

        # Optional per-job address position override from form POST
        addr_x_in = None
        addr_y_in = None
        for field in ("addr_x_in", "addr_y_in"):
            val = request.POST.get(field, "").strip()
            if val:
                try:
                    if field == "addr_x_in":
                        addr_x_in = float(val)
                    else:
                        addr_y_in = float(val)
                except (ValueError, TypeError):
                    pass

        job = MailMergeJob.objects.create(
            name=name or artwork.name,
            artwork_file=artwork,
            csv_file=csv_file,
            artwork_page_count=page_count,
            merge_page=merge_page,
            card_width=card_width,
            card_height=card_height,
            addr_x_in=addr_x_in,
            addr_y_in=addr_y_in,
            impose_template=impose_template,
            product=product,
            cutter_profile=cutter_profile,
            paper_stock=paper_stock,
            owner=request.user if request.user.is_authenticated else None,
        )
        # Thumbnail generation runs inside process_mail_merge_task.
        process_mail_merge_task.delay(str(job.pk))
        messages.success(request, "Mail-merge job submitted.")
        return redirect("mailmerge:detail", pk=job.pk)


class NewMoversCsvView(MailMergeAccessMixin, View):
    """Fetch Allen County new movers for a given month/year and return as CSV."""

    def get(self, request):
        try:
            month = int(request.GET["month"])
            year = int(request.GET["year"])
            if not (1 <= month <= 12 and 2000 <= year <= 2100):
                raise ValueError
        except (KeyError, ValueError, TypeError):
            return JsonResponse({"error": "Invalid month or year."}, status=400)

        from apps.mailmerge.get_addresses import generate_csv_for_period

        try:
            filename, csv_bytes = generate_csv_for_period(month, year)
        except Exception:
            logger.exception("New movers fetch failed")
            return JsonResponse(
                {"error": "Failed to fetch new movers data. Please try again."},
                status=502,
            )

        response = HttpResponse(csv_bytes, content_type="text/csv")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response


class PcoListsJsonView(MailMergeAccessMixin, View):
    """Return PCO Mailing lists as JSON for the frontend dropdown."""

    def get(self, request):
        from apps.mailmerge.pco import get_mailing_lists

        try:
            lists = get_mailing_lists()
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=503)
        except Exception as exc:
            logger.exception("PCO list fetch failed")
            return JsonResponse(
                {"error": str(exc) or "Failed to fetch PCO lists."}, status=502
            )
        return JsonResponse({"lists": lists})


class PcoCsvView(MailMergeAccessMixin, View):
    """Fetch a PCO list and return it as a USPS Intelligent Mail CSV download."""

    def get(self, request):
        list_id = request.GET.get("list_id", "").strip()
        if not list_id:
            return JsonResponse({"error": "list_id is required."}, status=400)
        clean = request.GET.get("clean") == "1"
        from apps.mailmerge.pco import list_to_csv_bytes

        try:
            filename, csv_bytes = list_to_csv_bytes(list_id, clean=clean)
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=503)
        except Exception as exc:
            logger.exception("PCO CSV fetch failed for list %s", list_id)
            return JsonResponse(
                {"error": str(exc) or "Failed to fetch PCO list."}, status=502
            )
        response = HttpResponse(csv_bytes, content_type="text/csv")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response


class MailMergeSampleCsvView(MailMergeAccessMixin, View):
    """Serve the project's sample CSV for download from the assets folder."""

    def get(self, request):
        sample_path = (
            Path(getattr(settings, "ASSETS_DIR", settings.BASE_DIR)) / "sample.csv"
        )
        if not sample_path.exists():
            raise Http404("Sample CSV not found")
        # Stream as attachment
        return FileResponse(
            open(sample_path, "rb"), as_attachment=True, filename="sample.csv"
        )


class MailMergeJobDeleteView(MailMergeAccessMixin, DeleteView):
    model = MailMergeJob
    template_name = "mailmerge/job_confirm_delete.html"
    success_url = "/mailmerge/"

    def get_queryset(self):
        qs = super().get_queryset()
        if not self.request.user.is_staff:
            qs = qs.filter(owner=self.request.user)
        return qs

    def form_valid(self, form):
        job = self.get_object()
        for field_name in (
            "artwork_file",
            "csv_file",
            "output_file",
            "gangup_file",
            "address_pdf_file",
            "thumbnail",
        ):
            try:
                f = getattr(job, field_name, None)
                if f and getattr(f, "name", None):
                    f.delete(save=False)
            except Exception:
                pass
        return super().form_valid(form)


class MailMergeJobEditView(MailMergeAccessMixin, View):
    """Edit an existing mail-merge job and re-trigger processing."""

    template_name = "mailmerge/job_edit.html"

    def _get_job(self, pk):
        return get_object_or_404(MailMergeJob, pk=pk)

    def _get_context(self, job):
        from apps.impose.models import ImpositionTemplate

        from .models import DEFAULT_CSV_FIELDS, AddressBlockConfig
        from .options import mailmerge_option_rows

        templates = ImpositionTemplate.objects.filter(allow_mailmerge=True).order_by(
            "name"
        )
        products, product_options = mailmerge_option_rows()
        config = AddressBlockConfig.get_solo()
        current_option = ""
        if job.cutter_profile_id and job.paper_stock_id:
            current_option = f"{job.cutter_profile_id}:{job.paper_stock_id}"
        return {
            "job": job,
            "impose_templates": templates,
            "products": products,
            "product_options": product_options,
            "current_option": current_option,
            "addr_config": config,
            "csv_fields_json": json.dumps(config.csv_fields or DEFAULT_CSV_FIELDS),
        }

    def get(self, request, pk):
        job = self._get_job(pk)
        return render(request, self.template_name, self._get_context(job))

    def post(self, request, pk):
        job = self._get_job(pk)

        name = request.POST.get("name", "").strip()
        if name:
            job.name = name

        # merge_page
        try:
            merge_page = int(request.POST.get("merge_page", job.merge_page))
        except (TypeError, ValueError):
            merge_page = job.merge_page
        job.merge_page = max(1, min(merge_page, max(job.artwork_page_count or 1, 1)))

        # Product + derived option (Option A); legacy template posts still work.
        product_id = request.POST.get("product_id", "").strip()
        option_value = request.POST.get("option", "").strip()
        impose_template_id = request.POST.get("impose_template_id", "").strip()
        if product_id or option_value:
            if product_id and option_value:
                from .options import resolve_option_choice

                resolved = resolve_option_choice(product_id, option_value)
                if resolved is None:
                    messages.error(
                        request, "That product option is not available for mail merge."
                    )
                else:
                    job.product, job.cutter_profile, job.paper_stock = resolved
                    job.impose_template = None
            else:
                messages.error(request, "Pick both a product and a layout option.")
        elif impose_template_id:
            from apps.impose.models import ImpositionTemplate

            try:
                template = ImpositionTemplate.objects.get(
                    pk=int(impose_template_id), allow_mailmerge=True
                )
            except (ImpositionTemplate.DoesNotExist, ValueError, TypeError):
                template = None
            if template is not None:
                from .options import map_template_to_option

                mapped = map_template_to_option(template)
                if (
                    mapped is not None
                    and mapped[0] is not None
                    and mapped[2] is not None
                ):
                    job.product, job.cutter_profile, job.paper_stock = mapped
                    job.impose_template = None
                else:
                    job.impose_template = template
                    job.product = None
                    job.cutter_profile = None
                    job.paper_stock = None
        elif "impose_template_id" in request.POST:
            job.impose_template = None
        elif "product_id" in request.POST:
            # Product picker rendered but nothing chosen: clear the option.
            job.product = None
            job.cutter_profile = None
            job.paper_stock = None

        # Optional per-job address position override
        for field in ("addr_x_in", "addr_y_in"):
            val = request.POST.get(field, "").strip()
            if val:
                try:
                    setattr(job, field, float(val))
                except (ValueError, TypeError):
                    pass

        job.status = MailMergeJob.Status.PENDING
        job.save()
        process_mail_merge_task.delay(str(job.pk))
        messages.success(request, "Job updated and re-processing started.")
        return redirect("mailmerge:detail", pk=pk)


class MailMergeJobArtworkServeView(MailMergeAccessMixin, View):
    """Serve the artwork PDF for a job (used by the edit-page preview canvas)."""

    def get(self, request, pk):
        job = get_object_or_404(MailMergeJob, pk=pk)
        if not job.artwork_file:
            raise Http404("No artwork file.")
        try:
            fh = job.artwork_file.open("rb")
        except Exception as exc:
            raise Http404("Artwork file could not be read.") from exc
        return FileResponse(fh, as_attachment=False, content_type="application/pdf")


def _serve_job_file(job_file_field, fallback_name: str) -> FileResponse:
    """Stream a FileField via FileResponse, raising Http404 on failure."""
    if not job_file_field:
        raise Http404("File not yet available.")
    try:
        fh = job_file_field.open("rb")
    except Exception as exc:
        raise Http404("File could not be read.") from exc
    fname = job_file_field.name.split("/")[-1] or fallback_name
    return FileResponse(
        fh, as_attachment=True, filename=fname, content_type="application/pdf"
    )


class MailMergeJobDownloadView(MailMergeAccessMixin, View):
    def get(self, request, pk):
        if request.user.is_staff:
            job = get_object_or_404(MailMergeJob, pk=pk)
        else:
            job = get_object_or_404(MailMergeJob, pk=pk, owner=request.user)
        return _serve_job_file(job.output_file, "merged.pdf")


class MailMergeJobDownloadGangupView(MailMergeAccessMixin, View):
    def get(self, request, pk):
        job = get_object_or_404(MailMergeJob, pk=pk)
        return _serve_job_file(job.gangup_file, "gangup.pdf")


class MailMergeJobDownloadAddressPdfView(MailMergeAccessMixin, View):
    def get(self, request, pk):
        job = get_object_or_404(MailMergeJob, pk=pk)
        return _serve_job_file(job.address_pdf_file, "addresses.pdf")


class MailMergeJobDownloadAddressesPrintPreviewView(MailMergeAccessMixin, View):
    """Return the interleaved address PDF as it would be sent to the printer.

    This does not modify stored files; it dynamically inserts blank pages
    paired with each address sheet for duplex printing and streams the
    resulting PDF to the client for preview.
    """

    def get(self, request, pk):
        if request.user.is_staff:
            job = get_object_or_404(MailMergeJob, pk=pk)
        else:
            job = get_object_or_404(MailMergeJob, pk=pk, owner=request.user)

        if not job.address_pdf_file:
            raise Http404("Address PDF not yet available.")

        try:
            tmp_out = tempfile.TemporaryFile(suffix=".pdf")
            with job.address_pdf_file.open("rb") as f:
                interleave_blank_pages(f, tmp_out, merge_page=job.merge_page)
            tmp_out.seek(0)

            return FileResponse(
                tmp_out,
                as_attachment=True,
                filename="addresses_print_preview.pdf",
                content_type="application/pdf",
            )
        except Exception as exc:
            raise Http404(f"Failed to build print-preview PDF: {exc}") from exc


class MailMergeJobReplaceCsvView(MailMergeAccessMixin, View):
    """Replace the CSV file for a mail-merge job and re-run processing.

    Expects a multipart POST with `csv_file` set. Validates file extension
    and then saves, marks the job pending, and enqueues processing.
    """

    def post(self, request, pk):
        if request.user.is_staff:
            job = get_object_or_404(MailMergeJob, pk=pk)
        else:
            job = get_object_or_404(MailMergeJob, pk=pk, owner=request.user)

        csv_file = request.FILES.get("csv_file")
        if not csv_file:
            messages.error(request, "No CSV uploaded.")
            return redirect("mailmerge:detail", pk=pk)
        if not csv_file.name.lower().endswith(".csv"):
            messages.error(request, "Uploaded file must be a CSV.")
            return redirect("mailmerge:detail", pk=pk)

        try:
            # Replace stored file
            if job.csv_file and getattr(job.csv_file, "name", None):
                try:
                    job.csv_file.delete(save=False)
                except Exception:
                    pass
            job.csv_file.save(csv_file.name, csv_file, save=False)
            job.status = MailMergeJob.Status.PENDING
            job.save()
            process_mail_merge_task.delay(str(job.pk))
            messages.success(request, "CSV replaced and re-processing started.")
        except Exception as exc:
            messages.error(request, f"Failed to replace CSV: {exc}")

        return redirect("mailmerge:detail", pk=pk)


class MailMergeGenerateMergedView(MailMergeAccessMixin, View):
    """Trigger on-demand generation of the full merged PDF."""

    def post(self, request, pk):
        if request.user.is_staff:
            job = get_object_or_404(MailMergeJob, pk=pk)
        else:
            job = get_object_or_404(MailMergeJob, pk=pk, owner=request.user)

        if job.status not in (MailMergeJob.Status.DONE, MailMergeJob.Status.ERROR):
            messages.warning(
                request, "Job must be completed before generating merged PDF."
            )
            return redirect("mailmerge:detail", pk=pk)

        from .tasks import generate_merged_pdf_task

        generate_merged_pdf_task.delay(str(job.pk))
        messages.success(request, "Merged PDF generation started.")
        return redirect("mailmerge:detail", pk=pk)


class MailMergeJobSendGangupToFieryView(MailMergeAccessMixin, View):
    """Send the artwork gang-up PDF to the Fiery."""

    def post(self, request, pk):
        if request.user.is_staff:
            job = get_object_or_404(MailMergeJob, pk=pk)
        else:
            job = get_object_or_404(MailMergeJob, pk=pk, owner=request.user)

        if not job.gangup_file:
            messages.error(request, "Gang-up PDF not yet available.")
            return redirect("mailmerge:detail", pk=pk)

        from apps.impose.jobspec import JobSpecError

        from .options import resolve_mailmerge_job_spec

        try:
            spec = resolve_mailmerge_job_spec(job)
        except JobSpecError as exc:
            messages.error(request, f"Could not resolve job specification: {exc}")
            return redirect("mailmerge:detail", pk=pk)
        if not spec.print.has_target:
            if job.paper_stock_id:
                messages.error(
                    request,
                    "No PrinterProfile is mapped to this paper stock.",
                )
            else:
                messages.error(
                    request,
                    "No PrinterProfile is paired with this template.",
                )
            return redirect("mailmerge:detail", pk=pk)

        tmp_path = None
        try:
            from apps.routing.services import send_to_fiery

            try:
                local_path = job.gangup_file.path
            except (NotImplementedError, AttributeError, ValueError):
                local_path = None

            if local_path and os.path.isfile(local_path):
                send_path = local_path
            else:
                with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                    with job.gangup_file.open("rb") as f:
                        shutil.copyfileobj(f, tmp)
                    tmp_path = tmp.name
                send_path = tmp_path

            title = f"{job.name or str(job.pk)}_master"
            send_to_fiery(
                send_path,
                None,
                title=title,
                print_user=f"Ember - {request.user.username}",
                sheet_size_pt=spec.sheet_size_pt,
                extra_attributes={"EFCreateMaster": "formC1"},
                via="lpr",
                job_spec=spec,
            )
            messages.success(request, "Gang-up PDF sent to printer.")
        except Exception as exc:
            messages.error(request, f"Failed to send: {exc}")
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass

        return redirect("mailmerge:detail", pk=pk)


class MailMergeJobSendAddressesToFieryView(MailMergeAccessMixin, View):
    """Send the address step-and-repeat PDF to the Fiery with blank pages interleaved.

    For two-sided printing the address PDF needs a blank page paired with each
    address sheet so the press feeds correctly:

    * merge_page == 1  (address on front/side 1) → [addr, blank, addr, blank, …]
    * merge_page != 1  (address on back/side 2)  → [blank, addr, blank, addr, …]
    """

    def post(self, request, pk):
        if request.user.is_staff:
            job = get_object_or_404(MailMergeJob, pk=pk)
        else:
            job = get_object_or_404(MailMergeJob, pk=pk, owner=request.user)

        if not job.address_pdf_file:
            messages.error(request, "Address PDF not yet available.")
            return redirect("mailmerge:detail", pk=pk)

        from apps.impose.jobspec import JobSpecError

        from .options import resolve_mailmerge_job_spec

        try:
            spec = resolve_mailmerge_job_spec(job)
        except JobSpecError as exc:
            messages.error(request, f"Could not resolve job specification: {exc}")
            return redirect("mailmerge:detail", pk=pk)
        if not spec.print.has_target:
            if job.paper_stock_id:
                messages.error(
                    request,
                    "No PrinterProfile is mapped to this paper stock.",
                )
            else:
                messages.error(
                    request,
                    "No PrinterProfile is paired with this template.",
                )
            return redirect("mailmerge:detail", pk=pk)

        tmp_path = None
        try:
            from apps.routing.services import send_to_fiery

            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                tmp_path = tmp.name
                with job.address_pdf_file.open("rb") as f:
                    interleave_blank_pages(f, tmp, merge_page=job.merge_page)

            title = f"{job.name or str(job.pk)}_addresses"
            send_to_fiery(
                tmp_path,
                None,
                title=title,
                print_user=f"Ember - {request.user.username}",
                sheet_size_pt=spec.sheet_size_pt,
                extra_attributes={"EFUseMaster": "formC1"},
                via="lpr",
                job_spec=spec,
            )
            messages.success(request, "Address PDF sent to printer.")
        except Exception as exc:
            messages.error(request, f"Failed to send: {exc}")
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass

        return redirect("mailmerge:detail", pk=pk)


class MailMergeJobRecordsView(MailMergeAccessMixin, View):
    """JSON endpoint: return parsed CSV records for client-side record preview."""

    def get(self, request, pk):
        if request.user.is_staff:
            job = get_object_or_404(MailMergeJob, pk=pk)
        else:
            job = get_object_or_404(MailMergeJob, pk=pk, owner=request.user)

        if not job.csv_file:
            return JsonResponse({"records": []})

        from .services import parse_usps_csv

        try:
            with job.csv_file.open("rb") as fh:
                records = parse_usps_csv(fh)
        except Exception:
            return JsonResponse({"records": []})

        return JsonResponse({"records": records})
