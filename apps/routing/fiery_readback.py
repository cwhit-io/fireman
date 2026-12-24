"""Read-only Fiery API helpers for job-list read-back and tray paper checks.

Both features reuse Ember's Fiery REST API client and settings conventions,
degrade gracefully when the Fiery is slow or unreachable (short timeouts,
caching, never raising 500s), and never log credentials, API keys, or cookies.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.core.cache import cache

from apps.estimates.pricing import BW_CLICK, COLOR_CLICK, fmt_cents, money
from apps.routing.fiery_api import FieryClient, get_pooled_fiery_client
from apps.routing.profile_resolution import (
    _normalize_media_type,
    _normalize_print_size,
    match_stock_from_media,
)
from apps.routing.reconcile import CLOCK_SKEW, _classify_exact_job
from apps.tracking.services import _as_int, _first_value, _parse_duplex, _parse_fiery_dt

logger = logging.getLogger(__name__)

# ── Cache keys, TTLs, and timeouts ────────────────────────────────────────────

JOB_LIST_CACHE_KEY = "fiery:job_list:readback"
JOB_LIST_CACHE_TTL = 30
JOB_LIST_ERROR_TTL = 15
JOB_LIST_TIMEOUT = 3.0

# Raw GET /live/api/v5/consumables payload, shared by the tray reader and the
# sidebar toner meters so the press is never queried twice for the same data.
CONSUMABLES_CACHE_KEY = "fiery:consumables:raw"
CONSUMABLES_CACHE_TTL = 20
CONSUMABLES_ERROR_TTL = 10
TRAYS_TIMEOUT = 3.0

# Request only the fields needed for read-back and cost calculation so the
# Fiery v5 jobs listing stays small and fast.
READBACK_JOB_FIELDS = (
    "id",
    "title",
    "status",
    "state",
    "pqm queue",
    "timestamp done printing",
    "timestamp joblog",
    "creation time",
    "copies printed",
    "copiesPrinted",
    "num copies",
    "copies",
    "num color pages",
    "colorPages",
    "num bw pages",
    "bwPages",
    "total color pages printed",
    "total bw pages printed",
    "total pages printed",
    "total sheets printed",
    "EFColorMode",
    "EFDuplex",
    "duplex printed",
    "isDuplex",
    "media size",
    "mediaSize",
    "media type",
    "mediaType",
    "num pages",
)

_MEDIA_TYPE_LABELS = {
    "plain": "Plain",
    "coatedmatteoffset": "Coated Matte/Satin",
    "coatedglossoffset": "Coated Gloss",
    "envelope": "Envelope",
    "highquality": "High Quality",
}

_WILDCARD_VALUES = frozenset({"", "any", "none", "def", "default", "auto"})
_TRAY_DIM_TOL_PT = 3.0


def fiery_api_configured() -> bool:
    """Return True when Fiery API host and credentials are configured."""
    host = str(
        getattr(settings, "FIERY_IP", "") or getattr(settings, "FIERY_HOST", "") or ""
    )
    password = str(getattr(settings, "FIERY_API_PASS", "") or "")
    api_key = str(getattr(settings, "FIERY_API_KEY", "") or "")
    return bool(host.strip() and (password.strip() or api_key.strip()))


# ── Job-list read-back & cost calculation ─────────────────────────────────────


@dataclass(frozen=True)
class JobFieryReadback:
    """Fiery print confirmation and cost summary for one PrintJob."""

    is_printed: bool = False
    printed_at: datetime | None = None
    fiery_state: str = ""
    sheets: int | None = None
    color_clicks: int = 0
    bw_clicks: int = 0
    copies: int | None = None
    is_duplex: bool | None = None
    paper_cost: Decimal | None = None
    click_cost: Decimal | None = None
    total_cost: Decimal | None = None
    paper_unknown: bool = False
    source: str = ""  # "fiery", "print_log", "job"

    @property
    def total_cost_display(self) -> str:
        if self.total_cost is None:
            return ""
        return fmt_cents(self.total_cost)

    @property
    def detail_summary(self) -> str:
        parts: list[str] = []
        if self.sheets:
            parts.append(f"{self.sheets} {'sht' if self.sheets == 1 else 'shts'}")
        if self.is_duplex is True:
            parts.append("2-sided")
        elif self.is_duplex is False and self.sheets:
            parts.append("1-sided")
        if self.paper_unknown and self.total_cost is not None:
            parts.append("clicks only")
        return " · ".join(parts)


def _fetch_fiery_jobs_raw(timeout: float = JOB_LIST_TIMEOUT) -> list[dict[str, Any]]:
    client = FieryClient.from_settings(timeout=timeout, allow_v4_login_fallback=False)
    with client:
        rows = client.list_jobs(params={"key[]": list(READBACK_JOB_FIELDS)})
    return [row for row in rows if isinstance(row, dict)]


def get_fiery_jobs_cached(
    *, timeout: float = JOB_LIST_TIMEOUT, use_cache: bool = True
) -> tuple[list[dict[str, Any]], bool]:
    """Return ``(fiery_rows, fiery_available)`` with short caching and fallback."""
    if not fiery_api_configured():
        return [], False

    if use_cache:
        try:
            cached = cache.get(JOB_LIST_CACHE_KEY)
        except Exception:
            cached = None
        if isinstance(cached, dict) and "ok" in cached and "rows" in cached:
            return cached["rows"], bool(cached["ok"])

    try:
        rows = _fetch_fiery_jobs_raw(timeout=timeout)
        payload = {"ok": True, "rows": rows}
        ttl = JOB_LIST_CACHE_TTL
    except Exception as exc:
        logger.debug("Fiery job-list read-back unavailable: %s", type(exc).__name__)
        payload = {"ok": False, "rows": []}
        ttl = JOB_LIST_ERROR_TTL

    if use_cache:
        try:
            cache.set(JOB_LIST_CACHE_KEY, payload, ttl)
        except Exception:
            logger.debug("Could not cache Fiery job-list read-back.")
    return payload["rows"], bool(payload["ok"])


def _title_keys(raw_title: str) -> tuple[str, ...]:
    cleaned = " ".join((raw_title or "").strip().lower().split())
    if not cleaned:
        return ()
    if cleaned.endswith(".pdf"):
        return (cleaned, cleaned[:-4].strip())
    return (cleaned, f"{cleaned}.pdf")


def _row_printed_info(row: dict[str, Any]) -> tuple[bool, datetime | None, str]:
    """Extract ``(is_printed, printed_at, fiery_state)`` from one Fiery row."""
    outcome, state = _classify_exact_job(row)
    done_dt = _parse_fiery_dt(
        _first_value(row, "timestamp done printing", "jobCompleteTime")
    )
    fallback_dt = _parse_fiery_dt(_first_value(row, "timestamp joblog"))
    copies_printed = _as_int(_first_value(row, "copies printed", "copiesPrinted"))
    total_pages = _as_int(_first_value(row, "total pages printed"))
    total_sheets = _as_int(_first_value(row, "total sheets printed"))
    total_color = _as_int(_first_value(row, "total color pages printed"))
    total_bw = _as_int(_first_value(row, "total bw pages printed"))

    has_output = any(
        (v is not None and v > 0)
        for v in (copies_printed, total_pages, total_sheets, total_color, total_bw)
    )
    if outcome == "error":
        return False, None, state
    if outcome == "printed":
        if has_output or done_dt is not None:
            return True, done_dt or fallback_dt, state
        # Explicitly completed row with zero counters (canceled/empty)
        if copies_printed == 0 or total_pages == 0:
            return False, None, state
        return True, done_dt or fallback_dt, state
    # Jobs held after printing (e.g. status="done ripping", pqm queue="hold")
    # still carry timestamp done printing and positive printed counts.
    if done_dt is not None and has_output:
        return True, done_dt, "printed"
    return False, None, state


def _row_sort_timestamp(row: dict[str, Any]) -> datetime:
    dt = _parse_fiery_dt(
        _first_value(
            row,
            "timestamp done printing",
            "timestamp joblog",
            "creation time",
        )
    )
    return dt or datetime.min.replace(tzinfo=UTC)


def _select_best_title_candidate(
    job, candidates: list[dict[str, Any]]
) -> dict[str, Any] | None:
    if not candidates:
        return None
    sent_at = getattr(job, "sent_at", None)
    filtered = candidates
    if sent_at is not None:
        floor = sent_at - CLOCK_SKEW
        after = []
        for row in candidates:
            created = _parse_fiery_dt(_first_value(row, "creation time"))
            done = _parse_fiery_dt(
                _first_value(row, "timestamp done printing", "timestamp joblog")
            )
            ts = done or created
            if ts is None or ts >= floor:
                after.append(row)
        filtered = after
        if not filtered:
            return None

    def _score(row: dict[str, Any]):
        is_printed, printed_at, _ = _row_printed_info(row)
        created = _parse_fiery_dt(_first_value(row, "creation time"))
        ref = created or printed_at
        if sent_at is not None and ref is not None:
            delta = abs((ref - sent_at).total_seconds())
        else:
            delta = float("inf")
        # Prefer printed rows; among those, closest to sent_at (or most recent).
        return (
            0 if is_printed else 1,
            delta,
            -_row_sort_timestamp(row).timestamp(),
        )

    return min(filtered, key=_score)


def _compute_cost_from_counts(
    *,
    sheets: int | None,
    color_clicks: int,
    bw_clicks: int,
    is_duplex: bool | None,
    paper_stock,
) -> tuple[Decimal | None, Decimal | None, Decimal | None, bool]:
    """Compute ``(paper_cost, click_cost, total_cost, paper_unknown)``."""
    effective_sheets = sheets if (sheets is not None and sheets > 0) else 0
    total_clicks = max(0, color_clicks) + max(0, bw_clicks)

    if effective_sheets <= 0 and total_clicks > 0:
        sides = 2 if is_duplex else 1
        effective_sheets = (total_clicks + sides - 1) // sides

    if effective_sheets <= 0 and total_clicks <= 0:
        return None, None, None, False

    if total_clicks > 0:
        click_cost = money(
            Decimal(max(0, color_clicks)) * COLOR_CLICK
            + Decimal(max(0, bw_clicks)) * BW_CLICK
        )
    else:
        sides = 2 if is_duplex else 1
        click_cost = money(Decimal(effective_sheets * sides) * COLOR_CLICK)

    price_per_sheet = paper_stock.price_per_sheet if paper_stock is not None else None
    if price_per_sheet is not None and price_per_sheet >= 0 and effective_sheets > 0:
        paper_cost = money(Decimal(effective_sheets) * price_per_sheet)
        paper_unknown = False
    else:
        paper_cost = None
        paper_unknown = True

    total_cost = click_cost + (paper_cost or Decimal("0"))
    return paper_cost, click_cost, total_cost, paper_unknown


def _resolve_job_paper_stock(
    job,
    *,
    stocks_by_id: dict[int, Any],
    active_sheet_stocks: list[Any],
    media_type: str = "",
    media_size: str = "",
):
    if getattr(job, "paper_stock_id", None):
        stock = stocks_by_id.get(job.paper_stock_id) or getattr(
            job, "paper_stock", None
        )
        if stock is not None:
            return stock
    spec = job.job_spec if isinstance(getattr(job, "job_spec", None), dict) else {}
    media = spec.get("media") if isinstance(spec.get("media"), dict) else {}
    spec_stock_id = media.get("paper_stock_id")
    if spec_stock_id and spec_stock_id in stocks_by_id:
        return stocks_by_id[spec_stock_id]
    product = getattr(job, "product", None)
    if product is not None and getattr(product, "default_paper_stock_id", None):
        stock = stocks_by_id.get(product.default_paper_stock_id) or getattr(
            product, "default_paper_stock", None
        )
        if stock is not None:
            return stock
    if media_type or media_size:
        return match_stock_from_media(media_type, media_size, active_sheet_stocks)
    return None


def _readback_from_fiery_row(
    job,
    row: dict[str, Any],
    *,
    stocks_by_id: dict[int, Any],
    active_sheet_stocks: list[Any],
) -> JobFieryReadback:
    is_printed, printed_at, state = _row_printed_info(row)
    if not is_printed:
        return JobFieryReadback(
            is_printed=False,
            printed_at=None,
            fiery_state=state,
            source="fiery",
        )

    copies = _as_int(
        _first_value(row, "copies printed", "copiesPrinted", "num copies", "copies")
    )
    if copies is not None and copies <= 0:
        copies = None

    total_color = _as_int(_first_value(row, "total color pages printed"))
    total_bw = _as_int(_first_value(row, "total bw pages printed"))
    if total_color is None:
        per_copy_color = _as_int(_first_value(row, "num color pages", "colorPages"))
        if per_copy_color is not None:
            total_color = per_copy_color * (copies or 1)
    if total_bw is None:
        per_copy_bw = _as_int(_first_value(row, "num bw pages", "bwPages"))
        if per_copy_bw is not None:
            total_bw = per_copy_bw * (copies or 1)

    color_clicks = max(total_color or 0, 0)
    bw_clicks = max(total_bw or 0, 0)

    duplex_raw = _first_value(row, "EFDuplex", "duplex printed")
    if duplex_raw is not None:
        is_duplex: bool | None = _parse_duplex(duplex_raw)
    elif row.get("isDuplex") is not None:
        is_duplex = bool(row.get("isDuplex"))
    else:
        is_duplex = bool(getattr(job, "is_double_sided", False))

    sheets = _as_int(_first_value(row, "total sheets printed"))
    total_pages = _as_int(_first_value(row, "total pages printed"))
    if (sheets is None or sheets <= 0) and (total_pages or color_clicks or bw_clicks):
        pages = (
            total_pages
            if (total_pages and total_pages > 0)
            else (color_clicks + bw_clicks)
        )
        sides = 2 if is_duplex else 1
        sheets = (pages + sides - 1) // sides

    # Infer 2-sided when sheets * 2 == total clicks (Fiery sometimes sets
    # duplex printed="No" even when EFDuplex is TopTop/TopBottom or vice versa).
    total_clicks = color_clicks + bw_clicks
    if sheets and sheets > 0 and total_clicks > sheets:
        is_duplex = True

    media_type = str(_first_value(row, "media type", "mediaType") or "")
    media_size = str(_first_value(row, "media size", "mediaSize") or "")
    stock = _resolve_job_paper_stock(
        job,
        stocks_by_id=stocks_by_id,
        active_sheet_stocks=active_sheet_stocks,
        media_type=media_type,
        media_size=media_size,
    )
    paper_cost, click_cost, total_cost, paper_unknown = _compute_cost_from_counts(
        sheets=sheets,
        color_clicks=color_clicks,
        bw_clicks=bw_clicks,
        is_duplex=is_duplex,
        paper_stock=stock,
    )
    return JobFieryReadback(
        is_printed=True,
        printed_at=printed_at or getattr(job, "printed_at", None),
        fiery_state=state,
        sheets=sheets if (sheets and sheets > 0) else None,
        color_clicks=color_clicks,
        bw_clicks=bw_clicks,
        copies=copies,
        is_duplex=is_duplex,
        paper_cost=paper_cost,
        click_cost=click_cost,
        total_cost=total_cost,
        paper_unknown=paper_unknown,
        source="fiery",
    )


def _readback_from_print_log(
    job,
    log,
    *,
    stocks_by_id: dict[int, Any],
    active_sheet_stocks: list[Any],
) -> JobFieryReadback:
    copies = max(int(log.copies or 1), 1)
    color_clicks = max(int(log.color_pages or 0), 0) * copies
    bw_clicks = max(int(log.bw_pages or 0), 0) * copies
    total_clicks = color_clicks + bw_clicks
    is_duplex = bool(log.duplex)
    sides = 2 if is_duplex else 1
    sheets = (total_clicks + sides - 1) // sides if total_clicks > 0 else None

    stock = None
    if getattr(log, "paper_stock_id", None):
        stock = stocks_by_id.get(log.paper_stock_id) or getattr(
            log, "paper_stock", None
        )
    if stock is None:
        stock = _resolve_job_paper_stock(
            job,
            stocks_by_id=stocks_by_id,
            active_sheet_stocks=active_sheet_stocks,
            media_type=log.media_type or "",
            media_size=log.media_size or "",
        )
    paper_cost, click_cost, total_cost, paper_unknown = _compute_cost_from_counts(
        sheets=sheets,
        color_clicks=color_clicks,
        bw_clicks=bw_clicks,
        is_duplex=is_duplex,
        paper_stock=stock,
    )
    return JobFieryReadback(
        is_printed=True,
        printed_at=log.printed_at,
        fiery_state="completed",
        sheets=sheets,
        color_clicks=color_clicks,
        bw_clicks=bw_clicks,
        copies=copies,
        is_duplex=is_duplex,
        paper_cost=paper_cost,
        click_cost=click_cost,
        total_cost=total_cost,
        paper_unknown=paper_unknown,
        source="print_log",
    )


def attach_fiery_readback(
    jobs: list[Any], *, use_cache: bool = True, timeout: float = JOB_LIST_TIMEOUT
) -> bool:
    """Attach ``job.fiery_readback`` to each PrintJob in *jobs*.

    Returns ``True`` when live Fiery data was reachable, ``False`` otherwise.
    Never raises: gracefully falls back to ``PrintLog`` / ``PrintJob`` fields
    when the Fiery is slow or unreachable.
    """
    if not jobs:
        return fiery_api_configured()

    from django.db.models import Q

    from apps.estimates.models import PaperStock
    from apps.tracking.models import PrintLog

    rows, fiery_available = get_fiery_jobs_cached(timeout=timeout, use_cache=use_cache)
    by_id: dict[str, dict[str, Any]] = {}
    by_title: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        fid = str(row.get("id") or "").strip()
        if fid:
            by_id[fid] = row
        for key in _title_keys(str(row.get("title") or "")):
            by_title.setdefault(key, []).append(row)

    # Preload PaperStocks once (small table) so cost resolution does zero N+1 queries.
    all_stocks = list(PaperStock.objects.all())
    stocks_by_id = {s.pk: s for s in all_stocks}
    active_sheet_stocks = [
        s
        for s in all_stocks
        if s.active
        and s.kind == PaperStock.Kind.SHEET
        and (s.fiery_pcmid or "").strip()
    ]

    # Collect IDs / titles for fallback PrintLog lookup in one query.
    from apps.jobs.services import compute_fiery_name

    def _effective_job_title(job) -> str:
        pjn = (getattr(job, "printer_job_name", "") or "").strip()
        if pjn:
            return pjn
        if getattr(job, "sent_at", None) is not None:
            return compute_fiery_name(job)
        return ""

    job_fiery_ids = {
        j.fiery_job_id.strip()
        for j in jobs
        if getattr(j, "fiery_job_id", "") and j.fiery_job_id.strip()
    }
    job_titles = {t for j in jobs if (t := _effective_job_title(j))}
    logs_by_id: dict[str, Any] = {}
    logs_by_title: dict[str, list[Any]] = {}
    if job_fiery_ids or job_titles:
        query = Q()
        if job_fiery_ids:
            query |= Q(fiery_job_id__in=job_fiery_ids)
        if job_titles:
            title_variants = set(job_titles)
            title_variants.update(
                f"{t}.pdf" for t in job_titles if not t.endswith(".pdf")
            )
            query |= Q(job_name__in=title_variants)
        for log in PrintLog.objects.filter(query).order_by("-printed_at"):
            if log.fiery_job_id and log.fiery_job_id not in logs_by_id:
                logs_by_id[log.fiery_job_id] = log
            for key in _title_keys(log.job_name):
                logs_by_title.setdefault(key, []).append(log)

    for job in jobs:
        fid = (getattr(job, "fiery_job_id", "") or "").strip()
        pjn = _effective_job_title(job)

        matched_row = by_id.get(fid) if fid else None
        if matched_row is None and pjn:
            candidates: list[dict[str, Any]] = []
            seen_ids: set[int] = set()
            for key in _title_keys(pjn):
                for candidate in by_title.get(key, ()):
                    if id(candidate) not in seen_ids:
                        seen_ids.add(id(candidate))
                        candidates.append(candidate)
            matched_row = _select_best_title_candidate(job, candidates)

        if matched_row is not None:
            job.fiery_readback = _readback_from_fiery_row(
                job,
                matched_row,
                stocks_by_id=stocks_by_id,
                active_sheet_stocks=active_sheet_stocks,
            )
            continue

        # Fallback 1: PrintLog table
        matched_log = logs_by_id.get(fid) if fid else None
        if matched_log is None and pjn:
            log_candidates: list[Any] = []
            for key in _title_keys(pjn):
                log_candidates.extend(logs_by_title.get(key, ()))
            if log_candidates:
                sent_at = getattr(job, "sent_at", None)
                if sent_at is not None:
                    floor = sent_at - CLOCK_SKEW
                    after = [lc for lc in log_candidates if lc.printed_at >= floor]
                    matched_log = (
                        min(
                            after,
                            key=lambda lc: abs(
                                (lc.printed_at - sent_at).total_seconds()
                            ),
                        )
                        if after
                        else None
                    )
                else:
                    matched_log = log_candidates[0]

        if matched_log is not None:
            job.fiery_readback = _readback_from_print_log(
                job,
                matched_log,
                stocks_by_id=stocks_by_id,
                active_sheet_stocks=active_sheet_stocks,
            )
            continue

        # Fallback 2: PrintJob's own stored printed_at / impressions
        if getattr(job, "printed_at", None) is not None or job.status == "printed":
            impressions = getattr(job, "impressions", None) or 0
            is_duplex = bool(getattr(job, "is_double_sided", False))
            sides = 2 if is_duplex else 1
            sheets = (impressions + sides - 1) // sides if impressions > 0 else None
            stock = _resolve_job_paper_stock(
                job,
                stocks_by_id=stocks_by_id,
                active_sheet_stocks=active_sheet_stocks,
            )
            paper_cost, click_cost, total_cost, paper_unknown = (
                _compute_cost_from_counts(
                    sheets=sheets,
                    color_clicks=impressions,
                    bw_clicks=0,
                    is_duplex=is_duplex,
                    paper_stock=stock,
                )
            )
            job.fiery_readback = JobFieryReadback(
                is_printed=True,
                printed_at=job.printed_at,
                fiery_state="printed",
                sheets=sheets,
                color_clicks=impressions,
                bw_clicks=0,
                is_duplex=is_duplex,
                paper_cost=paper_cost,
                click_cost=click_cost,
                total_cost=total_cost,
                paper_unknown=paper_unknown,
                source="job",
            )
        else:
            job.fiery_readback = JobFieryReadback()

    return fiery_available


# ── Tray media availability checks ────────────────────────────────────────────


@dataclass(frozen=True)
class LoadedTray:
    """One paper tray reported by the Fiery consumables endpoint."""

    name: str
    label: str
    level: int | None
    pcmid: str
    dimensions: tuple[float, float] | None
    media_type: str
    media_weight: str
    media_color: str
    page_size: str
    stock_name: str = ""

    @property
    def is_empty(self) -> bool:
        return self.level is not None and self.level <= 0

    @property
    def short_label(self) -> str:
        """Compact one-line summary for overlay badges on the tray diagram."""
        level_text = f"{self.level}%" if self.level is not None else ""
        if self.stock_name:
            name = self.stock_name
        else:
            parts: list[str] = []
            if self.dimensions:
                w = round(min(self.dimensions) / 72.0, 2)
                h = round(max(self.dimensions) / 72.0, 2)
                w_s = f"{w:.2f}".rstrip("0").rstrip(".")
                h_s = f"{h:.2f}".rstrip("0").rstrip(".")
                parts.append(f"{w_s}×{h_s}")
            elif self.page_size and self.page_size.lower() != "custom":
                parts.append(self.page_size)
            if self.media_type:
                norm = _normalize_media_type(self.media_type)
                parts.append(_MEDIA_TYPE_LABELS.get(norm, self.media_type))
            name = " ".join(parts) if parts else "Unknown"
        return f"{name} {level_text}".strip()

    @property
    def display_description(self) -> str:
        """Human-friendly summary of what is loaded in this tray."""
        level_text = f" ({self.level}%)" if self.level is not None else ""
        if self.stock_name:
            return f"{self.label}: {self.stock_name}{level_text}"
        parts: list[str] = []
        if self.dimensions:
            w = round(min(self.dimensions) / 72.0, 2)
            h = round(max(self.dimensions) / 72.0, 2)
            w_s = f"{w:.2f}".rstrip("0").rstrip(".")
            h_s = f"{h:.2f}".rstrip("0").rstrip(".")
            parts.append(f"{w_s}×{h_s}")
        elif self.page_size and self.page_size.lower() != "custom":
            parts.append(self.page_size)
        if self.media_type:
            norm = _normalize_media_type(self.media_type)
            parts.append(_MEDIA_TYPE_LABELS.get(norm, self.media_type))
        if self.media_weight:
            parts.append(f"{self.media_weight.replace('_', '–')} gsm")
        summary = " ".join(parts) if parts else "Unknown media"
        return f"{self.label}: {summary}{level_text}"


@dataclass(frozen=True)
class TrayCheckResult:
    """Outcome of checking whether a job's requested paper is loaded in trays."""

    status: str  # "loaded", "missing", "empty", "unavailable", "skipped"
    requested_paper: str = ""
    requested_pcmid: str = ""
    matched_trays: tuple[LoadedTray, ...] = ()
    all_trays: tuple[LoadedTray, ...] = ()
    warning: str = ""
    info: str = ""

    @property
    def has_warning(self) -> bool:
        return bool(self.warning)


