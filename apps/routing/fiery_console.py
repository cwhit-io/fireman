"""Experimental Fiery console — a Command WorkStation replacement.

Staff-only page at ``/presets/fiery-console/`` that lists all jobs on the
Fiery, shows printer/tray status, and provides actions to print, reprint,
print-and-hold, hold, process-and-hold, cancel, delete, and edit job
attributes (media, copies, duplex).

This is an experimental page. It talks directly to the Fiery REST API
bypassing Ember's normal hold-only submit pipeline.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.cache import cache
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from .fiery_api import (
    FieryApiError,
    FieryValidationError,
    get_pooled_fiery_client,
    validate_job_id,
)
from .fiery_readback import (
    _dims_close,
    _normalize_media_type,
    _normalize_print_size,
    fiery_api_configured,
    get_fiery_trays_cached,
)
from .toner import get_sidebar_toners

logger = logging.getLogger(__name__)

# Fields to request from the Fiery jobs listing for the console display.
CONSOLE_JOB_FIELDS = (
    "id",
    "title",
    "status",
    "state",
    "pqm queue",
    "queue",
    "creation time",
    "num copies",
    "NumCopies",
    "copies",
    "num pages",
    "media size",
    "mediaSize",
    "media type",
    "mediaType",
    "PageSize",
    "EFMediaType",
    "EFMediaWeight",
    "pcmid",
    "EFPCMID",
    "EFDuplex",
    "duplex printed",
    "EFColorMode",
    "user name",
    "source file name",
    "is printing?",
    "is ripping?",
    "is waiting to print?",
    "is waiting to rip?",
)

# Queue/action targets exposed as action buttons.
# Maps to Fiery action endpoints: PUT /live/api/v5/jobs/{id}/{action}
QUEUE_ACTIONS = {
    "print": {"label": "Print", "queue": "print", "class": "btn-success"},
    "reprint": {"label": "Reprint", "queue": "print", "class": "btn-warning"},
    # Backward-compatible alias for any cached client posting action=restart.
    "restart": {"label": "Reprint", "queue": "print", "class": "btn-warning"},
    "print_and_hold": {
        "label": "Print & Hold",
        "queue": "print_and_hold",
        "class": "btn-secondary",
    },
    "proof": {
        "label": "Print & Hold",
        "queue": "print_and_hold",
        "class": "btn-secondary",
    },
    "hold": {"label": "Hold", "queue": "hold", "class": "btn-warning"},
    "rip": {"label": "Process & Hold", "queue": "rip", "class": "btn-info"},
    "cancel": {"label": "Cancel", "queue": "cancel", "class": "btn-error"},
}

CONSOLE_JOBS_CACHE_KEY = "fiery:console:jobs"
CONSOLE_JOBS_CACHE_TTL = 8  # seconds — shared across HTMX polls
CONSOLE_JOBS_ERROR_TTL = 5  # seconds — avoid hammering Agali during blips

CONSOLE_DEVICES_CACHE_KEY = "fiery:console:devices"
CONSOLE_DEVICES_CACHE_TTL = 5  # seconds — shared across status polls
CONSOLE_DEVICES_ERROR_TTL = 5

_ACTIVE_STATES = frozenset({"printing", "waiting", "ripping"})
_QUEUED_STATES = frozenset({"printing", "waiting", "ripping", "processed", "spooled"})

_STATE_LABELS = {
    "printing": "Printing",
    "waiting": "Waiting",
    "ripping": "Ripping",
    "printed": "Printed",
    "processed": "Processed",
    "spooled": "Spooled",
    "canceled": "Canceled",
    "errored": "Error",
    "master": "Master",
}

_CUSTOM_DIM_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)\s*(mm|in|pt)?",
    re.IGNORECASE,
)


def _invalidate_console_caches() -> None:
    """Clear short-lived console caches so post-action views show fresh state."""
    for key in (CONSOLE_JOBS_CACHE_KEY, CONSOLE_DEVICES_CACHE_KEY):
        try:
            cache.delete(key)
        except Exception:
            pass


def _fetch_console_jobs() -> tuple[list[dict[str, Any]], bool]:
    """Fetch all jobs from the Fiery for the console. Returns (rows, available)."""
    if not fiery_api_configured():
        return [], False

    try:
        cached = cache.get(CONSOLE_JOBS_CACHE_KEY)
        if isinstance(cached, dict) and "rows" in cached:
            return cached["rows"], bool(cached.get("available", False))
    except Exception:
        pass

    try:
        client = get_pooled_fiery_client()
        rows = client.list_jobs(params={"key[]": list(CONSOLE_JOB_FIELDS)})
        valid_rows: list[dict[str, Any]] = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            raw_id = str(r.get("id") or "").strip()
            if not raw_id or "/" in raw_id:
                continue
            valid_rows.append(r)
        result = (valid_rows, True)
        ttl = CONSOLE_JOBS_CACHE_TTL
    except Exception as exc:
        logger.debug("Fiery console job list unavailable: %s", type(exc).__name__)
        result = ([], False)
        ttl = CONSOLE_JOBS_ERROR_TTL

    try:
        cache.set(
            CONSOLE_JOBS_CACHE_KEY,
            {"rows": result[0], "available": result[1]},
            ttl,
        )
    except Exception:
        pass

    return result


def _fetch_devices_cached() -> tuple[list[dict[str, Any]], bool]:
    """Fetch ``/live/api/v5/devices`` with short caching to avoid overloading Agali."""
    if not fiery_api_configured():
        return [], False

    try:
        cached = cache.get(CONSOLE_DEVICES_CACHE_KEY)
        if isinstance(cached, dict) and "items" in cached:
            return cached["items"], bool(cached.get("ok", False))
    except Exception:
        pass

    try:
        client = get_pooled_fiery_client()
        devices = client._request("GET", "/live/api/v5/devices", timeout=5.0)
        items = (
            devices.get("data", {}).get("items", [])
            if isinstance(devices, dict)
            else []
        )
        clean_items = [d for d in items if isinstance(d, dict)]
        payload = {"items": clean_items, "ok": True}
        ttl = CONSOLE_DEVICES_CACHE_TTL
    except Exception as exc:
        logger.debug("Fiery devices check unavailable: %s", type(exc).__name__)
        payload = {"items": [], "ok": False}
        ttl = CONSOLE_DEVICES_ERROR_TTL

    try:
        cache.set(CONSOLE_DEVICES_CACHE_KEY, payload, ttl)
    except Exception:
        pass

    return payload["items"], bool(payload["ok"])


def _format_duplex(raw_ef_duplex: Any, raw_duplex_printed: Any) -> tuple[str, str]:
    """Return ``(display_label, form_key)`` for a Fiery job's duplex values."""
    val = str(raw_ef_duplex or "").strip()
    low = val.lower()
    if low == "toptop":
        return "2-sided (long)", "duplex_long"
    if low == "topbottom":
        return "2-sided (short)", "duplex_short"
    if low in ("false", "no", "off", "simplex", "one-sided"):
        return "1-sided", "simplex"

    printed = str(raw_duplex_printed or "").strip().lower()
    if printed in ("yes", "true", "toptop", "topbottom"):
        return "2-sided", "duplex_long"
    if printed in ("no", "false"):
        return "1-sided", "simplex"
    return val, ""


