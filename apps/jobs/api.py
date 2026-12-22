import uuid
from typing import Literal

from django.shortcuts import get_object_or_404
from ninja import Field, Router, Schema
from ninja.files import UploadedFile

router = Router(tags=["jobs"])

# Per-job option values: duplex override and PrintJob.FitMode.
DuplexMode = Literal["simplex", "duplex_long", "duplex_short"]
FitMode = Literal["cover", "center"]


class PrintJobOut(Schema):
    """Representation of a PrintJob returned by the API."""

    id: uuid.UUID
    name: str
    status: str
    page_count: int | None = None
    page_width: float | None = None
    page_height: float | None = None
    product_type: str
    error_message: str
    is_double_sided: bool = False
    fit_mode: str = ""
    paper_stock_id: int | None = None
    product_id: int | None = None
    cutter_profile_id: int | None = None
    uses_product_option: bool = False
    product_option_label: str = ""
    job_spec: dict = Field(default_factory=dict)

    class Config:
        from_attributes = True


class PrintJobIn(Schema):
    """Fields accepted when creating or updating a PrintJob."""

    name: str = ""
    product_type: str = ""
    notes: str = ""


@router.get("/", response=list[PrintJobOut], summary="List all print jobs")
def list_jobs(request):
    """Return the most recent 100 print jobs ordered by creation date."""
    from apps.jobs.models import PrintJob

    return list(PrintJob.objects.all()[:100])


@router.post("/upload", response=PrintJobOut, summary="Upload a PDF and create a job")
def upload_job(
    request,
    file: UploadedFile,
    name: str = "",
    product_type: str = "",
    printer_profile_id: int | None = None,
    template_id: int | None = None,
    paper_stock_id: int | None = None,
    product_id: int | None = None,
    cutter_profile_id: int | None = None,
    duplex: DuplexMode | None = None,
    fit_mode: FitMode | None = None,
):
    """
    Accept a PDF file upload, persist it as a new PrintJob, and enqueue
    the processing pipeline (metadata extraction + imposition).

    Option A (preferred): pass ``product_id`` + ``cutter_profile_id`` +
    ``paper_stock_id`` to create the job from a derived product option; the
    pairing is validated against the product's derived options and the job
    resolves through ``resolve_product_job_spec``.

    Legacy transition: ``template_id`` (with optional ``paper_stock_id``
    override) keeps working unchanged until the retirement lane removes it.

    Optional printer_profile_id assigns a per-job PrinterProfile override so a
    later send resolves through JobSpec (a template with a paired profile is
    required to send).

    Optional duplex (simplex / duplex_long / duplex_short) sets
    job.is_double_sided for imposition; optional fit_mode (cover / center)
    sets job.fit_mode. Omitted values keep the model defaults.
    """
    from ninja.errors import HttpError

    from apps.estimates.models import PaperStock
    from apps.impose.jobspec import JobSpecError, resolve_job_spec
    from apps.impose.models import ImpositionTemplate, Product
    from apps.jobs.models import PrintJob
    from apps.jobs.product_backfill import backfill_job_product_fields
    from apps.jobs.tasks import process_job_task
    from apps.routing.models import PrinterProfile

    profile = None
    if printer_profile_id is not None:
        profile = get_object_or_404(
            PrinterProfile.objects.select_related("paper_stock"),
            pk=printer_profile_id,
        )

    options = {}
    if duplex is not None:
        options["is_double_sided"] = duplex != "simplex"
    if fit_mode is not None:
        options["fit_mode"] = fit_mode

    if product_id is not None:
        # ── Option A: derived product option ──────────────────────────────
        from apps.cutter.models import CutterProfile
        from apps.impose.options import derive_options, resolve_product_job_spec

        product = get_object_or_404(Product, pk=product_id, is_active=True)
        if cutter_profile_id is None or paper_stock_id is None:
            raise HttpError(
                400,
                "product_id requires cutter_profile_id and paper_stock_id "
                "(one derived option).",
            )
        option = next(
            (
                opt
                for opt in derive_options(product)
                if opt.cutter_profile_id == cutter_profile_id
                and opt.paper_stock_id == paper_stock_id
            ),
            None,
        )
        if option is None:
            raise HttpError(
                400,
                "That cutter profile / paper stock pairing is not a derived "
                "option of the selected product.",
            )
        cutter_profile = get_object_or_404(CutterProfile, pk=cutter_profile_id)
        stock = get_object_or_404(PaperStock, pk=paper_stock_id)
        try:
            spec = resolve_product_job_spec(
                product, cutter_profile, stock, printer_profile=profile
            )
        except JobSpecError as exc:
            raise HttpError(400, str(exc)) from None
        if profile is None and spec.print.printer_profile_id:
            profile = PrinterProfile.objects.filter(
                pk=spec.print.printer_profile_id
            ).first()
        options.update(
            product=product,
            cutter_profile=cutter_profile,
            paper_stock=stock,
            uses_product_option=True,
            product_option_label=option.label,
            imposition_template=ImpositionTemplate.objects.filter(
                cutter_profile=cutter_profile
            ).first(),
            job_spec=spec.to_dict(),
        )
    else:
        # ── Legacy template path (transition) ─────────────────────────────
        template = None
        if template_id is not None:
            template = get_object_or_404(ImpositionTemplate, pk=template_id)
        stock_override = None
        if paper_stock_id is not None:
            stock_override = get_object_or_404(PaperStock, pk=paper_stock_id)

        if template is not None:
            try:
                spec = resolve_job_spec(
                    template,
                    paper_stock_override=stock_override,
                    printer_profile_override=profile,
                )
            except JobSpecError as exc:
                raise HttpError(400, str(exc)) from None
            options["job_spec"] = spec.to_dict()
            if spec.media.paper_stock_id:
                options["paper_stock"] = PaperStock.objects.filter(
                    pk=spec.media.paper_stock_id
                ).first()
            if profile is None:
                profile = template.printer_profile
            options["imposition_template"] = template
        elif stock_override is not None:
            options["paper_stock"] = stock_override

    if profile is not None:
        options["printer_profile"] = profile

    job = PrintJob.objects.create(
        name=name or file.name,
        file=file,
        product_type=product_type,
        **options,
    )
    if not job.uses_product_option:
        # Fill Option A reference fields for display/curation; legacy jobs
        # keep resolving through their template.
        backfill_job_product_fields(job)
    process_job_task.delay(str(job.pk))
    return job