def _find_trays_raw(payload: Any) -> list[dict[str, Any]]:
    """Locate the trays list inside Fiery v1 or v5 consumables envelopes."""
    if isinstance(payload, dict):
        trays = payload.get("trays")
        if isinstance(trays, list):
            return [t for t in trays if isinstance(t, dict)]
        for key in ("item", "data", "result"):
            if key in payload:
                found = _find_trays_raw(payload[key])
                if found:
                    return found
        items = payload.get("items")
        if isinstance(items, list):
            for entry in items:
                found = _find_trays_raw(entry)
                if found:
                    return found
    elif isinstance(payload, list):
        for entry in payload:
            found = _find_trays_raw(entry)
            if found:
                return found
    return []


def parse_fiery_trays(
    payload: Any, *, stocks_by_pcmid: dict[str, str] | None = None
) -> list[LoadedTray]:
    """Parse Fiery consumables payload into a list of :class:`LoadedTray`."""
    lookup = stocks_by_pcmid or {}
    parsed: list[LoadedTray] = []
    for entry in _find_trays_raw(payload):
        name = str(entry.get("name") or "").strip()
        label = str(entry.get("i18n") or name or "Tray").strip()
        level = _as_int(entry.get("level"))
        raw_pcmid = entry.get("pcmid")
        pcmid = str(raw_pcmid).strip() if raw_pcmid not in (None, "") else ""

        dims_raw = entry.get("dimensions")
        dims: tuple[float, float] | None = None
        if isinstance(dims_raw, list | tuple) and len(dims_raw) >= 2:
            try:
                w, h = float(dims_raw[0]), float(dims_raw[1])
                if w > 0 and h > 0:
                    dims = (w, h)
            except (TypeError, ValueError):
                dims = None

        attrs = entry.get("attributes")
        if not isinstance(attrs, dict):
            attrs = {}

        parsed.append(
            LoadedTray(
                name=name or label,
                label=label,
                level=level,
                pcmid=pcmid,
                dimensions=dims,
                media_type=str(attrs.get("EFMediaType") or "").strip(),
                media_weight=str(attrs.get("EFMediaWeight") or "").strip(),
                media_color=str(attrs.get("EFMediaColor") or "").strip(),
                page_size=str(attrs.get("PageSize") or "").strip(),
                stock_name=lookup.get(pcmid, "") if pcmid else "",
            )
        )
    return parsed


