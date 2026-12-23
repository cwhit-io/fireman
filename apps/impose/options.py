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
    """One sellable pairing: a cutter profile (or sheet-only) on a paper stock."""

    cutter_profile_id: int | None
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


@dataclass(frozen=True)
class ProductPerThousandPricing:
    """Full-color cost per 1,000 finished pieces for the product selector."""

    n_up: int
    sheets_per_thousand: int
    paper_stock_name: str
    paper_cost: Decimal | None
    one_sided_color_cost: Decimal
    two_sided_color_cost: Decimal
    paper_unknown: bool

    @property
    def one_sided_display(self) -> str:
        from apps.estimates.pricing import fmt_cents

        return fmt_cents(self.one_sided_color_cost)

    @property
    def two_sided_display(self) -> str:
        from apps.estimates.pricing import fmt_cents

        return fmt_cents(self.two_sided_color_cost)


def _geometric_n_up(product: Product, stock: PaperStock | None) -> int | None:
    """Estimate pieces-per-sheet from product final size and stock sheet size.

    Used as a clean fallback when a product has no ``default_cutter_profile``
    (for example, Program Insert 5.5×8.5 on 11×17 = 4-up, or Standard 8.5×11
    on 8.5×11 = 1-up).
    """
    if stock is None:
        return None
    fw = _opt_decimal(getattr(product, "final_width", None))
    fh = _opt_decimal(getattr(product, "final_height", None))
    sw = _opt_decimal(getattr(stock, "sheet_width", None))
    sh = _opt_decimal(getattr(stock, "sheet_height", None))
    if not (fw and fh and sw and sh):
        return None
    fw_f, fh_f, sw_f, sh_f = float(fw), float(fh), float(sw), float(sh)
    if fw_f <= 0 or fh_f <= 0 or sw_f <= 0 or sh_f <= 0:
        return None
    tol = 0.5
    fit_a = int((sw_f + tol) // fw_f) * int((sh_f + tol) // fh_f)
    fit_b = int((sw_f + tol) // fh_f) * int((sh_f + tol) // fw_f)
    best = max(fit_a, fit_b)
    return best if best >= 1 else None


def resolve_product_n_up(
    product: Product,
    *,
    cutter_profile: Any = None,
    paper_stock: PaperStock | None = None,
    groups: list[ProductOptionGroup] | None = None,
) -> int:
    """Return pieces-per-sheet (n-up) for *product*, always >= 1."""
    profile = cutter_profile
    if profile is None and getattr(product, "default_cutter_profile_id", None):
        profile = product.default_cutter_profile
    if profile is not None:
        cols = max(1, int(getattr(profile, "columns", 1) or 1))
        rows = max(1, int(getattr(profile, "rows", 1) or 1))
        return cols * rows

    stock = paper_stock
    if stock is None and getattr(product, "default_paper_stock_id", None):
        stock = product.default_paper_stock
    geo_nup = _geometric_n_up(product, stock)
    if geo_nup is not None:
        return geo_nup

    if groups is None:
        groups = derive_option_groups(product)
    if groups:
        first_profile = groups[0].cutter_profile
        cols = max(1, int(getattr(first_profile, "columns", 1) or 1))
        rows = max(1, int(getattr(first_profile, "rows", 1) or 1))
        return cols * rows
    return 1


def product_cost_per_thousand(
    product: Product,
    *,
    cutter_profile: Any = None,
    paper_stock: PaperStock | None = None,
    groups: list[ProductOptionGroup] | None = None,
) -> ProductPerThousandPricing:
    """Calculate 1-sided and 2-sided full-color cost per 1,000 pieces.

    Uses the exact same click rates (``COLOR_CLICK``) and whole-sheet rounding
    (``ceil(1000 / n_up)``) as ``apps/estimates/pricing.py`` so selector prices
    match quotes. Never raises or returns NaN on missing cutter profiles or
    missing paper prices.
    """
    from apps.estimates.pricing import COLOR_CLICK, money

    stock = paper_stock
    if stock is None and getattr(product, "default_paper_stock_id", None):
        stock = product.default_paper_stock
    if stock is None:
        if groups is None:
            groups = derive_option_groups(product)
        if groups and groups[0].options:
            stock = PaperStock.objects.filter(
                pk=groups[0].options[0].paper_stock_id
            ).first()

    n_up = resolve_product_n_up(
        product,
        cutter_profile=cutter_profile,
        paper_stock=stock,
        groups=groups,
    )
    sheets = (1000 + n_up - 1) // n_up

    price_per_sheet = stock.price_per_sheet if stock is not None else None
    if price_per_sheet is not None and price_per_sheet >= 0:
        paper_cost = money(Decimal(sheets) * price_per_sheet)
        paper_unknown = False
    else:
        paper_cost = None
        paper_unknown = True

    one_sided_clicks = money(Decimal(sheets) * COLOR_CLICK)
    two_sided_clicks = money(Decimal(sheets * 2) * COLOR_CLICK)
    base_paper = paper_cost or Decimal("0")

    return ProductPerThousandPricing(
        n_up=n_up,
        sheets_per_thousand=sheets,
        paper_stock_name=stock.name if stock is not None else "",
        paper_cost=paper_cost,
        one_sided_color_cost=base_paper + one_sided_clicks,
        two_sided_color_cost=base_paper + two_sided_clicks,
        paper_unknown=paper_unknown,
    )


def default_paper_option_for_group(
    product: Product, group: ProductOptionGroup
) -> ProductOption | None:
    """Return the single option for *group* using the product's default paper.

    When ``product.default_paper_stock`` is set and matches the group's sheet
    size, it is always chosen; otherwise falls back to the first matching
    option in *group*.
    """
    if not group.options:
        return None
    if product.default_paper_stock_id:
        for opt in group.options:
            if opt.paper_stock_id == product.default_paper_stock_id:
                return opt
    return group.options[0]


def _sheet_only_grid(
    product: Product, stock: PaperStock
) -> tuple[Decimal, Decimal, Decimal, Decimal, int, int] | None:
    """Return ``(sheet_w, sheet_h, cut_w, cut_h, cols, rows)`` for a no-cutter product.

    Places ``product``'s finished dimensions onto ``stock``'s press sheet in
    whichever orientation yields the highest n-up (portrait sheet orientation).
    """
    fw = _opt_decimal(getattr(product, "final_width", None))
    fh = _opt_decimal(getattr(product, "final_height", None))
    sw = _opt_decimal(getattr(stock, "sheet_width", None))
    sh = _opt_decimal(getattr(stock, "sheet_height", None))
    if not (fw and fh and sw and sh):
        return None
    fw_f, fh_f, sw_f, sh_f = float(fw), float(fh), float(sw), float(sh)
    if fw_f <= 0 or fh_f <= 0 or sw_f <= 0 or sh_f <= 0:
        return None
    # Keep canonical portrait press-sheet dimensions (short edge × long edge).
    sheet_w, sheet_h = (sw, sh) if sw <= sh else (sh, sw)
    sw_f, sh_f = float(sheet_w), float(sheet_h)
    tol = 0.5
    cols_a, rows_a = int((sw_f + tol) // fw_f), int((sh_f + tol) // fh_f)
    cols_b, rows_b = int((sw_f + tol) // fh_f), int((sh_f + tol) // fw_f)
    fit_a = cols_a * rows_a
    fit_b = cols_b * rows_b
    if max(fit_a, fit_b) < 1:
        return None
    if fit_a >= fit_b:
        return (sheet_w, sheet_h, fw, fh, cols_a, rows_a)
    return (sheet_w, sheet_h, fh, fw, cols_b, rows_b)


def sheet_only_product_stock(
    product: Product,
    *,
    groups: list[ProductOptionGroup] | None = None,
) -> PaperStock | None:
    """Return *product*'s default PaperStock when *product* needs no cutter profile.

    A product is sheet-only (no Duplo cutter template needed) when:
    - ``default_cutter_profile`` is unset,
    - ``default_paper_stock`` is active, linked to Fiery (has ``fiery_pcmid``),
      and has press-sheet dimensions that fit the product's final size, and
    - no active cutter profile matches both the product's final size and the
      default paper stock's sheet size (e.g. Program Insert 5.5×8.5 on 11×17,
      Standard 8.5×11 on 8.5×11).
    """
    if getattr(product, "default_cutter_profile_id", None):
        return None
    if not getattr(product, "default_paper_stock_id", None):
        return None
    stock = product.default_paper_stock
    if stock is None or not getattr(stock, "active", False):
        return None
    if not str(getattr(stock, "fiery_pcmid", "") or "").strip():
        return None
    stock_dims = stock_sheet_dims(stock)
    if stock_dims is None or _sheet_only_grid(product, stock) is None:
        return None
    if groups is None:
        groups = derive_option_groups(product)
    for group in groups:
        if dims_match(cutter_sheet_dims(group.cutter_profile), stock_dims):
            return None
    return stock


def sheet_only_imposition_target(product: Product, paper_stock: PaperStock):
    """Build a synthetic no-cutter geometry object for a sheet-only product."""
    from types import SimpleNamespace

    grid = _sheet_only_grid(product, paper_stock)
    if grid is None:
        raise JobSpecError(
            f"Product {product!r} does not fit on paper stock "
            f"{getattr(paper_stock, 'name', paper_stock)!r}."
        )
    sheet_w, sheet_h, cut_w, cut_h, cols, rows = grid
    zero = Decimal("0")
    return SimpleNamespace(
        pk=None,
        name=str(product.name),
        duplo_code="",
        active=True,
        sheet_width=sheet_w,
        sheet_height=sheet_h,
        cut_width=cut_w,
        cut_height=cut_h,
        effective_sheet_dims=(sheet_w, sheet_h),
        effective_cut_dims=(cut_w, cut_h),
        bleed=zero,
        margin_top=zero,
        margin_right=zero,
        margin_bottom=zero,
        margin_left=zero,
        gutter_horizontal=zero,
        gutter_vertical=zero,
        columns=cols,
        rows=rows,
        barcode_x=None,
        barcode_y=None,
        barcode_width=Decimal("102.331"),
        barcode_height=Decimal("17.008"),
        print_barcode=False,
        crease_lines=[],
        slit_lines=[],
        perforation_lines=[],
        duplo_settings={},
    )


def product_layout_options(
    product: Product,
    *,
    groups: list[ProductOptionGroup] | None = None,
) -> list[tuple[ProductOptionGroup | None, ProductOption]]:
    """Return selectable layout options for *product* with default paper fixed.

    Users never choose between paper stocks: each cutter-profile group is
    paired with exactly one paper stock (the product's default paper stock when
    valid for that sheet, else the first matching stock). When a product needs
    no cutter profile (sheet-only, e.g. Program Insert or Standard 8.5×11), a
    single cutterless option on its default paper stock is returned so no
    layout/cutter selector is shown. When the product has an explicit
    ``default_cutter_profile`` that matches a derived group, only that single
    layout is returned so choosing the product is a one-step pick.
    """
    if groups is None:
        groups = derive_option_groups(product)

    sheet_stock = sheet_only_product_stock(product, groups=groups)
    if sheet_stock is not None:
        sheet_dims = stock_sheet_dims(sheet_stock)
        sheet_label = dims_label(*sheet_dims) if sheet_dims else ""
        return [
            (
                None,
                ProductOption(
                    cutter_profile_id=None,
                    cutter_profile_name="",
                    paper_stock_id=sheet_stock.pk,
                    paper_stock_key=sheet_stock.key,
                    paper_stock_name=sheet_stock.name,
                    crease_label="no crease",
                    sheet_label=sheet_label,
                    label=f"{sheet_label} sheet — {sheet_stock.name}"
                    if sheet_label
                    else sheet_stock.name,
                ),
            )
        ]

    if not groups:
        return []

    if product.default_cutter_profile_id:
        for group in groups:
            if group.cutter_profile.pk == product.default_cutter_profile_id:
                chosen = default_paper_option_for_group(product, group)
                if chosen is not None:
                    return [(group, chosen)]

    resolved: list[tuple[ProductOptionGroup | None, ProductOption]] = []
    for group in groups:
        chosen = default_paper_option_for_group(product, group)
        if chosen is not None:
            resolved.append((group, chosen))
    return resolved


def resolve_product_job_spec(
    product: Product,
    cutter_profile: Any,
    paper_stock: Any,
    *,
    fiery_properties: Any = None,
    validate_fiery: bool = True,
    warn: bool = True,
) -> JobSpec:
    """Resolve one derived option (or sheet-only no-cutter product) into a JobSpec.

    Validates that the cutter profile's cut dimensions equal the product's
    final size in either orientation (or synthesizes sheet-only geometry when
    *cutter_profile* is ``None``), then delegates to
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
    product_fiery_options = getattr(product, "fiery_options", None) or None
    if cutter_profile is None:
        if paper_stock is None:
            raise JobSpecError(
                f"Product {product!r} requires a cutter profile or default paper stock."
            )
        target = sheet_only_imposition_target(product, paper_stock)
        return resolve_option_job_spec(
            cutter_profile=target,
            paper_stock=paper_stock,
            product_fiery_options=product_fiery_options,
            template_name=str(product),
            fiery_properties=fiery_properties,
            validate_fiery=validate_fiery,
            warn=warn,
        )
    cut_dims = cutter_cut_dims(cutter_profile)
    if cut_dims is None or not dims_match(cut_dims, final_dims):
        raise JobSpecError(
            f"Cutter profile {getattr(cutter_profile, 'name', cutter_profile)!r} "
            f"cut size {cut_dims} does not match product final size {final_dims}."
        )
    return resolve_option_job_spec(
        cutter_profile=cutter_profile,
        paper_stock=paper_stock,
        product_fiery_options=product_fiery_options,
        template_name=str(product),
        fiery_properties=fiery_properties,
        validate_fiery=validate_fiery,
        warn=warn,
    )
