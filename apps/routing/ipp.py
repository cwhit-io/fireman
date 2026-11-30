"""
Minimal IPP (RFC 8010/8011) client, just enough to call Get-Jobs on the
Fiery and read back each job's state, title, user, and impression counts.

No credentials are used: the Fiery's IPP endpoint answers anonymous requests.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from urllib.parse import urlsplit

import requests

GET_JOBS = 0x000A

# Delimiter tags
TAG_OPERATION_GROUP = 0x01
TAG_JOB_GROUP = 0x02
TAG_END = 0x03

# Value tags
TAG_INTEGER = 0x21
TAG_BOOLEAN = 0x22
TAG_ENUM = 0x23
TAG_DATETIME = 0x31
TAG_TEXT_WITH_LANGUAGE = 0x35
TAG_NAME_WITH_LANGUAGE = 0x36
TAG_NO_VALUE = 0x13

# IPP job-state enum values (RFC 8011 §5.3.7)
JOB_STATE_NAMES = {
    3: "pending",
    4: "pending-held",
    5: "processing",
    6: "processing-stopped",
    7: "canceled",
    8: "aborted",
    9: "completed",
}

REQUESTED_ATTRIBUTES = [
    "job-id",
    "job-name",
    "job-originating-user-name",
    "job-state",
    "job-state-reasons",
    "job-impressions-completed",
    "job-media-sheets-completed",
    "date-time-at-creation",
    "date-time-at-completed",
]


class IppError(Exception):
    """Raised when the printer cannot be reached or returns an IPP error."""


@dataclass
class PrinterJob:
    job_id: int | None
    name: str = ""
    user: str = ""
    state: int | None = None
    reasons: list[str] = field(default_factory=list)
    impressions: int | None = None
    sheets: int | None = None
    created_at: datetime | None = None
    completed_at: datetime | None = None

    @property
    def state_name(self) -> str:
        return JOB_STATE_NAMES.get(self.state, "unknown")


# ── Encoding ─────────────────────────────────────────────────────────────────


def _attr(tag: int, name: bytes, value: bytes) -> bytes:
    return (
        struct.pack(">BH", tag, len(name))
        + name
        + struct.pack(">H", len(value))
        + value
    )


def build_get_jobs_request(
    printer_uri: str, *, limit: int = 200, request_id: int = 1
) -> bytes:
    """Encode an IPP Get-Jobs request asking for all jobs, newest first."""
    header = struct.pack(">BBHi", 2, 0, GET_JOBS, request_id)
    body = bytearray([TAG_OPERATION_GROUP])
    body += _attr(0x47, b"attributes-charset", b"utf-8")
    body += _attr(0x48, b"attributes-natural-language", b"en")
    body += _attr(0x45, b"printer-uri", printer_uri.encode())
    body += _attr(0x44, b"which-jobs", b"all")
    body += _attr(0x21, b"limit", struct.pack(">i", limit))
    body += _attr(0x44, b"requested-attributes", REQUESTED_ATTRIBUTES[0].encode())
    for keyword in REQUESTED_ATTRIBUTES[1:]:
        body += _attr(0x44, b"", keyword.encode())
    body += bytes([TAG_END])
    return header + bytes(body)


# ── Decoding ─────────────────────────────────────────────────────────────────


def _decode_value(tag: int, raw: bytes):
    if tag == TAG_NO_VALUE:
        return None
    if tag in (TAG_INTEGER, TAG_ENUM):
        return struct.unpack(">i", raw)[0]
    if tag == TAG_BOOLEAN:
        return bool(raw[0])
    if tag == TAG_DATETIME and len(raw) == 11:
        year, month, day, hour, minute, second = struct.unpack(">HBBBBB", raw[:7])
        utc_sign = chr(raw[8])
        utc_hours, utc_minutes = raw[9], raw[10]
        tz = UTC
        if utc_sign in "+-":
            offset = timedelta(hours=utc_hours, minutes=utc_minutes)
            tz = timezone(offset if utc_sign == "+" else -offset)
        return datetime(year, month, day, hour, minute, second, tzinfo=tz)
    if tag in (TAG_TEXT_WITH_LANGUAGE, TAG_NAME_WITH_LANGUAGE) and len(raw) >= 4:
        # Value is: language length (2), language, text length (2), text
        lang_len = struct.unpack(">H", raw[:2])[0]
        text_start = 2 + lang_len + 2
        return raw[text_start:].decode("utf-8", errors="replace")
    return raw.decode("utf-8", errors="replace")


def parse_get_jobs_response(data: bytes) -> list[PrinterJob]:
    """Parse an IPP Get-Jobs response body into PrinterJob objects."""
    if len(data) < 8:
        raise IppError("Printer returned a truncated IPP response.")
    _major, _minor, status, _request_id = struct.unpack(">BBHi", data[:8])
    # Status codes below 0x0100 are "successful"
    if status >= 0x0100:
        raise IppError(f"Printer returned IPP status 0x{status:04x}.")

    jobs: list[PrinterJob] = []
    current: PrinterJob | None = None
    attrs: dict[str, list] = {}
    last_name: str | None = None
    group = None
    pos = 8

    def finish_job():
        if current is None:
            return
        current.job_id = _first(attrs, "job-id")
        current.name = _first(attrs, "job-name") or ""
        current.user = _first(attrs, "job-originating-user-name") or ""
        current.state = _first(attrs, "job-state")
        current.reasons = [r for r in attrs.get("job-state-reasons", []) if r != "none"]
        current.impressions = _first(attrs, "job-impressions-completed")
        current.sheets = _first(attrs, "job-media-sheets-completed")
        current.created_at = _first(attrs, "date-time-at-creation")
        current.completed_at = _first(attrs, "date-time-at-completed")
        jobs.append(current)

    while pos < len(data):
        tag = data[pos]
        pos += 1
        if tag <= 0x05:  # delimiter tag starts a new group
            if tag == TAG_END:
                break
            if group == TAG_JOB_GROUP:
                finish_job()
            group = tag
            attrs = {}
            last_name = None
            current = PrinterJob(job_id=None) if tag == TAG_JOB_GROUP else None
            continue

        name_len = struct.unpack(">H", data[pos : pos + 2])[0]
        pos += 2
        name = data[pos : pos + name_len].decode("utf-8", errors="replace")
        pos += name_len
        value_len = struct.unpack(">H", data[pos : pos + 2])[0]
        pos += 2
        value = _decode_value(tag, data[pos : pos + value_len])
        pos += value_len

        if group != TAG_JOB_GROUP:
            continue
        if name:
            last_name = name
            attrs.setdefault(name, []).append(value)
        elif last_name is not None:
            # Additional value of a 1setOf attribute
            attrs[last_name].append(value)

    if group == TAG_JOB_GROUP:
        finish_job()
    return jobs


def _first(attrs: dict, name: str):
    values = attrs.get(name)
    return values[0] if values else None


# ── Transport ────────────────────────────────────────────────────────────────


def _http_url(printer_uri: str) -> str:
    parts = urlsplit(printer_uri)
    scheme = "https" if parts.scheme == "ipps" else "http"
    port = parts.port or 631
    path = parts.path or "/ipp/print"
    return f"{scheme}://{parts.hostname}:{port}{path}"


def get_printer_jobs(
    printer_uri: str,
    *,
    limit: int = 200,
    timeout: float = 10,
    verify_tls: bool = False,
) -> list[PrinterJob]:
    """Query the printer's job list. Raises IppError on any failure."""
    body = build_get_jobs_request(printer_uri, limit=limit)
    try:
        resp = requests.post(
            _http_url(printer_uri),
            data=body,
            headers={"Content-Type": "application/ipp"},
            timeout=timeout,
            verify=verify_tls,
        )
        resp.raise_for_status()
    except requests.RequestException as exc:
        raise IppError(f"Could not reach printer at {printer_uri}: {exc}") from exc
    return parse_get_jobs_response(resp.content)
