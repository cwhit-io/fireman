"""Read-only Fiery paper catalog sync and shadow comparison.

Uses :meth:`apps.routing.fiery_api.FieryClient.list_paper_catalog` (never a
direct ``/live/api`` call). Matching is deliberately conservative: a
PaperStock only receives press identity fields when one local stock and one
catalog entry match each other unambiguously. Local pricing/identity fields
are never overwritten, and no rows are created or deleted.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation

from django.core.cache import cache
from django.utils import timezone

from .models import PaperStock, parse_catalog_dimension

POINTS_PER_INCH = 72.0
DIMENSION_TOLERANCE = 1.0
CATALOG_CACHE_KEY = "fiery:papercatalog:raw"
CATALOG_CACHE_TTL = 600

# Fields the catalog sync may write. Local pricing fields are never included.
FIERY_IDENTITY_FIELDS = (
    "fiery_pcmid",
    "fiery_catalog_name",
    "fiery_media_type",
    "fiery_media_weight",
    "fiery_weight_gsm",
    "fiery_media_color",
    "fiery_print_size",
    "fiery_dimension",
    "fiery_ppd_settings",
    "fiery_synced_at",
    "sheet_width",
    "sheet_height",
    "updated_at",
)


class PaperCatalogUnavailable(RuntimeError):
    """The Fiery paper catalog could not be read (and no cache is available)."""


def _catalog_dimension_label(dimension: str) -> str:
    dims = parse_catalog_dimension(dimension)
    if dims is None:
        return str(dimension or "")
    return f"{dims[0]:g} x {dims[1]:g} pt"


_COLOR_WORDS = (
    "white",
    "canary",
    "gray",
    "grey",
    "salmon",
    "lavender",
    "ivory",
    "gold",
    "pink",
    "blue",
    "green",
    "yellow",
    "red",
    "orange",
    "purple",
    "cream",
)


@dataclass(frozen=True)
class CatalogEntry:
    id: str
    pcmid: str
    name: str
    unique_name: str
    media_type: str
    media_weight: str
    media_color: str
    print_size: str
    weight_gsm: Decimal | None
    dimension: str
    width_pt: float | None
    height_pt: float | None
    kind: str
    weight_lb: int | None
    paper_class: str | None
    finish: str | None
    color: str
    envelope_token: str | None
    ppd_settings: dict

    def summary(self) -> dict:
        return {
            "catalog_id": self.id,
            "pcmid": self.pcmid,
            "name": self.name,
            "kind": self.kind,
            "media_type": self.media_type,
            "media_weight": self.media_weight,
            "media_color": self.media_color,
            "print_size": self.print_size,
            "weight_gsm": str(self.weight_gsm) if self.weight_gsm is not None else "",
            "dimension": self.dimension,
            "finish": self.finish or "",
            "paper_class": self.paper_class or "",
            "color": self.color,
            "ppd_settings": dict(self.ppd_settings),
        }


@dataclass(frozen=True)
class LocalStockProfile:
    key: str
    name: str
    kind: str
    width_pt: float | None
    height_pt: float | None
    weight_lb: int | None
    paper_class: str | None
    finish: str | None
    color: str
    envelope_token: str | None

    def summary(self) -> dict:
        return {
            "stock_key": self.key,
            "name": self.name,
            "kind": self.kind,
            "dimension": _dimension_label(self.width_pt, self.height_pt),
            "weight_lb": self.weight_lb,
            "paper_class": self.paper_class or "",
            "finish": self.finish or "",
            "color": self.color,
        }


def _first_text(*values) -> str:
    for value in values:
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _decimal(value) -> Decimal | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError):
        return None


def _float(value) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


def _parse_dimensions(dimension: str) -> tuple[float | None, float | None]:
    parts = str(dimension or "").replace(",", " ").split()
    if len(parts) < 2:
        return None, None
    return _float(parts[0]), _float(parts[1])


def _extract_weight_lb(text: str) -> int | None:
    match = re.search(r"(\d{2,3})\s*#", str(text or ""))
    if not match:
        return None
    return int(match.group(1))


def _extract_color(text: str) -> str:
    lower = str(text or "").lower()
    for word in _COLOR_WORDS:
        if re.search(rf"\b{word}\b", lower):
            return "gray" if word == "grey" else word
    return "white"


def _extract_paper_class(text: str) -> str | None:
    lower = str(text or "").lower()
    if "cover" in lower:
        return "cover"
    if "text" in lower:
        return "text"
    return None


def _extract_local_finish(text: str) -> str | None:
    lower = str(text or "").lower()
    if "gloss" in lower:
        return "gloss"
    if "satin" in lower or "silk" in lower:
        return "satin"
    if any(
        word in lower for word in ("opaque", "offset", "copy paper", "wove", "lynx")
    ):
        return "plain"
    return None


def _extract_catalog_finish(media_type: str, name: str) -> str | None:
    media = str(media_type or "").lower()
    lower = str(name or "").lower()
    if "coatedglossoffset" in media or "_gloss" in lower:
        return "gloss"
    if "coatedmatteoffset" in media or "_satin" in lower:
        return "satin"
    if media == "plain" or "_plain" in lower:
        return "plain"
    if media == "highquality" or "_fine" in lower:
        return "fine"
    return None


def _extract_catalog_class(name: str) -> str | None:
    lower = str(name or "").lower()
    if "_cover_" in lower or lower.endswith("_cover") or " cover" in lower:
        return "cover"
    if "_text_" in lower or lower.endswith("_text") or " text" in lower:
        return "text"
    return None


def _envelope_token(text: str) -> str | None:
    lower = str(text or "").lower()
    match = re.search(r"#\s*(\d+(?:\s*-\s*\d+/\d+)?)", lower)
    if match:
        return "#" + re.sub(r"\s+", "", match.group(1))
    match = re.search(r"(?<![a-z])a[\s_-]?(\d+)\b", lower)
    if match:
        return "a" + match.group(1)
    return None


def _dimension_label(width, height) -> str:
    if width is None or height is None:
        return ""
    return f"{float(width):g} {float(height):g}"


def parse_catalog_entry(raw: dict) -> CatalogEntry:
    """Normalize one raw Fiery paper catalog JSON object."""
    raw = raw if isinstance(raw, dict) else {}
    ppd = raw.get("ppd_settings") if isinstance(raw.get("ppd_settings"), dict) else {}
    raw_id = _first_text(raw.get("id"), ppd.get("EFPCMID"))
    pcmid = _first_text(ppd.get("EFPCMID"), raw.get("id"))
    name = _first_text(raw.get("name"), ppd.get("EFPCName"))
    media_type = _first_text(ppd.get("EFMediaType"), raw.get("MediaType"))
    media_weight = _first_text(ppd.get("EFMediaWeight"))
    media_color = _first_text(ppd.get("EFMediaColor"), raw.get("MediaColorName"))
    print_size = _first_text(ppd.get("EFPrintSize"))
    dimension = _first_text(raw.get("Dimension"), raw.get("CustomDimension"))
    width_pt, height_pt = _parse_dimensions(dimension)
    kind = (
        "envelope"
        if media_type.lower() == "envelope" or name.lower().startswith("envelope")
        else "sheet"
    )
    return CatalogEntry(
        id=raw_id,
        pcmid=pcmid,
        name=name,
        unique_name=_first_text(raw.get("UniqueName")),
        media_type=media_type,
        media_weight=media_weight,
        media_color=media_color,
        print_size=print_size,
        weight_gsm=_decimal(raw.get("Weight")),
        dimension=dimension,
        width_pt=width_pt,
        height_pt=height_pt,
        kind=kind,
        weight_lb=_extract_weight_lb(name),
        paper_class=_extract_catalog_class(name),
        finish=_extract_catalog_finish(media_type, name),
        color=media_color.lower() or "white",
        envelope_token=_envelope_token(name),
        ppd_settings=dict(ppd),
    )


def analyze_stock(stock: PaperStock) -> LocalStockProfile:
    width_pt = height_pt = None
    if stock.sheet_width is not None and stock.sheet_height is not None:
        width_pt = float(stock.sheet_width)
        height_pt = float(stock.sheet_height)
    return LocalStockProfile(
        key=stock.key,
        name=stock.name,
        kind=stock.kind,
        width_pt=width_pt,
        height_pt=height_pt,
        weight_lb=_extract_weight_lb(stock.name),
        paper_class=_extract_paper_class(stock.name),
        finish=_extract_local_finish(stock.name),
        color=_extract_color(stock.name),
        envelope_token=_envelope_token(stock.name),
    )


def _dims_equal(a_w, a_h, b_w, b_h) -> bool:
    if None in (a_w, a_h, b_w, b_h):
        return False
    a = sorted((float(a_w), float(a_h)))
    b = sorted((float(b_w), float(b_h)))
    return (
        abs(a[0] - b[0]) <= DIMENSION_TOLERANCE
        and abs(a[1] - b[1]) <= DIMENSION_TOLERANCE
    )


def _identity_mismatches(stock: LocalStockProfile, entry: CatalogEntry) -> list[str]:
    """Return mismatches against exact identity rules (empty == candidate)."""
    mismatches: list[str] = []
    if stock.kind != entry.kind:
        mismatches.append(f"kind {stock.kind} vs {entry.kind}")
        return mismatches

    if stock.color != entry.color:
        mismatches.append(f"color {stock.color} vs {entry.color}")

    if stock.kind == "envelope":
        if not stock.envelope_token or not entry.envelope_token:
            mismatches.append("envelope size token missing")
        elif stock.envelope_token != entry.envelope_token:
            mismatches.append(
                f"envelope size {stock.envelope_token} vs {entry.envelope_token}"
            )
        return mismatches

    if not _dims_equal(
        stock.width_pt, stock.height_pt, entry.width_pt, entry.height_pt
    ):
        mismatches.append(
            "dimensions "
            f"{_dimension_label(stock.width_pt, stock.height_pt) or 'unknown'} vs "
            f"{_dimension_label(entry.width_pt, entry.height_pt) or 'unknown'}"
        )
    if stock.weight_lb is None or entry.weight_lb is None:
        mismatches.append("weight missing")
    elif stock.weight_lb != entry.weight_lb:
        mismatches.append(f"weight {stock.weight_lb}# vs {entry.weight_lb}#")
    if (
        stock.paper_class is not None
        and entry.paper_class is not None
        and stock.paper_class != entry.paper_class
    ):
        mismatches.append(f"paper class {stock.paper_class} vs {entry.paper_class}")
    if (
        stock.finish is not None
        and entry.finish is not None
        and stock.finish != entry.finish
    ):
        mismatches.append(f"finish {stock.finish} vs {entry.finish}")
    return mismatches


def _possible_candidates(
    stock: LocalStockProfile,
    entries: list[CatalogEntry],
    *,
    limit: int = 3,
) -> list[dict]:
    """Near-miss candidates for an unmatched stock, ranked by mismatch count."""
    ranked: list[tuple[int, CatalogEntry, list[str]]] = []
    for entry in entries:
        if entry.kind != stock.kind:
            continue
        mismatches = _identity_mismatches(stock, entry)
        if stock.kind == "sheet":
            # Only same-sheet-size stocks are useful as candidates.
            if not _dims_equal(
                stock.width_pt, stock.height_pt, entry.width_pt, entry.height_pt
            ):
                continue
        else:
            if (
                stock.envelope_token
                and entry.envelope_token
                and stock.envelope_token != entry.envelope_token
            ):
                continue
        if not mismatches:
            continue
        ranked.append((len(mismatches), entry, mismatches))
    ranked.sort(key=lambda item: (item[0], item[1].id, item[1].name))
    return [
        {**entry.summary(), "reasons": mismatches}
        for _, entry, mismatches in ranked[:limit]
    ]


def build_match_report(stocks: list[PaperStock], catalog: list[dict]) -> dict:
    """Compare local PaperStock rows against raw Fiery catalog entries."""
    parsed = [parse_catalog_entry(raw) for raw in catalog]
    parsed_by_id = {entry.id: entry for entry in parsed}

    profiles = {stock.key: analyze_stock(stock) for stock in stocks}
    exact_by_stock: dict[str, list[CatalogEntry]] = {}
    exact_stocks_by_entry: dict[str, list[str]] = defaultdict(list)
    for key, profile in profiles.items():
        matches = [
            entry for entry in parsed if not _identity_mismatches(profile, entry)
        ]
        exact_by_stock[key] = matches
        for entry in matches:
            exact_stocks_by_entry[entry.id].append(key)

    matched: list[dict] = []
    ambiguous: list[dict] = []
    unmatched_stocks: list[dict] = []
    matched_entry_ids: set[str] = set()
    ambiguous_entry_ids: set[str] = set()

    for key in sorted(profiles):
        profile = profiles[key]
        candidates = exact_by_stock[key]
        if len(candidates) == 1 and len(exact_stocks_by_entry[candidates[0].id]) == 1:
            entry = candidates[0]
            matched_entry_ids.add(entry.id)
            matched.append(
                {
                    "stock_key": key,
                    "stock_name": profile.name,
                    "catalog_id": entry.id,
                    "pcmid": entry.pcmid,
                    "catalog_name": entry.name,
                    "identity": {
                        "dimension": _dimension_label(
                            profile.width_pt, profile.height_pt
                        ),
                        "weight_lb": profile.weight_lb,
                        "finish": profile.finish or "",
                        "paper_class": profile.paper_class or "",
                        "color": profile.color,
                    },
                }
            )
        elif candidates:
            for entry in candidates:
                ambiguous_entry_ids.add(entry.id)
            if len(candidates) > 1:
                reason = "Multiple catalog entries match this local stock."
            else:
                others = [
                    other
                    for other in exact_stocks_by_entry[candidates[0].id]
                    if other != key
                ]
                reason = "Catalog entry matches multiple local stocks: " + ", ".join(
                    sorted(others)
                )
            ambiguous.append(
                {
                    **profile.summary(),
                    "reason": reason,
                    "candidates": [
                        {
                            **entry.summary(),
                            "reasons": ["exact identity match"],
                        }
                        for entry in sorted(candidates, key=lambda e: (e.id, e.name))
                    ],
                }
            )
        else:
            unmatched_stocks.append(
                {
                    **profile.summary(),
                    "possible_candidates": _possible_candidates(profile, parsed),
                }
            )

    possible_stocks_by_entry: dict[str, set[str]] = defaultdict(set)
    for item in unmatched_stocks:
        for candidate in item["possible_candidates"]:
            possible_stocks_by_entry[candidate["catalog_id"]].add(item["stock_key"])
    for item in ambiguous:
        for candidate in item["candidates"]:
            possible_stocks_by_entry[candidate["catalog_id"]].add(item["stock_key"])

    unmatched_catalog: list[dict] = []
    for entry in sorted(parsed, key=lambda e: (e.id, e.name)):
        if entry.id in matched_entry_ids:
            continue
        unmatched_catalog.append(
            {
                **entry.summary(),
                "status": (
                    "ambiguous_candidate"
                    if entry.id in ambiguous_entry_ids
                    else "unmatched"
                ),
                "possible_stocks": sorted(possible_stocks_by_entry.get(entry.id, ())),
            }
        )

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "summary": {
            "paper_stocks": len(stocks),
            "catalog_entries": len(parsed),
            "matched_pairs": len(matched),
            "ambiguous_stocks": len(ambiguous),
            "unmatched_stocks": len(unmatched_stocks),
            "matched_catalog_entries": len(matched),
            "unmatched_catalog_entries": len(parsed) - len(matched),
        },
        "matched": matched,
        "ambiguous": ambiguous,
        "unmatched_stocks": unmatched_stocks,
        "unmatched_catalog": unmatched_catalog,
        "_entries": {entry.id: entry for entry in parsed_by_id.values()},
    }


def _pricing_mismatches(stocks: list[PaperStock]) -> dict:
    """Shadow-check local PaperStock pricing against the frozen rate sheet."""
    from .rate_sheet import load_rate_sheet

    rate_sheet = load_rate_sheet()
    stock_rows = {stock.key: stock for stock in stocks}
    pricing = {item["key"]: item for item in rate_sheet}
    mismatches: list[dict] = []
    for key, item in pricing.items():
        row = stock_rows.get(key)
        if row is None:
            mismatches.append({"key": key, "problem": "missing PaperStock row"})
            continue
        fields: list[str] = []
        if row.name != item["name"]:
            fields.append("name")
        if row.kind != item["kind"]:
            fields.append("kind")
        expected_price = item["price_per_m"]
        if row.price_per_m != expected_price:
            fields.append("price_per_m")
        if (row.cmp_item or "") != (item.get("cmp_item") or ""):
            fields.append("cmp_item")
        if bool(row.core) != bool(item.get("core")):
            fields.append("core")
        if row.carton != item.get("carton"):
            fields.append("carton")
        if (row.notes or "") != (item.get("note") or ""):
            fields.append("notes")
        if fields:
            mismatches.append(
                {"key": key, "problem": "field mismatch", "fields": fields}
            )
    extra = sorted(set(stock_rows) - set(pricing))
    return {
        "pricing_stocks": len(pricing),
        "paper_stocks": len(stock_rows),
        "missing": [m for m in mismatches if m["problem"] != "field mismatch"],
        "field_mismatches": [m for m in mismatches if m["problem"] == "field mismatch"],
        "extra_paper_stocks": extra,
    }


def fetch_paper_catalog(client=None) -> list[dict]:
    """Fetch the paper catalog through the existing Fiery client method."""
    if client is None:
        from apps.routing.fiery_api import FieryClient

        client = FieryClient.from_settings()
    data = client.list_paper_catalog()
    if not isinstance(data, list):
        raise ValueError("Unexpected Fiery paper catalog response (expected a list).")
    return data


def cache_paper_catalog(raw_catalog: list[dict]) -> None:
    """Cache the raw catalog for read-only fallback when the press is offline."""
    if not isinstance(raw_catalog, list):
        return
    try:
        cache.set(CATALOG_CACHE_KEY, raw_catalog, CATALOG_CACHE_TTL)
    except Exception:  # noqa: BLE001 - cache must never break catalog reads
        pass


def get_cached_paper_catalog() -> list[dict] | None:
    try:
        cached = cache.get(CATALOG_CACHE_KEY)
    except Exception:  # noqa: BLE001 - cache must never break catalog reads
        return None
    return cached if isinstance(cached, list) and cached else None


def load_catalog_entries(
    *, client=None, prefer_cache: bool = False
) -> list[CatalogEntry]:
    """Return parsed catalog entries from the live press or cached fallback.

    Live reads go through :meth:`FieryClient.list_paper_catalog`. A successful
    read refreshes the cache; if the press is unavailable the last cached raw
    catalog is used. When neither is available :class:`PaperCatalogUnavailable`
    is raised so callers can show a clear message instead of a 500.
    """
    if prefer_cache:
        cached = get_cached_paper_catalog()
        if cached:
            return [parse_catalog_entry(raw) for raw in cached]
    try:
        raw_catalog = fetch_paper_catalog(client=client)
    except Exception as exc:  # noqa: BLE001 - press/network boundary
        cached = get_cached_paper_catalog()
        if cached:
            return [parse_catalog_entry(raw) for raw in cached]
        raise PaperCatalogUnavailable(
            f"Fiery paper catalog is unavailable ({exc})."
        ) from exc
    cache_paper_catalog(raw_catalog)
    return [parse_catalog_entry(raw) for raw in raw_catalog]


def catalog_entry_search_text(entry: CatalogEntry) -> str:
    """Case-insensitive search haystack for one catalog entry."""
    weight_lb = f"{entry.weight_lb}#" if entry.weight_lb is not None else ""
    parts = [
        entry.id,
        entry.pcmid,
        entry.name,
        entry.unique_name,
        entry.dimension,
        _catalog_dimension_label(entry.dimension),
        str(entry.weight_gsm) if entry.weight_gsm is not None else "",
        f"{entry.weight_gsm} gsm" if entry.weight_gsm is not None else "",
        weight_lb,
        entry.media_type,
        entry.media_weight,
        entry.media_color,
        entry.print_size,
        entry.finish or "",
        entry.paper_class or "",
        entry.kind,
        entry.color,
    ]
    return " ".join(part for part in parts if part).lower()


def catalog_entry_label(entry: CatalogEntry) -> str:
    weight = f"{entry.weight_gsm:g} gsm" if entry.weight_gsm is not None else "weight ?"
    dims = _catalog_dimension_label(entry.dimension) or "no dimension"
    media = " ".join(
        part
        for part in (entry.media_type, entry.media_weight, entry.media_color)
        if part
    )
    return (
        f"[{entry.pcmid}] {entry.name} · {entry.kind} · {dims} · {weight} · "
        f"{media or 'no media attrs'} · {entry.print_size or 'no print size'}"
    )


def catalog_entries_by_key(
    entries: list[CatalogEntry],
) -> dict[str, CatalogEntry]:
    """Index entries by both pcmid and catalog id."""
    indexed: dict[str, CatalogEntry] = {}
    for entry in entries:
        for key in (entry.pcmid, entry.id):
            if key:
                indexed[str(key)] = entry
    return indexed


def search_catalog_entries(
    query: str = "",
    *,
    pcmid: str = "",
    name: str = "",
    dimension: str = "",
    weight: str = "",
    media_type: str = "",
    media_color: str = "",
    entries: list[CatalogEntry] | None = None,
    catalog: list[dict] | None = None,
    client=None,
) -> list[CatalogEntry]:
    """Search catalog entries by pcmid, name, dimension, weight, type, or color."""
    if entries is None:
        if catalog is not None:
            entries = [parse_catalog_entry(raw) for raw in catalog]
        else:
            entries = load_catalog_entries(client=client)
    tokens = [token for token in str(query or "").lower().split() if token]
    filters = {
        "pcmid": str(pcmid or "").strip().lower(),
        "name": str(name or "").strip().lower(),
        "dimension": str(dimension or "").strip().lower(),
        "weight": str(weight or "").strip().lower(),
        "media_type": str(media_type or "").strip().lower(),
        "media_color": str(media_color or "").strip().lower(),
    }
    results: list[CatalogEntry] = []
    for entry in entries:
        blob = catalog_entry_search_text(entry)
        if any(token not in blob for token in tokens):
            continue
        if filters["pcmid"] and filters["pcmid"] not in (
            entry.pcmid.lower(),
            entry.id.lower(),
        ):
            continue
        if filters["name"] and filters["name"] not in (
            f"{entry.name} {entry.unique_name}".lower()
        ):
            continue
        if filters["dimension"]:
            dim_text = " ".join(
                [
                    entry.dimension.lower(),
                    _catalog_dimension_label(entry.dimension).lower(),
                    entry.print_size.lower(),
                    entry.name.lower(),
                ]
            )
            if filters["dimension"] not in dim_text:
                continue
        if filters["weight"]:
            weight_bits = [
                str(entry.weight_gsm or "").lower(),
                entry.media_weight.lower(),
                entry.name.lower(),
                f"{entry.weight_lb}#".lower() if entry.weight_lb else "",
            ]
            if not any(filters["weight"] in bit for bit in weight_bits if bit):
                continue
        if filters["media_type"] and filters["media_type"] not in (
            entry.media_type.lower()
        ):
            continue
        if filters["media_color"] and filters["media_color"] not in (
            f"{entry.media_color} {entry.color}".lower()
        ):
            continue
        results.append(entry)
    return sorted(results, key=lambda item: (item.name.lower(), item.pcmid, item.id))


def catalog_entry_fields(entry: CatalogEntry, *, now=None) -> dict:
    """All press-derived PaperStock fields populated from one catalog entry."""
    dims = parse_catalog_dimension(entry.dimension)
    sheet_width, sheet_height = dims if dims is not None else (None, None)
    return {
        "fiery_pcmid": entry.pcmid or entry.id,
        "fiery_catalog_name": entry.name,
        "fiery_media_type": entry.media_type,
        "fiery_media_weight": entry.media_weight,
        "fiery_weight_gsm": entry.weight_gsm,
        "fiery_media_color": entry.media_color,
        "fiery_print_size": entry.print_size,
        "fiery_dimension": entry.dimension,
        "fiery_ppd_settings": dict(entry.ppd_settings),
        "fiery_synced_at": now or timezone.now(),
        "sheet_width": sheet_width,
        "sheet_height": sheet_height,
        "needs_manual_mapping": False,
    }


def apply_catalog_entry(
    stock: PaperStock,
    entry: CatalogEntry | dict,
    *,
    activate: bool = False,
    save: bool = False,
    now=None,
) -> PaperStock:
    """Populate every press-derived field on *stock* from a catalog entry.

    Local identity, pricing, print-preset, and active fields are left alone
    unless ``activate=True`` explicitly requests activation.
    """
    if isinstance(entry, dict):
        entry = parse_catalog_entry(entry)
    fields = catalog_entry_fields(entry, now=now)
    for field, value in fields.items():
        setattr(stock, field, value)
    if activate:
        stock.active = True
    if save:
        stock.save()
    return stock


def find_catalog_entry(
    pcmid: str,
    *,
    entries: list[CatalogEntry] | None = None,
    catalog: list[dict] | None = None,
    client=None,
) -> CatalogEntry | None:
    entries = (
        entries
        if entries is not None
        else (
            [parse_catalog_entry(raw) for raw in catalog]
            if catalog is not None
            else load_catalog_entries(client=client)
        )
    )
    return catalog_entries_by_key(entries).get(str(pcmid or "").strip())


def suggest_stock_key(
    entry: CatalogEntry | dict, *, existing_keys: set[str] | list[str] | None = None
) -> str:
    if isinstance(entry, dict):
        entry = parse_catalog_entry(entry)
    base = entry.name or entry.pcmid or "stock"
    slug = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-") or f"fiery-{entry.pcmid}"
    slug = slug[:100]
    existing = set(existing_keys or ())
    if slug not in existing:
        return slug
    counter = 2
    while True:
        suffix = f"-{counter}"
        candidate = f"{slug[: 100 - len(suffix)]}{suffix}"
        if candidate not in existing:
            return candidate
        counter += 1


def catalog_entry_collisions(
    pcmid: str, *, exclude_pk: int | None = None
) -> list[PaperStock]:
    """Other PaperStock rows already linked to the same catalog pcmid."""
    pcmid = str(pcmid or "").strip()
    if not pcmid:
        return []
    rows = PaperStock.objects.exclude(fiery_pcmid="").filter(fiery_pcmid=pcmid)
    if exclude_pk is not None:
        rows = rows.exclude(pk=exclude_pk)
    return list(rows.order_by("key"))


def catalog_coverage(stocks: list[PaperStock] | None = None) -> dict:
    """Coverage check/list of PaperStock rows with and without a fiery_pcmid."""
    rows = list(stocks if stocks is not None else PaperStock.objects.order_by("key"))

    def row_summary(stock: PaperStock) -> dict:
        return {
            "key": stock.key,
            "name": stock.name,
            "active": bool(stock.active),
            "fiery_pcmid": stock.fiery_pcmid or "",
            "fiery_catalog_name": stock.fiery_catalog_name or "",
            "needs_manual_mapping": bool(stock.needs_manual_mapping),
            "sync_status": stock.sync_status,
        }

    mapped = [row_summary(stock) for stock in rows if stock.fiery_pcmid]
    unmapped = [row_summary(stock) for stock in rows if not stock.fiery_pcmid]
    return {
        "total": len(rows),
        "mapped_count": len(mapped),
        "unmapped_count": len(unmapped),
        "active_count": sum(1 for stock in rows if stock.active),
        "active_mapped_count": sum(
            1 for stock in rows if stock.active and stock.fiery_pcmid
        ),
        "active_unmapped_count": sum(
            1 for stock in rows if stock.active and not stock.fiery_pcmid
        ),
        "needs_manual_mapping_count": sum(
            1 for stock in rows if stock.needs_manual_mapping
        ),
        "mapped": mapped,
        "unmapped": unmapped,
        "needs_manual_mapping": [
            stock.key for stock in rows if stock.needs_manual_mapping
        ],
    }


def apply_catalog_matches(
    report: dict, catalog: list[dict], *, dry_run=False
) -> list[str]:
    """Upsert catalog-derived press fields for matched and linked stocks.

    Unambiguous matches are linked (and reactivated); stocks already carrying a
    pcmid have their press-derived fields refreshed from the current catalog
    entry. Local identity/pricing/print-preset fields are never touched.
    """
    parsed = [parse_catalog_entry(raw) for raw in catalog]
    entries_by_id = {entry.id: entry for entry in parsed}
    entries_by_pcmid = {entry.pcmid: entry for entry in parsed if entry.pcmid}
    stocks = list(PaperStock.objects.order_by("key"))
    stocks_by_key = {stock.key: stock for stock in stocks}
    updated: list[str] = []
    now = datetime.now(UTC)

    def _lookup_entry(stock: PaperStock) -> CatalogEntry | None:
        pcmid = (stock.fiery_pcmid or "").strip()
        if not pcmid:
            return None
        return entries_by_pcmid.get(pcmid) or entries_by_id.get(pcmid)

    pending: dict[int, tuple[PaperStock, dict, bool]] = {}
    for match in report.get("matched", []):
        stock = stocks_by_key.get(match["stock_key"])
        entry = entries_by_id.get(match["catalog_id"])
        if stock is None or entry is None:
            continue
        fields = catalog_entry_fields(entry, now=now)
        fields["active"] = True
        pending[stock.pk] = (stock, fields, True)

    for stock in stocks:
        if stock.pk in pending:
            continue
        entry = _lookup_entry(stock)
        if entry is None:
            continue
        fields = catalog_entry_fields(entry, now=now)
        pending[stock.pk] = (stock, fields, False)

    for stock, fields, _matched in pending.values():
        updated.append(stock.key)
        if dry_run:
            continue
        for field, value in fields.items():
            setattr(stock, field, value)
        save_fields = set(FIERY_IDENTITY_FIELDS)
        if "active" in fields:
            save_fields.add("active")
        save_fields.add("needs_manual_mapping")
        stock.save(update_fields=sorted(save_fields))
    return updated


def sync_paper_catalog(catalog=None, *, dry_run=False, client=None) -> dict:
    """Fetch (unless provided) and apply the read-only paper catalog sync."""
    if catalog is None:
        catalog = fetch_paper_catalog(client=client)
    stocks = list(PaperStock.objects.order_by("key"))
    report = build_match_report(stocks, catalog)
    public_report = {k: v for k, v in report.items() if not k.startswith("_")}
    matched_keys = {item["stock_key"] for item in report.get("matched", [])}
    updated = apply_catalog_matches(report, catalog, dry_run=dry_run)
    refreshed = [key for key in updated if key not in matched_keys]

    parsed = [parse_catalog_entry(raw) for raw in catalog]
    known_pcmids = {entry.pcmid for entry in parsed if entry.pcmid} | {
        entry.id for entry in parsed if entry.id
    }
    missing_catalog = sorted(
        stock.key
        for stock in stocks
        if stock.fiery_pcmid and stock.fiery_pcmid not in known_pcmids
    )
    current_stocks = stocks if dry_run else list(PaperStock.objects.order_by("key"))
    deactivated: list[str] = []
    needs_manual: list[str] = []
    now = datetime.now(UTC)
    for stock in current_stocks:
        if stock.fiery_pcmid:
            continue
        if dry_run and stock.key in matched_keys:
            continue
        if dry_run:
            needs_manual.append(stock.key)
            if stock.active:
                deactivated.append(stock.key)
            continue
        fields: list[str] = ["needs_manual_mapping", "fiery_synced_at"]
        if stock.active:
            stock.active = False
            fields.append("active")
            deactivated.append(stock.key)
        stock.needs_manual_mapping = True
        stock.fiery_synced_at = now
        stock.save(update_fields=fields)
        needs_manual.append(stock.key)

    public_report["coverage"] = catalog_coverage()
    return {
        "dry_run": dry_run,
        "updated": updated,
        "refreshed": refreshed,
        "deactivated": deactivated,
        "needs_manual_mapping": needs_manual,
        "missing_catalog": missing_catalog,
        "report": public_report,
    }


def paper_catalog_shadow_report(catalog=None, *, client=None) -> dict:
    """Build the full shadow report including local pricing drift."""
    if catalog is None:
        catalog = fetch_paper_catalog(client=client)
    stocks = list(PaperStock.objects.order_by("key"))
    report = build_match_report(stocks, catalog)
    public_report = {k: v for k, v in report.items() if not k.startswith("_")}
    public_report["local_pricing_check"] = _pricing_mismatches(stocks)
    public_report["coverage"] = catalog_coverage(stocks)
    return public_report
