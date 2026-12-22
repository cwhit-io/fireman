"""Product + derived-option selection for mail-merge jobs (Option A cutover).

New mail-merge jobs pick a Product (final cut size) plus one of its derived
options — a cutter profile (layout) paired with a paper stock — instead of an
ImpositionTemplate. The legacy ``impose_template`` FK keeps working for jobs
created before the cutover; everything here is additive.

Eligibility mirrors the legacy ``allow_mailmerge`` template flag: a derived
option group is offered when its cutter profile has a paired template flagged
``allow_mailmerge``. That flag moves to the product/option curation lane when
templates are retired.
"""

from __future__ import annotations

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.jobspec import JobSpec, JobSpecError, resolve_job_spec
from apps.impose.models import ImpositionTemplate, Product
from apps.impose.options import (
    cutter_cut_dims,
    cutter_sheet_dims,
    derive_option_groups,
    resolve_product_job_spec,
    stock_sheet_dims,
)

DIM_TOLERANCE_PT = 0.01


def mailmerge_profile_ids() -> set[int]:
    """Cutter profile ids eligible for mail-merge (legacy allow_mailmerge flag)."""
    return set(
        ImpositionTemplate.objects.filter(allow_mailmerge=True)
        .exclude(cutter_profile__isnull=True)
        .values_list("cutter_profile_id", flat=True)
    )


def mailmerge_option_rows() -> tuple[list[dict], list[dict]]:
    """Return ``(products, options)`` rows for the mail-merge picker selects.

    One product row per active Product with at least one eligible derived
    option group; one option row per derived option (cutter profile × paper
    stock) with a ``"<cutter_pk>:<stock_pk>"`` value.
    """
    allowed = mailmerge_profile_ids()
    products: list[dict] = []
    options: list[dict] = []
    rows = Product.objects.filter(is_active=True).order_by("category__name", "name")
    for product in rows:
        groups = [
            group
            for group in derive_option_groups(product)
            if group.cutter_profile.pk in allowed
        ]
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

    Returns ``(product, cutter_profile, paper_stock)`` when the pairing is a
    valid derived option of the product and the cutter profile is mail-merge
    eligible, else ``None``.
    """
    try:
        product_id = int(product_pk)
        cutter_pk, stock_pk = str(option_value).split(":", 1)
        cutter_id, stock_id = int(cutter_pk), int(stock_pk)
    except (TypeError, ValueError):
        return None
    product = Product.objects.filter(pk=product_id, is_active=True).first()
    if product is None:
        return None
    profile = CutterProfile.objects.filter(pk=cutter_id, active=True).first()
    stock = PaperStock.objects.filter(pk=stock_id, active=True).first()
    if profile is None or stock is None:
        return None
    if profile.pk not in mailmerge_profile_ids():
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


class ProfileTemplateShim:
    """Template-like shim so impose services resolve geometry from a CutterProfile.

    ``resolve_geometry`` / ``get_template_effective_margins`` /
    ``impose_from_template`` only read ``template.cutter_profile`` (plus
    name/pk for error messages), so a derived option's cutter profile can
    drive the exact same imposition code path without touching apps/impose.
    Replace with the jobs lane's shared option-impose helper once it lands.
    """

    def __init__(self, profile, name: str = ""):
        self.cutter_profile = profile
        self.name = name or getattr(profile, "name", "") or "product option"
        self.pk = None


def job_layout_source(job):
    """Return the template-like object driving gang-up layout for *job*.

    Prefers the Option A product option (cutter profile), falls back to the
    legacy imposition template, else ``None`` (auto-compute gang-up grid).
    """
    if job.cutter_profile_id and job.cutter_profile is not None:
        product_name = str(job.product) if job.product_id else ""
        return ProfileTemplateShim(job.cutter_profile, name=product_name)
    if job.impose_template_id:
        return job.impose_template
    return None


def resolve_mailmerge_job_spec(job) -> JobSpec:
    """Resolve the JobSpec for a mail-merge send (gang-up master or addresses).

    Option A jobs resolve through :func:`resolve_product_job_spec` (product +
    cutter profile + paper stock); legacy jobs through
    :func:`resolve_job_spec` on their imposition template.
    """
    if job.product_id and job.cutter_profile_id:
        return resolve_product_job_spec(
            job.product, job.cutter_profile, job.paper_stock
        )
    template = job.impose_template if job.impose_template_id else None
    if template is not None:
        return resolve_job_spec(template)
    raise JobSpecError(
        "Assign a product option or an imposition template with a paired "
        "PrinterProfile first."
    )


def map_template_to_option(template) -> tuple | None:
    """Map a legacy imposition template to ``(product, cutter_profile, stock)``.

    Used when a legacy ``impose_template_id`` is posted: the template's cutter
    profile maps to the Product with matching final dimensions, and the stock
    is the template's paper stock (else its printer profile's stock) when it
    still pairs with the profile's sheet. Returns ``None`` when the template
    has no cutter profile; the caller then keeps the legacy template as-is.
    """
    if template is None or template.cutter_profile_id is None:
        return None
    profile = template.cutter_profile
    dims = cutter_cut_dims(profile)
    if dims is None:
        return None
    product = Product.objects.filter(
        is_active=True, final_width=dims[0], final_height=dims[1]
    ).first()
    if product is None:
        for candidate in Product.objects.filter(is_active=True):
            if (
                abs(float(candidate.final_width) - float(dims[0])) <= DIM_TOLERANCE_PT
                and abs(float(candidate.final_height) - float(dims[1]))
                <= DIM_TOLERANCE_PT
            ):
                product = candidate
                break
    stock = None
    if template.paper_stock_id:
        stock = template.paper_stock
    elif template.printer_profile_id and template.printer_profile.paper_stock_id:
        stock = template.printer_profile.paper_stock
    if stock is not None:
        sheet_dims = cutter_sheet_dims(profile)
        if sheet_dims is None or stock_sheet_dims(stock) != sheet_dims:
            stock = None
    return (product, profile, stock)
