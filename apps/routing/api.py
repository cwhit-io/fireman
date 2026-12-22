from typing import Literal
from uuid import UUID

from django.shortcuts import get_object_or_404
from ninja import Field, Router, Schema
from ninja.errors import HttpError

from .fiery_api import FieryApiError, FieryValidationError, get_pooled_fiery_client

router = Router(tags=["routing"])

# Per-send duplex overrides accepted by send_job.
DuplexMode = Literal["simplex", "duplex_long", "duplex_short"]

_HELD_JOB_STATUSES = frozenset({"done spooling", "done ripping"})

_PRINTER_QUEUE_DESCRIPTION = (
    "CUPS/LPD queue name or IPP URI. Used only by the CUPS transport; the "
    "Fiery API transport always submits to the Hold queue and ignores this value."
)

_FIERY_OPTIONS_DESCRIPTION = (
    "Fiery PPD options as key=value strings (for example "
    "{'EFMediaType': 'Plain', 'InputSlot': 'Tray1'}). See "
    "GET /api/routing/printer-profiles/options for available keys and values."
)


class PrinterProfileOut(Schema):
    """Printer profile details returned by the API."""

    id: int
    name: str
    paper_stock_id: int | None = None
    paper_stock_key: str | None = None
    paper_stock_name: str | None = None
    printer_queue: str = Field(description=_PRINTER_QUEUE_DESCRIPTION)
    copies: int
    duplex: str = "auto"
    color_mode: str = "auto"
    finishing: str = ""
    fiery_options: dict[str, str] = Field(description=_FIERY_OPTIONS_DESCRIPTION)
    extra_lpr_options: str
    fiery_preset_id: str = ""
    hold: bool = True
    active: bool
    needs_review: bool = False
    notes: str = ""


class PrinterProfileIn(Schema):
    """Fields required to create a printer profile."""

    name: str
    paper_stock_key: str | None = None
    printer_queue: str = Field(
        default="fiery_hold", description=_PRINTER_QUEUE_DESCRIPTION
    )
    copies: int = Field(default=1, ge=1)
    duplex: str = "auto"
    color_mode: str = "auto"
    finishing: str = ""
    fiery_options: dict[str, str] = Field(
        default_factory=dict, description=_FIERY_OPTIONS_DESCRIPTION
    )
    extra_lpr_options: str = ""
    fiery_preset_id: str = ""
    hold: bool = True
    active: bool = True
    needs_review: bool = False
    notes: str = ""


class FieryOptionChoiceOut(Schema):
    value: str
    label: str


class FieryOptionOut(Schema):
    key: str
    label: str
    choices: list[FieryOptionChoiceOut]


class FieryOptionSectionOut(Schema):
    title: str
    options: list[FieryOptionOut]


class PrinterProfileOptionsOut(Schema):
    """Option metadata for building PrinterProfile.fiery_options."""

    sections: list[FieryOptionSectionOut]
    notes: list[str]


def _profile_out(profile) -> dict:
    stock = profile.paper_stock if profile.paper_stock_id else None
    return {
        "id": profile.pk,
        "name": profile.name,
        "paper_stock_id": profile.paper_stock_id,
        "paper_stock_key": stock.key if stock else None,
        "paper_stock_name": stock.name if stock else None,
        "printer_queue": profile.printer_queue,
        "copies": profile.copies,
        "duplex": profile.duplex,
        "color_mode": profile.color_mode,
        "finishing": profile.finishing,
        "fiery_options": profile.fiery_options or {},
        "extra_lpr_options": profile.extra_lpr_options,
        "fiery_preset_id": profile.fiery_preset_id,
        "hold": profile.hold,
        "active": profile.active,
        "needs_review": profile.needs_review,
        "notes": profile.notes,
    }


@router.get(
    "/printer-profiles",
    response=list[PrinterProfileOut],
    summary="List active printer profiles",
)
def list_printer_profiles(request):
    """Return all active printer profiles."""
    from apps.routing.models import PrinterProfile

    profiles = PrinterProfile.objects.filter(active=True).select_related("paper_stock")
    return [_profile_out(profile) for profile in profiles]


@router.get(
    "/presets",
    response=list[PrinterProfileOut],
    summary="List active printer profiles (legacy alias)",
    include_in_schema=False,
)
def list_presets_alias(request):
    return list_printer_profiles(request)


@router.get(
    "/printer-profiles/options",
    response=PrinterProfileOptionsOut,
    summary="List Fiery option metadata for printer profiles",
)
def printer_profile_options(request):
    """Return option keys, labels, and choices used in ``fiery_options``."""
    from .fiery_options import FIERY_OPTION_SECTIONS

    return {
        "sections": [
            {
                "title": section_title,
                "options": [
                    {
                        "key": key,
                        "label": label,
                        "choices": [
                            {"value": value, "label": choice_label}
                            for value, choice_label in choices
                        ],
                    }
                    for key, label, choices in options
                ],
            }
            for section_title, options in FIERY_OPTION_SECTIONS
        ],
        "notes": [
            "fiery_options values are sent as Fiery PPD/API attributes; omit a key to use the printer default.",
            "printer_queue is used only by the CUPS transport. The Fiery API transport always submits to Hold and ignores printer_queue.",
        ],
    }