def _classify_job_state(row: dict[str, Any]) -> str:
    """Map raw Fiery job status/state/queue fields to a console state key."""
    raw_status = str(row.get("status") or "").strip().lower()
    raw_state = str(row.get("state") or "").strip().lower()
    queue = str(row.get("pqm queue") or row.get("queue") or "").strip().lower()

    is_printing = str(row.get("is printing?") or "").strip().lower() == "yes"
    is_waiting_print = (
        str(row.get("is waiting to print?") or "").strip().lower() == "yes"
    )
    is_ripping = str(row.get("is ripping?") or "").strip().lower() == "yes"
    is_waiting_rip = (
        str(row.get("is waiting to rip?") or "").strip().lower() == "yes"
    )

    # 1. Active states take top priority (must not be confused with "done printing").
    if is_printing or (raw_status == "printing"):
        return "printing"
    if is_waiting_print or "waiting to print" in raw_status or raw_status == "waiting":
        return "waiting"
    if (
        is_ripping
        or is_waiting_rip
        or raw_status in ("ripping", "waiting to rip")
        or ("spooling" in raw_status and "done" not in raw_status)
    ):
        return "ripping"

    # 2. FreeForm masters are templates, not printable jobs.
    if (
        queue == "freeform master"
        or raw_state == "master"
        or raw_status == "freeform master"
    ):
        return "master"

    # 3. Terminal non-success states.
    if raw_state in ("errored", "error") or "error" in raw_status:
        return "errored"
    if raw_state == "canceled" or raw_status == "canceled":
        return "canceled"

    # 4. Completed / processed / spooled.
    if (
        raw_status in ("done printing", "printed", "completed")
        or raw_state in ("completed", "printed")
        or queue == "printed"
    ):
        return "printed"
    if raw_status == "done ripping" or raw_state == "processed":
        return "processed"
    return "spooled"