def _fetch_consumables_raw(timeout: float = TRAYS_TIMEOUT) -> Any:
    """Fetch the raw consumables payload through the pooled client.

    The pooled client stays authenticated between calls, so a cache miss
    costs one GET instead of a fresh login/fetch/logout cycle per consumer.
    """
    client = get_pooled_fiery_client()
    return client.list_consumables(timeout=timeout)


def get_consumables_payload_cached(
    *, timeout: float = TRAYS_TIMEOUT, use_cache: bool = True
) -> tuple[Any, bool]:
    """Return ``(raw_payload, ok)`` for ``GET /live/api/v5/consumables``.

    Single shared cache entry for both the tray status reader and the sidebar
    toner meters (they parse different views of the same payload). ``use_cache=False``
    forces a fresh fetch and still updates the shared cache.
    """
    if not fiery_api_configured():
        return None, False

    if use_cache:
        try:
            cached = cache.get(CONSUMABLES_CACHE_KEY)
        except Exception:
            cached = None
        if isinstance(cached, dict) and "ok" in cached and "payload" in cached:
            return cached["payload"], bool(cached["ok"])

    try:
        raw_payload = _fetch_consumables_raw(timeout=timeout)
        cache_entry = {"ok": True, "payload": raw_payload}
        ttl = CONSUMABLES_CACHE_TTL
    except Exception as exc:
        logger.debug("Fiery consumables query unavailable: %s", type(exc).__name__)
        cache_entry = {"ok": False, "payload": None}
        ttl = CONSUMABLES_ERROR_TTL

    try:
        cache.set(CONSUMABLES_CACHE_KEY, cache_entry, ttl)
    except Exception:
        logger.debug("Could not cache Fiery consumables payload.")

    return cache_entry["payload"], bool(cache_entry["ok"])


