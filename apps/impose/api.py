from typing import Literal

from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404
from ninja import Router, Schema
from ninja.errors import HttpError

from .serialization import (
    _resolve_reference,
    format_validation_error,
)

router = Router(tags=["impose"])

# Per-job option values: duplex override and PrintJob.FitMode.
DuplexMode = Literal["simplex", "duplex_long", "duplex_short"]
FitMode = Literal["cover", "center"]


class TemplateOut(Schema):
    """Imposition template pairing details returned by the API."""

    id: int
    name: str
    product_category: str | None = None
    cutter_profile: str | None = None
    printer_profile: str | None = None
    paper_stock: str | None = None
    sheet_width: float | None = None
    sheet_height: float | None = None
    cut_width: float | None = None
    cut_height: float | None = None
    columns: int = 1
    rows: int = 1
    duplo_code: str = ""
    notes: str = ""
    allow_mailmerge: bool = False
    is_published: bool = True


class TemplateIn(Schema):
    """Fields accepted when creating a new imposition template."""

    name: str
    product_category: str | None = None
    cutter_profile: str | None = None
    printer_profile: str | None = None
    paper_stock: str | None = None
    notes: str = ""
    allow_mailmerge: bool = False
    is_published: bool = True


def _template_out(template) -> dict:
    profile = template.cutter_profile if template.cutter_profile_id else None
    sheet = profile.sheet_size if profile and profile.sheet_size_id else None
    cut = profile.cut_size if profile and profile.cut_size_id else None
    return {
        "id": template.pk,
        "name": template.name,
        "product_category": template.product_category.name
        if template.product_category_id
        else None,
        "cutter_profile": profile.name if profile else None,
        "printer_profile": template.printer_profile.name
        if template.printer_profile_id
        else None,
        "paper_stock": template.paper_stock.key if template.paper_stock_id else None,
        "sheet_width": float(sheet.width) if sheet else None,
        "sheet_height": float(sheet.height) if sheet else None,
        "cut_width": float(cut.width) if cut else None,
        "cut_height": float(cut.height) if cut else None,
        "columns": int(profile.columns) if profile else 1,
        "rows": int(profile.rows) if profile else 1,
        "duplo_code": str(profile.duplo_code or "") if profile else "",
        "notes": template.notes,
        "allow_mailmerge": template.allow_mailmerge,
        "is_published": template.is_published,
    }


@router.get(
    "/templates", response=list[TemplateOut], summary="List imposition templates"
)
def list_templates(request):
    """Return all available imposition templates."""
    from apps.impose.models import ImpositionTemplate

    templates = ImpositionTemplate.objects.select_related(
        "product_category",
        "cutter_profile__sheet_size",
        "cutter_profile__cut_size",
        "printer_profile",
        "paper_stock",
    ).order_by("name")
    return [_template_out(t) for t in templates]


@router.get(
    "/templates/{template_id}",
    response=TemplateOut,
    summary="Get a single imposition template",
)
def get_template(request, template_id: int):
    """Return details for the imposition template identified by *template_id*."""
    from apps.impose.models import ImpositionTemplate

    template = get_object_or_404(
        ImpositionTemplate.objects.select_related(
            "product_category",
            "cutter_profile__sheet_size",
            "cutter_profile__cut_size",
            "printer_profile",
            "paper_stock",
        ),
        pk=template_id,
    )
    return _template_out(template)


@router.post(
    "/templates", response=TemplateOut, summary="Create an imposition template"
)
def create_template(request, data: TemplateIn):
    """Create and persist a new imposition template pairing after validation."""
    from apps.cutter.models import CutterProfile
    from apps.estimates.models import PaperStock
    from apps.impose.models import ImpositionTemplate, ProductCategory
    from apps.routing.models import PrinterProfile

    fields = {
        "name": data.name,
        "notes": data.notes,
        "allow_mailmerge": data.allow_mailmerge,
        "is_published": data.is_published,
    }
    for source, model, field_name, aliases in (
        (data.product_category, ProductCategory, "product_category_id", ()),
        (data.cutter_profile, CutterProfile, "cutter_profile_id", ("duplo_code",)),
        (data.printer_profile, PrinterProfile, "printer_profile_id", ()),
        (data.paper_stock, PaperStock, "paper_stock_id", ("key",)),
    ):
        if source is None:
            continue
        obj = _resolve_reference(model, source, aliases=aliases)
        if obj is None:
            raise HttpError(400, f"Unknown {source!r} reference for {field_name}.")
        fields[field_name] = obj.pk

    template = ImpositionTemplate(**fields)
    try:
        template.full_clean()
    except ValidationError as exc:
        raise HttpError(400, format_validation_error(exc)) from None
    template.save()
    template = ImpositionTemplate.objects.select_related(
        "product_category",
        "cutter_profile__sheet_size",
        "cutter_profile__cut_size",
        "printer_profile",
        "paper_stock",
    ).get(pk=template.pk)
    return _template_out(template)


@router.post("/{job_id}/impose", summary="Queue imposition for a job")
def impose_job(
    request,
    job_id: str,
    template_id: int | None = None,
    duplex: DuplexMode | None = None,
    fit_mode: FitMode | None = None,
):
    """
    Enqueue the imposition task for *job_id*.  Optionally override the
    template with *template_id*.  Imposition only; never sends to a printer.

    Optional duplex (simplex / duplex_long / duplex_short), fit_mode
    (cover / center), and template_id are saved on the job before imposing,
    so this and later re-imposition use them.
    """
    from apps.impose.tasks import impose_job_task

    if duplex is not None or fit_mode is not None or template_id:
        from apps.impose.models import ImpositionTemplate
        from apps.jobs.models import PrintJob

        job = get_object_or_404(PrintJob, pk=job_id)
        fields = []
        if duplex is not None:
            job.is_double_sided = duplex != "simplex"
            fields.append("is_double_sided")
        if fit_mode is not None:
            job.fit_mode = fit_mode
            fields.append("fit_mode")
        if template_id:
            template = (
                ImpositionTemplate.objects.select_related(
                    "cutter_profile", "printer_profile"
                )
                .filter(pk=template_id)
                .first()
            )
            if template is not None:
                job.imposition_template = template
                job.printer_profile = template.printer_profile
                fields.extend(["imposition_template", "printer_profile"])
        if fields:
            fields.append("updated_at")
            job.save(update_fields=fields)

    impose_job_task.delay(job_id, template_id)
    return {
        "queued": True,
        "job_id": job_id,
        "template_id": template_id,
        "duplex": duplex,
        "fit_mode": fit_mode,
    }