def _normalize_job_row(row: dict[str, Any]) -> dict[str, Any]:
    """Extract display-friendly fields from a raw Fiery job row."""

    def first(*keys: str) -> Any:
        for k in keys:
            v = row.get(k)
            if v not in (None, ""):
                return v
        return None

    raw_status = str(first("status", "state") or "").strip().lower()
    simplified = _classify_job_state(row)

    # Parse creation time — Fiery may return Unix timestamp or ISO string.
    created_raw = first("creation time")
    created_display = ""
    created_sort = ""
    if created_raw:
        try:
            ts = int(str(created_raw).strip())
            dt = datetime.fromtimestamp(ts, tz=ZoneInfo("America/New_York"))
            created_display = dt.strftime("%b %d, %Y %I:%M %p %Z")
            created_sort = f"{ts:020d}"
        except (ValueError, TypeError):
            created_display = str(created_raw)
            created_sort = str(created_raw)

    duplex_display, duplex_key = _format_duplex(
        row.get("EFDuplex"), row.get("duplex printed")
    )

    return {
        "id": str(first("id") or ""),
        "title": str(first("title") or "(untitled)"),
        "simplified_state": simplified,
        "state_label": _STATE_LABELS.get(simplified, simplified.title()),
        "is_active": simplified in _ACTIVE_STATES,
        "raw_status": raw_status,
        "copies": first("num copies", "NumCopies", "copies"),
        "pages": first("num pages"),
        "media_size": str(first("media size", "mediaSize", "PageSize") or ""),
        "media_type": str(first("media type", "mediaType", "EFMediaType") or ""),
        "pcmid": str(first("pcmid", "EFPCMID") or ""),
        "duplex": duplex_display,
        "duplex_key": duplex_key,
        "color_mode": str(first("EFColorMode") or ""),
        "user": str(first("user name") or ""),
        "created": created_display,
        "created_sort": created_sort,
    }


def _trays_by_number(trays: list) -> dict[int, Any]:
    """Map trays to their tray number (1-5) for SVG overlay positioning."""
    result: dict[int, Any] = {}
    for tray in trays:
        match = re.search(r"(\d+)", tray.name or "")
        if match:
            num = int(match.group(1))
            if 1 <= num <= 5:
                result[num] = tray
    return result


def _parse_custom_dims_pt(media_size: str) -> tuple[float, float] | None:
    """Parse ``Custom PageSize (288.925x219.075 mm)`` into ``(w_pt, h_pt)``."""
    match = _CUSTOM_DIM_RE.search(media_size or "")
    if not match:
        return None
    try:
        w = float(match.group(1))
        h = float(match.group(2))
    except (TypeError, ValueError):
        return None
    if w <= 0 or h <= 0:
        return None
    unit = (match.group(3) or "in").lower()
    if unit == "mm":
        return (w * 72.0 / 25.4, h * 72.0 / 25.4)
    if unit == "pt":
        return (w, h)
    return (w * 72.0, h * 72.0)


