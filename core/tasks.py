import logging

from celery import shared_task
from django.core.management import call_command

logger = logging.getLogger(__name__)


@shared_task
def example_task(name: str) -> str:
    """Example Celery task."""
    return f"Hello, {name}!"


@shared_task(name="core.tasks.cleanup_qr_logos_task")
def cleanup_qr_logos_task(max_age_hours: float = 24.0) -> None:
    """Delete temporary QR logo uploads older than *max_age_hours*."""
    call_command("cleanup_qr_logos", max_age_hours=max_age_hours)
