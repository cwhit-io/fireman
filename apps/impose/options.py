"""Derived product options for the Option A print structure.

A Product is one row per final (cut) size. Its sellable options are the
active CutterProfiles whose cut dimensions equal the product's final size,
paired with the active PaperStocks whose sheet dimensions equal the cutter
profile's sheet size::

    product (final W×H)
      └── cutter profile (cut W×H == product final, sheet S)
            └── paper stock (sheet == S)

Matching is orientation-normalized: a 180°-rotated cut or sheet (width and
height swapped) is the same physical size, matching the curation plan's
orientation-normalized Product groups. Dimension readers read the
denormalized columns written at import/backfill time.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.jobspec import (
    JobSpec,
    JobSpecError,
    resolve_option_job_spec,
)
from apps.impose.models import Product

POINTS_PER_INCH = 72.0


def _opt_decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _column_dims(
    obj: Any, width_field: str, height_field: str
) -> tuple[Decimal, Decimal] | None:
    width = _opt_decimal(getattr(obj, width_field, None))
    height = _opt_decimal(getattr(obj, height_field, None))
    if width is None or height is None:
        return None
    return (width, height)


def normalized_dims(
    dims: tuple[Decimal, Decimal] | None,
) -> tuple[Decimal, Decimal] | None:
    """Return *dims* as an orientation-normalized ``(min, max)`` pair."""
    if dims is None:
        return None
    width, height = dims
    if width is None or height is None:
        return None
    return (min(width, height), max(width, height))


def dims_match(
    first: tuple[Decimal, Decimal] | None,
    second: tuple[Decimal, Decimal] | None,
) -> bool:
    """True when two dimension pairs match in either orientation."""
    if first is None or second is None:
        return False
    return normalized_dims(first) == normalized_dims(second)


def cutter_cut_dims(profile: Any) -> tuple[Decimal, Decimal] | None:
    """Finished cut (width, height) in points, from the denormalized columns.

    Column-only since the Size drop (lane G slice D): the legacy cut_size FK
    is gone, and every migration that reaches these readers runs after the
    column backfills (cutter 0006 / estimates 0005).
    """
    return _column_dims(profile, "cut_width", "cut_height")


def cutter_sheet_dims(profile: Any) -> tuple[Decimal, Decimal] | None:
    """Press sheet (width, height) in points, from the denormalized columns."""
    return _column_dims(profile, "sheet_width", "sheet_height")


def stock_sheet_dims(stock: Any) -> tuple[Decimal, Decimal] | None:
    """Press sheet (width, height) in points, from the denormalized columns."""
    return _column_dims(stock, "sheet_width", "sheet_height")


def dims_label(width: Any, height: Any) -> str:
    """Human-readable dimensions, e.g. '12 × 18 in'."""
    w = round(float(width) / POINTS_PER_INCH, 4)
    h = round(float(height) / POINTS_PER_INCH, 4)
    return f"{w:g} × {h:g} in"


def _enabled_crease_count(profile: Any) -> int:
    lines = getattr(profile, "crease_lines", None) or []
    count = sum(
        1 for line in lines if not isinstance(line, dict) or line.get("enabled", True)
    )
    if count == 0 and not lines:
        creases = (getattr(profile, "duplo_settings", None) or {}).get("creases") or []
        count = sum(1 for value in creases if isinstance(value, int | float) and value)
    return count


def crease_label(profile: Any) -> str:
    """Fold/crease descriptor for option labels (from Duplo settings/lines)."""
    settings = getattr(profile, "duplo_settings", None) or {}
    fold = settings.get("fold") or {}
    fold_type = str(fold.get("fold_type") or "").strip()
    parts: list[str] = []
    if fold_type and fold_type.lower() not in ("no fold", "none"):
        parts.append(fold_type)
    count = _enabled_crease_count(profile)
    if count:
        parts.append(f"{count} crease" + ("s" if count != 1 else ""))
    return ", ".join(parts) if parts else "no crease"


@dataclass(frozen=True)
class ProductOption:
    """One sellable pairing: a cutter profile on a paper stock."""

    cutter_profile_id: int
    cutter_profile_name: str
    paper_stock_id: int
    paper_stock_key: str
    paper_stock_name: str
    crease_label: str
    sheet_label: str
    label: str


@dataclass(frozen=True)
class ProductOptionGroup:
    """All paper-stock options for one cutter profile."""

    cutter_profile: CutterProfile
    crease_label: str
    sheet_label: str
    options: tuple[ProductOption, ...]


def derive_option_groups(
    product: Product,
    *,
    include_inactive: bool = False,
    profiles: Any = None,
    stocks: Any = None,
) -> list[ProductOptionGroup]:
    """Group derived options for *product* by cutter profile.

    Each group is one active CutterProfile whose cut dimensions match the
    product's final size in either orientation, with the active PaperStocks
    whose sheet dimensions match that profile's sheet size in either
    orientation. Profiles without sheet dimensions or without any matching
    stock produce no group.

    ``profiles``/``stocks`` let read-only planners pass pre-filtered
    iterables (e.g. excluding profiles queued for archiving) without
    changing the default live-DB lookup.
    """
    final_width = _opt_decimal(getattr(product, "final_width", None))
    final_height = _opt_decimal(getattr(product, "final_height", None))
    if final_width is None or final_height is None:
        return []
    final_dims = normalized_dims((final_width, final_height))

    if profiles is None:
        profile_qs = CutterProfile.objects.order_by("name")
        if not include_inactive:
            profile_qs = profile_qs.filter(active=True)
        profile_list = list(profile_qs)
    else:
        profile_list = sorted(
            profiles,
            key=lambda profile: (str(getattr(profile, "name", "")), profile.pk),
        )
        if not include_inactive:
            profile_list = [p for p in profile_list if getattr(p, "active", True)]
    if stocks is None:
        stock_qs = PaperStock.objects.order_by("name")
        if not include_inactive:
            stock_qs = stock_qs.filter(active=True).exclude(fiery_pcmid="")
        stock_list = list(stock_qs)
    else:
        stock_list = sorted(
            stocks,
            key=lambda stock: (str(getattr(stock, "name", "")), stock.pk),
        )
        if not include_inactive:
            stock_list = [
                s
                for s in stock_list
                if getattr(s, "active", True)
                and str(getattr(s, "fiery_pcmid", "") or "").strip()
            ]

    groups: list[ProductOptionGroup] = []
    for profile in profile_list:
        if not dims_match(cutter_cut_dims(profile), final_dims):
            continue
        sheet_dims = cutter_sheet_dims(profile)
        if sheet_dims is None:
            continue
        paired = [
            stock
            for stock in stock_list
            if dims_match(stock_sheet_dims(stock), sheet_dims)
        ]
        if not paired:
            continue
        crease = crease_label(profile)
        sheet_label = dims_label(*sheet_dims)
        options = tuple(
            ProductOption(
                cutter_profile_id=profile.pk,
                cutter_profile_name=profile.name,
                paper_stock_id=stock.pk,
                paper_stock_key=stock.key,
                paper_stock_name=stock.name,
                crease_label=crease,
                sheet_label=sheet_label,
                label=(
                    f"{profile.name} — {crease}, {sheet_label} sheet — {stock.name}"
                ),
            )
            for stock in paired
        )
        groups.append(
            ProductOptionGroup(
                cutter_profile=profile,
                crease_label=crease,
                sheet_label=sheet_label,
                options=options,
            )
        )
    return groups


def derive_options(
    product: Product,
    *,
    include_inactive: bool = False,
    profiles: Any = None,
    stocks: Any = None,
) -> list[ProductOption]:
    """Flattened derived options for *product* (cutter profile × paper stock)."""
    return [
        option
        for group in derive_option_groups(
            product,
            include_inactive=include_inactive,
            profiles=profiles,
            stocks=stocks,
        )
        for option in group.options
    ]


def default_option(product: Product) -> ProductOption | None:
    """Return the unambiguous default option for *product*, else None.

    An explicit default cutter profile + paper stock pair on the product wins
    when it is still a valid derived option; otherwise the single derived
    option wins when there is exactly one; otherwise None (ambiguous).
    """
    options = derive_options(product)
    if product.default_cutter_profile_id and product.default_paper_stock_id:
        for option in options:
            if (
                option.cutter_profile_id == product.default_cutter_profile_id
                and option.paper_stock_id == product.default_paper_stock_id
            ):
                return option
    if len(options) == 1:
        return options[0]
    return None


def resolve_product_job_spec(
    product: Product,
    cutter_profile: Any,
    paper_stock: Any,
    *,
    fiery_properties: Any = None,
    validate_fiery: bool = True,
    warn: bool = True,
) -> JobSpec:
    """Resolve one derived option into the existing JobSpec.

    Validates that the cutter profile's cut dimensions equal the product's
    final size in either orientation, then delegates to
    :func:`resolve_option_job_spec` so geometry, media, sheet-match
    validation, and Fiery attribute mapping all reuse the existing jobspec
    code paths. Print settings come from the PaperStock's own folded print
    preset fields (the only print path since the PrinterProfile drop).
    """
    if product is None:
        raise JobSpecError("No product is assigned.")
    final_dims = (
        _opt_decimal(getattr(product, "final_width", None)),
        _opt_decimal(getattr(product, "final_height", None)),
    )
    if final_dims[0] is None or final_dims[1] is None:
        raise JobSpecError(f"Product {product!r} has no final dimensions.")
    cut_dims = cutter_cut_dims(cutter_profile)
    if cut_dims is None or not dims_match(cut_dims, final_dims):
        raise JobSpecError(
            f"Cutter profile {getattr(cutter_profile, 'name', cutter_profile)!r} "
            f"cut size {cut_dims} does not match product final size {final_dims}."
        )
    return resolve_option_job_spec(
        cutter_profile=cutter_profile,
        paper_stock=paper_stock,
        template_name=str(product),
        fiery_properties=fiery_properties,
        validate_fiery=validate_fiery,
        warn=warn,
    )
