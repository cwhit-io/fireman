"""Experimental Fiery console — a Command WorkStation replacement.

Staff-only page at ``/fiery-console/`` that lists all jobs on the Fiery,
shows printer/tray status, and provides actions to print, proof print,
hold, process-and-hold, delete, and edit job attributes (media, copies).

This is an experimental page. It talks directly to the Fiery REST API
bypassing Ember's normal hold-only submit pipeline.
"""

from __future__ import annotations

import logging
from typing import Any

from django.contrib.admin.views.decorators import staff_member_required
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from .fiery_api import (
    FieryApiError,
    FieryValidationError,
    get_pooled_fiery_client,
    validate_job_id,
)
from .fiery_readback import (
    fiery_api_configured,
    get_fiery_trays_cached,
)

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
    "copies",
    "num pages",
    "media size",
    "mediaSize",
    "media type",
    "mediaType",
    "PageSize",
    "EFMediaType",
    "pcmid",
    "EFPCMID",
    "EFDuplex",
    "duplex printed",
    "EFColorMode",
    "user name",
    "source file name",
)

# Queue/action targets exposed as action buttons.
# Maps to Fiery action endpoints: PUT /live/api/v5/jobs/{id}/{action}
QUEUE_ACTIONS = {
    "print": {"label": "Print", "queue": "print", "class": "btn-success"},
    "restart": {"label": "Reprint", "queue": "restart", "class": "btn-warning"},
    "hold": {"label": "Hold", "queue": "hold", "class": "btn-warning"},
    "rip": {"label": "Process & Hold", "queue": "rip", "class": "btn-info"},
    "proof": {"label": "Proof Print", "queue": "proof", "class": "btn-secondary"},
    "cancel": {"label": "Cancel", "queue": "cancel", "class": "btn-error"},
}


CONSOLE_JOBS_CACHE_KEY = "fiery:console:jobs"
CONSOLE_JOBS_CACHE_TTL = 5  # seconds — shared across HTMX polls


def _fetch_console_jobs() -> tuple[list[dict[str, Any]], bool]:
    """Fetch all jobs from the Fiery for the console. Returns (rows, available)."""
    from django.core.cache import cache

    if not fiery_api_configured():
        return [], False

    try:
        cached = cache.get(CONSOLE_JOBS_CACHE_KEY)
        if isinstance(cached, dict) and "rows" in cached:
            return cached["rows"], cached.get("available", False)
    except Exception:
        pass

    try:
        client = get_pooled_fiery_client()
        rows = client.list_jobs(params={"key[]": list(CONSOLE_JOB_FIELDS)})
        result = ([r for r in rows if isinstance(r, dict)], True)
    except Exception as exc:
        logger.debug("Fiery console job list unavailable: %s", type(exc).__name__)
        result = ([], False)

    try:
        cache.set(CONSOLE_JOBS_CACHE_KEY, {"rows": result[0], "available": result[1]}, CONSOLE_JOBS_CACHE_TTL)
    except Exception:
        pass

    return result


