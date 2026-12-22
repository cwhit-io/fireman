import struct
from datetime import UTC, datetime, timedelta
from unittest import mock

import pytest
from django.utils import timezone

from apps.jobs.models import PrintJob
from apps.routing import reconcile
from apps.routing.ipp import (
    IppError,
    PrinterJob,
    build_get_jobs_request,
    parse_get_jobs_response,
)

# ── helpers that build IPP responses the way a printer would ─────────────────


def _attr(tag, name, value):
    return (
        struct.pack(">BH", tag, len(name))
        + name
        + struct.pack(">H", len(value))
        + value
    )


def _int(v):
    return struct.pack(">i", v)


def _job_group(job_id, name, user, state, impressions=None, completed=None, reasons=()):
    out = bytes([0x02])
    out += _attr(0x21, b"job-id", _int(job_id))
    out += _attr(0x42, b"job-name", name.encode())
    out += _attr(0x42, b"job-originating-user-name", user.encode())
    out += _attr(0x23, b"job-state", _int(state))
    first = True
    for r in reasons:
        out += _attr(0x44, b"job-state-reasons" if first else b"", r.encode())
        first = False
    if impressions is not None:
        out += _attr(0x21, b"job-impressions-completed", _int(impressions))
    if completed is not None:
        out += _attr(0x31, b"date-time-at-completed", _dt_bytes(completed))
    return out


def _dt_bytes(d: datetime) -> bytes:
    # RFC 8010 dateTime: year, month, day, hour, minute, second, decisecond,
    # UTC direction, UTC offset hours, UTC offset minutes (11 bytes)
    return struct.pack(
        ">HBBBBBBcBB", d.year, d.month, d.day, d.hour, d.minute, d.second, 0, b"+", 0, 0
    )


def _response(*groups: bytes) -> bytes:
    header = struct.pack(">BBHi", 2, 0, 0x0000, 1)
    op = bytes([0x01]) + _attr(0x47, b"attributes-charset", b"utf-8")
    return header + op + b"".join(groups) + bytes([0x03])


# ── IPP encoding / decoding ──────────────────────────────────────────────────


def test_request_is_get_jobs_for_all_jobs():
    body = build_get_jobs_request("ipp://10.0.0.5/ipp/print", limit=7)
    assert body[:2] == b"\x02\x00"
    assert struct.unpack(">H", body[2:4])[0] == 0x000A  # Get-Jobs
    assert b"which-jobs" in body and b"all" in body
    assert b"job-impressions-completed" in body
    assert body.endswith(b"\x03")


def test_parses_completed_job_with_impressions_and_time():
    done = datetime(2026, 11, 20, 14, 5, 9, tzinfo=UTC)
    data = _response(
        _job_group(42, "preset_flyer", "Ember", 9, impressions=15, completed=done)
    )
    [job] = parse_get_jobs_response(data)
    assert job.job_id == 42
    assert job.name == "preset_flyer"
    assert job.user == "Ember"
    assert job.state == 9
    assert job.state_name == "completed"
    assert job.impressions == 15


def test_parses_multiple_jobs_and_reasons():
    data = _response(
        _job_group(1, "a", "u", 8, reasons=["job-aborted-by-system"]),
        _job_group(2, "b", "u", 5),
    )
    jobs = parse_get_jobs_response(data)
    assert [j.job_id for j in jobs] == [1, 2]
    assert jobs[0].state_name == "aborted"
    assert jobs[0].reasons == ["job-aborted-by-system"]
    assert jobs[1].state_name == "processing"
    assert jobs[1].impressions is None


def test_ipp_error_status_raises():
    data = struct.pack(">BBHi", 2, 0, 0x0407, 1) + bytes([0x03])
    with pytest.raises(IppError):
        parse_get_jobs_response(data)


def test_truncated_response_raises():
    with pytest.raises(IppError):
        parse_get_jobs_response(b"\x02\x00")


# ── reconciliation ───────────────────────────────────────────────────────────


