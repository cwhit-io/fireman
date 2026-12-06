import uuid
from typing import Literal

from django.shortcuts import get_object_or_404
from ninja import Router, Schema
from ninja.files import UploadedFile

router = Router(tags=["jobs"])

# Exact model enums: RoutingPreset.DuplexMode / PrintJob.FitMode.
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
    routing_preset_id: int | None = None,
    duplex: DuplexMode | None = None,
    fit_mode: FitMode | None = None,
):
    """
    Accept a PDF file upload, persist it as a new PrintJob, and enqueue
    the processing pipeline (metadata extraction + imposition).

    Optional routing_preset_id assigns job.routing_preset so a later send
    can reach Fiery (send_job_task no-ops without a preset).

    Optional duplex (simplex / duplex_long / duplex_short) sets
    job.is_double_sided for imposition; optional fit_mode (cover / center)
    sets job.fit_mode. Omitted values keep the model defaults.
    """
    from apps.jobs.models import PrintJob
    from apps.jobs.tasks import process_job_task
    from apps.routing.models import RoutingPreset

    preset = None
    if routing_preset_id is not None:
        preset = get_object_or_404(RoutingPreset, pk=routing_preset_id)

    options = {}
    if duplex is not None:
        options["is_double_sided"] = duplex != "simplex"
    if fit_mode is not None:
        options["fit_mode"] = fit_mode

    job = PrintJob.objects.create(
        name=name or file.name,
        file=file,
        product_type=product_type,
        routing_preset=preset,
        **options,
    )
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