def get_fiery_trays_cached(
    *, timeout: float = TRAYS_TIMEOUT, use_cache: bool = True
) -> tuple[list[LoadedTray], bool]:
    """Return ``(trays, available)`` parsed from the shared consumables payload."""
    payload, ok = get_consumables_payload_cached(timeout=timeout, use_cache=use_cache)
    if not ok or payload is None:
        return [], False
    return parse_fiery_trays(payload, stocks_by_pcmid=_stock_names_by_pcmid()), True


def _stock_names_by_pcmid() -> dict[str, str]:
    from apps.estimates.models import PaperStock

    mapping: dict[str, str] = {}
    rows = (
        PaperStock.objects.exclude(fiery_pcmid="")
        .order_by("-active", "id")
        .values_list("fiery_pcmid", "name")
    )
    for pcmid, name in rows:
        key = str(pcmid or "").strip()
        if key and key not in mapping:
            mapping[key] = name
    return mapping


def _dims_close(
    first: tuple[float, float] | None, second: tuple[float, float] | None
) -> bool:
    if first is None or second is None:
        return False
    a = sorted((float(first[0]), float(first[1])))
    b = sorted((float(second[0]), float(second[1])))
    return abs(a[0] - b[0]) <= _TRAY_DIM_TOL_PT and abs(a[1] - b[1]) <= _TRAY_DIM_TOL_PT


