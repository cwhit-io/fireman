from typing import Literal

from django.shortcuts import get_object_or_404
from ninja import Router, Schema
from ninja.errors import HttpError

router = Router(tags=["impose"])

# Per-job option values: duplex override and PrintJob.FitMode.
DuplexMode = Literal["simplex", "duplex_long", "duplex_short"]
FitMode = Literal["stretch", "cover", "center"]


class OptionOut(Schema):
    """One derived product option (cutter profile × paper stock)."""

    cutter_profile_id: int
    cutter_profile_name: str
    paper_stock_id: int
    paper_stock_key: str
    paper_stock_name: str
    crease_label: str
    sheet_label: str
    label: str


class ProductOut(Schema):
    """A Product with its derived options, returned by the API."""

    id: int
    name: str
    label: str
    category: str | None = None
    final_width: float
    final_height: float
    allow_mailmerge: bool = False
    is_published: bool = True
    is_featured: bool = False
    options: list[OptionOut] = []


def _product_out(product, *, include_inactive: bool = False) -> dict:
    from apps.impose.options import derive_options

    return {
        "id": product.pk,
        "name": product.name,
        "label": product.label,
        "category": product.category.name if product.category_id else None,
        "final_width": float(product.final_width),
        "final_height": float(product.final_height),
        "allow_mailmerge": bool(product.allow_mailmerge),
        "is_published": bool(product.is_published),
        "is_featured": bool(product.is_featured),
        "options": [
            {
                "cutter_profile_id": opt.cutter_profile_id,
                "cutter_profile_name": opt.cutter_profile_name,
                "paper_stock_id": opt.paper_stock_id,
                "paper_stock_key": opt.paper_stock_key,
                "paper_stock_name": opt.paper_stock_name,
                "crease_label": opt.crease_label,
                "sheet_label": opt.sheet_label,
                "label": opt.label,
            }
            for opt in derive_options(product, include_inactive=include_inactive)
        ],
    }


@router.get("/products", response=list[ProductOut], summary="List products + options")
def list_products(request):
    """Return active products that have at least one derived option."""
    from apps.impose.models import Product
    from apps.impose.options import derive_options

    products = (
        Product.objects.filter(is_active=True)
        .select_related("category")
        .in_size_order()
    )
    # Defensive: zero-option products are deactivated by curation/data
    # migration, but are also excluded from the API so no picker can select
    # an unresolvable product.
    return [_product_out(p) for p in products if derive_options(p)]


@router.get(
    "/products/{product_id}",
    response=ProductOut,
    summary="Get a single product with its derived options",
)
def get_product(request, product_id: int):
    """Return one active product with derived options (zero-option -> 404)."""
    from apps.impose.models import Product
    from apps.impose.options import derive_options

    product = get_object_or_404(
        Product.objects.select_related("category"), pk=product_id, is_active=True
    )
    if not derive_options(product):
        raise HttpError(404, "Product not found.")
    return _product_out(product)


# ── Deprecated template-path aliases (lane G compat) ──────────────────────
# ImpositionTemplate is retired. List/read map cleanly onto Product + derived
# options; create cannot map and returns 410 with guidance. Old paths never
# 500 and never dangle.

_TEMPLATE_DEPRECATION = (
    "ImpositionTemplate is retired (Option A). Products with derived options "
    "replace templates: GET /api/impose/products lists products with their "
    "options; pass product_id + cutter_profile_id + paper_stock_id to "
    "POST /api/jobs/upload or POST /api/impose/{job_id}/impose."
)


@router.get(
    "/templates",
    response=list[ProductOut],
    summary="DEPRECATED alias: list products with derived options",
    include_in_schema=False,
    openapi_extra={"deprecated": True},
)
def list_templates_deprecated(request):
    """Deprecated alias for GET /api/impose/products (templates retired)."""
    return list_products(request)


