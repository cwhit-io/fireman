"""
Service for pulling the Fiery job log via its REST API and importing
entries into PrintLog.

The Fiery XF/IS REST API is available at:
  https://<fiery_ip>/live/api/v5/

Authentication: POST /login  → returns a session cookie.
Job log:        GET  /jobs   → paginated list of completed jobs.

Relevant fields returned per job:
  id, title, userName, jobStatus, colorMode,
  colorPages, bwPages, copies, mediaSize, mediaType,
  isDuplex, jobSubmitTime, jobCompleteTime

Reference: Fiery API Programmer Guide v5 (EFI).
"""

import logging
from datetime import UTC, datetime
from decimal import Decimal

from apps.routing.fiery_api import FieryApiError, get_pooled_fiery_client

from .models import CostRate, PrintLog

logger = logging.getLogger(__name__)


def _parse_fiery_dt(value: str | None) -> datetime | None:
    """Parse ISO-8601 datetime string from Fiery, return UTC-aware datetime."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt
    except (ValueError, AttributeError):
        return None


def _color_mode(raw: str) -> str:
    raw = (raw or "").lower()
    if raw in ("color", "colour"):
        return PrintLog.ColorMode.COLOR
    if raw in ("grayscale", "bw", "black and white", "black&white", "monochrome"):
        return PrintLog.ColorMode.BW
    return PrintLog.ColorMode.MIXED


def _build_print_log(entry: dict, rate: CostRate | None) -> tuple[PrintLog | None, str]:
    """Build an unsaved PrintLog from a raw Fiery job dict, or return (None, reason)."""
    fiery_id = str(entry.get("id") or "")
    printed_at = _parse_fiery_dt(
        entry.get("jobCompleteTime") or entry.get("jobSubmitTime")
    )
    if printed_at is None:
        return (None, f"No timestamp for job {fiery_id!r}")

    username = (entry.get("userName") or "unknown").strip() or "unknown"
    color_pages = int(entry.get("colorPages") or 0)
    bw_pages = int(entry.get("bwPages") or 0)
    copies = max(int(entry.get("copies") or 1), 1)
    color_mode = _color_mode(entry.get("colorMode") or "")

    log = PrintLog(
        fiery_job_id=fiery_id,
        username=username,
        job_name=(entry.get("title") or "")[:500],
        printed_at=printed_at,
        color_pages=color_pages,
        bw_pages=bw_pages,
        copies=copies,
        color_mode=color_mode,
        media_size=(entry.get("mediaSize") or "")[:100],
        media_type=(entry.get("mediaType") or "")[:100],
        duplex=bool(entry.get("isDuplex") or False),
        raw_data=entry,
    )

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

    log, reason = _build_print_log(entry, rate)
    if log is None:
        return ("error", reason)

    log.save()
    return ("created", "")


def sync_fiery_logs(limit: int = 500) -> dict:
    """
    Pull the latest *limit* completed jobs from the Fiery and import new ones.
    Returns a summary dict: {"created": N, "skipped": N, "errors": N}.
    """

    rate = CostRate.objects.filter(active=True).order_by("-updated_at").first()
    summary = {"created": 0, "skipped": 0, "errors": 0}

    try:
        jobs = get_pooled_fiery_client().list_jobs(
            params={"jobstatus": "printed", "limit": limit}
        )
        if not isinstance(jobs, list):
            return {"error": "Unexpected Fiery jobs response"}
    except FieryApiError:
        return {"error": "Could not fetch Fiery jobs"}

    candidate_ids = {
        str(entry.get("id") or "")
        for entry in jobs
        if isinstance(entry, dict) and entry.get("id")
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

    to_create: list[PrintLog] = []
    for entry in jobs:
        if not isinstance(entry, dict):
            summary["errors"] += 1
            continue
        fiery_id = str(entry.get("id") or "")
        if fiery_id and fiery_id in seen_ids:
            summary["skipped"] += 1
            continue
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
