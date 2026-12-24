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
import time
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
    _MEDIA_TYPE_LABELS,
    _dims_close,
    _normalize_media_type,
    _normalize_print_size,
    fiery_api_configured,
    get_fiery_trays_cached,
)
from .toner import get_toner_levels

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
    "InputSlot",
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

# Circuit breaker: when the Fiery is unreachable, the pooled client's login()
# tries v5 (15s) + v4 (15s) = ~30s on EVERY API call since _authenticated stays
# False. This cache flag stops console polls from hammering an offline Fiery.
CONSOLE_OFFLINE_CACHE_KEY = "fiery:console:offline"
CONSOLE_OFFLINE_COOLDOWN = 30  # seconds — skip all Fiery calls while tripped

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

# Normalized standard Fiery PageSize names -> (short_pt, long_pt) for dimension
# comparison against loaded trays (including trays with PageSize="custom").
_STANDARD_SIZE_DIMS_PT: dict[str, tuple[float, float]] = {
    "letter": (612.0, 792.0),
    "letterr": (612.0, 792.0),
    "8.5x11": (612.0, 792.0),
    "legal": (612.0, 1008.0),
    "8.5x14": (612.0, 1008.0),
    "statement": (396.0, 612.0),
    "5.5x8.5": (396.0, 612.0),
    "tabloid": (792.0, 1224.0),
    "ledger": (792.0, 1224.0),
    "11x17": (792.0, 1224.0),
    "tabloidextra": (864.0, 1296.0),
    "12x18": (864.0, 1296.0),
    "13x19": (936.0, 1368.0),
    "sra3": (907.1, 1275.6),
    "a4": (595.3, 841.9),
    "a3": (841.9, 1190.6),
}

_SIZE_WILDCARD = frozenset({"", "any", "none", "def", "default", "auto", "custom"})

# Dot anchors on the accuriopress-c4070.svg diagram (viewBox 1080×690), as
# (left %, top %, pill side). Positions match the tray drawers; all hover
# pills open to the right of their dot.
_TRAY_DOT_POSITIONS: dict[int, tuple[float, float, str]] = {
    1: (25.4, 74.0, "right"),
    2: (25.4, 84.8, "right"),
    3: (67.3, 42.0, "right"),
    4: (67.3, 60.7, "right"),
    5: (67.3, 79.1, "right"),
}


def _tray_dots(trays_by_number: dict[int, Any]) -> list[dict[str, Any]]:
    """Build the compact tray-diagram dot markers and list rows for the console."""
    dots: list[dict[str, Any]] = []
    for num, (left, top, side) in _TRAY_DOT_POSITIONS.items():
        tray = trays_by_number.get(num)
        if tray is None:
            continue
        size_disp = _dims_display(tray.dimensions, tray.page_size)
        norm_type = _normalize_media_type(tray.media_type)
        type_label = _MEDIA_TYPE_LABELS.get(norm_type, tray.media_type)
        weight_disp = _format_weight(tray.media_weight)
        if tray.stock_name:
            stock_title = tray.stock_name
            meta_parts: list[str] = []
            if (
                size_disp
                and size_disp.replace("×", "x").lower() not in tray.stock_name.lower()
            ):
                meta_parts.append(size_disp)
            if weight_disp and weight_disp.lower() not in tray.stock_name.lower():
                meta_parts.append(weight_disp)
            meta = " · ".join(meta_parts)
        else:
            stock_title = (
                " ".join(p for p in (size_disp, type_label) if p) or "Unknown media"
            )
            meta = weight_disp
        is_low = tray.level is not None and 0 < tray.level <= 20
        dots.append(
            {
                "num": num,
                "tray": tray,
                "code": _tray_code(tray),
                "left": left,
                "top": top,
                "side": side,
                "stock_title": stock_title,
                "meta": meta,
                "level": tray.level,
                "is_low": is_low,
            }
        )
    return dots