def _check_job_paper(job_row: dict[str, Any], trays: list) -> str:
    """Check if a job's requested paper is loaded in a tray.

    Returns ``"T1"``-``"T5"`` when found in a tray, ``"missing"``, or ``"unknown"``.

    Matching strategy (first match wins):
    1. ``pcmid``/``EFPCMID`` exact match against tray ``pcmid``
    2. ``PageSize``/``media size`` (or parsed custom dimensions) + optional
       media type & weight match against loaded trays
    3. Media type only match (when size is Custom/unknown without dimensions)
    """

    def first(*keys: str) -> str:
        for k in keys:
            v = job_row.get(k)
            if v not in (None, ""):
                return str(v).strip()
        return ""

    pcmid = first("pcmid", "EFPCMID")
    media_size = first("media size", "mediaSize", "PageSize")
    media_type = first("media type", "mediaType", "EFMediaType")
    media_weight = first("EFMediaWeight")

    loaded_trays = [t for t in trays if not t.is_empty]
    if not loaded_trays:
        return "unknown"

    def _tray_number(tray) -> str:
        match = re.search(r"(\d+)", tray.name or "")
        return f"T{match.group(1)}" if match else "T?"

    wildcard = ("", "any", "none", "def", "default", "auto", "custom")

    # Strategy 1: pcmid exact match (authoritative)
    if pcmid:
        for tray in loaded_trays:
            if tray.pcmid and tray.pcmid == pcmid:
                return _tray_number(tray)

    req_size = _normalize_print_size(media_size)
    req_type = _normalize_media_type(media_type)
    req_weight = media_weight.lower()
    custom_dims = (
        _parse_custom_dims_pt(media_size)
        if ("custom" in media_size.lower() or "mm" in media_size.lower())
        else None
    )

    def _type_and_weight_ok(tray) -> bool:
        if req_type and req_type not in wildcard:
            tray_type = _normalize_media_type(tray.media_type)
            if not tray_type or tray_type in wildcard or req_type != tray_type:
                return False
        if req_weight and req_weight not in wildcard:
            tray_weight = (tray.media_weight or "").strip().lower()
            if tray_weight and tray_weight not in wildcard and req_weight != tray_weight:
                return False
        return True

    # Strategy 2a: parsed custom dimensions against tray.dimensions
    if custom_dims is not None:
        for tray in loaded_trays:
            if tray.dimensions is not None and _dims_close(custom_dims, tray.dimensions):
                if _type_and_weight_ok(tray):
                    return _tray_number(tray)

    # Strategy 2b: named PageSize + type/weight match
    if req_size and req_size not in wildcard:
        for tray in loaded_trays:
            tray_size = _normalize_print_size(tray.page_size)
            if not tray_size or tray_size in wildcard or req_size != tray_size:
                continue
            if _type_and_weight_ok(tray):
                return _tray_number(tray)

    # Strategy 3: media type only match (when size is Custom/unavailable with no dims)
    if (
        custom_dims is None
        and req_type
        and req_type not in wildcard
        and (not req_size or req_size in wildcard)
    ):
        for tray in loaded_trays:
            if _type_and_weight_ok(tray):
                return _tray_number(tray)

    if (
        pcmid
        or custom_dims is not None
        or (req_size and req_size not in wildcard)
        or (req_type and req_type not in wildcard)
    ):
        return "missing"
    return "unknown"


def _fetch_printer_status(
    jobs: list[dict[str, Any]],
    trays: list,
    *,
    fiery_available: bool = True,
) -> dict[str, Any]:
    """Build the top status strip data: printer state, queue size, warnings."""
    jobs_by_id = {j["id"]: j for j in jobs if j.get("id")}

    # Check cached devices endpoint for actual print engine state.
    printer_state = "Idle"
    device_jobs: list[Any] = []
    device_status_msg = ""
    devices_items, devices_ok = _fetch_devices_cached()
    for d in devices_items:
        device_jobs = d.get("jobs") or []
        dev_status = d.get("status") or {}
        lcd = str(dev_status.get("lcd status") or "").upper()
        device_status_msg = str(dev_status.get("status message") or "")
        if device_jobs:
            printer_state = "Printing"
        elif lcd and lcd != "STR_IDLE":
            printer_state = "Busy"

    # Find the currently active job (prefer device_jobs, then active job rows).
    active_job = None
    for dj in device_jobs:
        dj_id = dj.get("id") if isinstance(dj, dict) else str(dj or "")
        if dj_id and dj_id in jobs_by_id:
            j = jobs_by_id[dj_id]
            active_job = {
                "id": j["id"],
                "title": j["title"],
                "status": j["raw_status"],
                "paper_status": j.get("paper_status", "unknown"),
            }
            break
    if active_job is None:
        for j in jobs:
            if j.get("is_active") and j.get("id"):
                active_job = {
                    "id": j["id"],
                    "title": j.get("title", ""),
                    "status": j.get("raw_status", ""),
                    "paper_status": j.get("paper_status", "unknown"),
                }
                break

    # Fall back to active job status if devices didn't report activity.
    if printer_state == "Idle" and active_job is not None:
        raw = active_job["status"]
        paper = active_job["paper_status"]
        if "waiting to print" in raw or raw == "waiting":
            printer_state = "Paper needed" if paper == "missing" else "Waiting"
        elif "printing" in raw and "done" not in raw:
            printer_state = "Printing"
        elif "ripping" in raw and "done" not in raw:
            printer_state = "Processing"
        elif "spooling" in raw and "done" not in raw:
            printer_state = "Receiving"

    # Queue size: jobs actually queued/held/active (exclude printed/canceled/errored/masters).
    queue_size = sum(
        1 for j in jobs if j.get("simplified_state") in _QUEUED_STATES
    )

    # Toner warnings
    toners = get_sidebar_toners()
    low_toners = [t for t in toners if t.get("level") is not None and t["level"] < 15]

    # Paper warnings: empty trays + actively queued jobs missing paper
    empty_trays = [t for t in trays if t.is_empty]
    paper_blocked = sum(
        1
        for j in jobs
        if j.get("is_active") and j.get("paper_status") == "missing"
    )

    return {
        "printer_state": printer_state,
        "queue_size": queue_size,
        "fiery_running": fiery_available or devices_ok,
        "toners": toners,
        "low_toners": low_toners,
        "empty_trays": empty_trays,
        "paper_blocked": paper_blocked,
        "device_status_msg": device_status_msg,
        "active_job": active_job,
        "has_warnings": bool(low_toners or empty_trays or paper_blocked),
    }