def _normalize_job_row(row: dict[str, Any]) -> dict[str, Any]:
    """Extract display-friendly fields from a raw Fiery job row."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    def first(*keys: str) -> Any:
        for k in keys:
            v = row.get(k)
            if v not in (None, ""):
                return v
        return None

    raw_status = str(first("status", "state") or "").strip().lower()
    queue = str(first("pqm queue", "queue") or "").strip().lower()

    # Simplify to Spooled / Processed / Printed
    if queue == "printed" or "printing" in raw_status or raw_status in ("printed", "completed"):
        simplified = "printed"
    elif "ripping" in raw_status:
        simplified = "processed"
    else:
        simplified = "spooled"

    # Parse creation time — Fiery may return Unix timestamp or ISO string
    created_raw = first("creation time")
    created_display = ""
    created_sort = ""
    if created_raw:
        try:
            # Try Unix timestamp (int or numeric string)
            ts = int(str(created_raw).strip())
            dt = datetime.fromtimestamp(ts, tz=ZoneInfo("America/New_York"))
            created_display = dt.strftime("%b %d, %Y %I:%M %p %Z")
            created_sort = str(ts)
        except (ValueError, TypeError):
            # Fallback: use as-is
            created_display = str(created_raw)
            created_sort = str(created_raw)

    return {
        "id": str(first("id") or ""),
        "title": str(first("title") or "(untitled)"),
        "simplified_state": simplified,
        "raw_status": raw_status,
        "copies": first("num copies", "copies"),
        "pages": first("num pages"),
        "media_size": str(first("media size", "mediaSize", "PageSize") or ""),
        "media_type": str(first("media type", "mediaType", "EFMediaType") or ""),
        "duplex": str(first("EFDuplex", "duplex printed") or ""),
        "color_mode": str(first("EFColorMode") or ""),
        "user": str(first("user name") or ""),
        "created": created_display,
        "created_sort": created_sort,
    }


def _trays_by_number(trays: list) -> dict[int, Any]:
    """Map trays to their tray number (1-5) for SVG overlay positioning."""
    import re

    result: dict[int, Any] = {}
    for tray in trays:
        match = re.search(r"(\d+)", tray.name or "")
        if match:
            num = int(match.group(1))
            if 1 <= num <= 5:
                result[num] = tray
    return result


def _check_job_paper(job_row: dict[str, Any], trays: list) -> str:
    """Check if a job's requested paper is loaded in a tray.

    Returns "T1"-"T5" when found in a tray, "missing", or "unknown".

    Matching strategy (first match wins):
    1. pcmid/EFPCMID exact match against tray pcmid
    2. PageSize/media size match against tray page_size
    3. Media type match against tray media_type (when size is Custom/unknown)
    """
    import re

    from .fiery_readback import _normalize_media_type, _normalize_print_size

    def first(*keys: str) -> str:
        for k in keys:
            v = job_row.get(k)
            if v not in (None, ""):
                return str(v).strip()
        return ""

    pcmid = first("pcmid", "EFPCMID")
    media_size = first("media size", "mediaSize", "PageSize")
    media_type = first("media type", "mediaType", "EFMediaType")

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

    # Strategy 2: size + type match (when both specified, both must match)
    req_size = _normalize_print_size(media_size)
    req_type = _normalize_media_type(media_type)

    if req_size and req_size not in wildcard:
        for tray in loaded_trays:
            tray_size = _normalize_print_size(tray.page_size)
            if not tray_size or tray_size in wildcard or req_size != tray_size:
                continue
            # If job specifies a media type, tray must also match it
            if req_type and req_type not in wildcard:
                tray_type = _normalize_media_type(tray.media_type)
                if not tray_type or tray_type in wildcard or req_type != tray_type:
                    continue
            return _tray_number(tray)

    # Strategy 3: media type only match (when size is Custom or unavailable)
    if req_type and req_type not in wildcard and (not req_size or req_size in wildcard):
        for tray in loaded_trays:
            tray_type = _normalize_media_type(tray.media_type)
            if tray_type and tray_type not in wildcard and req_type == tray_type:
                return _tray_number(tray)

    # If we had some media info but nothing matched, it's missing.
    # If we had no usable media info at all, it's unknown.
    if pcmid or (req_size and req_size not in wildcard) or (req_type and req_type not in wildcard):
        return "missing"
    return "unknown"


def _fetch_printer_status(jobs: list[dict[str, Any]], trays: list) -> dict[str, Any]:
    """Build the top status strip data: printer state, queue size, warnings."""
    from .toner import get_sidebar_toners

    # Find the currently active job (printing, ripping, or waiting on print queue)
    active_job = None
    for j in jobs:
        raw = j.get("raw_status", "")
        if ("printing" in raw and "done" not in raw) or \
           ("ripping" in raw and "done" not in raw) or \
           "waiting to print" in raw or raw == "waiting":
            active_job = {
                "id": j.get("id", ""),
                "title": j.get("title", ""),
                "status": raw,
                "paper_status": j.get("paper_status", "unknown"),
            }
            break

    # Printer state: check devices endpoint first (actual print engine state),
    # then fall back to job status analysis.
    printer_state = "Idle"
    device_jobs: list = []
    device_status_msg = ""
    try:
        client = get_pooled_fiery_client()
        devices = client._request("GET", "/live/api/v5/devices")
        items = devices.get("data", {}).get("items", []) if isinstance(devices, dict) else []
        for d in items:
            if not isinstance(d, dict):
                continue
            device_jobs = d.get("jobs") or []
            dev_status = d.get("status") or {}
            lcd = str(dev_status.get("lcd status") or "").upper()
            device_status_msg = str(dev_status.get("status message") or "")
            if device_jobs:
                printer_state = "Printing"
            elif lcd and lcd != "STR_IDLE":
                printer_state = "Busy"
    except Exception:
        pass

    # Fall back to job status analysis if devices didn't indicate activity
    if printer_state == "Idle":
        for j in jobs:
            raw = j.get("raw_status", "")
            paper = j.get("paper_status", "unknown")
            if "waiting to print" in raw or raw == "waiting":
                if paper == "missing":
                    printer_state = "Paper needed"
                else:
                    printer_state = "Ready"
                break
            if "printing" in raw and "done" not in raw:
                printer_state = "Printing"
                break
            if "ripping" in raw and "done" not in raw:
                printer_state = "Processing"
                break
            if "spooling" in raw and "done" not in raw:
                printer_state = "Receiving"
                break

    # Queue size: jobs not yet printed
    queue_size = sum(1 for j in jobs if j.get("simplified_state") != "printed")

    # Toner warnings
    toners = get_sidebar_toners()
    low_toners = [t for t in toners if t.get("level") is not None and t["level"] < 15]

    # Paper warnings: empty trays
    empty_trays = [t for t in trays if t.is_empty]

    # Jobs waiting to print but with missing paper
    paper_blocked = sum(
        1 for j in jobs
        if j.get("paper_status") == "missing" and j.get("simplified_state") != "printed"
    )

    # Fiery server status
    fiery_running = False
    try:
        client = get_pooled_fiery_client()
        status = client.status()
        item = status.get("data", {}).get("item", {}) if isinstance(status, dict) else {}
        fiery_running = str(item.get("fiery") or "").lower() == "running"
    except Exception:
        pass

    return {
        "printer_state": printer_state,
        "queue_size": queue_size,
        "fiery_running": fiery_running,
        "toners": toners,
        "low_toners": low_toners,
        "empty_trays": empty_trays,
        "paper_blocked": paper_blocked,
        "device_status_msg": device_status_msg,
        "active_job": active_job,
        "has_warnings": bool(low_toners or empty_trays or paper_blocked),
    }


def _build_console_context(request) -> dict[str, Any]:
    """Build the full template context for the console page and HTMX fragments."""
    from django.core.paginator import Paginator

    trays, trays_available = get_fiery_trays_cached()

    rows, available = _fetch_console_jobs()
    jobs = [_normalize_job_row(r) for r in rows]

    # Check paper availability for each job
    for job, row in zip(jobs, rows, strict=False):
        job["paper_status"] = _check_job_paper(row, trays) if trays_available else "unknown"

    # Search filter
    query = request.GET.get("q", "").strip().lower()
    if query:
        jobs = [
            j for j in jobs
            if query in j["title"].lower()
            or query in j["user"].lower()
            or query in j["id"].lower()
        ]

    # Sort by creation time, newest first
    jobs.sort(key=lambda j: j["created_sort"], reverse=True)

    # Build status strip data
    printer_status = _fetch_printer_status(jobs, trays)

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


@staff_member_required
def fiery_console(request):
    """Render the experimental Fiery console HTML page (staff only)."""
    from django.shortcuts import render

    return render(request, "routing/fiery_console.html", _build_console_context(request))


@staff_member_required
def fiery_console_status(request):
    """HTMX fragment: status strip only (polled every few seconds)."""
    from django.shortcuts import render

    return render(request, "routing/_status_strip.html", _build_console_context(request))


@staff_member_required
def fiery_console_jobs(request):
    """HTMX fragment: jobs table + pagination only (polled less frequently)."""
    from django.shortcuts import render

    return render(request, "routing/_jobs_table.html", _build_console_context(request))


@staff_member_required
@require_POST
def fiery_job_action(request, job_id: str):
    """Perform a queue/action on a Fiery job (print, proof, hold, etc.)."""
    from django.contrib import messages
    from django.shortcuts import redirect

    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"

    def _respond(ok: bool, error: str = ""):
        if is_ajax:
            return JsonResponse({"ok": ok, "error": error, "job_id": job_id}, status=200 if ok else 400)
        if ok:
            messages.success(request, f"Action '{action}' sent to Fiery.")
        elif error:
            messages.error(request, error)
        return redirect("routing:fiery_console")

    action = request.POST.get("action", "").strip().lower()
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
        return _respond(True)
    except FieryValidationError as exc:
        return _respond(False, str(exc))
    except FieryApiError as exc:
        logger.warning("Fiery job action failed (job=%s action=%s): %s", clean_id, action, exc)
        return _respond(False, "Fiery request failed")


@staff_member_required
@require_POST
def fiery_job_delete(request, job_id: str):
    """Delete a Fiery job."""
    from django.contrib import messages
    from django.shortcuts import redirect

    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"

    def _respond(ok: bool, error: str = ""):
        if is_ajax:
            return JsonResponse({"ok": ok, "error": error}, status=200 if ok else 400)
        if ok:
            messages.success(request, "Job deleted from Fiery.")
        elif error:
            messages.error(request, error)
        return redirect("routing:fiery_console")

    try:
        clean_id = validate_job_id(job_id)
    except FieryValidationError as exc:
        return _respond(False, str(exc))
    try:
        client = get_pooled_fiery_client()
        client.delete_job(clean_id)
        return _respond(True)
    except FieryApiError:
        return _respond(False, "Fiery request failed")


@staff_member_required
@require_POST
def fiery_job_update(request, job_id: str):
    """Update job attributes (copies, media/pcmid, duplex)."""
    from django.contrib import messages
    from django.shortcuts import redirect

    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"

    def _respond(ok: bool, error: str = ""):
        if is_ajax:
            return JsonResponse({"ok": ok, "error": error}, status=200 if ok else 400)
        if ok:
            messages.success(request, "Job updated.")
        elif error:
            messages.error(request, error)
        return redirect("routing:fiery_console")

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
        return _respond(True)
    except FieryValidationError as exc:
        return _respond(False, str(exc))
    except FieryApiError:
        return _respond(False, "Fiery request failed")