def _attach_ember_jobs(jobs: list[dict[str, Any]]) -> None:
    """Tag console rows that Ember sent with their ``PrintJob`` id.

    Matching is exact on ``PrintJob.fiery_job_id`` (recorded when Ember sent
    the job through the Fiery API transport). Title matching is deliberately
    avoided so a same-named job submitted from another workstation is never
    re-imposed by mistake.
    """
    from apps.jobs.models import PrintJob

    fiery_ids = [j["id"] for j in jobs if j.get("id")]
    if not fiery_ids:
        return
    matches = PrintJob.objects.filter(fiery_job_id__in=fiery_ids).only(
        "pk", "fiery_job_id", "name"
    )
    by_fiery_id = {m.fiery_job_id: m for m in matches}
    for job in jobs:
        match = by_fiery_id.get(job["id"])
        job["ember_job_id"] = str(match.pk) if match else ""
        job["ember_job_name"] = match.name if match else ""


def _format_weight(raw: Any) -> str:
    """Format a Fiery weight bucket like ``257_300`` as ``257–300 gsm``."""
    text = str(raw or "").strip()
    if not text or text.lower() in _SIZE_WILDCARD:
        return ""
    return f"{text.replace('_', '–')} gsm"


def _weight_midpoint_gsm(raw: Any) -> int | None:
    """Return numeric midpoint in gsm for a Fiery weight bucket (e.g. ``257_300`` -> 278)."""
    text = str(raw or "").strip()
    if not text:
        return None
    nums = [int(n) for n in re.findall(r"\d+", text)]
    if not nums:
        return None
    return sum(nums) // len(nums)


def _tray_code(tray) -> str:
    """Return short tray code like ``T4`` for a :class:`LoadedTray`."""
    match = re.search(r"(\d+)", tray.name or "")
    return f"T{match.group(1)}" if match else "T?"


def _dims_display(dims: tuple[float, float] | None, page_size: str = "") -> str:
    """Human-readable sheet dimensions like ``13×19`` or ``8.5×11``."""
    if dims:
        w = round(min(dims) / 72.0, 2)
        h = round(max(dims) / 72.0, 2)
        w_s = f"{w:.2f}".rstrip("0").rstrip(".")
        h_s = f"{h:.2f}".rstrip("0").rstrip(".")
        return f"{w_s}×{h_s}"
    if page_size and page_size.lower() != "custom":
        return page_size
    return ""


def _job_dims_pt(row: dict[str, Any]) -> tuple[float, float] | None:
    """Extract a job's requested sheet dimensions in points, if determinable."""
    for key in ("media size", "mediaSize", "PageSize", "EFPrintSize"):
        raw = str(row.get(key) or "").strip()
        if not raw:
            continue
        norm = _normalize_print_size(raw)
        if norm in _STANDARD_SIZE_DIMS_PT:
            return _STANDARD_SIZE_DIMS_PT[norm]
        if "custom" in raw.lower() or "mm" in raw.lower() or "x" in raw.lower():
            parsed = _parse_custom_dims_pt(raw)
            if parsed is not None:
                return parsed
    return None


def _tray_size_relation(job_row: dict[str, Any], tray) -> str:
    """Compare a job's requested sheet size against *tray*.

    Returns ``"same"``, ``"mismatch"``, or ``"unknown"`` (when the job has no
    identifiable sheet size).
    """
    job_dims = _job_dims_pt(job_row)
    tray_dims = tray.dimensions
    if job_dims is not None and tray_dims is not None:
        return "same" if _dims_close(job_dims, tray_dims) else "mismatch"

    job_size = ""
    for key in ("media size", "mediaSize", "PageSize", "EFPrintSize"):
        val = _normalize_print_size(str(job_row.get(key) or ""))
        if val and val not in _SIZE_WILDCARD:
            job_size = val
            break
    tray_size = _normalize_print_size(tray.page_size)
    if job_size and tray_size and tray_size not in _SIZE_WILDCARD:
        return "same" if job_size == tray_size else "mismatch"
    return "unknown"


