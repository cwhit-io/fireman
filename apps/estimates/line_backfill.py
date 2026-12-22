"""Rewrite legacy template-keyed estimate lines onto Product option keys.

Saved estimate lines created before the Option A cutover reference an
ImpositionTemplate pk in their ``template`` JSON key. This module rewrites
those keys to the Option A ``product``/``option`` pair (matched through the
template's paired CutterProfile cut dimensions, exact then 0.01 pt
tolerance) so lines keep resolving after ImpositionTemplate is retired.

Called from the estimates migration with *historical* model classes
(``apps.get_model(...)``), so this module must not import any app models at
module level. Lines whose template no longer maps keep their stored values
(the dangling ``template`` key is removed and the line is counted as
unmapped); their last-computed ``pieces_per_sheet`` stays in the JSON.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

DIM_TOLERANCE_PT = Decimal("0.01")


def _opt_decimal(value: Any):
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _profile_cut_dims(profile) -> tuple | None:
    """Cut (width, height) in points: denormalized columns, else cut_size FK."""
    width = _opt_decimal(getattr(profile, "cut_width", None))
    height = _opt_decimal(getattr(profile, "cut_height", None))
    if width is not None and height is not None:
        return (width, height)
    cut_size = (
        getattr(profile, "cut_size", None)
        if getattr(profile, "cut_size_id", None)
        else None
    )
    if cut_size is None:
        return None
    return (_opt_decimal(cut_size.width), _opt_decimal(cut_size.height))


def _match_product(product_model, dims) -> Any:
    """Orientation-normalized exact match first, then 0.01 pt tolerance."""
    norm_dims = (min(dims[0], dims[1]), max(dims[0], dims[1]))
    product = product_model.objects.filter(
        is_active=True, final_width=dims[0], final_height=dims[1]
    ).first()
    if product is None:
        product = product_model.objects.filter(
            is_active=True, final_width=dims[1], final_height=dims[0]
        ).first()
    if product is not None:
        return product
    for candidate in product_model.objects.filter(is_active=True).iterator():
        candidate_dims = (
            min(candidate.final_width, candidate.final_height),
            max(candidate.final_width, candidate.final_height),
        )
        if (
            abs(candidate_dims[0] - norm_dims[0]) <= DIM_TOLERANCE_PT
            and abs(candidate_dims[1] - norm_dims[1]) <= DIM_TOLERANCE_PT
        ):
            return candidate
    return None


def rewrite_legacy_template_lines(
    estimate_model, template_model, product_model
) -> dict:
    """Rewrite every Estimate.lines JSON template key onto product/option."""
    counts = {"estimates": 0, "lines": 0, "mapped": 0, "unmapped": 0}
    templates = {
        t.pk: t
        for t in template_model.objects.select_related("cutter_profile").iterator()
    }
    for estimate in estimate_model.objects.all().iterator():
        lines = estimate.lines if isinstance(estimate.lines, list) else []
        changed = False
        for line in lines:
            if not isinstance(line, dict):
                continue
            template_pk = line.get("template")
            if not template_pk:
                continue
            counts["lines"] += 1
            changed = True
            try:
                pk = int(str(template_pk))
            except (TypeError, ValueError):
                pk = None
            template = templates.get(pk) if pk is not None else None
            profile = (
                getattr(template, "cutter_profile", None)
                if template is not None and getattr(template, "cutter_profile_id", None)
                else None
            )
            dims = _profile_cut_dims(profile) if profile is not None else None
            product = _match_product(product_model, dims) if dims is not None else None
            if product is not None and profile is not None:
                line["product"] = str(product.pk)
                line["option"] = str(profile.pk)
                counts["mapped"] += 1
            else:
                counts["unmapped"] += 1
            line.pop("template", None)
        if changed:
            counts["estimates"] += 1
            estimate.lines = lines
            estimate.save(update_fields=["lines"])
    return counts
