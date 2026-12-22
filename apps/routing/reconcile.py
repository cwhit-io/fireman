"""
Confirm with the printer what happened to jobs fireman has sent.

API submissions use exact Fiery IDs. Only legacy submissions without an ID
use IPP Get-Jobs. The resulting states are:

* PRINTED – the Fiery finished the job (IPP state ``completed``, or API
  status ``done printing`` / ``freeform master``)
* ERROR   – the Fiery aborted, canceled, or errored it, or an exact API job
  returned 404 and was removed from the press
* SENT    – still in progress, or the printer has not reported it yet

Legacy jobs are matched by title (the ``-t`` value fireman sent) and by creation time
being at or after the moment fireman sent them. Each printer job can match at
most one fireman job.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .ipp import IppError, PrinterJob, get_printer_jobs

logger = logging.getLogger(__name__)

# Only look at jobs sent in this window; older ones are left as they are.
LOOKBACK = timedelta(hours=48)
# Allow a little clock skew between fireman and the printer.
CLOCK_SKEW = timedelta(minutes=2)

# Live Fiery API v5 job vocabularies (verified against Fiery-C4070).
_API_ERROR_STATES = frozenset(
    {"failed", "aborted", "canceled", "cancelled", "error", "errored"}
)
_API_PRINTED_STATUSES = frozenset({"done printing", "printed", "completed"})
_API_MASTER_STATUSES = frozenset({"freeform master"})


def _classify_exact_job(row: dict) -> tuple[str, str]:
    """Classify a Fiery API job row as ``printed``, ``error``, ``pending`` or ``unmatched``.

    Returns ``(outcome, printer_state)``. Live rows expose a human ``status``
    (``done printing``, ``done spooling``, ``done ripping``, ``freeform master``),
    a machine ``state`` (``completed``, ``canceled``, ``errored``, ...), and
    ``pqm queue`` (``printed``, ``hold``, ``freeform master``). Canceled/errored
    jobs can still report ``status=done printing``, so error states are checked
    first. ``done spooling`` / ``done ripping`` on the Hold queue are still in
    progress and must stay SENT.
    """
    raw_status = str(row.get("jobStatus") or row.get("status") or "").strip().lower()
    machine_state = str(row.get("state") or "").strip().lower()
    queue = str(row.get("pqm queue") or row.get("queue") or "").strip().lower()
    state_text = raw_status or machine_state or queue
    if not state_text:
        return ("unmatched", "")

    if raw_status in _API_ERROR_STATES or machine_state in _API_ERROR_STATES:
        error_state = (
            machine_state if machine_state in _API_ERROR_STATES else raw_status
        )
        return ("error", error_state[:20])
    if raw_status in _API_PRINTED_STATUSES or machine_state == "completed":
        return ("printed", state_text[:20])
    if raw_status in _API_MASTER_STATUSES or machine_state == "master":
        return ("printed", state_text[:20])
    if queue == "printed":
        return ("printed", state_text[:20])
    # Pending, processing, held, done spooling, done ripping, etc.
    return ("pending", state_text[:20])


def _candidates(
    job, printer_jobs: list[PrinterJob], claimed: set[int]
) -> list[PrinterJob]:
    found = []
    for pj in printer_jobs:
        if pj.job_id is None or pj.job_id in claimed or pj.name != job.printer_job_name:
            continue
        if pj.created_at is not None and pj.created_at < job.sent_at - CLOCK_SKEW:
            continue
        found.append(pj)
    return found


def _apply(job, pj: PrinterJob) -> str:
    """Copy printer state onto *job*. Returns the job's resulting status."""
    from apps.jobs.models import PrintJob

    job.printer_job_id = pj.job_id
    job.printer_state = pj.state_name
    job.printer_reasons = ",".join(pj.reasons)[:500]
    job.impressions = pj.impressions

    if pj.state == 9:  # completed
        job.status = PrintJob.Status.PRINTED
        job.printed_at = pj.completed_at or timezone.now()
        job.error_message = ""
    elif pj.state in (7, 8):  # canceled / aborted
        verb = "aborted" if pj.state == 8 else "canceled"
        reason = f" ({job.printer_reasons})" if job.printer_reasons else ""
        job.status = PrintJob.Status.ERROR
        job.error_message = f"The printer {verb} this job{reason}."
        job.printed_at = None
    # Otherwise (pending / processing / held) the job stays SENT.

    job.save(
        update_fields=[
            "status",
            "printer_job_id",
            "printer_state",
            "printer_reasons",
            "impressions",
            "printed_at",
            "error_message",
        ]
    )
    return job.status


