"""Legacy ImpositionTemplate sync helpers (migration-only).

ImpositionTemplate, PrinterProfile and the CutterProfile/PaperStock Size FKs
are retired. ``ensure_templates_for_cutter_profiles`` is kept importable only
for the historical migration (impose 0024), which passes Django's historical
app-registry models; live model callers are guarded out with a RuntimeError
before any dropped field is touched. ``infer_product_category_name`` is the
one live helper still used by curation.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from apps.impose.jobspec import JobSpecError, resolve_profile_geometry

NAME_MAX_LENGTH = 100


def _normalize_name(name: str) -> str:
    return re.sub(r"[\s_-]+", " ", (name or "").strip().lower())


def _has_dimension(name: str, token: str) -> bool:
    """Match a dimension token without matching inside a longer number."""
    return re.search(rf"(?<![\d.]){re.escape(token)}(?![\d.])", name) is not None


def infer_product_category_name(profile_name: str) -> str | None:
    """Infer an existing ProductCategory name from a cutter profile name.

    Conservative keyword/size rules only; ambiguous or test-style names return
    ``None`` rather than inventing a product category.
    """
    normalized = _normalize_name(profile_name)
    if not normalized:
        return None

    # These prefixes are table-tent / legacy names where dimension tokens do
    # not reliably describe the finished product.
    skip_dimension_rules = (
        "table tent" in normalized
        or "tbl " in f"{normalized} "
        or normalized.startswith("tbl ")
    )

    if (
        "business card" in normalized
        or "trading card" in normalized
        or "biz card" in normalized
        or re.search(r"(?<![a-z0-9])bcard(?![a-z0-9])", normalized)
    ):
        return "Business Card"

    if "bookmark" in normalized:
        return "Bookmark"
    if not skip_dimension_rules and any(
        _has_dimension(normalized, token) for token in ("2x6", "6x2", "6x2.5", "6x3")
    ):
        return "Bookmark"

    if (
        "brochure" in normalized
        or "tri fold" in normalized
        or "trifold" in normalized
        or "booklet" in normalized
    ):
        return "Brochure"

    if (
        "greeting card" in normalized
        or "thank you" in normalized
        or "thankyou" in normalized
        or "card crese" in normalized
    ):
        return "Greeting Card"
    if not skip_dimension_rules and _has_dimension(normalized, "6x9"):
        return "Greeting Card"

    if "postcard" in normalized:
        return "Postcard"
    if not skip_dimension_rules and any(
        _has_dimension(normalized, token) for token in ("4x6", "5x7", "5.5x8.5")
    ):
        return "Postcard"

    if (
        "poster" in normalized
        or "sign" in normalized.split()
        or (not skip_dimension_rules and _has_dimension(normalized, "12x18"))
    ):
        return "Poster"

    if not skip_dimension_rules and any(
        _has_dimension(normalized, token) for token in ("3.5x3.5", "4x4", "5.5x5.5")
    ):
        return "Square Card"

    return None


def unique_template_name(
    profile_name: str, profile_id: Any, existing_names: Iterable[str]
) -> str:
    """Return a deterministic unique template name derived from the profile."""
    taken = set(existing_names)
    base = (profile_name or "").strip() or f"Cutter profile {profile_id}"
    base = base[:NAME_MAX_LENGTH]
    if base not in taken:
        return base

    suffix = f" (profile {profile_id})"
    candidate = f"{base[: NAME_MAX_LENGTH - len(suffix)].rstrip()}{suffix}"
    counter = 2
    while candidate in taken:
        suffix = f" (profile {profile_id} {counter})"
        candidate = f"{base[: NAME_MAX_LENGTH - len(suffix)].rstrip()}{suffix}"
        counter += 1
    return candidate


def _sheet_matches(profile_sheet: Any, stock_sheet: Any) -> bool:
    if profile_sheet is None or stock_sheet is None:
        return False
    if (
        getattr(profile_sheet, "pk", None) is not None
        and getattr(stock_sheet, "pk", None) is not None
        and profile_sheet.pk == stock_sheet.pk
    ):
        return True
    return (
        profile_sheet.width == stock_sheet.width
        and profile_sheet.height == stock_sheet.height
    )


def _default_pairing(profile: Any, stocks: list[Any], printers: list[Any]):
    sheet = profile.sheet_size if profile.sheet_size_id else None
    if sheet is None:
        return None, None, []
    matching_stocks = [
        stock
        for stock in stocks
        if stock.sheet_size_id and _sheet_matches(sheet, stock.sheet_size)
    ]
    matching_printers = [
        printer
        for printer in printers
        if printer.paper_stock_id
        and printer.paper_stock is not None
        and printer.paper_stock.active
        and printer.paper_stock.sheet_size_id
        and _sheet_matches(sheet, printer.paper_stock.sheet_size)
    ]
    notes = []
    if len(matching_printers) > 1:
        notes.append(
            "multiple matching PrinterProfiles: "
            + ", ".join(p.name for p in matching_printers)
        )
    if len(matching_stocks) > 1 and len(matching_printers) != 1:
        notes.append(f"{len(matching_stocks)} matching sheet PaperStocks")
    if len(matching_printers) == 1:
        printer = matching_printers[0]
        return printer, printer.paper_stock, notes
    if len(matching_stocks) == 1 and not matching_printers:
        return None, matching_stocks[0], notes
    if matching_printers:
        notes.append("ambiguous PrinterProfile candidates")
    if not matching_printers and not matching_stocks:
        notes.append("no matching active PrinterProfile/PaperStock")
    return None, None, notes


def _validate_profile_geometry(profile: Any):
    if profile.sheet_size_id is None or profile.cut_size_id is None:
        raise JobSpecError("missing sheet_size/cut_size geometry")
    columns = int(getattr(profile, "columns", 0) or 0)
    rows = int(getattr(profile, "rows", 0) or 0)
    if columns < 1 or rows < 1:
        raise JobSpecError(f"invalid grid {columns}×{rows}")
    geometry, _warnings = resolve_profile_geometry(
        profile, validate_fit=True, warn=False
    )
    return geometry


def _model_has_field(model, field_name: str) -> bool:
    try:
        return any(
            getattr(field, "name", None) == field_name
            for field in model._meta.get_fields()
        )
    except Exception:  # noqa: BLE001 - fake/minimal legacy model objects
        return hasattr(model, field_name)


def _require_legacy_models(
    *,
    cutter_profile_model,
    template_model,
    printer_profile_model,
    paper_stock_model,
) -> None:
    required = (
        (cutter_profile_model, ("cut_size", "sheet_size"), "CutterProfile"),
        (
            template_model,
            ("cutter_profile", "paper_stock", "printer_profile"),
            "ImpositionTemplate",
        ),
        (printer_profile_model, ("paper_stock",), "PrinterProfile"),
        (paper_stock_model, ("sheet_size",), "PaperStock"),
    )
    missing = []
    for model, fields, label in required:
        for field in fields:
            if not _model_has_field(model, field):
                missing.append(f"{label}.{field}")
    if missing:
        raise RuntimeError(
            "ensure_templates_for_cutter_profiles is a legacy migration-only "
            "helper (ImpositionTemplate/PrinterProfile retired); missing "
            + ", ".join(missing)
        )


def ensure_templates_for_cutter_profiles(
    *,
    cutter_profile_model,
    template_model,
    category_model,
    printer_profile_model,
    paper_stock_model,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Legacy migration-only: create paired templates for valid profiles.

    ImpositionTemplate is retired. Only the historical migration (impose
    0024) may call this; live models are guarded out with a RuntimeError
    before any dropped field is touched.
    """
    _require_legacy_models(
        cutter_profile_model=cutter_profile_model,
        template_model=template_model,
        printer_profile_model=printer_profile_model,
        paper_stock_model=paper_stock_model,
    )
    profiles = list(cutter_profile_model.objects.order_by("id"))
    existing_pairings = set(
        template_model.objects.exclude(cutter_profile_id=None).values_list(
            "cutter_profile_id", flat=True
        )
    )
    existing_names = set(template_model.objects.values_list("name", flat=True))
    categories = {
        category.name.lower(): category for category in category_model.objects.all()
    }
    stocks = list(
        paper_stock_model.objects.filter(active=True, kind="sheet").select_related(
            "sheet_size"
        )
    )
    printers = list(
        printer_profile_model.objects.filter(active=True).select_related(
            "paper_stock__sheet_size"
        )
    )

    created = []
    skipped = []
    already_paired = 0
    for profile in profiles:
        if profile.pk in existing_pairings:
            already_paired += 1
            continue
        try:
            _validate_profile_geometry(profile)
        except JobSpecError as exc:
            skipped.append(
                {
                    "profile_id": profile.pk,
                    "profile_name": profile.name,
                    "reason": str(exc),
                }
            )
            continue

        template_name = unique_template_name(profile.name, profile.pk, existing_names)
        category_name = infer_product_category_name(profile.name)
        category = categories.get(category_name.lower()) if category_name else None
        printer, stock, pairing_notes = _default_pairing(profile, stocks, printers)
        entry = {
            "profile_id": profile.pk,
            "profile_name": profile.name,
            "template_name": template_name,
            "category": category.name if category is not None else None,
            "paper_stock": stock.key if stock is not None else None,
            "printer_profile": printer.name if printer is not None else None,
            "pairing_notes": pairing_notes,
        }
        if category_name and category is None:
            entry["pairing_notes"] = [
                *pairing_notes,
                f"category {category_name!r} does not exist",
            ]
        if dry_run:
            entry["template_id"] = None
        else:
            template = template_model.objects.create(
                name=template_name,
                cutter_profile_id=profile.pk,
                product_category_id=category.pk if category is not None else None,
                paper_stock_id=stock.pk if stock is not None else None,
                printer_profile_id=printer.pk if printer is not None else None,
                is_published=True,
                allow_mailmerge=False,
            )
            entry["template_id"] = template.pk
            existing_pairings.add(profile.pk)
            existing_names.add(template_name)
        created.append(entry)

    return {
        "dry_run": bool(dry_run),
        "profiles_checked": len(profiles),
        "already_paired": already_paired,
        "created": len(created),
        "skipped": len(skipped),
        "created_templates": created,
        "skipped_profiles": skipped,
    }


__all__ = [
    "ensure_templates_for_cutter_profiles",
    "infer_product_category_name",
    "unique_template_name",
]