def _build_status_context() -> dict[str, Any]:
    """Lightweight context for the status strip HTMX poll (no sorting/pagination)."""
    trays, trays_available = get_fiery_trays_cached()
    rows, available = _fetch_console_jobs()
    jobs = [_normalize_job_row(r) for r in rows]
    for job, row in zip(jobs, rows, strict=False):
        if job["is_active"]:
            job["paper_status"] = (
                _check_job_paper(row, trays) if trays_available else "unknown"
            )
        else:
            job["paper_status"] = "unknown"

    printer_status = _fetch_printer_status(
        jobs, trays, fiery_available=available
    )
    return {
        "fiery_available": available,
        "fiery_configured": fiery_api_configured(),
        "printer_status": printer_status,
    }


def _build_console_context(request) -> dict[str, Any]:
    """Build the full template context for the console page and jobs fragment."""
    trays, trays_available = get_fiery_trays_cached()

    rows, available = _fetch_console_jobs()
    jobs = [_normalize_job_row(r) for r in rows]

    # Check paper availability for each job
    for job, row in zip(jobs, rows, strict=False):
        job["paper_status"] = (
            _check_job_paper(row, trays) if trays_available else "unknown"
        )

    # Build status strip data BEFORE search filtering so status reflects the whole Fiery.
    printer_status = _fetch_printer_status(
        jobs, trays, fiery_available=available
    )

    # Search filter
    query = request.GET.get("q", "").strip().lower()
    if query:
        jobs = [
            j
            for j in jobs
            if query in j["title"].lower()
            or query in j["user"].lower()
            or query in j["id"].lower()
        ]

    # Sort by creation time, newest first
    jobs.sort(key=lambda j: j["created_sort"], reverse=True)

    # Paginate
    paginator = Paginator(jobs, 25)
    page_obj = paginator.get_page(request.GET.get("page", 1))

    return {
        "jobs": page_obj.object_list,
        "page_obj": page_obj,
        "is_paginated": paginator.num_pages > 1,
        "search_query": request.GET.get("q", ""),
        "fiery_available": available,
        "fiery_configured": fiery_api_configured(),
        "trays": trays,
        "trays_by_number": _trays_by_number(trays),
        "trays_available": trays_available,
        "queue_actions": QUEUE_ACTIONS,
        "printer_status": printer_status,
    }


def _console_redirect(request):
    """Redirect back to the console, preserving page/search query when safe."""
    next_url = (
        request.POST.get("next") or request.headers.get("Referer") or ""
    ).strip()
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(next_url)
    return redirect("routing:fiery_console")


@staff_member_required
def fiery_console(request):
    """Render the experimental Fiery console HTML page (staff only)."""
    return render(
        request, "routing/fiery_console.html", _build_console_context(request)
    )


@staff_member_required
def fiery_console_status(request):
    """HTMX fragment: status strip only (polled every few seconds)."""
    return render(
        request, "routing/_status_strip.html", _build_status_context()
    )


@staff_member_required
def fiery_console_jobs(request):
    """HTMX fragment: jobs table + pagination only (polled less frequently)."""
    return render(
        request, "routing/_jobs_table.html", _build_console_context(request)
    )