def _serialize_trays_for_ui(trays: list) -> list[dict[str, Any]]:
    """Serialize loaded/empty trays into JSON-safe dicts for the Match Tray modal."""
    serialized: list[dict[str, Any]] = []
    for tray in trays:
        match = re.search(r"(\d+)", tray.name or "")
        num = int(match.group(1)) if match else None
        norm_type = _normalize_media_type(tray.media_type)
        type_label = _MEDIA_TYPE_LABELS.get(norm_type, tray.media_type)
        weight_mid = _weight_midpoint_gsm(tray.media_weight)
        weight_class = (
            "cover"
            if (weight_mid is not None and weight_mid >= 200)
            else ("text" if weight_mid is not None else "")
        )
        size_disp = _dims_display(tray.dimensions, tray.page_size)
        serialized.append(
            {
                "name": tray.name,
                "number": num,
                "code": _tray_code(tray),
                "label": tray.label,
                "short_label": tray.short_label,
                "stock_name": tray.stock_name or f"{size_disp} {type_label}".strip(),
                "level": tray.level,
                "is_empty": tray.is_empty,
                "pcmid": tray.pcmid,
                "page_size": tray.page_size,
                "norm_size": _normalize_print_size(tray.page_size),
                "dimensions": list(tray.dimensions) if tray.dimensions else None,
                "size_display": size_disp,
                "media_type": tray.media_type,
                "norm_type": norm_type,
                "media_type_label": type_label,
                "media_weight": tray.media_weight,
                "weight_display": _format_weight(tray.media_weight),
                "weight_mid": weight_mid,
                "weight_class": weight_class,
                "media_color": tray.media_color,
            }
        )
    return serialized


def _invalidate_console_caches() -> None:
    """Clear short-lived console caches so post-action views show fresh state."""
    for key in (CONSOLE_JOBS_CACHE_KEY, CONSOLE_DEVICES_CACHE_KEY):
        try:
            cache.delete(key)
        except Exception:
            pass


def _circuit_open() -> bool:
    """Return True if the Fiery was recently unreachable — skip all Fiery calls.

    The pooled client's login() blocks ~30s (v5 + v4 fallback) on every call
    when the Fiery is offline. This breaker prevents console HTMX polls from
    hammering an unreachable Fiery.
    """
    if not fiery_api_configured():
        return True
    try:
        return bool(cache.get(CONSOLE_OFFLINE_CACHE_KEY))
    except Exception:
        return False


def _circuit_trip() -> None:
    """Mark the Fiery as unreachable — open the breaker for the cooldown period."""
    try:
        cache.set(CONSOLE_OFFLINE_CACHE_KEY, True, CONSOLE_OFFLINE_COOLDOWN)
    except Exception:
        pass


def _circuit_reset() -> None:
    """Mark the Fiery as reachable — close the breaker."""
    try:
        cache.delete(CONSOLE_OFFLINE_CACHE_KEY)
    except Exception:
        pass