def _tray_matches_media(
    tray: LoadedTray,
    *,
    pcmid: str,
    media_type: str,
    media_weight: str,
    media_color: str,
    print_size: str,
    sheet_dims: tuple[float, float] | None,
) -> bool:
    """Return True if *tray* holds the requested paper media.

    1. Exact ``pcmid`` match wins immediately.
    2. Otherwise, falls back to matching sheet dimensions / page size plus
       Fiery media type, weight bucket, and non-conflicting color (handling
       trays without a linked catalog pcmid or LEF/SEF catalog variants).
    """
    if pcmid and tray.pcmid and tray.pcmid == pcmid:
        return True

    # Dimension or print-size check
    size_ok = False
    if sheet_dims is not None and tray.dimensions is not None:
        size_ok = _dims_close(sheet_dims, tray.dimensions)
    if not size_ok and print_size and tray.page_size:
        req_size = _normalize_print_size(print_size)
        tray_size = _normalize_print_size(tray.page_size)
        if req_size and tray_size and tray_size != "custom":
            size_ok = req_size == tray_size
    if not size_ok:
        return False

    # Media type must match when specified on the requested stock.
    req_type = _normalize_media_type(media_type)
    tray_type = _normalize_media_type(tray.media_type)
    if req_type and req_type not in _WILDCARD_VALUES:
        if not tray_type or tray_type in _WILDCARD_VALUES or tray_type != req_type:
            return False

    # Media weight bucket must match when specified on both sides.
    req_weight = media_weight.strip().lower()
    tray_weight = tray.media_weight.strip().lower()
    if req_weight and req_weight not in _WILDCARD_VALUES:
        if (
            not tray_weight
            or tray_weight in _WILDCARD_VALUES
            or tray_weight != req_weight
        ):
            return False

    # Media color must not conflict when neither side is Any/default.
    req_color = media_color.strip().lower()
    tray_color = tray.media_color.strip().lower()
    if (
        req_color
        and req_color not in _WILDCARD_VALUES
        and tray_color
        and tray_color not in _WILDCARD_VALUES
        and req_color != tray_color
    ):
        return False

    return True


