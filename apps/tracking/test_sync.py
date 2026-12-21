from unittest.mock import Mock, patch

import pytest
import requests

from .admin import PrintLogAdmin
from .models import CostRate, PrintLog
from .services import sync_fiery_logs


@pytest.mark.django_db
def test_sync_and_recalculate(django_assert_num_queries):
    entries = [
        {"id": i, "jobCompleteTime": "2026-01-01T12:00:00Z", "colorPages": 2}
        for i in (1, 1, 2)
    ]
    with patch("apps.tracking.services.requests.Session") as factory:
        session = factory.return_value.__enter__.return_value
        session.post.side_effect = [requests.ConnectionError(), Mock(), Mock()]
        session.get.return_value.json.return_value = {"data": {"items": entries}}
        with django_assert_num_queries(3):
            assert sync_fiery_logs() == {"created": 2, "skipped": 1, "errors": 0}
        assert all(
            call.args[0].startswith("https://") for call in session.post.call_args_list
        )
        assert "/v5/jobs" in session.get.call_args.args[0]
        session.delete.assert_called_once()
        factory.return_value.__exit__.assert_called_once()
        assert sync_fiery_logs()["skipped"] == 3
    CostRate.objects.create()
    with django_assert_num_queries(3):
        PrintLogAdmin.recalculate_costs(Mock(), Mock(), PrintLog.objects.all())
    assert PrintLog.objects.filter(calculated_cost="0.10").count() == 2
