import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task
def impose_job_task(job_id: str, template_id: int | None = None) -> None:
    """Run imposition for a job, optionally overriding the template."""
    from apps.impose.models import ImpositionTemplate
    from apps.jobs.models import PrintJob
    from apps.jobs.services import impose_job_to_storage

    try:
        job = PrintJob.objects.select_related(
            "imposition_template",
            "imposition_template__cutter_program",
            "cutter_program",
        ).get(pk=job_id)
    except PrintJob.DoesNotExist:
        return

    tmpl = job.imposition_template
    if template_id:
        try:
            tmpl = ImpositionTemplate.objects.select_related("cutter_program").get(
                pk=template_id
            )
        except ImpositionTemplate.DoesNotExist:
            pass

    if not tmpl:
        logger.warning("No imposition template for job %s", job_id)
        return

    job.status = PrintJob.Status.PROCESSING
    job.save(update_fields=["status", "updated_at"])

    try:
        impose_job_to_storage(job, tmpl=tmpl)
        job.status = PrintJob.Status.IMPOSED
        job.save(update_fields=["imposed_file", "status", "updated_at"])
    except Exception as exc:
        logger.exception("Imposition failed for job %s: %s", job_id, exc)
        job.status = PrintJob.Status.ERROR
        job.error_message = str(exc)
        job.save(update_fields=["status", "error_message"])
