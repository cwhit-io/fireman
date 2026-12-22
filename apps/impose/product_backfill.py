"""Idempotent Stage 1 (Option A foundation) backfills.

These functions are called from migrations with *historical* model classes
(``apps.get_model(...)``) and from tests with the real models, so this module
must not import any app models at module level.

Stage 1 is additive: old FKs, tables, and pairings stay authoritative. The
backfills only fill new columns/rows and never overwrite existing values:

- ``backfill_cutter_profile_dimensions`` fills the new cut/sheet dimension
  columns from the Size FKs where the columns are still NULL.
- ``backfill_paper_stock_dimensions`` fills the new sheet dimension columns
  from the sheet_size FK where still NULL.
- ``fold_printer_profile_presets`` copies the print preset fields from the
  PrinterProfile mapped to each PaperStock (debug Print-to-PDF profiles are
  ignored; stocks without a mapped profile keep their field defaults).
- ``backfill_products`` creates one Product per distinct cutter cut size,
  copying presentation metadata from the matching Size and the category from
  the paired templates where unambiguous. Existing Products are never
  modified, so re-running is a no-op.
"""

from __future__ import annotations

POINTS_PER_INCH = 72.0

PRESET_FIELDS = (
    "duplex",
    "color_mode",
    "finishing",
    "fiery_options",
    "extra_lpr_options",
    "fiery_preset_id",
    "printer_queue",
    "hold",
)


def _dims_label(width, height) -> str:
    w = round(float(width) / POINTS_PER_INCH, 4)
    h = round(float(height) / POINTS_PER_INCH, 4)
    return f"{w:g} × {h:g} in"


def is_debug_printer_profile(profile) -> bool:
    """True for the Print-to-PDF debug transport (never folded onto stocks)."""
    queue = str(getattr(profile, "printer_queue", "") or "").strip().upper()
    name = str(getattr(profile, "name", "") or "").lower()
    return queue == "PDF" or "debug" in name


def backfill_cutter_profile_dimensions(cutter_profile_model) -> dict:
    """Fill cut_width/cut_height/sheet_width/sheet_height from the Size FKs.

    Only NULL columns are written, so re-running never clobbers edits.
    """
    updated = 0
    for profile in cutter_profile_model.objects.all().iterator():
        changes = {}
        cut_size = profile.cut_size if profile.cut_size_id else None
        if cut_size is not None:
            if profile.cut_width is None:
                changes["cut_width"] = cut_size.width
            if profile.cut_height is None:
                changes["cut_height"] = cut_size.height
        sheet_size = profile.sheet_size if profile.sheet_size_id else None
        if sheet_size is not None:
            if profile.sheet_width is None:
                changes["sheet_width"] = sheet_size.width
            if profile.sheet_height is None:
                changes["sheet_height"] = sheet_size.height
        if changes:
            for field, value in changes.items():
                setattr(profile, field, value)
            profile.save(update_fields=list(changes))
            updated += 1
    return {"cutter_profiles_updated": updated}


def backfill_paper_stock_dimensions(paper_stock_model) -> dict:
    """Fill sheet_width/sheet_height from the sheet_size FK where NULL."""
    updated = 0
    for stock in paper_stock_model.objects.all().iterator():
        changes = {}
        sheet_size = stock.sheet_size if stock.sheet_size_id else None
        if sheet_size is not None:
            if stock.sheet_width is None:
                changes["sheet_width"] = sheet_size.width
            if stock.sheet_height is None:
                changes["sheet_height"] = sheet_size.height
        if changes:
            for field, value in changes.items():
                setattr(stock, field, value)
            stock.save(update_fields=list(changes))
            updated += 1
    return {"paper_stocks_updated": updated}


def fold_printer_profile_presets(paper_stock_model, printer_profile_model) -> dict:
    """Copy print preset fields from each stock's mapped PrinterProfile.

    The mapped profile is the active, non-debug PrinterProfile whose
    ``paper_stock`` FK points at the stock (lowest pk wins when several map to
    the same stock). Stocks without a mapped profile keep their defaults; no
    paper links or prices are invented. Re-running copies the same values, so
    the fold is idempotent.
    """
    folded = 0
    skipped_debug = 0
    for stock in paper_stock_model.objects.all().iterator():
        candidates = [
            profile
            for profile in printer_profile_model.objects.filter(
                paper_stock_id=stock.pk
            ).iterator()
            if not is_debug_printer_profile(profile)
        ]
        if not candidates:
            skipped_debug += 1
            continue
        candidates.sort(key=lambda profile: (not profile.active, profile.pk))
        profile = candidates[0]
        for field in PRESET_FIELDS:
            setattr(stock, field, getattr(profile, field))
        stock.save(update_fields=list(PRESET_FIELDS))
        folded += 1
    return {
        "paper_stocks_folded": folded,
        "paper_stocks_without_profile": skipped_debug,
    }


