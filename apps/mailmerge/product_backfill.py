"""Legacy migration-only Option A backfill for MailMergeJobs (mailmerge 0015).

Called from the mailmerge migration with *historical* model classes
(``apps.get_model(...)``), so this module must not import any app models at
module level (mirroring ``apps/jobs/product_backfill.py``).

The backfill only fills still-NULL reference fields on jobs that resolve
through a legacy ImpositionTemplate (``impose_template`` FK):

- ``cutter_profile`` from the template's paired CutterProfile.
- ``product`` by exact final-dimension match against the cutter's cut dims,
  else a 0.01 pt tolerance match (Duplo mm rounding).
- ``paper_stock`` from the template's default stock, else its printer
  profile's stock — only when the stock sheet matches the cutter sheet, so
  re-resolution of old jobs cannot break.

Existing values are never overwritten, so re-running is a no-op. Jobs without
a template keep their safe NULLs (auto-compute gang-up grid).

MailMergeJob.impose_template is dropped. Runtime callers with the live models
are guarded out with a RuntimeError before any dropped field is touched; only
the historical migration state can run this.
"""

from __future__ import annotations

from typing import Any

DIM_TOLERANCE_PT = 0.01


def _opt_decimal(value: Any):
    from decimal import Decimal, InvalidOperation

    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _norm_dim_pair(width: Any, height: Any):
    w = _opt_decimal(width)
    h = _opt_decimal(height)
    if w is None or h is None:
        return None
    return (min(w, h), max(w, h))


def _dims_close(first, second, tolerance_pt=DIM_TOLERANCE_PT) -> bool:
    if first is None or second is None:
        return False
    tolerance = _opt_decimal(tolerance_pt)
    return (
        abs(first[0] - second[0]) <= tolerance
        and abs(first[1] - second[1]) <= tolerance
    )


def _model_has_field(model, field_name: str) -> bool:
    try:
        return any(
            getattr(field, "name", None) == field_name
            for field in model._meta.get_fields()
        )
    except Exception:  # noqa: BLE001 - fake/minimal legacy model objects
        return hasattr(model, field_name)


def _require_legacy_job_model(job_model, function_name: str) -> None:
    if not _model_has_field(job_model, "impose_template"):
        raise RuntimeError(
            f"{function_name} is a legacy migration-only helper; "
            "MailMergeJob.impose_template is retired."
        )


def _column_dims(obj: Any, width_field: str, height_field: str):
    width = _opt_decimal(getattr(obj, width_field, None))
    height = _opt_decimal(getattr(obj, height_field, None))
    if width is None or height is None:
        return None
    return (width, height)


def _fk_dims(obj: Any, fk_name: str):
    if getattr(obj, f"{fk_name}_id", None) is None:
        return None
    related = getattr(obj, fk_name, None)
    if related is None:
        return None
    return _column_dims(related, "width", "height")


def cutter_cut_dims(profile: Any):
    """Finished cut (width, height) in points: columns, else cut_size FK."""
    dims = _column_dims(profile, "cut_width", "cut_height")
    return dims if dims is not None else _fk_dims(profile, "cut_size")


def cutter_sheet_dims(profile: Any):
    """Press sheet (width, height) in points: columns, else sheet_size FK."""
    dims = _column_dims(profile, "sheet_width", "sheet_height")
    return dims if dims is not None else _fk_dims(profile, "sheet_size")


def stock_sheet_dims(stock: Any):
    """Press sheet (width, height) in points: columns, else sheet_size FK."""
    dims = _column_dims(stock, "sheet_width", "sheet_height")
    return dims if dims is not None else _fk_dims(stock, "sheet_size")


def _real_models():
    """Real model classes for runtime callers (lazy: migration-safe module)."""
    from apps.estimates.models import PaperStock
    from apps.impose.models import Product

    return Product, PaperStock


def build_product_index(product_model=None) -> dict:
    """Map orientation-normalized final dims -> product."""
    if product_model is None:
        product_model, _ = _real_models()
    index = {}
    for product in product_model.objects.all().iterator():
        dims = _norm_dim_pair(product.final_width, product.final_height)
        if dims is not None:
            index[dims] = product
    return index