def _sent_job(title, sent_at=None, **kw):
    return PrintJob.objects.create(
        name=kw.pop("name", "flyer.pdf"),
        file="jobs/originals/x.pdf",
        status=PrintJob.Status.SENT,
        sent_at=sent_at or timezone.now(),
        printer_job_name=title,
        **kw,
    )


def _printer(jobs):
    return mock.patch.object(reconcile, "get_printer_jobs", return_value=jobs)


@pytest.mark.django_db
def test_completed_printer_job_marks_printed_with_impressions():
    job = _sent_job("preset_flyer")
    pj = PrinterJob(
        job_id=7,
        name="preset_flyer",
        state=9,
        impressions=15,
        created_at=job.sent_at + timedelta(seconds=5),
        completed_at=job.sent_at + timedelta(minutes=1),
    )
    with _printer([pj]):
        summary = reconcile.reconcile_sent_jobs()
    job.refresh_from_db()
    assert summary["printed"] == 1
    assert job.status == PrintJob.Status.PRINTED
    assert job.printer_job_id == 7
    assert job.impressions == 15
    assert job.printed_at is not None
    assert job.printer_status[0] == "success"


@pytest.mark.django_db
def test_aborted_printer_job_marks_error_with_reason():
    job = _sent_job("preset_flyer")
    pj = PrinterJob(
        job_id=8,
        name="preset_flyer",
        state=8,
        reasons=["media-empty"],
        created_at=job.sent_at,
    )
    with _printer([pj]):
        summary = reconcile.reconcile_sent_jobs()
    job.refresh_from_db()
    assert summary["failed"] == 1
    assert job.status == PrintJob.Status.ERROR
    assert "aborted" in job.error_message
    assert "media-empty" in job.error_message
    assert job.printer_status == ("error", job.error_message)


@pytest.mark.django_db
def test_canceled_printer_job_marks_error():
    job = _sent_job("preset_flyer")
    pj = PrinterJob(job_id=9, name="preset_flyer", state=7, created_at=job.sent_at)
    with _printer([pj]):
        reconcile.reconcile_sent_jobs()
    job.refresh_from_db()
    assert job.status == PrintJob.Status.ERROR
    assert "canceled" in job.error_message


@pytest.mark.django_db
def test_processing_job_stays_sent_and_records_printer_id():
    job = _sent_job("preset_flyer")
    pj = PrinterJob(job_id=10, name="preset_flyer", state=5, created_at=job.sent_at)
    with _printer([pj]):
        reconcile.reconcile_sent_jobs()
    job.refresh_from_db()
    assert job.status == PrintJob.Status.SENT
    assert job.printer_job_id == 10
    assert job.printer_state == "processing"
    assert job.printer_status == ("info", "Sent to the printer. Printing in progress.")


@pytest.mark.django_db
def test_title_mismatch_is_not_matched():
    job = _sent_job("preset_flyer")
    pj = PrinterJob(job_id=11, name="someone_else", state=9, created_at=job.sent_at)
    with _printer([pj]):
        summary = reconcile.reconcile_sent_jobs()
    job.refresh_from_db()
    assert summary["unmatched"] == 1
    assert job.status == PrintJob.Status.SENT


@pytest.mark.django_db
def test_jobs_before_send_time_are_not_matched():
    job = _sent_job("preset_flyer")
    old = PrinterJob(
        job_id=12,
        name="preset_flyer",
        state=9,
        created_at=job.sent_at - timedelta(hours=1),
    )
    with _printer([old]):
        reconcile.reconcile_sent_jobs()
    job.refresh_from_db()
    assert job.status == PrintJob.Status.SENT


@pytest.mark.django_db
def test_same_title_jobs_each_claim_one_printer_job():
    first = _sent_job("preset_flyer", sent_at=timezone.now() - timedelta(minutes=5))
    second = _sent_job("preset_flyer")
    printer = [
        PrinterJob(job_id=20, name="preset_flyer", state=9, created_at=first.sent_at),
        PrinterJob(job_id=21, name="preset_flyer", state=9, created_at=second.sent_at),
    ]
    with _printer(printer):
        summary = reconcile.reconcile_sent_jobs()
    first.refresh_from_db()
    second.refresh_from_db()
    assert summary["printed"] == 2
    assert first.printer_job_id == 20
    assert second.printer_job_id == 21