def _profile_cut_dims(profile):
    """Cut (width, height) in points: denormalized columns, else cut_size FK."""
    width = getattr(profile, "cut_width", None)
    height = getattr(profile, "cut_height", None)
    if width is not None and height is not None:
        return (width, height)
    cut_size = (
        getattr(profile, "cut_size", None)
        if getattr(profile, "cut_size_id", None)
        else None
    )
    if cut_size is None:
        return None
    return (cut_size.width, cut_size.height)


def backfill_product_allow_mailmerge(
    product_model,
    template_model,
    *,
    tolerance_pt: float = 0.01,
) -> dict:
    """Move mail-merge eligibility from templates onto Products (idempotent).

    Every ImpositionTemplate flagged ``allow_mailmerge`` marks the Product
    whose final dimensions match its paired CutterProfile's cut dimensions
    (exact match first, then a 0.01 pt tolerance for Duplo mm rounding).
    Products are only ever flagged True, never cleared, so re-running is a
    no-op once applied.
    """
    flagged = 0
    already = 0
    unmatched = []
    products = list(product_model.objects.all().iterator())
    for template in template_model.objects.filter(allow_mailmerge=True).iterator():
        profile = (
            template.cutter_profile
            if getattr(template, "cutter_profile_id", None)
            else None
        )
        if profile is None:
            continue
        dims = _profile_cut_dims(profile)
        if dims is None:
            continue
        match = next(
            (
                product
                for product in products
                if (product.final_width, product.final_height) == dims
            ),
            None,
        )
        if match is None:
            match = next(
                (
                    product
                    for product in products
                    if abs(float(product.final_width) - float(dims[0])) <= tolerance_pt
                    and abs(float(product.final_height) - float(dims[1]))
                    <= tolerance_pt
                ),
                None,
            )
        if match is None:
            unmatched.append(getattr(template, "name", str(template.pk)))
            continue
        if match.allow_mailmerge:
            already += 1
            continue
        match.allow_mailmerge = True
        match.save(update_fields=["allow_mailmerge", "updated_at"])
        flagged += 1
    return {
        "products_flagged": flagged,
        "products_already_flagged": already,
        "templates_without_product_match": unmatched,
    }


def backfill_products(
    product_model,
    cutter_profile_model,
    size_model,
    template_model,
) -> dict:
    """Create one Product per distinct cutter cut size (idempotent).

    Name and presentation metadata (thumbnail, Canva URL, published flag)
    come from the Size with the same dimensions. The category comes from the
    paired ImpositionTemplates when they agree on exactly one category, else
    from the matching Size when no template category exists, else NULL
    (ambiguous). Existing Products are left untouched.
    """
    created = 0
    existing = 0
    # order_by() clears the model's default ordering: with Meta.ordering set,
    # DISTINCT would include the ordering column and not dedupe dimensions.
    dim_rows = (
        cutter_profile_model.objects.filter(cut_size__isnull=False)
        .order_by()
        .values_list("cut_size__width", "cut_size__height")
        .distinct()
    )
    for width, height in dim_rows:
        size = size_model.objects.filter(width=width, height=height).first()

        template_category_ids = set(
            template_model.objects.filter(
                cutter_profile__cut_size__width=width,
                cutter_profile__cut_size__height=height,
            )
            .order_by()
            .exclude(product_category__isnull=True)
            .values_list("product_category_id", flat=True)
            .distinct()
        )
        if len(template_category_ids) == 1:
            category_id = next(iter(template_category_ids))
        elif not template_category_ids and size is not None:
            category_id = size.category_id
        else:
            category_id = None

        defaults = {
            "name": (size.name if size is not None else _dims_label(width, height)),
            "category_id": category_id,
            "thumbnail": (
                size.thumbnail.name if size is not None and size.thumbnail else None
            ),
            "canva_template_url": (size.canva_template_url if size is not None else "")
            or "",
            "is_published": (size.is_published if size is not None else True),
            "is_active": True,
            "notes": "",
        }
        _, was_created = product_model.objects.get_or_create(
            final_width=width,
            final_height=height,
            defaults=defaults,
        )
        if was_created:
            created += 1
        else:
            existing += 1
    return {"products_created": created, "products_existing": existing}
