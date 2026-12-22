import pytest

from apps.estimates.models import PaperStock
from apps.jobs.models import PrintJob
from apps.tracking.services import _build_print_log

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("legacy_active_stocks")]


def _entry(**overrides):
    entry = {
        "id": "A00244361.6B297B89.2001",
        "title": "linked.pdf",
        "status": "done printing",
        "state": "completed",
        "pqm queue": "printed",
        "username": "operator",
        "timestamp done printing": "1797882655:051336",
        "num color pages": "2",
        "num bw pages": "0",
        "num copies": "1",
        "media size": "Tabloid",
        "media type": "Plain",
        "EFDuplex": "TopTop",
    }
    entry.update(overrides)
    return entry


def test_print_log_links_paper_stock_from_job_spec_snapshot():
    stock = PaperStock.objects.get(key="13x19-60-omnilux")
    PrintJob.objects.create(
        name="snapshot",
        fiery_job_id="A00244361.6B297B89.2001",
        paper_stock=stock,
        job_spec={
            "geometry": {"sheet_width": 936.0, "sheet_height": 1368.0},
            "media": {"paper_stock_id": stock.pk, "paper_stock_key": stock.key},
            "print": {},
        },
    )
    log, reason = _build_print_log(
        _entry(**{"media size": "Letter", "media type": "Any"}), None
    )
    assert reason == ""
    assert log.paper_stock_id == stock.pk


def test_print_log_links_unique_media_match_and_leaves_ambiguous_unlinked():
    unique, _ = _build_print_log(
        _entry(
            id="A00244361.6B297B89.2002",
            **{"media size": "Tabloid", "media type": "Plain"},
        ),
        None,
    )
    assert unique.paper_stock.key == "11x17-60-omnilux"

    ambiguous, _ = _build_print_log(
        _entry(
            id="A00244361.6B297B89.2003",
            **{"media size": "13x19", "media type": "Plain"},
        ),
        None,
    )
    assert ambiguous.paper_stock_id is None