@staff_member_required
@require_POST
def fiery_job_action(request, job_id: str):
    """Perform a queue/action on a Fiery job (print, reprint, hold, etc.)."""
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    action = request.POST.get("action", "").strip().lower()

    def _respond(ok: bool, message: str = ""):
        if is_ajax:
            return JsonResponse(
                {
                    "ok": ok,
                    "message": message if ok else "",
                    "error": "" if ok else message,
                    "job_id": job_id,
                    "action": action,
                },
                status=200 if ok else 400,
            )
        if ok:
            messages.success(request, message)
        elif message:
            messages.error(request, message)
        return _console_redirect(request)

    if action not in QUEUE_ACTIONS:
        return _respond(False, f"Unknown action: {action}")
    try:
        clean_id = validate_job_id(job_id)
    except FieryValidationError as exc:
        return _respond(False, str(exc))

    spec = QUEUE_ACTIONS[action]
    try:
        client = get_pooled_fiery_client()
        client.set_job_queue(clean_id, spec["queue"])
        _invalidate_console_caches()
        return _respond(True, f"{spec['label']} sent to Fiery.")
    except FieryValidationError as exc:
        return _respond(False, str(exc))
    except FieryApiError as exc:
        logger.warning(
            "Fiery job action failed (job=%s action=%s): %s", clean_id, action, exc
        )
        return _respond(False, str(exc) or "Fiery request failed")


@staff_member_required
@require_POST
def fiery_job_delete(request, job_id: str):
    """Delete a Fiery job."""
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"

    def _respond(ok: bool, message: str = ""):
        if is_ajax:
            return JsonResponse(
                {
                    "ok": ok,
                    "message": message if ok else "",
                    "error": "" if ok else message,
                    "job_id": job_id,
                },
                status=200 if ok else 400,
            )
        if ok:
            messages.success(request, message)
        elif message:
            messages.error(request, message)
        return _console_redirect(request)

    try:
        clean_id = validate_job_id(job_id)
    except FieryValidationError as exc:
        return _respond(False, str(exc))
    try:
        client = get_pooled_fiery_client()
        client.delete_job(clean_id)
        _invalidate_console_caches()
        return _respond(True, "Job deleted from Fiery.")
    except FieryApiError as exc:
        logger.warning("Fiery job delete failed (job=%s): %s", clean_id, exc)
        return _respond(False, str(exc) or "Fiery request failed")


@staff_member_required
@require_POST
def fiery_job_update(request, job_id: str):
    """Update job attributes (copies, media/pcmid, duplex)."""
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"

    def _respond(ok: bool, message: str = ""):
        if is_ajax:
            return JsonResponse(
                {
                    "ok": ok,
                    "message": message if ok else "",
                    "error": "" if ok else message,
                    "job_id": job_id,
                },
                status=200 if ok else 400,
            )
        if ok:
            messages.success(request, message)
        elif message:
            messages.error(request, message)
        return _console_redirect(request)

    try:
        clean_id = validate_job_id(job_id)
    except FieryValidationError as exc:
        return _respond(False, str(exc))

    attributes: dict[str, Any] = {}
    pcmid = request.POST.get("pcmid", "").strip()
    copies = request.POST.get("copies", "").strip()
    duplex = request.POST.get("duplex", "").strip()

    if pcmid:
        attributes["pcmid"] = pcmid
    if copies:
        try:
            n = int(copies)
            if n < 1:
                raise ValueError
            attributes["num copies"] = str(n)
        except ValueError:
            return _respond(False, "Invalid copies value")
    if duplex:
        duplex_map = {
            "simplex": "False",
            "duplex_long": "TopTop",
            "duplex_short": "TopBottom",
        }
        if duplex in duplex_map:
            attributes["EFDuplex"] = duplex_map[duplex]
        else:
            return _respond(False, "Invalid duplex value")

    if not attributes:
        return _respond(False, "No attributes to update")

    try:
        client = get_pooled_fiery_client()
        client.update_job_attributes(clean_id, attributes)
        _invalidate_console_caches()
        return _respond(True, "Job updated.")
    except FieryValidationError as exc:
        return _respond(False, str(exc))
    except FieryApiError as exc:
        logger.warning("Fiery job update failed (job=%s): %s", clean_id, exc)
        return _respond(False, str(exc) or "Fiery request failed")