def _fetch_console_jobs(
    timings: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch all jobs from the Fiery for the console. Returns (rows, available)."""
    if not fiery_api_configured():
        return [], False

    started = time.perf_counter()

    def _record(cache_state: str) -> None:
        if timings is not None:
            timings["jobs"] = {
                "ms": round((time.perf_counter() - started) * 1000.0, 1),
                "cache": cache_state,
            }

    # Circuit breaker: skip the Fiery entirely if recently unreachable.
    if _circuit_open():
        _record("breaker")
        return [], False

    try:
        cached = cache.get(CONSOLE_JOBS_CACHE_KEY)
        if isinstance(cached, dict) and "rows" in cached:
            _record("hit")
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
        _circuit_reset()
    except Exception as exc:
        logger.debug("Fiery console job list unavailable: %s", type(exc).__name__)
        result = ([], False)
        ttl = CONSOLE_JOBS_ERROR_TTL
        _circuit_trip()

    try:
        cache.set(
            CONSOLE_JOBS_CACHE_KEY,
            {"rows": result[0], "available": result[1]},
            ttl,
        )
    except Exception:
        pass

    _record("miss")
    return result


def _fetch_devices_cached(
    timings: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch ``/live/api/v5/devices`` with short caching to avoid overloading Agali."""
    if not fiery_api_configured():
        return [], False

    started = time.perf_counter()

    # Circuit breaker: skip the Fiery entirely if recently unreachable.
    if _circuit_open():
        if timings is not None:
            timings["devices"] = {"ms": 0.0, "cache": "breaker"}
        return [], False

    def _record(cache_state: str) -> None:
        if timings is not None:
            timings["devices"] = {
                "ms": round((time.perf_counter() - started) * 1000.0, 1),
                "cache": cache_state,
            }

    try:
        cached = cache.get(CONSOLE_DEVICES_CACHE_KEY)
        if isinstance(cached, dict) and "items" in cached:
            _record("hit")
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
        _circuit_reset()
    except Exception as exc:
        logger.debug("Fiery devices check unavailable: %s", type(exc).__name__)
        payload = {"items": [], "ok": False}
        ttl = CONSOLE_DEVICES_ERROR_TTL
        _circuit_trip()

    try:
        cache.set(CONSOLE_DEVICES_CACHE_KEY, payload, ttl)
    except Exception:
        pass

    _record("miss")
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
    is_waiting_rip = str(row.get("is waiting to rip?") or "").strip().lower() == "yes"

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

    media_size = str(first("media size", "mediaSize", "PageSize") or "")
    media_type = str(first("media type", "mediaType", "EFMediaType") or "")
    media_weight = str(first("EFMediaWeight") or "")
    norm_type = _normalize_media_type(media_type)
    job_dims = _job_dims_pt(row)
    weight_mid = _weight_midpoint_gsm(media_weight)

    return {
        "id": str(first("id") or ""),
        "title": str(first("title") or "(untitled)"),
        "simplified_state": simplified,
        "state_label": _STATE_LABELS.get(simplified, simplified.title()),
        "is_active": simplified in _ACTIVE_STATES,
        "raw_status": raw_status,
        "copies": first("num copies", "NumCopies", "copies"),
        "pages": first("num pages"),
        "media_size": media_size,
        "media_type": media_type,
        "media_type_label": _MEDIA_TYPE_LABELS.get(norm_type, media_type),
        "media_weight": media_weight,
        "weight_display": _format_weight(media_weight),
        "weight_mid": weight_mid,
        "norm_size": _normalize_print_size(media_size),
        "dims_pt": list(job_dims) if job_dims else None,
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
            if (
                tray_weight
                and tray_weight not in wildcard
                and req_weight != tray_weight
            ):
                return False
        return True

    # Strategy 2a: parsed custom dimensions against tray.dimensions
    if custom_dims is not None:
        for tray in loaded_trays:
            if tray.dimensions is not None and _dims_close(
                custom_dims, tray.dimensions
            ):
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

    # Strategy 3: explicit InputSlot match when no pcmid is set and media matches
    input_slot = first("InputSlot")
    if not pcmid and input_slot and input_slot.lower() not in ("autoselect", *wildcard):
        for tray in loaded_trays:
            if tray.name.lower() == input_slot.lower() and _type_and_weight_ok(tray):
                return _tray_number(tray)

    # Strategy 4: media type only match (when size is Custom/unavailable with no dims)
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
    timings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the top status strip data: printer state, queue size, warnings."""
    jobs_by_id = {j["id"]: j for j in jobs if j.get("id")}

    # Check cached devices endpoint for actual print engine state.
    printer_state = "Idle"
    device_jobs: list[Any] = []
    device_status_msg = ""
    devices_items, devices_ok = _fetch_devices_cached(timings)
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
    queue_size = sum(1 for j in jobs if j.get("simplified_state") in _QUEUED_STATES)
    active_count = sum(1 for j in jobs if j.get("simplified_state") in _ACTIVE_STATES)
    processed_count = sum(1 for j in jobs if j.get("simplified_state") == "processed")
    spooled_count = sum(1 for j in jobs if j.get("simplified_state") == "spooled")

    # Toner warnings — skip the Fiery call when the circuit breaker is open.
    toner_started = time.perf_counter()
    if fiery_available and not _circuit_open():
        toners = get_toner_levels()
    else:
        toners = []
    if timings is not None:
        timings["toner_ms"] = round((time.perf_counter() - toner_started) * 1000.0, 1)
    low_toners = [t for t in toners if t.get("level") is not None and t["level"] < 15]

    # Paper warnings: empty trays + actively queued jobs missing paper
    empty_trays = [t for t in trays if t.is_empty]
    loaded_tray_count = sum(1 for t in trays if not t.is_empty)
    paper_blocked = sum(
        1 for j in jobs if j.get("is_active") and j.get("paper_status") == "missing"
    )

    # Surface the press LCD message only when it adds information beyond printer_state.
    raw_note = device_status_msg.strip()
    status_note = (
        raw_note
        if raw_note
        and raw_note.lower() not in {printer_state.lower(), "idle", "ready", "str_idle"}
        else ""
    )

    return {
        "printer_state": printer_state,
        "queue_size": queue_size,
        "active_count": active_count,
        "processed_count": processed_count,
        "spooled_count": spooled_count,
        "fiery_running": fiery_available or devices_ok,
        "toners": toners,
        "low_toners": low_toners,
        "empty_trays": empty_trays,
        "loaded_tray_count": loaded_tray_count,
        "total_tray_count": len(trays),
        "paper_blocked": paper_blocked,
        "device_status_msg": device_status_msg,
        "status_note": status_note,
        "active_job": active_job,
        "has_warnings": bool(low_toners or empty_trays or paper_blocked),
    }


def _build_status_context() -> dict[str, Any]:
    """Context for the press-status card HTMX poll (no sorting/pagination).

    Provides everything ``routing/_press_status.html`` needs so the polled
    fragment renders the same card as the full page include.
    """
    started = time.perf_counter()
    timings: dict[str, Any] = {}

    # Circuit breaker: if the Fiery is known-offline, return instantly.
    if _circuit_open():
        return {
            "fiery_available": False,
            "fiery_configured": fiery_api_configured(),
            "printer_status": {
                "printer_state": "Idle",
                "queue_size": 0,
                "fiery_running": False,
                "toners": [],
                "low_toners": [],
                "empty_trays": [],
                "paper_blocked": 0,
                "device_status_msg": "",
                "status_note": "",
                "active_job": None,
                "has_warnings": False,
            },
            "trays_available": False,
            "tray_dots": "",
        }

    trays_started = time.perf_counter()
    trays, trays_available = get_fiery_trays_cached()
    timings["trays_ms"] = round((time.perf_counter() - trays_started) * 1000.0, 1)
    rows, available = _fetch_console_jobs(timings)
    jobs = [_normalize_job_row(r) for r in rows]
    for job, row in zip(jobs, rows, strict=False):
        if job["is_active"]:
            job["paper_status"] = (
                _check_job_paper(row, trays) if trays_available else "unknown"
            )
        else:
            job["paper_status"] = "unknown"

    printer_status = _fetch_printer_status(
        jobs, trays, fiery_available=available, timings=timings
    )
    timings["total_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
    logger.debug("fiery console status context timings: %s", timings)
    return {
        "fiery_available": available,
        "fiery_configured": fiery_api_configured(),
        "printer_status": printer_status,
        "trays_available": trays_available,
        "tray_dots": _tray_dots(_trays_by_number(trays)),
    }


def _build_console_context(request, *, quick: bool = False) -> dict[str, Any]:
    """Build the full template context for the console page and jobs fragment.

    When ``quick=True`` (initial page load), skip all Fiery network calls and
    return an empty shell instantly. HTMX fragments poll for real data after
    the page has rendered, so an offline Fiery never blocks page load.
    """
    started = time.perf_counter()
    timings: dict[str, Any] = {}

    if quick:
        # Instant shell — no Fiery network calls. HTMX fragments populate
        # jobs/status/trays after render.
        return {
            "jobs": [],
            "page_obj": None,
            "is_paginated": False,
            "search_query": request.GET.get("q", ""),
            "fiery_available": False,
            "fiery_configured": fiery_api_configured(),
            "trays": [],
            "trays_by_number": {},
            "tray_dots": "",
            "trays_json": "[]",
            "trays_available": False,
            "queue_actions": QUEUE_ACTIONS,
            "printer_status": {
                "printer_state": "Idle",
                "queue_size": 0,
                "fiery_running": False,
                "toners": [],
                "low_toners": [],
                "empty_trays": [],
                "paper_blocked": 0,
                "device_status_msg": "",
                "active_job": None,
                "has_warnings": False,
            },
            "debug_timings": None,
            "quick_load": True,
        }

    # Circuit breaker: if the Fiery is known-offline, skip the trays fetch.
    # _fetch_console_jobs() also checks the breaker, so this just avoids the
    # consumables call too.
    if _circuit_open():
        trays, trays_available = [], False
        timings["trays_ms"] = 0.0
    else:
        trays_started = time.perf_counter()
        trays, trays_available = get_fiery_trays_cached()
        timings["trays_ms"] = round((time.perf_counter() - trays_started) * 1000.0, 1)

    rows, available = _fetch_console_jobs(timings)
    jobs = [_normalize_job_row(r) for r in rows]

    # Check paper availability for each job
    for job, row in zip(jobs, rows, strict=False):
        job["paper_status"] = (
            _check_job_paper(row, trays) if trays_available else "unknown"
        )

    # Build status strip data BEFORE search filtering so status reflects the whole Fiery.
    printer_status = _fetch_printer_status(
        jobs, trays, fiery_available=available, timings=timings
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

    # Tag rows Ember sent so the template can offer Reimpose.
    _attach_ember_jobs(page_obj.object_list)

    timings["total_ms"] = round((time.perf_counter() - started) * 1000.0, 1)
    logger.debug("fiery console context timings: %s", timings)

    trays_by_number = _trays_by_number(trays)
    return {
        "jobs": page_obj.object_list,
        "page_obj": page_obj,
        "is_paginated": paginator.num_pages > 1,
        "search_query": request.GET.get("q", ""),
        "fiery_available": available,
        "fiery_configured": fiery_api_configured(),
        "trays": trays,
        "trays_by_number": trays_by_number,
        "tray_dots": _tray_dots(trays_by_number),
        "trays_json": _serialize_trays_for_ui(trays),
        "trays_available": trays_available,
        "queue_actions": QUEUE_ACTIONS,
        "printer_status": printer_status,
        # Staff-only page: ?debug=1 renders the fetch timing breakdown.
        "debug_timings": timings if request.GET.get("debug") else None,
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
    """Render the experimental Fiery console HTML page (staff only).

    Uses quick mode — returns an instant shell with no Fiery network calls.
    HTMX fragments (jobs table, status strip, trays) poll for real data
    after the page renders, so an offline Fiery never blocks page load.
    """
    return render(
        request,
        "routing/fiery_console.html",
        _build_console_context(request, quick=True),
    )


@staff_member_required
def fiery_console_status(request):
    """HTMX fragment: the press-status card (polled every few seconds)."""
    return render(request, "routing/_press_status.html", _build_status_context())


@staff_member_required
def fiery_console_jobs(request):
    """HTMX fragment: jobs table + pagination only (polled less frequently)."""
    return render(request, "routing/_jobs_table.html", _build_console_context(request))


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


@staff_member_required
@require_POST
def fiery_job_match_tray(request, job_id: str):
    """Switch a Fiery job's paper settings to match a currently loaded tray.

    Guards enforced server-side:
    1. Exact job_id validation.
    2. Fresh Fiery tray check — rejects unknown or empty trays.
    3. Blocks active (printing/waiting/ripping) and FreeForm master jobs.
    4. Blocks different sheet sizes unless ``allow_size_mismatch=1`` is sent.
    5. Applies the tray's full media identity (catalog ``pcmid`` when linked,
       or ``EFPCMID=""`` + explicit media type/weight/color/slot when unlinked)
       so C4070 fuser temperature/transfer settings match the physical stock.
    """
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"

    def _respond(ok: bool, message: str = "", extra: dict[str, Any] | None = None):
        if is_ajax:
            body: dict[str, Any] = {
                "ok": ok,
                "message": message if ok else "",
                "error": "" if ok else message,
                "job_id": job_id,
            }
            if extra:
                body.update(extra)
            return JsonResponse(body, status=200 if ok else 400)
        if ok:
            messages.success(request, message)
        elif message:
            messages.error(request, message)
        return _console_redirect(request)

    try:
        clean_id = validate_job_id(job_id)
    except FieryValidationError as exc:
        return _respond(False, str(exc))

    tray_name = request.POST.get("tray", "").strip()
    if not tray_name:
        return _respond(False, "No paper tray selected.")

    # Re-fetch fresh tray status so we never switch to a stale or empty tray.
    trays, trays_ok = get_fiery_trays_cached(use_cache=False)
    if not trays_ok:
        return _respond(False, "Could not read live printer trays from Fiery.")

    target_tray = next(
        (t for t in trays if t.name.lower() == tray_name.lower()),
        None,
    )
    if target_tray is None:
        return _respond(False, f"Tray {tray_name!r} was not found on the Fiery.")
    if target_tray.is_empty:
        return _respond(
            False,
            f"{target_tray.label} is empty — load paper before switching this job.",
        )

    try:
        client = get_pooled_fiery_client()
        job = client.get_job(clean_id)
    except FieryApiError as exc:
        logger.warning(
            "Fiery get_job failed before tray match (job=%s): %s", clean_id, exc
        )
        return _respond(False, str(exc) or "Could not load job from Fiery.")

    job_state = _classify_job_state(job)
    if job_state in _ACTIVE_STATES:
        return _respond(
            False,
            "Cannot switch paper while job is actively printing or processing. Cancel or Hold it first.",
        )
    if job_state == "master":
        return _respond(False, "Cannot switch paper on a FreeForm master.")

    size_rel = _tray_size_relation(job, target_tray)
    allow_mismatch = request.POST.get("allow_size_mismatch", "").strip() == "1"
    if size_rel == "mismatch" and not allow_mismatch:
        return _respond(
            False,
            f"{target_tray.label} has a different sheet size and may clip artwork. Confirm size mismatch to continue.",
            {"size_mismatch": True},
        )

    # Apply the tray's full media identity so fuser/transfer settings match.
    try:
        if target_tray.pcmid:
            client.update_job_attributes(
                clean_id,
                {"InputSlot": "AutoSelect"},
                pcmid=target_tray.pcmid,
            )
        else:
            attrs: dict[str, str] = {
                "EFPCMID": "",
                "InputSlot": target_tray.name,
            }
            if target_tray.media_type:
                attrs["EFMediaType"] = target_tray.media_type
            if target_tray.media_weight:
                attrs["EFMediaWeight"] = target_tray.media_weight
            if target_tray.media_color:
                attrs["EFMediaColor"] = target_tray.media_color
            if (
                target_tray.page_size
                and target_tray.page_size.lower() not in _SIZE_WILDCARD
            ):
                attrs["PageSize"] = target_tray.page_size
            client.update_job_attributes(clean_id, attrs)
    except FieryValidationError as exc:
        return _respond(False, str(exc))
    except FieryApiError as exc:
        logger.warning(
            "Fiery tray match failed (job=%s tray=%s): %s",
            clean_id,
            target_tray.name,
            exc,
        )
        return _respond(False, str(exc) or "Fiery rejected paper tray update.")

    _invalidate_console_caches()
    code = _tray_code(target_tray)
    msg = f"Switched paper to {code} ({target_tray.short_label})."
    return _respond(True, msg, {"tray": target_tray.name, "tray_code": code})


@staff_member_required
@require_POST
def fiery_job_reimpose(request, job_id: str):
    """Re-run Ember's impose pipeline on the original file for an Ember-sent job.

    The Fiery job id is resolved back to its ``PrintJob`` (exact
    ``fiery_job_id`` match only), then the standard processing pipeline
    (preflight when not yet run, imposition from the original upload,
    thumbnail) is queued again. The rebuilt imposed PDF can then be resent
    from the job detail page. Nothing on the Fiery itself is modified.
    """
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

    from apps.jobs.models import PrintJob

    job = PrintJob.objects.filter(fiery_job_id=clean_id).first()
    if job is None:
        return _respond(
            False, "This Fiery job was not sent from Ember — nothing to reimpose."
        )
    if not job.file:
        return _respond(
            False, "The original file for this job is no longer in Ember storage."
        )
    if not job.has_imposition_source:
        return _respond(
            False,
            "This Ember job has no product option assigned, so it cannot be re-imposed.",
        )

    from apps.jobs.tasks import process_job_task

    job.status = PrintJob.Status.PENDING
    job.error_message = ""
    job.save(update_fields=["status", "error_message", "updated_at"])
    process_job_task.delay(str(job.pk))
    logger.info(
        "Reimpose queued for Ember job %s (fiery_job_id=%s) by %s",
        job.pk,
        clean_id,
        request.user.username,
    )
    return _respond(
        True,
        f"Reimposing “{job.name}” from the original file — resend it from the job page when the new proof is ready.",
    )