@router.get(
    "/presets/options",
    response=PrinterProfileOptionsOut,
    summary="List Fiery option metadata for printer profiles (legacy alias)",
    include_in_schema=False,
)
def preset_options_alias(request):
    return printer_profile_options(request)


@router.post(
    "/printer-profiles",
    response=PrinterProfileOut,
    summary="Create a printer profile",
)
def create_printer_profile(request, data: PrinterProfileIn):
    """Create and persist a new printer profile."""
    from apps.estimates.models import PaperStock
    from apps.routing.models import PrinterProfile

    fields = data.dict()
    stock_key = fields.pop("paper_stock_key", None)
    if stock_key:
        stock = PaperStock.objects.filter(key=stock_key).first()
        if stock is None:
            raise HttpError(400, f"Unknown paper stock key {stock_key!r}.")
        fields["paper_stock"] = stock
    profile = PrinterProfile.objects.create(**fields)
    return _profile_out(profile)


@router.post("/{job_id}/send", summary="Queue a job for sending to the printer")
def send_job(
    request,
    job_id: str,
    printer_profile_id: int | None = None,
    duplex: DuplexMode | None = None,
):
    """Enqueue the send-to-printer task for *job_id*.

    Optional printer_profile_id sets a per-job PrinterProfile override before
    queueing send_job_task (which resolves the job through its JobSpec).

    Optional duplex (simplex / duplex_long / duplex_short) overrides the
    profile's duplex for this send only.
    """
    from apps.jobs.models import PrintJob
    from apps.routing.models import PrinterProfile
    from apps.routing.tasks import send_job_task

    if printer_profile_id is not None:
        job = get_object_or_404(PrintJob, pk=job_id)
        profile = get_object_or_404(PrinterProfile, pk=printer_profile_id)
        job.printer_profile = profile
        job.job_spec = {}
        job.save(update_fields=["printer_profile", "job_spec"])

    if duplex is not None:
        send_job_task.delay(job_id, duplex_override=duplex)
    else:
        send_job_task.delay(job_id)
    return {
        "queued": True,
        "job_id": job_id,
        "printer_profile_id": printer_profile_id,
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
    attributes: dict[str, str | int | float | bool] = Field(default_factory=dict)
    pcmid: str | None = Field(
        default=None,
        description="Optional Fiery Paper Catalog id (sent as the documented PUT parameter).",
    )
    preset: str | None = Field(
        default=None,
        description="Optional Fiery preset id (sent as the documented PUT parameter).",
    )


def _held_job(request, job_id):
    from apps.jobs.models import PrintJob

    from .services import get_fiery_transport

    job = get_object_or_404(PrintJob, pk=job_id)
    from config.api import HELD_JOB_SCOPE

    auth = getattr(request, "auth", None)
    has_scope = getattr(auth, "has_scope", None)
    service_authorized = callable(has_scope) and has_scope(HELD_JOB_SCOPE)
    user = getattr(request, "user", None)
    session_authorized = bool(
        user is not None
        and getattr(user, "is_authenticated", False)
        and (
            getattr(user, "is_staff", False)
            or getattr(user, "pk", None) == job.owner_id
        )
    )
    if not (service_authorized or session_authorized):
        raise HttpError(403, "Staff or job owner required")
    if (
        get_fiery_transport() != "api"
        or job.status != PrintJob.Status.SENT
        or not job.fiery_job_id.strip()
    ):
        raise HttpError(409, "An existing Fiery job is required")
    client = get_pooled_fiery_client()
    item = client.get_job(job.fiery_job_id)
    status = (
        str(item.get("status") or item.get("jobStatus") or item.get("state") or "")
        .strip()
        .lower()
    )
    queue = str(item.get("pqm queue") or item.get("queue") or "").strip().lower()
    if (
        str(item.get("id")) != job.fiery_job_id
        or queue != "hold"
        or status not in _HELD_JOB_STATUSES
    ):
        raise HttpError(409, "Exact held job required")
    return job, client


@router.patch(
    "/{job_id}/fiery-attributes",
    operation_id="apps_routing_api_edit_attributes",
)
@router.put(
    "/{job_id}/fiery-attributes",
    operation_id="apps_routing_api_put_attributes",
)
def edit_attributes(request, job_id: UUID, data: AttributesIn):
    try:
        job, client = _held_job(request, job_id)
        extra = {}
        if data.pcmid is not None:
            extra["pcmid"] = data.pcmid
        if data.preset is not None:
            extra["preset_id"] = data.preset
        if extra:
            client.update_job_attributes(job.fiery_job_id, data.attributes, **extra)
        else:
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
