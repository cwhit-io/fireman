import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task
def impose_job_task(job_id: str) -> None:
    """Run imposition for a job through its product option."""
    from apps.jobs.models import PrintJob
    from apps.jobs.services import impose_job_to_storage

    try:
        job = PrintJob.objects.select_related(
            "printer_profile",
            "paper_stock",
            "product",
            "cutter_profile",
        ).get(pk=job_id)
    except PrintJob.DoesNotExist:
        return

    if not (job.product_id and job.cutter_profile_id):
        logger.warning("No product option for job %s", job_id)
        return

    job.status = PrintJob.Status.PROCESSING
    job.save(update_fields=["status", "updated_at"])

    try:
        impose_job_to_storage(job)
        job.status = PrintJob.Status.IMPOSED
        job.save(update_fields=["imposed_file", "status", "updated_at"])
    except Exception as exc:
        logger.exception("Imposition failed for job %s: %s", job_id, exc)
        job.status = PrintJob.Status.ERROR
        job.error_message = str(exc)
        job.save(update_fields=["status", "error_message"])