@pytest.mark.django_db
def test_printer_unreachable_returns_error_and_changes_nothing():
    job = _sent_job("preset_flyer")
    with mock.patch.object(reconcile, "get_printer_jobs", side_effect=IppError("down")):
        result = reconcile.reconcile_sent_jobs()
    job.refresh_from_db()
    assert result == {"error": "down"}
    assert job.status == PrintJob.Status.SENT


@pytest.mark.django_db
def test_no_sent_jobs_skips_printer_query():
    with mock.patch.object(reconcile, "get_printer_jobs") as get:
        result = reconcile.reconcile_sent_jobs()
    get.assert_not_called()
    assert result["checked"] == 0


@pytest.mark.django_db
def test_unconfirmed_job_after_30_minutes_warns():
    job = _sent_job("preset_flyer", sent_at=timezone.now() - timedelta(minutes=45))
    level, text = job.printer_status
    assert level == "warning"
    assert "has not confirmed" in text


@pytest.mark.django_db
def test_recently_sent_unconfirmed_job_is_waiting():
    job = _sent_job("preset_flyer")
    assert job.printer_status[0] == "info"
    assert "Waiting" in job.printer_status[1]


def test_language_tagged_names_are_decoded():
    # The Fiery sends job-name and user as nameWithLanguage (0x36):
    # language length, language, text length, text.
    value = b"\x00\x05en-us" + struct.pack(">H", 11) + b"my flyer.pdf"
    group = (
        bytes([0x02])
        + _attr(0x21, b"job-id", _int(5))
        + _attr(0x36, b"job-name", value)
        + _attr(0x36, b"job-originating-user-name", b"\x00\x05en-us\x00\x03bob")
        + _attr(0x23, b"job-state", _int(9))
    )
    [job] = parse_get_jobs_response(_response(group))
    assert job.name == "my flyer.pdf"
    assert job.user == "bob"


# ── exact-ID reconciliation against live Fiery v5 job payloads ───────────────


def _live_fiery_job(**overrides):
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
        "media size": "Letter",
        "media type": "Any",
        "EFDuplex": "TopTop",
        "InputSlot": "Tray1",
        "printed tray": "None",
        "num pages": "140",
        "num copies": "4",
    }
    row.update(overrides)
    return row


@pytest.mark.django_db
def test_api_done_printing_marks_job_printed():
    job = _sent_job("13x19 Cover_flyer", fiery_job_id="A00244361.6B297B89.1287")
    from apps.routing import fiery_api

    with mock.patch.object(fiery_api, "get_pooled_fiery_client") as factory:
        factory.return_value.get_job.return_value = _live_fiery_job()
        with _printer([]) as get_printer:
            summary = reconcile.reconcile_sent_jobs()
    job.refresh_from_db()
    assert summary["printed"] == 1
    assert summary["failed"] == 0
    assert job.status == PrintJob.Status.PRINTED
    assert job.printer_state == "done printing"
    assert job.printed_at is not None
    get_printer.assert_not_called()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "live_status,live_state,expected_state",
    [
        ("done spooling", "done spooling", "done spooling"),
        ("done ripping", "processed", "done ripping"),
    ],
)
def test_api_held_jobs_stay_sent(live_status, live_state, expected_state):
    job = _sent_job("13x19 Cover_flyer", fiery_job_id="A00244361.6B297B89.1287")
    from apps.routing import fiery_api

    with mock.patch.object(fiery_api, "get_pooled_fiery_client") as factory:
        factory.return_value.get_job.return_value = _live_fiery_job(
            status=live_status,
            state=live_state,
            **{"pqm queue": "hold"},
        )
        summary = reconcile.reconcile_sent_jobs()
    job.refresh_from_db()
    assert summary["printed"] == 0
    assert summary["failed"] == 0
    assert job.status == PrintJob.Status.SENT
    assert job.printer_state == expected_state


