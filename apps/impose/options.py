"""Derived product options for the Option A refactor (Stage 1, additive).

A Product is one row per final (cut) size. Its sellable options are the
active CutterProfiles whose cut dimensions equal the product's final size,
paired with the active PaperStocks whose sheet dimensions equal the cutter
profile's sheet size::

    product (final W×H)
      └── cutter profile (cut W×H == product final, sheet S)
            └── paper stock (sheet == S)

Old Size/ImpositionTemplate pairings stay authoritative until the cutover
lane; nothing here changes existing runtime behavior. Dimension readers
prefer the Stage 1 denormalized columns and fall back to the Size FKs, so
rows created after the backfill migration still resolve.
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
from apps.impose.product_backfill import is_debug_printer_profile
from apps.routing.models import PrinterProfile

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


def _fk_dims(obj: Any, fk_name: str) -> tuple[Decimal, Decimal] | None:
    if getattr(obj, f"{fk_name}_id", None) is None:
        return None
    related = getattr(obj, fk_name, None)
    if related is None:
        return None
    return _column_dims(related, "width", "height")


def cutter_cut_dims(profile: Any) -> tuple[Decimal, Decimal] | None:
    """Finished cut (width, height) in points: Stage 1 columns, else cut_size FK."""
    dims = _column_dims(profile, "cut_width", "cut_height")
    return dims if dims is not None else _fk_dims(profile, "cut_size")


def cutter_sheet_dims(profile: Any) -> tuple[Decimal, Decimal] | None:
    """Press sheet (width, height) in points: Stage 1 columns, else sheet_size FK."""
    dims = _column_dims(profile, "sheet_width", "sheet_height")
    return dims if dims is not None else _fk_dims(profile, "sheet_size")


def stock_sheet_dims(stock: Any) -> tuple[Decimal, Decimal] | None:
    """Press sheet (width, height) in points: Stage 1 columns, else sheet_size FK."""
    dims = _column_dims(stock, "sheet_width", "sheet_height")
    return dims if dims is not None else _fk_dims(stock, "sheet_size")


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
    product: Product, *, include_inactive: bool = False
) -> list[ProductOptionGroup]:
    """Group derived options for *product* by cutter profile.

    Each group is one active CutterProfile whose cut dimensions equal the
    product's final size, with the active PaperStocks whose sheet dimensions
    equal that profile's sheet size. Profiles without sheet dimensions or
    without any matching stock produce no group.
    """
    final_width = _opt_decimal(getattr(product, "final_width", None))
    final_height = _opt_decimal(getattr(product, "final_height", None))
    if final_width is None or final_height is None:
        return []
    final_dims = (final_width, final_height)

    profiles = CutterProfile.objects.select_related("cut_size", "sheet_size").order_by(
        "name"
    )
    stocks = PaperStock.objects.select_related("sheet_size").order_by("name")
    if not include_inactive:
        profiles = profiles.filter(active=True)
        stocks = stocks.filter(active=True)
    stock_list = list(stocks)

    groups: list[ProductOptionGroup] = []
    for profile in profiles:
        if cutter_cut_dims(profile) != final_dims:
            continue
        sheet_dims = cutter_sheet_dims(profile)
        if sheet_dims is None:
            continue
        paired = [
            stock for stock in stock_list if stock_sheet_dims(stock) == sheet_dims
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
    product: Product, *, include_inactive: bool = False
) -> list[ProductOption]:
    """Flattened derived options for *product* (cutter profile × paper stock)."""
    return [
        option
        for group in derive_option_groups(product, include_inactive=include_inactive)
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


def mapped_printer_profile(paper_stock: Any) -> PrinterProfile | None:
    """The PrinterProfile mapped to *paper_stock* (active, non-debug, lowest pk).

    Mirrors the Stage 1 preset fold in ``apps/impose/product_backfill.py``;
    returns None when no profile maps to the stock.
    """
    if paper_stock is None or getattr(paper_stock, "pk", None) is None:
        return None
    candidates = [
        profile
        for profile in PrinterProfile.objects.filter(paper_stock_id=paper_stock.pk)
        if not is_debug_printer_profile(profile)
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda profile: (not profile.active, profile.pk))
    return candidates[0]


def resolve_product_job_spec(
    product: Product,
    cutter_profile: Any,
    paper_stock: Any,
    *,
    printer_profile: Any = None,
    fiery_properties: Any = None,
    validate_fiery: bool = True,
    warn: bool = True,
) -> JobSpec:
    """Resolve one derived option into the existing JobSpec.

    Validates that the cutter profile's cut dimensions equal the product's
    final size, then delegates to :func:`resolve_option_job_spec` so geometry,
    media, sheet-match validation, and Fiery attribute mapping all reuse the
    existing jobspec code paths. Print settings come from ``printer_profile``
    when given, else from the PrinterProfile mapped to ``paper_stock``, else
    from the PaperStock's own folded print preset fields.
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
    if cut_dims is None or cut_dims != final_dims:
        raise JobSpecError(
            f"Cutter profile {getattr(cutter_profile, 'name', cutter_profile)!r} "
            f"cut size {cut_dims} does not match product final size {final_dims}."
        )
    if printer_profile is None:
        printer_profile = mapped_printer_profile(paper_stock)
    return resolve_option_job_spec(
        cutter_profile=cutter_profile,
        paper_stock=paper_stock,
        printer_profile=printer_profile,
        template_name=str(product),
        fiery_properties=fiery_properties,
        validate_fiery=validate_fiery,
        warn=warn,
    )
