import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task(name="apps.jobs.tasks.purge_old_jobs_task")
def purge_old_jobs_task(days: int = 30) -> dict:
    """Daily cleanup of unsaved print jobs older than *days*."""
    from .services import purge_unsaved_jobs

    result = purge_unsaved_jobs(days=days)
    logger.info(
        "Purged %s unsaved print job(s) older than %s days",
        result["deleted"],
        days,
    )
    return result


@shared_task
def process_job_task(job_id: str) -> None:
    """
    Processing pipeline for a print job (steps 2–3 of the full workflow):

    Upload  →  Preflight  →  Impose (Using Template Settings)  →  Send to Printer

    This task handles:
    1. Run preflight (when not already run) and extract PDF metadata
    2. Impose the PDF using the template's settings (streaming I/O)
    3. Generate thumbnail (best-effort, after imposition so preview is not blocked)

    Sending to the printer is a manual operator action from the job detail page.
    """
    from .models import PrintJob
    from .services import (
        extract_pdf_metadata,
        generate_job_thumbnail,
        impose_job_to_storage,
        run_preflight_for_job,
    )

    try:
        job = PrintJob.objects.select_related(
            "imposition_template__cutter_profile__sheet_size",
            "imposition_template__cutter_profile__cut_size",
            "imposition_template__printer_profile__paper_stock",
            "printer_profile",
            "paper_stock",
            "product",
            "cutter_profile",
        ).get(pk=job_id)
    except PrintJob.DoesNotExist:
        return

    job.status = PrintJob.Status.PROCESSING
    job.error_message = ""
    job.save(update_fields=["status", "error_message"])

    # Run preflight inside the task when not already run (e.g. async upload / API).
    if not job.preflight_status and job.has_imposition_source:
        try:
            run_preflight_for_job(job)
        except Exception:
            logger.exception("Preflight failed for job %s", job.pk)

    if not job.page_count or not job.page_width or not job.page_height:
        extract_pdf_metadata(job)
    if job.status == PrintJob.Status.ERROR:
        return

    # ── Imposition (runs before thumbnail so preview is ready immediately) ─
    if job.has_imposition_source:
        try:
            impose_job_to_storage(job)
            job.status = PrintJob.Status.IMPOSED
            job.save(update_fields=["imposed_file", "status", "updated_at"])
        except Exception as exc:
            logger.exception("Imposition failed for job %s", job.pk)
            job.status = PrintJob.Status.ERROR
            job.error_message = f"Imposition failed: {exc}"
            job.save(update_fields=["status", "error_message"])
            return

    # ── Thumbnail (best-effort; never blocks or reverts IMPOSED status) ───
    try:
        generate_job_thumbnail(job)
    except Exception:
        logger.exception("Thumbnail generation failed for job %s", job.pk)

    # Without an imposition source, return to PENDING instead of staying
    # stuck in PROCESSING (which would otherwise poll forever in the UI).
    if not job.has_imposition_source:
        job.status = PrintJob.Status.PENDING
        job.save(update_fields=["status", "updated_at"])


def queue_thumbnail(kind, pk):
    from django.conf import settings
    from django.core.cache import cache

    if getattr(settings, "CELERY_TASK_ALWAYS_EAGER", False):
        return
    key = f"thumbnail:{kind}:{pk}"
    try:
        if cache.add(key, True, timeout=120):
            generate_job_thumbnail_task.apply_async(args=(kind, pk), retry=False)
    except Exception:
        logger.warning("Thumbnail queue unavailable for %s", pk)


@shared_task
def generate_job_thumbnail_task(kind, pk):
    if kind == "jobs":
        from .models import PrintJob as Model
        from .services import generate_job_thumbnail as generate
    else:
        from apps.mailmerge.models import MailMergeJob as Model
        from apps.mailmerge.services import generate_mailmerge_thumbnail as generate
    job = Model.objects.filter(pk=pk).first()
    if job and not (job.thumbnail and job.thumbnail.storage.exists(job.thumbnail.name)):
        generate(job)
