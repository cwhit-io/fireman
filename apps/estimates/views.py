from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from .forms import EstimateHeaderForm, LineFormSet, initial_from_spec, spec_from_cleaned
from .models import Estimate
from .pricing import RATE_INFO, PricingError, price_estimate


def _header_initial(estimate: Estimate) -> dict:
    return {
        "title": estimate.title,
        "notes": estimate.notes,
        "ministry": estimate.ministry,
        "gl_number": estimate.gl_number,
        "account_name": estimate.account_name,
    }


def _try_price(specs):
    try:
        return price_estimate(specs), ""
    except PricingError as exc:
        return None, str(exc)


def _specs_from_formset(formset) -> list[dict]:
    specs = []
    for form in formset.forms:
        data = getattr(form, "cleaned_data", None)
        if not data or data.get("DELETE"):
            continue
        specs.append(spec_from_cleaned(data))
    return specs


def _specs_from_unbound(formset) -> list[dict]:
    specs = []
    for form in formset.forms:
        data = {}
        for name, field in form.fields.items():
            if name == "DELETE":
                continue
            value = form.initial[name] if name in form.initial else field.initial
            data[name] = "" if value is None else value
        specs.append(spec_from_cleaned(data))
    return specs


def _formset_message(formset) -> str:
    seen = []
    for form in formset.forms:
        for key, errs in form.errors.items():
            if key == "DELETE":
                continue
            for err in errs:
                text = str(err)
                if text not in seen:
                    seen.append(text)
    return " ".join(seen) if seen else "Check the fields below."


def _save(request, estimate, header, specs, quote):
    if estimate is None:
        estimate = Estimate(created_by=request.user)
    data = header.cleaned_data
    estimate.title = data["title"]
    estimate.notes = data["notes"]
    estimate.ministry = data["ministry"]
    estimate.gl_number = data["gl_number"]
    estimate.account_name = data["account_name"]
    estimate.lines = specs
    estimate.total = quote.total
    estimate.per_piece = quote.per_piece
    estimate.paper_unknown = quote.paper_unknown
    estimate.result = quote.as_dict()
    estimate.save()
    return estimate


def _charge_fields(data) -> dict | None:
    ministry = (data.get("ministry") or "").strip()
    gl_number = (data.get("gl_number") or "").strip()
    account_name = (data.get("account_name") or "").strip()
    if not (ministry or gl_number or account_name):
        return None
    return {
        "ministry": ministry,
        "gl_number": gl_number,
        "account_name": account_name,
    }


def _charge_line(header, estimate):
    if header.is_bound:
        return _charge_fields(getattr(header, "cleaned_data", None) or {})
    if estimate is not None:
        return _charge_fields(
            {
                "ministry": estimate.ministry,
                "gl_number": estimate.gl_number,
                "account_name": estimate.account_name,
            }
        )
    return None


def _page_context(estimate, header, formset, quote, banner_error):
    rate_changed = (
        estimate is not None
        and quote is not None
        and estimate.total is not None
        and estimate.total != quote.total
    )
    return {
        "estimate": estimate,
        "header_form": header,
        "formset": formset,
        "quote": quote,
        "rates": RATE_INFO,
        "banner_error": banner_error,
        "rate_changed": rate_changed,
        "charge_line": _charge_line(header, estimate),
    }


def _edit(request, estimate: Estimate | None):
    banner_error = ""
    quote = None
    htmx = request.headers.get("HX-Request") == "true"

    if request.method == "POST":
        header = EstimateHeaderForm(request.POST)
        formset = LineFormSet(request.POST)
        action = request.POST.get("action") or "calculate"
        header_ok = header.is_valid()
        lines_ok = formset.is_valid()
        specs = []
        if lines_ok:
            specs = _specs_from_formset(formset)
            if not specs:
                banner_error = "Add at least one part to price."
            else:
                quote, pricing_error = _try_price(specs)
                if pricing_error:
                    banner_error = pricing_error
        else:
            banner_error = _formset_message(formset)

        priced = quote is not None and not banner_error
        if htmx and action != "save":
            return render(
                request,
                "estimates/_quote.html",
                _page_context(estimate, header, formset, quote, banner_error),
            )
        if priced and action == "save" and header_ok and header.cleaned_data["title"]:
            saved = _save(request, estimate, header, specs, quote)
            messages.success(request, f"Saved “{saved.title}.”")
            return redirect(saved)
        if action == "save" and header_ok and priced:
            header.add_error("title", "Name this estimate so you can find it later.")
        elif action == "save" or not header_ok:
            banner_error = banner_error or "Check the fields below."
    elif estimate is None:
        header = EstimateHeaderForm()
        formset = LineFormSet()
        quote, pricing_error = _try_price(_specs_from_unbound(formset))
        if pricing_error:
            banner_error = pricing_error
    else:
        header = EstimateHeaderForm(initial=_header_initial(estimate))
        formset = LineFormSet(
            initial=[initial_from_spec(line) for line in estimate.lines]
        )
        quote, pricing_error = _try_price(estimate.lines)
        if pricing_error:
            banner_error = pricing_error

    return render(
        request,
        "estimates/estimate_form.html",
        _page_context(estimate, header, formset, quote, banner_error),
    )


@login_required
def estimate_list(request):
    query = (request.GET.get("q") or "").strip()
    estimates = Estimate.objects.select_related("created_by")
    if query:
        estimates = estimates.filter(
            Q(title__icontains=query)
            | Q(ministry__icontains=query)
            | Q(gl_number__icontains=query)
            | Q(account_name__icontains=query)
            | Q(notes__icontains=query)
        )
    rows = []
    for estimate in estimates:
        quote, error = _try_price(estimate.lines)
        rows.append({"estimate": estimate, "quote": quote, "error": error})
    return render(
        request,
        "estimates/estimate_list.html",
        {"rows": rows, "query": query, "rates": RATE_INFO},
    )


@login_required
def estimate_new(request):
    return _edit(request, None)


@login_required
def estimate_edit(request, pk):
    estimate = get_object_or_404(Estimate, pk=pk)
    return _edit(request, estimate)


@login_required
@require_POST
def estimate_delete(request, pk):
    estimate = get_object_or_404(Estimate, pk=pk)
    title = estimate.title
    estimate.delete()
    messages.success(request, f"Deleted “{title}.”")
    return redirect("estimates:list")
