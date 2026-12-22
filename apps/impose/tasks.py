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
            "imposition_template__cutter_profile__sheet_size",
            "imposition_template__cutter_profile__cut_size",
            "imposition_template__printer_profile__paper_stock",
            "printer_profile",
            "paper_stock",
        ).get(pk=job_id)
    except PrintJob.DoesNotExist:
        return

    tmpl = job.imposition_template
    if template_id:
        try:
            override = ImpositionTemplate.objects.select_related(
                "cutter_profile__sheet_size",
                "cutter_profile__cut_size",
                "printer_profile__paper_stock",
            ).get(pk=template_id)
        except ImpositionTemplate.DoesNotExist:
            override = None
        if override is not None:
            tmpl = override
            if job.imposition_template_id != tmpl.pk:
                job.imposition_template = tmpl
                job.printer_profile = tmpl.printer_profile
                job.save(update_fields=["imposition_template", "printer_profile"])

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
