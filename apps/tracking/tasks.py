from celery import shared_task

from .services import sync_fiery_logs


@shared_task
def sync_fiery_logs_task():
    return sync_fiery_logs()
