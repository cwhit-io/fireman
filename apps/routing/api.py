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
    """Option metadata for building a PaperStock preset's fiery_options."""

    sections: list[FieryOptionSectionOut]
    notes: list[str]


# ── Deprecated printer-profile aliases (lane G compat) ────────────────────
# PrinterProfile is retired; print presets live on PaperStock. The list paths
# map cleanly onto stock presets; create cannot map and returns 410.

_PRESET_DEPRECATION = (
    "PrinterProfile is retired (Option A). Print presets live on each "
    "PaperStock: GET /api/routing/printer-profiles now returns stock presets; "
    "edit a stock's preset in Ember admin (Paper Stocks screen). Jobs resolve "
    "print settings from their product option's paper stock."
)


class StockPresetOut(Schema):
    """One PaperStock print preset (replaces the retired PrinterProfile)."""

    id: int
    key: str
    name: str
    kind: str
    sheet_width: float | None = None
    sheet_height: float | None = None
    duplex: str = "auto"
    color_mode: str = "auto"
    finishing: str = ""
    fiery_options: dict[str, str] = Field(default_factory=dict)
    extra_lpr_options: str = ""
    fiery_preset_id: str = ""
    printer_queue: str = ""
    hold: bool = True
    active: bool = True


def _stock_preset_out(stock) -> dict:
    return {
        "id": stock.pk,
        "key": stock.key,
        "name": stock.name,
        "kind": stock.kind,
        "sheet_width": float(stock.sheet_width) if stock.sheet_width else None,
        "sheet_height": float(stock.sheet_height) if stock.sheet_height else None,
        "duplex": stock.duplex,
        "color_mode": stock.color_mode,
        "finishing": stock.finishing or "",
        "fiery_options": stock.fiery_options or {},
        "extra_lpr_options": stock.extra_lpr_options or "",
        "fiery_preset_id": stock.fiery_preset_id or "",
        "printer_queue": stock.printer_queue or "",
        "hold": bool(stock.hold),
        "active": bool(stock.active),
    }


def _list_stock_presets(request):
    from apps.estimates.models import PaperStock

    stocks = (
        PaperStock.objects.filter(active=True).exclude(fiery_pcmid="").order_by("name")
    )
    return [_stock_preset_out(stock) for stock in stocks]


@router.get(
    "/printer-profiles",
    response=list[StockPresetOut],
    summary="DEPRECATED alias: list PaperStock print presets",
    include_in_schema=False,
    openapi_extra={"deprecated": True},
)
def list_printer_profiles_deprecated(request):
    """Deprecated alias: PrinterProfile list now returns PaperStock presets."""
    return _list_stock_presets(request)


@router.get(
    "/presets",
    response=list[StockPresetOut],
    summary="DEPRECATED alias: list PaperStock print presets",
    include_in_schema=False,
    openapi_extra={"deprecated": True},
)
def list_presets_deprecated(request):
    """Deprecated alias for the stock preset list (PrinterProfile retired)."""
    return _list_stock_presets(request)


@router.post(
    "/printer-profiles",
    summary="DEPRECATED: printer profile creation is retired (410 with guidance)",
    include_in_schema=False,
    openapi_extra={"deprecated": True},
)
def create_printer_profile_deprecated(request):
    """PrinterProfile creation cannot map onto Option A; 410 with guidance."""
    raise HttpError(410, _PRESET_DEPRECATION)


@router.get(
    "/printer-profiles/options",
    response=PrinterProfileOptionsOut,
    summary="List Fiery option metadata for paper stock presets",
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
    summary="List Fiery option metadata for paper stock presets (legacy alias)",
    include_in_schema=False,
)
def preset_options_alias(request):
    return printer_profile_options(request)


@router.post("/{job_id}/send", summary="Queue a job for sending to the printer")
def send_job(
    request,
    job_id: str,
    duplex: DuplexMode | None = None,
):
    """Enqueue the send-to-printer task for *job_id*.

    send_job_task resolves the job through its JobSpec (product option +
    PaperStock print preset). Optional duplex (simplex / duplex_long /
    duplex_short) overrides the preset's duplex for this send only.
    """
    from apps.jobs.models import PrintJob
    from apps.routing.fiery_readback import (
        check_job_paper_in_trays,
        fiery_api_configured,
    )
    from apps.routing.tasks import send_job_task

    tray_status = "skipped"
    tray_warning = None
    if fiery_api_configured():
        try:
            job = (
                PrintJob.objects.select_related(
                    "paper_stock", "product", "product__default_paper_stock"
                )
                .filter(pk=job_id)
                .first()
            )
        except Exception:
            job = None
        if job is not None:
            check = check_job_paper_in_trays(job, use_cache=False)
            tray_status = check.status
            tray_warning = check.warning or None

    if duplex is not None:
        send_job_task.delay(job_id, duplex_override=duplex)
    else:
        send_job_task.delay(job_id)
    return {
        "queued": True,
        "job_id": job_id,
        "duplex": duplex,
        "tray_status": tray_status,
        "tray_warning": tray_warning,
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
