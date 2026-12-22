"""Idempotent Option A backfill pairing legacy PrintJobs with product fields.

Called from the jobs migration with *historical* model classes
(``apps.get_model(...)``) and from views/services/tests with the real models,
so this module must not import any app models at module level (mirroring
``apps/impose/product_backfill.py``).

The backfill only fills still-NULL reference fields on jobs that resolve
through a legacy ImpositionTemplate (``uses_product_option=False``):

- ``cutter_profile`` from the template's paired CutterProfile.
- ``product`` by exact final-dimension match against the cutter's cut dims.
- ``paper_stock`` from the job's own JobSpec snapshot, then the template
  pairing defaults — only when the stock sheet exactly matches the cutter
  sheet, so re-resolution of old jobs cannot break.
- ``printer_profile`` from the template pairing when the job has none (an
  equal profile is not an override, so resolution is unchanged).

``uses_product_option`` jobs are never touched, and existing values are never
overwritten, so re-running is a no-op.
"""

from __future__ import annotations

from typing import Any


def _real_models():
    """Real model classes for runtime callers (lazy: migration-safe module)."""
    from apps.estimates.models import PaperStock
    from apps.impose.models import Product

    return Product, PaperStock


def _dimension_readers():
    """Stage 1 dimension readers (lazy import: options.py imports models)."""
    from apps.impose.options import cutter_cut_dims, cutter_sheet_dims, stock_sheet_dims

    return cutter_cut_dims, cutter_sheet_dims, stock_sheet_dims


def build_product_index(product_model=None) -> dict:
    """Map (final_width, final_height) -> product for exact-dimension matching."""
    if product_model is None:
        product_model, _ = _real_models()
    index = {}
    for product in product_model.objects.all().iterator():
        index[(product.final_width, product.final_height)] = product
    return index


def _snapshot_stock_id(job) -> int | None:
    """Paper stock id recorded in the job's own JobSpec snapshot, if any."""
    spec = getattr(job, "job_spec", None)
    if not isinstance(spec, dict):
        return None
    media = spec.get("media")
    if not isinstance(media, dict):
        return None
    raw = media.get("paper_stock_id")
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def _template_default_stock(template) -> Any:
    if getattr(template, "paper_stock_id", None):
        return template.paper_stock
    profile = getattr(template, "printer_profile", None)
    if profile is not None and getattr(profile, "paper_stock_id", None):
        return profile.paper_stock
    return None


def backfill_job_product_fields(
    job,
    *,
    product_model=None,
    paper_stock_model=None,
    product_index: dict | None = None,
    commit: bool = True,
) -> list[str]:
    """Fill Option A reference fields on one legacy *job* from its template.

    Returns the list of field names changed. Only empty fields are filled and
    product-option jobs are skipped, so the function is idempotent.
    """
    if getattr(job, "uses_product_option", False):
        return []
    if not getattr(job, "imposition_template_id", None):
        return []
    template = job.imposition_template
    if template is None:
        return []

    if product_model is None or paper_stock_model is None:
        real_product, real_stock = _real_models()
        product_model = product_model or real_product
        paper_stock_model = paper_stock_model or real_stock
    cutter_cut_dims, cutter_sheet_dims, stock_sheet_dims = _dimension_readers()

    changed: list[str] = []

    profile = template.cutter_profile if template.cutter_profile_id else None
    if profile is not None and not job.cutter_profile_id:
        job.cutter_profile = profile
        changed.append("cutter_profile")

    if profile is not None and not job.product_id:
        if product_index is None:
            product_index = build_product_index(product_model)
        product = product_index.get(cutter_cut_dims(profile))
        if product is not None:
            job.product = product
            changed.append("product")

    if not job.paper_stock_id:
        stock = None
        snapshot_id = _snapshot_stock_id(job)
        if snapshot_id is not None:
            stock = paper_stock_model.objects.filter(pk=snapshot_id).first()
        if stock is None:
            stock = _template_default_stock(template)
        if stock is not None and profile is not None:
            sheet = cutter_sheet_dims(profile)
            stock_sheet = stock_sheet_dims(stock)
            if sheet is not None and stock_sheet is not None and sheet == stock_sheet:
                job.paper_stock = stock
                changed.append("paper_stock")

    if not job.printer_profile_id and template.printer_profile_id:
        job.printer_profile = template.printer_profile
        changed.append("printer_profile")

    if commit and changed and getattr(job, "pk", None) is not None:
        job.save(update_fields=[*changed, "updated_at"])
    return changed


def backfill_all_jobs(
    job_model,
    *,
    product_model=None,
    paper_stock_model=None,
) -> dict:
    """Backfill every legacy job; used by the migration. Returns counts."""
    if product_model is None or paper_stock_model is None:
        real_product, real_stock = _real_models()
        product_model = product_model or real_product
        paper_stock_model = paper_stock_model or real_stock
    product_index = build_product_index(product_model)
    counts = {"jobs": 0, "updated": 0, "fields": {}}
    qs = job_model.objects.filter(uses_product_option=False).select_related(
        "imposition_template__cutter_profile",
        "imposition_template__printer_profile__paper_stock",
        "imposition_template__paper_stock",
    )
    for job in qs.iterator():
        counts["jobs"] += 1
        changed = backfill_job_product_fields(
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


def backfill_job_spec_snapshots(job_model) -> dict:
    """Persist a JobSpec snapshot on every job that lacks one (idempotent).

    Runs before the legacy imposition_template FK is dropped so historical
    jobs keep resolving through their persisted snapshot even when their
    product-option reference fields are incomplete. Jobs that cannot resolve
    are skipped and reported, never blocked.
    """
    from apps.jobs.services import resolve_job_spec_for_job

    counts = {"jobs": 0, "snapshotted": 0, "skipped": 0, "errors": []}
    for job in job_model.objects.all().iterator():
        existing = getattr(job, "job_spec", None)
        if isinstance(existing, dict) and existing.get("geometry"):
            continue
        counts["jobs"] += 1
        try:
            spec = resolve_job_spec_for_job(job, validate_fiery=False, warn=False)
        except Exception as exc:  # resolution must never block the migration
            counts["skipped"] += 1
            counts["errors"].append(f"{job.pk}: {exc}")
            continue
        job.job_spec = spec.to_dict()
        job.save(update_fields=["job_spec", "updated_at"])
        counts["snapshotted"] += 1
    return counts
