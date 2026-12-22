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

from decimal import Decimal, InvalidOperation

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


def _opt_decimal(value):
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _norm_dim_pair(width, height):
    """Orientation-normalized (min, max) point pair, else None."""
    w = _opt_decimal(width)
    h = _opt_decimal(height)
    if w is None or h is None:
        return None
    return (min(w, h), max(w, h))


def _obj_dims(obj, width_field, height_field):
    return _norm_dim_pair(
        getattr(obj, width_field, None), getattr(obj, height_field, None)
    )


def _dims_close(first, second, tolerance_pt=0.01) -> bool:
    if first is None or second is None:
        return False
    return abs(first[0] - second[0]) <= Decimal(str(tolerance_pt)) and abs(
        first[1] - second[1]
    ) <= Decimal(str(tolerance_pt))


def _model_has_field(model, field_name: str) -> bool:
    try:
        return any(
            getattr(field, "name", None) == field_name
            for field in model._meta.get_fields()
        )
    except Exception:  # noqa: BLE001 - fake/minimal legacy model objects
        return hasattr(model, field_name)


def _require_legacy_fields(model, fields, function_name: str) -> None:
    missing = [field for field in fields if not _model_has_field(model, field)]
    if missing:
        raise RuntimeError(
            f"{function_name} is a legacy migration-only helper; "
            f"{model!r} no longer has {', '.join(missing)}."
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
    _require_legacy_fields(
        cutter_profile_model,
        ("cut_size", "sheet_size"),
        "backfill_cutter_profile_dimensions",
    )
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
    _require_legacy_fields(
        paper_stock_model, ("sheet_size",), "backfill_paper_stock_dimensions"
    )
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
    _require_legacy_fields(
        paper_stock_model,
        ("sheet_size",),
        "fold_printer_profile_presets",
    )
    _require_legacy_fields(
        printer_profile_model,
        ("paper_stock", "active"),
        "fold_printer_profile_presets",
    )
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
    whose final dimensions match its paired CutterProfile's cut dimensions.
    Matching is orientation-normalized (180° swapped width/height counts as
    the same finished size): exact match first, then a 0.01 pt tolerance for
    Duplo mm rounding. Products are only ever flagged True, never cleared, so
    re-running is a no-op once applied.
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
        norm_dims = _norm_dim_pair(dims[0], dims[1])
        match = next(
            (
                product
                for product in products
                if _norm_dim_pair(product.final_width, product.final_height)
                == norm_dims
            ),
            None,
        )
        if match is None:
            match = next(
                (
                    product
                    for product in products
                    if _dims_close(
                        _norm_dim_pair(product.final_width, product.final_height),
                        norm_dims,
                        tolerance_pt,
                    )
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
    _require_legacy_fields(cutter_profile_model, ("cut_size",), "backfill_products")
    _require_legacy_fields(size_model, ("width", "height"), "backfill_products")
    _require_legacy_fields(
        template_model,
        ("cutter_profile", "product_category"),
        "backfill_products",
    )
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


# ── Migration-safe Option A curation helpers ───────────────────────────────


def deactivate_zero_option_products(
    product_model,
    cutter_profile_model,
    paper_stock_model,
) -> dict:
    """Deactivate/unpublish active Products that derive zero options.

    Matching is orientation-normalized for both cut and sheet dimensions.
    Rows are never deleted; IDs are returned for planning/audit output.
    """
    profiles = [
        profile
        for profile in cutter_profile_model.objects.all().iterator()
        if getattr(profile, "active", True)
        and _obj_dims(profile, "cut_width", "cut_height") is not None
        and _obj_dims(profile, "sheet_width", "sheet_height") is not None
    ]
    stocks = [
        stock
        for stock in paper_stock_model.objects.all().iterator()
        if getattr(stock, "active", True)
        and _obj_dims(stock, "sheet_width", "sheet_height") is not None
    ]
    stock_norms = {_obj_dims(stock, "sheet_width", "sheet_height") for stock in stocks}
    deactivated = []
    for product in product_model.objects.all().iterator():
        if not getattr(product, "is_active", True):
            continue
        final_dims = _obj_dims(product, "final_width", "final_height")
        if final_dims is None:
            continue
        has_option = any(
            _obj_dims(profile, "cut_width", "cut_height") == final_dims
            and _obj_dims(profile, "sheet_width", "sheet_height") in stock_norms
            for profile in profiles
        )
        if has_option:
            continue
        changes = {"is_active": False}
        if getattr(product, "is_published", False):
            changes["is_published"] = False
        product_model.objects.filter(pk=product.pk).update(**changes)
        deactivated.append(product.pk)
    return {
        "products_deactivated": len(deactivated),
        "product_ids": deactivated,
    }


def deactivate_zero_option_profiles(
    cutter_profile_model,
    product_model,
    paper_stock_model,
    *,
    job_model=None,
    mailmerge_job_model=None,
) -> dict:
    """Deactivate active CutterProfiles that derive zero options.

    A dimension-bearing active profile is kept only when at least one active
    Product matches its orientation-normalized cut size AND at least one
    active PaperStock matches its orientation-normalized sheet size. Profiles
    referenced by a PrintJob or MailMergeJob are skipped for job history
    safety. Profiles without cut/sheet dimensions are inert and left alone.
    """
    active_products = [
        product
        for product in product_model.objects.all().iterator()
        if getattr(product, "is_active", True)
        and _obj_dims(product, "final_width", "final_height") is not None
    ]
    product_norms = {
        _obj_dims(product, "final_width", "final_height") for product in active_products
    }
    stock_norms = {
        _obj_dims(stock, "sheet_width", "sheet_height")
        for stock in paper_stock_model.objects.all().iterator()
        if getattr(stock, "active", True)
        and _obj_dims(stock, "sheet_width", "sheet_height") is not None
    }
    deactivated = []
    skipped_jobs = []
    for profile in cutter_profile_model.objects.all().iterator():
        if not getattr(profile, "active", True):
            continue
        cut_dims = _obj_dims(profile, "cut_width", "cut_height")
        sheet_dims = _obj_dims(profile, "sheet_width", "sheet_height")
        if cut_dims is None or sheet_dims is None:
            continue
        if cut_dims in product_norms and sheet_dims in stock_norms:
            continue
        referenced = False
        if (
            job_model is not None
            and job_model.objects.filter(cutter_profile_id=profile.pk).exists()
        ):
            referenced = True
        if (
            mailmerge_job_model is not None
            and mailmerge_job_model.objects.filter(
                cutter_profile_id=profile.pk
            ).exists()
        ):
            referenced = True
        if referenced:
            skipped_jobs.append(profile.pk)
            continue
        cutter_profile_model.objects.filter(pk=profile.pk).update(active=False)
        deactivated.append(profile.pk)
    return {
        "profiles_deactivated": len(deactivated),
        "profile_ids": deactivated,
        "profiles_skipped_for_jobs": skipped_jobs,
    }


def repoint_job_product_fks(job_model, product_model) -> dict:
    """Repoint jobs from deactivated duplicate Products to canonical ones.

    A job whose Product is inactive is moved to the active Product with the
    same orientation-normalized final size, when one exists. Only the
    ``product`` FK is changed: cutter_profile, paper_stock and JobSpec stay
    intact. Jobs with no active canonical match are left untouched and
    reported.
    """
    products = list(product_model.objects.all().iterator())
    active_by_dims = {}
    for product in sorted(products, key=lambda item: item.pk):
        if not getattr(product, "is_active", True):
            continue
        dims = _obj_dims(product, "final_width", "final_height")
        if dims is not None and dims not in active_by_dims:
            active_by_dims[dims] = product
    product_by_id = {product.pk: product for product in products}
    repointed = []
    unresolved = []
    for job in job_model.objects.all().iterator():
        product_id = getattr(job, "product_id", None)
        if product_id is None:
            continue
        product = product_by_id.get(product_id)
        if product is not None and getattr(product, "is_active", True):
            continue
        if product is None:
            unresolved.append(job.pk)
            continue
        dims = _obj_dims(product, "final_width", "final_height")
        canonical = active_by_dims.get(dims)
        if canonical is None:
            unresolved.append(job.pk)
            continue
        job_model.objects.filter(pk=job.pk).update(product_id=canonical.pk)
        repointed.append({"job_id": job.pk, "from": product_id, "to": canonical.pk})
    return {
        "jobs_repointed": len(repointed),
        "repointed": repointed,
        "unresolved_job_ids": unresolved,
    }
