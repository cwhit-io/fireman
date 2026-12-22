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
    """Send the imposed PDF for a job to the Fiery using its resolved JobSpec.

    Dispatches via CUPS (default ``FIERY_TRANSPORT="cups"``) or Fiery REST API v5
    Hold-only mode (``FIERY_TRANSPORT="api"``).

    *duplex_override* (simplex / duplex_long / duplex_short) overrides the
    profile's duplex for this send only.
    """
    from apps.impose.jobspec import JobSpecError, job_spec_from_job
    from apps.jobs.models import PrintJob
    from apps.jobs.services import compute_fiery_name, resolve_job_spec_for_job
    from apps.routing.services import get_fiery_transport, send_to_fiery

    try:
        job = PrintJob.objects.select_related(
            "imposition_template__cutter_profile__sheet_size",
            "imposition_template__cutter_profile__cut_size",
            "imposition_template__printer_profile__paper_stock",
            "printer_profile__paper_stock",
            "paper_stock",
            "product",
            "cutter_profile",
        ).get(pk=job_id)
    except PrintJob.DoesNotExist:
        return None

    # Resolve through the persisted snapshot when present, else live through
    # the job's product option or legacy template pairing — never keyed off
    # template presence alone, so product-option jobs send without a bridge
    # template.
    try:
        spec = job_spec_from_job(job, use_snapshot=True)
    except JobSpecError:
        try:
            spec = resolve_job_spec_for_job(job)
        except (JobSpecError, ValueError) as exc:
            logger.warning("Could not resolve JobSpec for job %s: %s", job_id, exc)
            return None
    if not (spec.print.has_target or spec.print.source == "paper_stock"):
        logger.warning("No resolvable print preset JobSpec for job %s", job_id)
        return None

    update_fields = []
    if job.job_spec != spec.to_dict():
        job.job_spec = spec.to_dict()
        update_fields.append("job_spec")
    stock_id = spec.media.paper_stock_id
    if stock_id is not None and job.paper_stock_id != stock_id:
        job.paper_stock_id = stock_id
        update_fields.append("paper_stock")
    if update_fields:
        update_fields.append("updated_at")
        job.save(update_fields=update_fields)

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
            spec.print.printer_queue,
            title,
        )
        result = send_to_fiery(
            pdf_file.path,
            None,
            title=title,
            duplex_override=duplex_override,
            sheet_size_pt=spec.sheet_size_pt,
            via="ipp",
            job_spec=spec,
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
