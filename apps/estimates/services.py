"""Create estimates from plain data (used by the PrintOps API).

Runs the same header and line forms, pricing, and save as the web estimate
page, so an estimate made here looks the same in the app.
"""

from .forms import (
    SPEC_KEYS,
    EstimateHeaderForm,
    EstimateLineForm,
    LineFormSet,
    spec_from_cleaned,
)
from .models import Estimate
from .pricing import PricingError, price_estimate, resolve_estimate_paper_stock

HEADER_FIELDS = ("title", "notes", "ministry", "gl_number", "account_name")
# The web header form only asks for a title. These extra fields are stored on the
# estimate (and searched on the list page), so the API sets them directly.
EXTRA_FIELDS = ("notes", "ministry", "gl_number", "account_name")


def _line_defaults() -> dict:
    """Field defaults the web form pre-fills, so omitted part fields behave the same."""
    defaults = {}
    for name, field in EstimateLineForm.base_fields.items():
        if name in SPEC_KEYS and field.initial is not None:
            defaults[name] = _form_value(field.initial)
    return defaults


class EstimateInputError(ValueError):
    """The submitted estimate cannot be saved. The message is safe to show."""


def _form_value(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "on" if value else ""
    if isinstance(value, list | dict):
        raise EstimateInputError(
            "Estimate fields must be plain values, not lists or objects."
        )
    return str(value)


def _form_errors(form) -> str:
    messages = [str(err) for errs in form.errors.values() for err in errs]
    return " ".join(messages) or "Check the estimate fields."


def _formset_errors(formset) -> str:
    messages = [str(err) for err in formset.non_form_errors()]
    for form in formset.forms:
        messages.extend(str(err) for errs in form.errors.values() for err in errs)
    return " ".join(messages) or "Check the part fields."


def create_estimate(data: dict, created_by=None) -> Estimate:
    """Validate, price, and save one estimate. Raises EstimateInputError on bad input."""
    header = EstimateHeaderForm({"title": _form_value(data.get("title"))})
    if not header.is_valid():
        raise EstimateInputError(_form_errors(header))
    title = header.cleaned_data["title"]
    if not title:
        raise EstimateInputError("Give the estimate a title so you can find it later.")

    extra = {}
    for name in EXTRA_FIELDS:
        value = _form_value(data.get(name)).strip()
        max_length = Estimate._meta.get_field(name).max_length
        if max_length and len(value) > max_length:
            raise EstimateInputError(f"{name} is longer than {max_length} characters.")
        extra[name] = value

    lines = data.get("lines") or []
    if not isinstance(lines, list) or not all(isinstance(line, dict) for line in lines):
        raise EstimateInputError("lines must be a list of part objects.")
    if not lines:
        raise EstimateInputError("Add at least one part to price.")

    payload = {"form-TOTAL_FORMS": str(len(lines)), "form-INITIAL_FORMS": "0"}
    defaults = _line_defaults()
    for index, line in enumerate(lines):
        merged = {
            **defaults,
            **{k: _form_value(v) for k, v in line.items() if k in SPEC_KEYS},
        }
        for key, value in merged.items():
            payload[f"form-{index}-{key}"] = value

    formset = LineFormSet(payload)
    if not formset.is_valid():
        raise EstimateInputError(_formset_errors(formset))
    specs = [
        spec_from_cleaned(form.cleaned_data)
        for form in formset.forms
        if form.cleaned_data
    ]
    if not specs:
        raise EstimateInputError("Add at least one part to price.")

    try:
        quote = price_estimate(specs)
    except PricingError as exc:
        raise EstimateInputError(str(exc)) from exc

    return Estimate.objects.create(
        created_by=created_by,
        title=title,
        **extra,
        lines=specs,
        total=quote.total,
        per_piece=quote.per_piece,
        paper_unknown=quote.paper_unknown,
        result=quote.as_dict(),
        paper_stock=resolve_estimate_paper_stock(specs),
    )