def _extract_requested_media(job, job_spec=None) -> dict[str, Any] | None:
    """Gather paper identity fields from *job_spec* or *job*'s PaperStock."""
    media = getattr(job_spec, "media", None) if job_spec is not None else None
    stock = getattr(job, "paper_stock", None)
    if stock is None:
        product = getattr(job, "product", None)
        if product is not None:
            stock = getattr(product, "default_paper_stock", None)

    if media is None and isinstance(getattr(job, "job_spec", None), dict):
        raw_media = job.job_spec.get("media")
        if isinstance(raw_media, dict) and raw_media:
            from apps.impose.jobspec import MediaSpec

            media = MediaSpec.from_dict(raw_media)

    if media is None and stock is None:
        return None

    name = (
        (getattr(media, "paper_stock_name", "") or "")
        or (getattr(stock, "name", "") or "")
        or (getattr(media, "catalog_name", "") or "")
    ).strip()
    pcmid = (
        (getattr(media, "pcmid", "") or "") or (getattr(stock, "fiery_pcmid", "") or "")
    ).strip()
    media_type = (
        (getattr(media, "media_type", "") or "")
        or (getattr(stock, "fiery_media_type", "") or "")
    ).strip()
    media_weight = (
        (getattr(media, "media_weight", "") or "")
        or (getattr(stock, "fiery_media_weight", "") or "")
    ).strip()
    media_color = (
        (getattr(media, "media_color", "") or "")
        or (getattr(stock, "fiery_media_color", "") or "")
    ).strip()
    print_size = (
        (getattr(media, "print_size", "") or "")
        or (getattr(stock, "fiery_print_size", "") or "")
    ).strip()

    sw = getattr(media, "sheet_width_pt", None) or getattr(stock, "sheet_width", None)
    sh = getattr(media, "sheet_height_pt", None) or getattr(stock, "sheet_height", None)
    sheet_dims: tuple[float, float] | None = None
    if sw and sh:
        try:
            sheet_dims = (float(sw), float(sh))
        except (TypeError, ValueError):
            sheet_dims = None

    if not (name or pcmid or media_type or sheet_dims):
        return None
    return {
        "name": name or f"Catalog #{pcmid}" if pcmid else "Requested paper",
        "pcmid": pcmid,
        "media_type": media_type,
        "media_weight": media_weight,
        "media_color": media_color,
        "print_size": print_size,
        "sheet_dims": sheet_dims,
    }