def _match_product(product_model, product_index: dict, dims) -> Any:
    """Orientation-normalized exact match first, then 0.01 pt tolerance."""
    norm_dims = _norm_dim_pair(dims[0], dims[1])
    product = product_index.get(norm_dims)
    if product is not None:
        return product
    for candidate in product_model.objects.all().iterator():
        if _dims_close(
            _norm_dim_pair(candidate.final_width, candidate.final_height),
            norm_dims,
        ):
            return candidate
    return None


def _template_default_stock(template) -> Any:
    if getattr(template, "paper_stock_id", None):
        return template.paper_stock
    profile = getattr(template, "printer_profile", None)
    if profile is not None and getattr(profile, "paper_stock_id", None):
        return profile.paper_stock
    return None


def backfill_mailmerge_job_product_fields(
    job,
    *,
    product_model=None,
    paper_stock_model=None,
    product_index: dict | None = None,
    commit: bool = True,
) -> list[str]:
    """Fill Option A reference fields on one legacy mail-merge *job*.

    Returns the list of field names changed. Only empty fields are filled, so
    the function is idempotent.
    """
    if not hasattr(job, "impose_template_id"):
        raise RuntimeError(
            "backfill_mailmerge_job_product_fields is a legacy "
            "migration-only helper; MailMergeJob.impose_template is retired."
        )
    if not getattr(job, "impose_template_id", None):
        return []
    template = job.impose_template
    if template is None:
        return []

    if product_model is None or paper_stock_model is None:
        real_product, real_stock = _real_models()
        product_model = product_model or real_product
        paper_stock_model = paper_stock_model or real_stock

    changed: list[str] = []

    profile = template.cutter_profile if template.cutter_profile_id else None
    if profile is not None and not job.cutter_profile_id:
        job.cutter_profile = profile
        changed.append("cutter_profile")

    if profile is not None and not job.product_id:
        dims = cutter_cut_dims(profile)
        if dims is not None:
            if product_index is None:
                product_index = build_product_index(product_model)
            product = _match_product(product_model, product_index, dims)
            if product is not None:
                job.product = product
                changed.append("product")

    if not job.paper_stock_id:
        stock = _template_default_stock(template)
        if stock is not None and profile is not None:
            sheet = cutter_sheet_dims(profile)
            stock_sheet = stock_sheet_dims(stock)
            if (
                sheet is not None
                and stock_sheet is not None
                and _norm_dim_pair(sheet[0], sheet[1])
                == _norm_dim_pair(stock_sheet[0], stock_sheet[1])
            ):
                job.paper_stock = stock
                changed.append("paper_stock")

    if commit and changed and getattr(job, "pk", None) is not None:
        job.save(update_fields=[*changed, "updated_at"])
    return changed


def backfill_all_mailmerge_jobs(
    job_model,
    *,
    product_model=None,
    paper_stock_model=None,
) -> dict:
    """Backfill every legacy mail-merge job; used by the migration."""
    _require_legacy_job_model(job_model, "backfill_all_mailmerge_jobs")
    if product_model is None or paper_stock_model is None:
        real_product, real_stock = _real_models()
        product_model = product_model or real_product
        paper_stock_model = paper_stock_model or real_stock
    product_index = build_product_index(product_model)
    counts = {"jobs": 0, "updated": 0, "fields": {}}
    qs = job_model.objects.filter(impose_template__isnull=False).select_related(
        "impose_template__cutter_profile",
        "impose_template__printer_profile__paper_stock",
        "impose_template__paper_stock",
    )
    for job in qs.iterator():
        counts["jobs"] += 1
        changed = backfill_mailmerge_job_product_fields(
            job,
            product_model=product_model,
            paper_stock_model=paper_stock_model,
            product_index=product_index,
            commit=True,
        )
        if changed:
            counts["updated"] += 1
            for field in changed:
                counts["fields"][field] = counts["fields"].get(field, 0) + 1
    return counts
