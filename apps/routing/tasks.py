import logging

from celery import shared_task
from django.utils import timezone

logger = logging.getLogger(__name__)


@shared_task
def reconcile_printer_status_task() -> dict:
    """Ask the printer which sent jobs it has finished, aborted, or canceled."""
    from apps.routing.reconcile import reconcile_sent_jobs

    return reconcile_sent_jobs()


@shared_task
def send_job_task(job_id: str, duplex_override: str | None = None) -> dict | None:
    """Send the imposed PDF for a job to the Fiery using its routing preset.

    Dispatches via CUPS (default ``FIERY_TRANSPORT="cups"``) or Fiery REST API v5
    Hold-only mode (``FIERY_TRANSPORT="api"``).

    *duplex_override* (simplex / duplex_long / duplex_short) overrides the
    preset's duplex for this send only.
    """
    from apps.jobs.models import PrintJob
    from apps.jobs.services import compute_fiery_name
    from apps.routing.services import get_fiery_transport, send_to_fiery

    try:
        job = PrintJob.objects.select_related(
            "imposition_template",
            "imposition_template__cutter_program",
            "cutter_program",
            "routing_preset",
        ).get(pk=job_id)
    except PrintJob.DoesNotExist:
        return None

    preset = job.routing_preset
    if not preset:
        logger.warning("No routing preset for job %s", job_id)
        return None

    pdf_file = job.imposed_file or job.file
    if not pdf_file:
        logger.warning("No PDF file for job %s", job_id)
        return None

    job.status = PrintJob.Status.ROUTING
    job.fiery_job_id = ""
    job.printer_job_id = None
    job.save(update_fields=["status", "fiery_job_id", "printer_job_id"])

    try:
        title = compute_fiery_name(job)
        transport = get_fiery_transport()
        logger.info(
            "Sending job %s via %s to %s with title %r",
            job.pk,
            transport,
            preset.printer_queue,
            title,
        )
        sheet_size_pt = None
        if job.imposition_template_id and job.imposed_file:
            tmpl = job.imposition_template
            dims = tmpl.effective_sheet_dims if tmpl else None
            if dims:
                sheet_size_pt = (float(dims[0]), float(dims[1]))

        result = send_to_fiery(
            pdf_file.path,
            preset,
            title=title,
            duplex_override=duplex_override,
            sheet_size_pt=sheet_size_pt,
            via="ipp",
        )
        fiery_job_id = result.get("fiery_job_id") if isinstance(result, dict) else None
        if fiery_job_id:
            logger.info(
                "Job %s sent to Fiery API Hold queue (fiery_job_id=%s, status=%s)",
                job.pk,
                fiery_job_id,
                result.get("status", ""),
            )

        job.status = PrintJob.Status.SENT
        job.sent_at = timezone.now()
        job.fiery_job_id = fiery_job_id or ""
        job.printer_job_name = title
        job.printer_job_id = None
        job.save(
            update_fields=[
                "status",
                "sent_at",
                "fiery_job_id",
                "printer_job_name",
                "printer_job_id",
            ]
        )
        return {
            "job_id": str(job.pk),
            "status": job.status,
            "transport": transport,
            "fiery_job_id": fiery_job_id,
        }
    except Exception as exc:
        logger.exception("Failed to send job %s: %s", job_id, exc)
        job.status = PrintJob.Status.ERROR
        job.error_message = str(exc)
        job.save(update_fields=["status", "error_message"])
        return {
            "job_id": str(job.pk),
            "status": job.status,
            "error": str(exc),
        }