@router.get("/{job_id}", response=PrintJobOut, summary="Get a single print job")
def get_job(request, job_id: uuid.UUID):
    """Return details for the print job identified by *job_id*."""
    from apps.jobs.models import PrintJob

    return get_object_or_404(PrintJob, pk=job_id)


class JobFileOut(Schema):
    """Where the original uploaded file for a job is stored on this machine."""

    id: uuid.UUID
    name: str
    original_file_path: str


@router.get(
    "/{job_id}/file",
    response={200: JobFileOut, 404: dict},
    summary="Absolute path of the job's original uploaded file",
)
def get_job_file(request, job_id: uuid.UUID):
    """Return the absolute path to the original PDF for *job_id*.

    The path is on the server's disk. Local tools (such as the Ask Ember
    bot) open it directly instead of downloading it.
    """
    import os

    from django.http import Http404

    from apps.jobs.models import PrintJob

    job = get_object_or_404(PrintJob, pk=job_id)
    if not job.file or not job.file.name:
        raise Http404("This job has no original file.")
    path = job.file.path
    if not os.path.isfile(path):
        raise Http404("The original file is missing from storage.")
    return {"id": job.pk, "name": job.name, "original_file_path": path}


@router.delete("/{job_id}", summary="Delete a print job")
def delete_job(request, job_id: uuid.UUID):
    """Permanently delete the print job and its associated files."""
    from apps.jobs.models import PrintJob

    job = get_object_or_404(PrintJob, pk=job_id)
    job.delete()
    return {"success": True}
