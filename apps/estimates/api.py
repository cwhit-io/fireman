from typing import Any

from django.urls import reverse
from ninja import Router, Schema
from ninja.errors import HttpError

from .forms import INK_CHOICES, EstimateLineForm
from .pricing import active_stocks
from .services import EstimateInputError, create_estimate

router = Router(tags=["estimates"])


class EstimateIn(Schema):
    """One estimate with one part. Each line uses the same fields as the web estimate form."""

    title: str
    notes: str = ""
    ministry: str = ""
    gl_number: str = ""
    account_name: str = ""
    lines: list[dict[str, Any]]


class EstimateOut(Schema):
    id: int
    title: str
    total: str | None = None
    per_piece: str | None = None
    paper_unknown: bool
    one_line: str
    url: str


@router.post(
    "/",
    response={201: EstimateOut, 400: dict},
    summary="Create and price an estimate; it appears in the Estimates list",
)
def create_estimate_api(request, payload: EstimateIn):
    try:
        estimate = create_estimate(payload.model_dump())
    except EstimateInputError as exc:
        raise HttpError(400, str(exc)) from exc
    result = estimate.result or {}
    return 201, EstimateOut(
        id=estimate.pk,
        title=estimate.title,
        total=str(estimate.total) if estimate.total is not None else None,
        per_piece=str(estimate.per_piece) if estimate.per_piece is not None else None,
        paper_unknown=estimate.paper_unknown,
        one_line=result.get("one_line", ""),
        url=request.build_absolute_uri(reverse("estimates:edit", args=[estimate.pk])),
    )


@router.get(
    "/options",
    summary="Valid stock keys, job types, products, and ink choices for estimate parts",
)
def estimate_options(request):
    from apps.impose.models import Product

    job_types = [
        {"value": value, "label": label}
        for value, label in EstimateLineForm.base_fields["job_type"].choices
        if value
    ]
    stocks = [
        {"key": s.key, "name": s.name, "size": s.size, "kind": s.kind}
        for s in active_stocks()
    ]
    products = [
        {
            "id": p.pk,
            "name": p.name,
            "label": p.label,
            "category_id": p.category_id,
        }
        for p in Product.objects.filter(is_active=True).order_by("name")
    ]
    ink = [{"value": value, "label": label} for value, label in INK_CHOICES]
    return {
        "job_types": job_types,
        "stocks": stocks,
        "products": products,
        "ink": ink,
    }
