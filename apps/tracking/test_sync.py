from unittest.mock import Mock, patch

import pytest

from .admin import PrintLogAdmin
from .models import CostRate, PrintLog
from .services import sync_fiery_logs


@pytest.mark.django_db
def test_sync_and_recalculate(django_assert_num_queries):
    entries = [
        {"id": i, "jobCompleteTime": "2026-01-01T12:00:00Z", "colorPages": 2}
        for i in (1, 1, 2)
    ]
    with patch("apps.tracking.services.get_pooled_fiery_client") as factory:
        factory.return_value.list_jobs.return_value = entries
        with django_assert_num_queries(3):
            assert sync_fiery_logs() == {"created": 2, "skipped": 1, "errors": 0}
        factory.return_value.list_jobs.assert_called_once_with(
            params={"jobstatus": "printed", "limit": 500}
        )
        assert sync_fiery_logs()["skipped"] == 3
    CostRate.objects.create()
    with django_assert_num_queries(3):
        PrintLogAdmin.recalculate_costs(Mock(), Mock(), PrintLog.objects.all())
    assert PrintLog.objects.filter(calculated_cost="0.10").count() == 2