def reconcile_sent_jobs() -> dict:
    """
    Check the printer for every recently sent job and update its status.

    Returns a summary:
    {"checked": N, "printed": N, "failed": N, "unmatched": N, "not_found": N}
    or {"error": "..."} if the printer could not be queried. ``not_found``
    counts exact API jobs whose Fiery lookup returned 404.
    """
    from apps.jobs.models import PrintJob

    cutoff = timezone.now() - LOOKBACK
    pending = list(
        PrintJob.objects.filter(
            status=PrintJob.Status.SENT,
            sent_at__gte=cutoff,
        )
        .exclude(printer_job_name="", fiery_job_id="")
        .order_by("sent_at")
    )
    summary = {
        "checked": len(pending),
        "printed": 0,
        "failed": 0,
        "unmatched": 0,
        "not_found": 0,
    }
    from .fiery_api import FieryApiError, get_pooled_fiery_client

    exact = [job for job in pending if job.fiery_job_id]
    pending = [job for job in pending if not job.fiery_job_id]
    if exact:
        client = get_pooled_fiery_client()
        index = None
        if len(exact) > 15:
            try:
                index = {
                    str(row.get("id")): row
                    for row in client.list_jobs()
                    if isinstance(row, dict)
                }
            except FieryApiError as exc:
                logger.warning("Fiery job index unavailable: %s", exc)
                index = {}
        for job in exact:
            key = job.fiery_job_id
            if index is not None:
                row = index.get(key)
                if not isinstance(row, dict) or str(row.get("id")) != key:
                    summary["unmatched"] += 1
                    continue
            else:
                try:
                    row = client.get_job(key)
                except FieryApiError as exc:
                    summary["unmatched"] += 1
                    if exc.status_code == 404:
                        summary["not_found"] += 1
                        summary["failed"] += 1
                        message = (
                            f"Fiery job {key} was not found on the press (404). "
                            "It may have been removed or never printed; resend the "
                            "job if needed."
                        )
                        PrintJob.objects.filter(
                            pk=job.pk,
                            fiery_job_id=key,
                            status=PrintJob.Status.SENT,
                        ).update(
                            status=PrintJob.Status.ERROR,
                            printer_state="not_found",
                            error_message=message,
                            printed_at=None,
                        )
                        logger.warning(
                            "Fiery job %s was not found on the press (404); "
                            "marked job %s as error",
                            key,
                            job.pk,
                        )
                    else:
                        logger.warning("Fiery job %s lookup failed: %s", key, exc)
                    continue
            if not isinstance(row, dict) or str(row.get("id")) != key:
                summary["unmatched"] += 1
                continue
            outcome, state = _classify_exact_job(row)
            if outcome == "unmatched":
                summary["unmatched"] += 1
                continue
            changes = {"printer_state": state[:20]}
            if outcome == "printed":
                changes.update(
                    status=PrintJob.Status.PRINTED,
                    printed_at=timezone.now(),
                    error_message="",
                )
                summary["printed"] += 1
            elif outcome == "error":
                changes.update(
                    status=PrintJob.Status.ERROR,
                    error_message=f"Fiery job {state}",
                    printed_at=None,
                )
                summary["failed"] += 1
            PrintJob.objects.filter(
                pk=job.pk, fiery_job_id=key, status=PrintJob.Status.SENT
            ).update(**changes)

    if not pending:
        return summary

    uri = getattr(settings, "FIERY_IPP_URI", "ipp://10.10.96.103/ipp/print")
    try:
        printer_jobs = get_printer_jobs(uri)
    except IppError as exc:
        logger.warning("Printer status check failed: %s", exc)
        return {"error": str(exc)}

    # Printer jobs already linked to a fireman job must not be matched again.
    claimed = set(
        PrintJob.objects.exclude(printer_job_id__isnull=True).values_list(
            "printer_job_id", flat=True
        )
    )

    for job in pending:
        candidates = _candidates(job, printer_jobs, claimed)
        if not candidates:
            summary["unmatched"] += 1
            continue
        # The oldest unclaimed printer job with this title is the one we sent.
        pj = min(candidates, key=lambda c: c.job_id)
        claimed.add(pj.job_id)
        status = _apply(job, pj)
        if status == PrintJob.Status.PRINTED:
            summary["printed"] += 1
        elif status == PrintJob.Status.ERROR:
            summary["failed"] += 1

    logger.info("Printer status reconcile: %s", summary)
    return summary
