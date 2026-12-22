"""Product + derived-option selection for mail-merge jobs (Option A).

Mail-merge jobs pick a Product (final cut size) plus one of its derived
options — a cutter profile (layout) paired with a paper stock. Eligibility
lives on the Product itself (``Product.allow_mailmerge``, backfilled from the
retired ImpositionTemplate flag); every derived option of an eligible product
is offered in the picker.

Gang-up layout and send resolution go through the shared Option A helpers:
``apps.impose.services.profile_imposition_target`` exposes the option's
CutterProfile to the impose engine, and
``apps.impose.options.resolve_product_job_spec`` resolves the JobSpec.
"""

from __future__ import annotations

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.jobspec import JobSpec, JobSpecError
from apps.impose.models import Product
from apps.impose.options import (
    cutter_cut_dims,
    cutter_sheet_dims,
    derive_option_groups,
    resolve_product_job_spec,
    stock_sheet_dims,
)
from apps.impose.services import profile_imposition_target

DIM_TOLERANCE_PT = 0.01


def mailmerge_option_rows() -> tuple[list[dict], list[dict]]:
    """Return ``(products, options)`` rows for the mail-merge picker selects.

    One product row per active mail-merge-eligible Product with at least one
    derived option group; one option row per derived option (cutter profile ×
    paper stock) with a ``"<cutter_pk>:<stock_pk>"`` value.
    """
    products: list[dict] = []
    options: list[dict] = []
    rows = Product.objects.filter(is_active=True, allow_mailmerge=True).order_by(
        "category__name", "name"
    )
    for product in rows:
        groups = derive_option_groups(product)
        if not groups:
            continue
        products.append(
            {
                "id": product.pk,
                "name": product.name,
                "label": product.label,
                "category_id": product.category_id or "",
            }
        )
        for group in groups:
            for option in group.options:
                options.append(
                    {
                        "value": f"{option.cutter_profile_id}:{option.paper_stock_id}",
                        "product_id": product.pk,
                        "cutter_profile_id": option.cutter_profile_id,
                        "paper_stock_id": option.paper_stock_id,
                        "label": option.label,
                        "sheet_label": group.sheet_label,
                        "cols": group.cutter_profile.columns,
                        "rows": group.cutter_profile.rows,
                    }
                )
    return products, options


def resolve_option_choice(product_pk, option_value) -> tuple | None:
    """Resolve a posted ``product_id`` + ``"<cutter_pk>:<stock_pk>"`` choice.

    Returns ``(product, cutter_profile, paper_stock)`` when the product is
    mail-merge eligible and the pairing is a valid derived option of it, else
    ``None``.
    """
    try:
        product_id = int(product_pk)
        cutter_pk, stock_pk = str(option_value).split(":", 1)
        cutter_id, stock_id = int(cutter_pk), int(stock_pk)
    except (TypeError, ValueError):
        return None
    product = Product.objects.filter(
        pk=product_id, is_active=True, allow_mailmerge=True
    ).first()
    if product is None:
        return None
    profile = CutterProfile.objects.filter(pk=cutter_id, active=True).first()
    stock = PaperStock.objects.filter(pk=stock_id, active=True).first()
    if profile is None or stock is None:
        return None
    # The pairing must be a derived option: cut dims == product final dims and
    # stock sheet == cutter sheet (same rule as derive_option_groups).
    final_dims = (product.final_width, product.final_height)
    if cutter_cut_dims(profile) != final_dims:
        return None
    sheet_dims = cutter_sheet_dims(profile)
    if sheet_dims is None or stock_sheet_dims(stock) != sheet_dims:
        return None
    return (product, profile, stock)


def job_layout_source(job):
    """Return the template-shaped object driving gang-up layout for *job*.

    The Option A product option's cutter profile drives layout through the
    shared :func:`profile_imposition_target` helper; jobs without a selected
    option return ``None`` (auto-compute gang-up grid).
    """
    if job.cutter_profile_id and job.cutter_profile is not None:
        product_name = str(job.product) if job.product_id else ""
        return profile_imposition_target(job.cutter_profile, name=product_name)
    return None


def resolve_mailmerge_job_spec(job) -> JobSpec:
    """Resolve the JobSpec for a mail-merge send (gang-up master or addresses).

    Jobs resolve through :func:`resolve_product_job_spec` (product + cutter
    profile + paper stock). Jobs without a selected product option cannot be
    sent and raise :class:`JobSpecError`.
    """
    if job.product_id and job.cutter_profile_id:
        return resolve_product_job_spec(
            job.product, job.cutter_profile, job.paper_stock
        )
    raise JobSpecError("Assign a product option with a paper stock before sending.")
