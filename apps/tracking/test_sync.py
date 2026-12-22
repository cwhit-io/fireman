from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import Mock, patch

import pytest

from .admin import PrintLogAdmin
from .models import CostRate, PrintLog
from .services import sync_fiery_logs


def _live_printed_job(**overrides):
    """Representative Fiery v5 job row for a job that finished printing."""
    row = {
        "id": "A00244361.6B297B89.1287",
        "title": "tgp5_v10_yk_leader_guide.pdf",
        "status": "done printing",
        "state": "completed",
        "pqm queue": "printed",
        "username": "aakers",
        "timestamp done printing": "1797882655:051336",
        "creation time": "1797880713",
        "num color pages": "139",
        "num bw pages": "0",
        "total color pages printed": "556",
        "total bw pages printed": "0",
        "total pages printed": "556",
        "media size": "Letter",
        "media type": "Any",
        "EFDuplex": "TopTop",
        "InputSlot": "Tray4",
        "printed tray": "None",
        "num pages": "140",
        "num copies": "4",
    }
    row.update(overrides)
    return row


@pytest.mark.django_db
def test_sync_live_v5_payload_uses_per_copy_counters():
    rate = CostRate.objects.create(
        label="Test",
        color_per_page=Decimal("0.0500"),
        bw_per_page=Decimal("0.0100"),
    )
    entry = _live_printed_job()
    with patch("apps.tracking.services.get_pooled_fiery_client") as factory:
        factory.return_value.list_jobs.return_value = [entry]
        assert sync_fiery_logs() == {"created": 1, "skipped": 0, "errors": 0}
        factory.return_value.list_jobs.assert_called_once_with(
            params={"status": "done printing"}
        )
        assert sync_fiery_logs() == {"created": 0, "skipped": 1, "errors": 0}

    log = PrintLog.objects.get(fiery_job_id=entry["id"])
    assert log.username == "aakers"
    assert log.job_name == "tgp5_v10_yk_leader_guide.pdf"
    assert log.printed_at == datetime(2026, 12, 21, 19, 50, 55, 51336, tzinfo=UTC)
    # num color pages is per copy; total color pages printed already includes copies.
    assert log.color_pages == 139
    assert log.bw_pages == 0
    assert log.copies == 4
    assert log.total_impressions == 556
    assert log.color_mode == PrintLog.ColorMode.COLOR
    assert log.media_size == "Letter"
    assert log.media_type == "Any"
    assert log.input_slot == "Tray4"
    assert log.printed_tray == "None"
    assert log.duplex is True
    assert log.cost_rate_id == rate.pk
    assert log.calculated_cost == Decimal("27.8000")
    assert log.raw_data == entry


@pytest.mark.django_db
def test_sync_live_bw_payload_falls_back_to_creation_time_and_lowercase_slot():
    entry = _live_printed_job(
        id="A00244361.69E50526.87",
        title="flyer.pdf",
        username="cwhit",
        **{
            "timestamp done printing": "",
            "creation time": "1776616742",
            "num color pages": "0",
            "num bw pages": "2",
            "total color pages printed": "0",
            "total bw pages printed": "0",
            "EFDuplex": "False",
            "InputSlot": None,
            "input slot": "AutoSelect",
            "printed tray": "None",
            "media size": "TabloidExtra",
            "media type": "Plain",
            "num copies": "1",
        },
    )
    with patch("apps.tracking.services.get_pooled_fiery_client") as factory:
        factory.return_value.list_jobs.return_value = [entry]
        assert sync_fiery_logs()["created"] == 1

    log = PrintLog.objects.get(fiery_job_id=entry["id"])
    assert log.printed_at == datetime.fromtimestamp(1776616742, tz=UTC)
    assert log.color_pages == 0
    assert log.bw_pages == 2
    assert log.copies == 1
    assert log.color_mode == PrintLog.ColorMode.BW
    assert log.duplex is False
    assert log.input_slot == "AutoSelect"
    assert log.printed_tray == "None"
    assert log.media_size == "TabloidExtra"
    assert log.media_type == "Plain"


@pytest.mark.django_db
def test_sync_mixed_color_and_bw_pages():
    entry = _live_printed_job(
        id="A00244361.6B297B89.1290",
        **{
            "num color pages": "46",
            "num bw pages": "2",
            "total color pages printed": "46",
            "total bw pages printed": "0",
            "num copies": "1",
        },
    )
    with patch("apps.tracking.services.get_pooled_fiery_client") as factory:
        factory.return_value.list_jobs.return_value = [entry]
        sync_fiery_logs()
    log = PrintLog.objects.get(fiery_job_id=entry["id"])
    assert log.color_pages == 46
    assert log.bw_pages == 2
    assert log.color_mode == PrintLog.ColorMode.MIXED


@pytest.mark.django_db
def test_sync_falls_back_to_total_counters_when_per_copy_fields_missing():
    entry = _live_printed_job(
        id="A00244361.6B297B89.1291",
        **{
            "num color pages": None,
            "num bw pages": None,
            "total color pages printed": "556",
            "total bw pages printed": "0",
            "num copies": "4",
        },
    )
    with patch("apps.tracking.services.get_pooled_fiery_client") as factory:
        factory.return_value.list_jobs.return_value = [entry]
        sync_fiery_logs()
    log = PrintLog.objects.get(fiery_job_id=entry["id"])
    assert log.color_pages == 139
    assert log.copies == 4
    assert log.total_impressions == 556


@pytest.mark.django_db
def test_sync_limit_keeps_newest_entries():
    newer = _live_printed_job(
        id="A00244361.6B297B89.2000",
        **{"timestamp done printing": "1797882999:000000"},
    )
    older = _live_printed_job(
        id="A00244361.6B297B89.1999",
        **{"timestamp done printing": "1797882000:000000"},
    )
    with patch("apps.tracking.services.get_pooled_fiery_client") as factory:
        factory.return_value.list_jobs.return_value = [older, newer]
        assert sync_fiery_logs(limit=1)["created"] == 1
    assert PrintLog.objects.filter(fiery_job_id=newer["id"]).exists()
    assert not PrintLog.objects.filter(fiery_job_id=older["id"]).exists()


@pytest.mark.django_db
def test_recalculate_costs_uses_per_copy_counters():
    with patch("apps.tracking.services.get_pooled_fiery_client") as factory:
        factory.return_value.list_jobs.return_value = [_live_printed_job()]
        sync_fiery_logs()
    CostRate.objects.create()
    PrintLogAdmin.recalculate_costs(Mock(), Mock(), PrintLog.objects.all())
    assert PrintLog.objects.filter(calculated_cost=Decimal("27.8000")).count() == 1


def test_sync_task_is_in_celery_beat_schedule():
    from django.conf import settings

    tasks = {entry["task"] for entry in settings.CELERY_BEAT_SCHEDULE.values()}
    assert "apps.tracking.tasks.sync_fiery_logs_task" in tasks
