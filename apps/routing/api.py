from typing import Literal
from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Router, Schema
from ninja.errors import HttpError

from .fiery_api import FieryApiError, FieryValidationError, get_pooled_fiery_client

router = Router(tags=["routing"])

# Exact model enum: RoutingPreset.DuplexMode.
DuplexMode = Literal["simplex", "duplex_long", "duplex_short"]


class RoutingPresetOut(Schema):
    """Routing preset details returned by the API."""

    id: int
    name: str
    printer_queue: str
    duplex: str
    color_mode: str
    copies: int
    active: bool

    class Config:
        from_attributes = True


class RoutingPresetIn(Schema):
    """Fields required to create a routing preset."""

    name: str
    printer_queue: str = "fiery"
    media_type: str = ""
    media_size: str = ""
    duplex: str = "simplex"
    color_mode: str = "color"
    tray: str = ""
    copies: int = 1
    extra_lpr_options: str = ""


@router.get(
    "/presets", response=list[RoutingPresetOut], summary="List active routing presets"
)
def list_presets(request):
    """Return all active routing presets."""
    from apps.routing.models import RoutingPreset

    return list(RoutingPreset.objects.filter(active=True))


@router.post("/presets", response=RoutingPresetOut, summary="Create a routing preset")
def create_preset(request, data: RoutingPresetIn):
    """Create and persist a new routing preset."""
    from apps.routing.models import RoutingPreset

    return RoutingPreset.objects.create(**data.dict())


@router.post("/{job_id}/send", summary="Queue a job for sending to the printer")
def send_job(
    request,
    job_id: str,
    routing_preset_id: int | None = None,
    duplex: DuplexMode | None = None,
):
    """Enqueue the send-to-printer task for *job_id*.

    Optional routing_preset_id is saved on the job before queueing
    send_job_task (which uses job.routing_preset).

    Optional duplex (simplex / duplex_long / duplex_short) overrides the
    preset's duplex for this send only (EFDuplex for Fiery PPD presets,
    sides= for plain CUPS presets).
    """
    from apps.jobs.models import PrintJob
    from apps.routing.models import RoutingPreset
    from apps.routing.tasks import send_job_task

    if routing_preset_id is not None:
        job = get_object_or_404(PrintJob, pk=job_id)
        preset = get_object_or_404(RoutingPreset, pk=routing_preset_id)
        job.routing_preset = preset
        job.save(update_fields=["routing_preset"])

    if duplex is not None:
        send_job_task.delay(job_id, duplex_override=duplex)
    else:
        send_job_task.delay(job_id)
    return {
        "queued": True,
        "job_id": job_id,
        "routing_preset_id": routing_preset_id,
        "duplex": duplex,
    }


@router.get("/fiery/discovery")
def discover(request):
    from . import discovery

    return {
        "status": discovery.get_status(),
        "consumables": discovery.get_consumables(),
        "paper_catalog": discovery.get_paper_catalog(),
        "presets": discovery.get_presets(),
    }


class AttributesIn(Schema):
    attributes: dict[str, str | int | float | bool]


def _held_job(request, job_id):
    from apps.jobs.models import PrintJob

    from .services import get_fiery_transport

    job = get_object_or_404(PrintJob, pk=job_id)
    user = request.user
    if not user.is_authenticated or not (user.is_staff or user.pk == job.owner_id):
        raise HttpError(403, "Staff or job owner required")
    if (
        get_fiery_transport() != "api"
        or job.status != PrintJob.Status.SENT
        or not job.fiery_job_id.strip()
    ):
        raise HttpError(409, "An existing Fiery job is required")
    client = get_pooled_fiery_client()
    item = client.get_job(job.fiery_job_id)
    state = str(
        item.get("jobStatus") or item.get("status") or item.get("state") or ""
    ).lower()
    if (
        str(item.get("id")) != job.fiery_job_id
        or state not in {"hold", "held"}
        or str(item.get("queue", "hold")).lower() != "hold"
    ):
        raise HttpError(409, "Exact held job required")
    return job, client


@router.patch("/{job_id}/fiery-attributes")
@router.put("/{job_id}/fiery-attributes")
def edit_attributes(request, job_id: UUID, data: AttributesIn):
    try:
        job, client = _held_job(request, job_id)
        client.update_job_attributes(job.fiery_job_id, data.attributes)
    except FieryValidationError:
        raise HttpError(400, "Invalid Hold attributes or ID") from None
    except FieryApiError:
        raise HttpError(502, "Fiery unavailable") from None
    return {"ok": True}


@router.delete("/{job_id}/fiery-job")
def delete_job(request, job_id: UUID):
    try:
        job, client = _held_job(request, job_id)
        client.delete_job(job.fiery_job_id)
    except FieryApiError:
        raise HttpError(502, "Fiery unavailable") from None
    type(job).objects.filter(pk=job.pk, fiery_job_id=job.fiery_job_id).update(
        fiery_job_id="",
        status=job.Status.ERROR,
        error_message="Canceled on Fiery",
        printer_state="canceled",
    )
    return {"ok": True}