@router.get(
    "/templates/{template_id}",
    response=ProductOut,
    summary="DEPRECATED alias: read one product with derived options",
    include_in_schema=False,
    openapi_extra={"deprecated": True},
)
def get_template_deprecated(request, template_id: int):
    """Deprecated alias for GET /api/impose/products/{id} (templates retired)."""
    from apps.impose.models import Product
    from apps.impose.options import derive_options

    product = Product.objects.filter(pk=template_id, is_active=True).first()
    if product is None or not derive_options(product):
        raise HttpError(404, _TEMPLATE_DEPRECATION)
    return _product_out(product)


@router.post(
    "/templates",
    summary="DEPRECATED: template creation is retired (410 with guidance)",
    include_in_schema=False,
    openapi_extra={"deprecated": True},
)
def create_template_deprecated(request):
    """Template creation cannot map onto Option A; returns 410 with guidance."""
    raise HttpError(410, _TEMPLATE_DEPRECATION)


@router.post("/{job_id}/impose", summary="Queue imposition for a job")
def impose_job(
    request,
    job_id: str,
    product_id: int | None = None,
    cutter_profile_id: int | None = None,
    paper_stock_id: int | None = None,
    duplex: DuplexMode | None = None,
    fit_mode: FitMode | None = None,
):
    """
    Enqueue the imposition task for *job_id*. Imposition only; never sends.

    Optionally (re)assign the job's product option with ``product_id`` +
    ``cutter_profile_id`` + ``paper_stock_id`` (one derived option, validated
    against the product) before imposing. Optional duplex
    (simplex / duplex_long / duplex_short) and fit_mode (cover / center) are
    saved on the job before imposing.
    """
    from apps.impose.tasks import impose_job_task
    from apps.jobs.models import PrintJob

    job = get_object_or_404(PrintJob, pk=job_id)
    fields = []
    if duplex is not None:
        job.is_double_sided = duplex != "simplex"
        fields.append("is_double_sided")
    if fit_mode is not None:
        job.fit_mode = fit_mode
        fields.append("fit_mode")

    if (
        product_id is not None
        or cutter_profile_id is not None
        or paper_stock_id is not None
    ):
        from apps.cutter.models import CutterProfile
        from apps.estimates.models import PaperStock
        from apps.impose.jobspec import JobSpecError
        from apps.impose.models import Product
        from apps.impose.options import derive_options, resolve_product_job_spec

        if product_id is None or cutter_profile_id is None or paper_stock_id is None:
            raise HttpError(
                400,
                "product_id, cutter_profile_id and paper_stock_id are required "
                "together (one derived option).",
            )
        product = get_object_or_404(Product, pk=product_id, is_active=True)
        option = next(
            (
                opt
                for opt in derive_options(product)
                if opt.cutter_profile_id == cutter_profile_id
                and opt.paper_stock_id == paper_stock_id
            ),
            None,
        )
        if option is None:
            raise HttpError(
                400,
                "That cutter profile / paper stock pairing is not a derived "
                "option of the selected product.",
            )
        cutter_profile = get_object_or_404(CutterProfile, pk=cutter_profile_id)
        stock = get_object_or_404(PaperStock, pk=paper_stock_id)
        try:
            spec = resolve_product_job_spec(product, cutter_profile, stock)
        except JobSpecError as exc:
            raise HttpError(400, str(exc)) from None
        job.product = product
        job.cutter_profile = cutter_profile
        job.paper_stock = stock
        job.uses_product_option = True
        job.product_option_label = option.label
        job.job_spec = spec.to_dict()
        fields.extend(
            [
                "product",
                "cutter_profile",
                "paper_stock",
                "uses_product_option",
                "product_option_label",
                "job_spec",
            ]
        )

    if fields:
        fields.append("updated_at")
        job.save(update_fields=fields)

    impose_job_task.delay(job_id)
    return {
        "queued": True,
        "job_id": job_id,
        "product_id": product_id,
        "cutter_profile_id": cutter_profile_id,
        "paper_stock_id": paper_stock_id,
        "duplex": duplex,
        "fit_mode": fit_mode,
    }