def check_job_paper_in_trays(
    job,
    *,
    job_spec=None,
    use_cache: bool = True,
    timeout: float = TRAYS_TIMEOUT,
) -> TrayCheckResult:
    """Check whether *job*'s requested paper is loaded in an available Fiery tray."""
    requested = _extract_requested_media(job, job_spec=job_spec)
    if requested is None:
        return TrayCheckResult(status="skipped")

    trays, available = get_fiery_trays_cached(timeout=timeout, use_cache=use_cache)
    req_name = requested["name"]
    req_pcmid = requested["pcmid"]

    if not available:
        return TrayCheckResult(
            status="unavailable",
            requested_paper=req_name,
            requested_pcmid=req_pcmid,
            warning=(
                f"Could not confirm loaded printer trays (Fiery API unavailable). "
                f"Verify {req_name} is loaded before printing."
            ),
        )

    matched_loaded: list[LoadedTray] = []
    matched_empty: list[LoadedTray] = []
    for tray in trays:
        if _tray_matches_media(
            tray,
            pcmid=req_pcmid,
            media_type=requested["media_type"],
            media_weight=requested["media_weight"],
            media_color=requested["media_color"],
            print_size=requested["print_size"],
            sheet_dims=requested["sheet_dims"],
        ):
            if tray.is_empty:
                matched_empty.append(tray)
            else:
                matched_loaded.append(tray)

    if matched_loaded:
        tray_text = ", ".join(
            f"{t.label}" + (f" ({t.level}%)" if t.level is not None else "")
            for t in matched_loaded
        )
        return TrayCheckResult(
            status="loaded",
            requested_paper=req_name,
            requested_pcmid=req_pcmid,
            matched_trays=tuple(matched_loaded),
            all_trays=tuple(trays),
            info=f"Loaded in {tray_text}",
        )

    loaded_summary = (
        "; ".join(t.display_description for t in trays)
        if trays
        else "no trays reported"
    )
    if matched_empty:
        empty_names = ", ".join(t.label for t in matched_empty)
        return TrayCheckResult(
            status="empty",
            requested_paper=req_name,
            requested_pcmid=req_pcmid,
            matched_trays=tuple(matched_empty),
            all_trays=tuple(trays),
            warning=(
                f"Paper tray empty: {req_name} is assigned to {empty_names}, "
                f"but the tray is at 0%. Load paper before printing. "
                f"Current trays: {loaded_summary}."
            ),
        )

    return TrayCheckResult(
        status="missing",
        requested_paper=req_name,
        requested_pcmid=req_pcmid,
        all_trays=tuple(trays),
        warning=(
            f"Paper not loaded in printer: this job requests {req_name}, "
            f"which is not loaded in any available tray. "
            f"Loaded trays: {loaded_summary}."
        ),
    )
