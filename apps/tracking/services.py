"""
Service for pulling the Fiery job log via its REST API and importing
entries into PrintLog.

The Fiery XF/IS REST API is available at:
  https://<fiery_ip>/live/api/v5/

Authentication: POST /login  → returns a session cookie.
Job log:        GET  /jobs   → paginated list of completed jobs.

Relevant fields returned per job:
  id, title, username, status, state, pqm queue,
  timestamp done printing, creation time,
  num color pages, num bw pages, num copies,
  total color pages printed, total bw pages printed,
  media size, media type, EFDuplex, InputSlot, printed tray

Reference: Fiery API Programmer Guide v5 (EFI).
"""

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from apps.routing.fiery_api import FieryApiError, get_pooled_fiery_client

from .models import CostRate, PrintLog

logger = logging.getLogger(__name__)


def _parse_fiery_dt(value) -> datetime | None:
    """Parse ISO-8601 or Fiery epoch timestamp into a UTC-aware datetime.

    Fiery v5 job rows use Unix timestamps, often formatted as
    ``"<seconds>:<microseconds>"`` (for example ``"1797882655:051336"``).
    Legacy/accounting entries may use ISO-8601 strings, so both are accepted.
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    if isinstance(value, int | float) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(float(value), tz=UTC)
        except (ValueError, OverflowError, OSError):
            return None

    text = str(value).strip()
    if not text:
        return None

    # Fiery v5 timestamp format: "<unix seconds>:<fractional seconds>".
    if text.count(":") == 1 and "T" not in text and " " not in text:
        seconds_text, _, fraction_text = text.partition(":")
        if seconds_text.lstrip("-").isdigit() and fraction_text.isdigit():
            try:
                seconds = int(seconds_text)
                micros = int(fraction_text.ljust(6, "0")[:6])
                return datetime.fromtimestamp(seconds, tz=UTC) + timedelta(
                    microseconds=micros
                )
            except (ValueError, OverflowError, OSError):
                pass

    # Plain Unix seconds (live `creation time` and similar fields).
    try:
        return datetime.fromtimestamp(float(text), tz=UTC)
    except (ValueError, OverflowError, OSError):
        pass

    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    except (ValueError, TypeError):
        return None


def _first_value(entry: dict, *keys: str):
    """Return the first non-empty value among *keys*."""
    for key in keys:
        value = entry.get(key)
        if value is not None and str(value).strip() != "":
            return value
    return None


def _as_int(value) -> int | None:
    """Parse a Fiery counter value, treating None/empty as missing."""
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int | float):
        return int(value)
    text = str(value).strip()
    if not text or text.lower() in {"none", "null"}:
        return None
    try:
        return int(float(text))
    except (TypeError, ValueError, OverflowError):
        return None


def _per_copy_from_total(total: int | None, copies: int) -> int | None:
    """Derive a per-copy counter from a `total ... printed` value."""
    if total is None:
        return None
    if copies <= 1:
        return total
    if total % copies == 0:
        return total // copies
    return round(total / copies)


def _parse_duplex(value) -> bool:
    """Read Fiery EFDuplex values such as TopTop, TopBottom, False."""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    text = str(value).strip().lower()
    if text in {
        "",
        "false",
        "none",
        "null",
        "simplex",
        "off",
        "0",
        "no",
        "one-sided",
        "onesided",
    }:
        return False
    if text in {
        "true",
        "toptop",
        "topbottom",
        "duplex",
        "on",
        "1",
        "yes",
        "two-sided",
    }:
        return True
    return False


def _color_mode(raw: str) -> str:
    raw = (raw or "").lower()
    if raw in ("color", "colour", "cmyk", "rgb"):
        return PrintLog.ColorMode.COLOR
    if raw in (
        "grayscale",
        "gray",
        "bw",
        "black and white",
        "black&white",
        "monochrome",
    ):
        return PrintLog.ColorMode.BW
    return PrintLog.ColorMode.MIXED


def _entry_timestamp(entry: dict) -> datetime | None:
    value = _first_value(
        entry,
        "timestamp done printing",
        "timestamp joblog",
        "creation time",
        "jobCompleteTime",
        "jobSubmitTime",
    )
    return _parse_fiery_dt(value)


# Fields needed to build a PrintLog. Requesting only these via `key[]` keeps
# the queue listing small (live rows otherwise carry 256 fields / ~15 KB each).
_TRACKING_JOB_FIELDS = (
    "id",
    "title",
    "state",
    "status",
    "username",
    "userName",
    "timestamp done printing",
    "timestamp joblog",
    "creation time",
    "jobCompleteTime",
    "jobSubmitTime",
    "copies printed",
    "copiesPrinted",
    "num copies",
    "copies",
    "num color pages",
    "colorPages",
    "num bw pages",
    "bwPages",
    "total color pages printed",
    "total bw pages printed",
    "total pages printed",
    "colorMode",
    "EFColorMode",
    "EFDuplex",
    "duplex printed",
    "isDuplex",
    "media size",
    "mediaSize",
    "media type",
    "mediaType",
    "InputSlot",
    "input slot",
    "printed tray",
)


def _skip_reason(entry: dict) -> str | None:
    """Return why a Fiery row must not be accounted as printed, or None.

    The queue listing includes canceled/errored rows with ``status=done
    printing``. Only ``state=completed`` rows with actual printed copy/page
    counters are importable; freeform masters and other states are skipped.
    """
    fiery_id = str(entry.get("id") or "")
    state = str(entry.get("state") or "").strip().lower()
    if state and state != "completed":
        return f"Job {fiery_id!r} state is {state!r}, not completed"

    copies_printed = _as_int(_first_value(entry, "copies printed", "copiesPrinted"))
    if copies_printed is not None and copies_printed <= 0:
        return f"No copies printed for job {fiery_id!r}"

    total_color = _as_int(_first_value(entry, "total color pages printed"))
    total_bw = _as_int(_first_value(entry, "total bw pages printed"))
    total_pages = _as_int(_first_value(entry, "total pages printed"))
    totals = [
        value for value in (total_color, total_bw, total_pages) if value is not None
    ]
    if totals:
        if max(totals) <= 0:
            return f"No pages printed for job {fiery_id!r}"
    else:
        color_pages = _as_int(_first_value(entry, "num color pages", "colorPages"))
        bw_pages = _as_int(_first_value(entry, "num bw pages", "bwPages"))
        if max(color_pages or 0, bw_pages or 0) <= 0:
            return f"No pages printed for job {fiery_id!r}"

    num_copies = _as_int(_first_value(entry, "num copies", "copies"))
    if copies_printed is None and num_copies is not None and num_copies <= 0:
        return f"No copies printed for job {fiery_id!r}"
    return None


def _resolve_log_paper_stock(entry: dict, fiery_id: str):
    """Link a Fiery log entry to a PaperStock via JobSpec snapshot or media."""
    from apps.estimates.models import PaperStock
    from apps.jobs.models import PrintJob
    from apps.routing.profile_resolution import match_stock_from_media

    if fiery_id:
        job = (
            PrintJob.objects.filter(fiery_job_id=fiery_id)
            .only("job_spec", "paper_stock_id")
            .first()
        )
        if job is not None:
            spec = job.job_spec if isinstance(job.job_spec, dict) else {}
            media = spec.get("media") if isinstance(spec.get("media"), dict) else {}
            stock_id = media.get("paper_stock_id") or job.paper_stock_id
            if stock_id:
                stock = PaperStock.objects.filter(pk=stock_id).first()
                if stock is not None:
                    return stock

    media_size = str(_first_value(entry, "media size", "mediaSize") or "")
    media_type = str(_first_value(entry, "media type", "mediaType") or "")
    if not media_size and not media_type:
        return None
    stocks = list(
        PaperStock.objects.filter(active=True, kind=PaperStock.Kind.SHEET)
        .select_related("sheet_size")
        .order_by("id")
    )
    return match_stock_from_media(media_type, media_size, stocks)


def _build_print_log(entry: dict, rate: CostRate | None) -> tuple[PrintLog | None, str]:
    """Build an unsaved PrintLog from a raw Fiery job dict, or return (None, reason)."""
    fiery_id = str(entry.get("id") or "")
    skip_reason = _skip_reason(entry)
    if skip_reason:
        return (None, skip_reason)
    printed_at = _entry_timestamp(entry)
    if printed_at is None:
        return (None, f"No timestamp for job {fiery_id!r}")

    username = (
        str(_first_value(entry, "username", "userName") or "unknown").strip()
        or "unknown"
    )
    # `copies printed` is the actual output count; `num copies` is only the
    # requested count and overstates partial/canceled jobs.
    copies = _as_int(
        _first_value(entry, "copies printed", "copiesPrinted", "num copies", "copies")
    )
    if copies is None:
        copies = 1
    copies = max(copies, 1)
    color_pages = _as_int(_first_value(entry, "num color pages", "colorPages"))
    bw_pages = _as_int(_first_value(entry, "num bw pages", "bwPages"))
    if color_pages is None:
        color_pages = _per_copy_from_total(
            _as_int(_first_value(entry, "total color pages printed")), copies
        )
    if bw_pages is None:
        bw_pages = _per_copy_from_total(
            _as_int(_first_value(entry, "total bw pages printed")), copies
        )
    color_pages = max(color_pages or 0, 0)
    bw_pages = max(bw_pages or 0, 0)

    if color_pages and bw_pages:
        color_mode = PrintLog.ColorMode.MIXED
    elif color_pages:
        color_mode = PrintLog.ColorMode.COLOR
    elif bw_pages:
        color_mode = PrintLog.ColorMode.BW
    else:
        color_mode = _color_mode(
            str(_first_value(entry, "colorMode", "EFColorMode") or "")
        )

    duplex_value = _first_value(entry, "EFDuplex", "duplex printed")
    if duplex_value is None:
        duplex = bool(entry.get("isDuplex") or False)
    else:
        duplex = _parse_duplex(duplex_value)

    log = PrintLog(
        fiery_job_id=fiery_id,
        username=username,
        job_name=(entry.get("title") or "")[:500],
        printed_at=printed_at,
        color_pages=color_pages,
        bw_pages=bw_pages,
        copies=copies,
        color_mode=color_mode,
        media_size=str(_first_value(entry, "media size", "mediaSize") or "")[:100],
        media_type=str(_first_value(entry, "media type", "mediaType") or "")[:100],
        input_slot=str(_first_value(entry, "InputSlot", "input slot") or "")[:100],
        printed_tray=str(_first_value(entry, "printed tray") or "")[:100],
        duplex=duplex,
        raw_data=entry,
    )
    log.paper_stock = _resolve_log_paper_stock(entry, fiery_id)

    if rate:
        cost = (
            Decimal(color_pages) * copies * rate.color_per_page
            + Decimal(bw_pages) * copies * rate.bw_per_page
        )
        log.cost_rate = rate
        log.calculated_cost = cost

    return (log, "")


def _import_job(entry: dict, rate: CostRate | None) -> tuple[str, str]:
    """
    Create or skip a PrintLog record from a raw Fiery job dict.
    Returns ("created"|"skipped"|"error", reason).
    """
    fiery_id = str(entry.get("id") or "")
    if fiery_id and PrintLog.objects.filter(fiery_job_id=fiery_id).exists():
        return ("skipped", "already imported")

    skip_reason = _skip_reason(entry)
    if skip_reason:
        return ("skipped", skip_reason)

    log, reason = _build_print_log(entry, rate)
    if log is None:
        return ("error", reason)

    log.save()
    return ("created", "")


def sync_fiery_logs(limit: int = 500) -> dict:
    """
    Pull completed jobs from the Fiery and import new ones.

    Already-imported and non-importable rows are filtered out *before* the
    per-run *limit* is applied, so older unseen jobs cannot be starved by an
    ever-growing window of newer rows. Only fields needed for accounting are
    requested from the Fiery.
    Returns a summary dict: {"created": N, "skipped": N, "errors": N}.
    """
    rate = CostRate.objects.filter(active=True).order_by("-updated_at").first()
    summary = {"created": 0, "skipped": 0, "errors": 0}

    params = {"status": "done printing", "key[]": list(_TRACKING_JOB_FIELDS)}
    try:
        jobs = get_pooled_fiery_client().list_jobs(params=params)
        if not isinstance(jobs, list):
            return {"error": "Unexpected Fiery jobs response"}
    except FieryApiError:
        return {"error": "Could not fetch Fiery jobs"}

    valid_entries: list[dict] = []
    for entry in jobs:
        if not isinstance(entry, dict):
            summary["errors"] += 1
            continue
        valid_entries.append(entry)

    candidate_ids = {
        str(entry.get("id") or "") for entry in valid_entries if entry.get("id")
    }
    seen_ids: set[str] = (
        set(
            PrintLog.objects.filter(fiery_job_id__in=candidate_ids).values_list(
                "fiery_job_id", flat=True
            )
        )
        if candidate_ids
        else set()
    )

    oldest = datetime.min.replace(tzinfo=UTC)
    ordered_entries = sorted(
        valid_entries,
        key=lambda entry: _entry_timestamp(entry) or oldest,
        reverse=True,
    )

    to_create: list[PrintLog] = []
    for entry in ordered_entries:
        fiery_id = str(entry.get("id") or "")
        if fiery_id and fiery_id in seen_ids:
            summary["skipped"] += 1
            continue
        if _skip_reason(entry):
            summary["skipped"] += 1
            continue
        if limit and len(to_create) >= limit:
            break
        log, _ = _build_print_log(entry, rate)
        if log is None:
            summary["errors"] += 1
            continue
        if fiery_id:
            seen_ids.add(fiery_id)
        to_create.append(log)

    if to_create:
        PrintLog.objects.bulk_create(to_create, ignore_conflicts=True, batch_size=500)
        summary["created"] = len(to_create)

    logger.info("Fiery log sync: %s", summary)
    return summary