@pytest.mark.django_db
def test_api_freeform_master_closes_job():
    job = _sent_job("13x19 Cover_flyer", fiery_job_id="A00244361.6B297B89.1287")
    from apps.routing import fiery_api

    with mock.patch.object(fiery_api, "get_pooled_fiery_client") as factory:
        factory.return_value.get_job.return_value = _live_fiery_job(
            status="freeform master",
            state="master",
            **{"pqm queue": "freeform master"},
        )
        summary = reconcile.reconcile_sent_jobs()
    job.refresh_from_db()
    assert summary["printed"] == 1
    assert job.status == PrintJob.Status.PRINTED
    assert job.printer_state == "freeform master"


@pytest.mark.django_db
@pytest.mark.parametrize("live_state", ["canceled", "errored"])
def test_api_canceled_or_errored_done_printing_marks_error(live_state):
    job = _sent_job("13x19 Cover_flyer", fiery_job_id="A00244361.6B297B89.1287")
    from apps.routing import fiery_api

    with mock.patch.object(fiery_api, "get_pooled_fiery_client") as factory:
        factory.return_value.get_job.return_value = _live_fiery_job(state=live_state)
        summary = reconcile.reconcile_sent_jobs()
    job.refresh_from_db()
    assert summary["failed"] == 1
    assert job.status == PrintJob.Status.ERROR
    assert job.printer_state == live_state
    assert live_state in job.error_message
    assert job.printed_at is None


@pytest.mark.django_db
def test_api_missing_job_404_counted_explicitly():
    job = _sent_job("13x19 Cover_flyer", fiery_job_id="A00244361.6B297B89.1287")
    from apps.routing import fiery_api

    with mock.patch.object(fiery_api, "get_pooled_fiery_client") as factory:
        factory.return_value.get_job.side_effect = fiery_api.FieryApiError(
            "Fiery API GET /live/api/v5/jobs/... failed (HTTP 404)", status_code=404
        )
        summary = reconcile.reconcile_sent_jobs()
    job.refresh_from_db()
    assert summary["not_found"] == 1
    assert summary["failed"] == 1
    assert summary["unmatched"] == 1
    assert job.status == PrintJob.Status.ERROR
    assert job.printer_state == "not_found"
    assert "not found" in job.error_message.lower()
    assert "404" in job.error_message
    assert job.printed_at is None
    assert job.printer_status[0] == "error"
    assert "not found" in job.printer_status[1].lower()


@pytest.mark.django_db
def test_api_unmatched_id_is_counted_without_closing_job():
    job = _sent_job("13x19 Cover_flyer", fiery_job_id="A00244361.6B297B89.1287")
    from apps.routing import fiery_api

    with mock.patch.object(fiery_api, "get_pooled_fiery_client") as factory:
        factory.return_value.get_job.return_value = _live_fiery_job(
            id="A00244361.6B297B89.9999"
        )
        summary = reconcile.reconcile_sent_jobs()
    job.refresh_from_db()
    assert summary["unmatched"] == 1
    assert summary["not_found"] == 0
    assert summary["printed"] == 0
    assert job.status == PrintJob.Status.SENT


@pytest.mark.django_db
def test_api_missing_job_404_no_longer_reconciled_as_sent():
    job = _sent_job("13x19 Cover_flyer", fiery_job_id="A00244361.6B297B89.1287")
    from apps.routing import fiery_api

    with mock.patch.object(fiery_api, "get_pooled_fiery_client") as factory:
        factory.return_value.get_job.side_effect = fiery_api.FieryApiError(
            "Fiery API GET /live/api/v5/jobs/... failed (HTTP 404)", status_code=404
        )
        reconcile.reconcile_sent_jobs()
        job.refresh_from_db()
        assert job.status == PrintJob.Status.ERROR
        second = reconcile.reconcile_sent_jobs()
    assert second["checked"] == 0
    factory.return_value.get_job.assert_called_once()
