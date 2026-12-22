"""JSON serialisation helpers for imposition templates.

Templates are pairing records: they reference a cutter profile by name, a
printer profile by name, an optional PaperStock by key, and a ProductCategory
by name. Older exports that still carry legacy ``cutter_program`` /
``routing_preset`` keys (and flat geometry) are accepted tolerantly: the legacy
links are mapped to the matching new profile when possible and geometry keys
are ignored (geometry lives on the cutter profile).
"""

from django.core.exceptions import ValidationError

from .models import ImpositionTemplate, ProductCategory

EXPORT_VERSION = 2

_PLAIN_FIELDS = [
    "name",
    "notes",
    "allow_mailmerge",
    "is_published",
]

_FIELD_DISPLAY = {
    "product_category_id": "product_category",
    "cutter_profile_id": "cutter_profile",
    "printer_profile_id": "printer_profile",
    "paper_stock_id": "paper_stock",
}


def template_to_dict(tmpl: ImpositionTemplate) -> dict:
    """Serialize one template with pairing references by name/key."""
    d = {f: getattr(tmpl, f) for f in _PLAIN_FIELDS}
    d["product_category"] = (
        tmpl.product_category.name if tmpl.product_category_id else None
    )
    d["cutter_profile"] = tmpl.cutter_profile.name if tmpl.cutter_profile_id else None
    d["printer_profile"] = (
        tmpl.printer_profile.name if tmpl.printer_profile_id else None
    )
    d["paper_stock"] = tmpl.paper_stock.key if tmpl.paper_stock_id else None
    return d


def _reference_text(value):
    if isinstance(value, dict):
        for key in ("name", "key", "duplo_code"):
            if value.get(key) not in (None, ""):
                return str(value[key]).strip()
        return ""
    if value is None:
        return ""
    return str(value).strip()


def _resolve_reference(model, value, *, aliases=()):
    """Resolve an exported name/key, returning None when missing or unknown."""
    text = _reference_text(value)
    if not text:
        return None
    obj = model.objects.filter(name=text).first()
    if obj is not None:
        return obj
    for alias in aliases:
        obj = model.objects.filter(**{alias: text}).first()
        if obj is not None:
            return obj
    if text.isdigit():
        return model.objects.filter(pk=int(text)).first()
    return None


def _set_reference(
    fields: dict,
    raw,
    source_key: str,
    model,
    field_key: str,
    *,
    aliases=(),
    unresolved: list | None = None,
) -> None:
    text = _reference_text(raw)
    obj = _resolve_reference(model, raw, aliases=aliases)
    fields[field_key] = obj.pk if obj else None
    if unresolved is not None and text and obj is None:
        unresolved.append({"source": source_key, "field": field_key, "value": text})


def template_fields_from_dict(d: dict, *, unresolved: list | None = None) -> dict:
    """Convert an exported dict back to model kwargs.

    Only pairing/base keys that are present (or their legacy aliases) are
    returned for relations, so overwriting a template preserves links that a
    legacy export did not mention. If *unresolved* is a list, unresolved
    non-empty named references are appended to it as
    ``{"source", "field", "value"}`` dicts so importers can warn and preserve
    existing links.
    """
    if not isinstance(d, dict):
        raise ValueError("entry is not a JSON object")

    fields = {}
    if "name" in d:
        fields["name"] = d.get("name")
    if "notes" in d:
        fields["notes"] = d.get("notes") or ""
    if "allow_mailmerge" in d:
        fields["allow_mailmerge"] = bool(d.get("allow_mailmerge", False))
    if "is_published" in d:
        if d.get("is_published") is None:
            fields["is_published"] = True
        else:
            fields["is_published"] = bool(d.get("is_published"))

    if "product_category" in d:
        _set_reference(
            fields,
            d.get("product_category"),
            "product_category",
            ProductCategory,
            "product_category_id",
            unresolved=unresolved,
        )

    from apps.cutter.models import CutterProfile
    from apps.estimates.models import PaperStock
    from apps.routing.models import PrinterProfile

    if "cutter_profile" in d:
        _set_reference(
            fields,
            d.get("cutter_profile"),
            "cutter_profile",
            CutterProfile,
            "cutter_profile_id",
            aliases=("duplo_code",),
            unresolved=unresolved,
        )
    elif "cutter_program" in d:
        # Legacy export: map the old CutterProgram reference to its profile.
        _set_reference(
            fields,
            d.get("cutter_program"),
            "cutter_program",
            CutterProfile,
            "cutter_profile_id",
            aliases=("duplo_code",),
            unresolved=unresolved,
        )

    if "printer_profile" in d:
        _set_reference(
            fields,
            d.get("printer_profile"),
            "printer_profile",
            PrinterProfile,
            "printer_profile_id",
            unresolved=unresolved,
        )
    elif "routing_preset" in d:
        # Legacy export: PrinterProfile rows kept the legacy preset names.
        _set_reference(
            fields,
            d.get("routing_preset"),
            "routing_preset",
            PrinterProfile,
            "printer_profile_id",
            unresolved=unresolved,
        )

    if "paper_stock" in d:
        _set_reference(
            fields,
            d.get("paper_stock"),
            "paper_stock",
            PaperStock,
            "paper_stock_id",
            aliases=("key",),
            unresolved=unresolved,
        )

    return fields


def format_validation_error(exc: ValidationError) -> str:
    if hasattr(exc, "message_dict"):
        parts = []
        for field, messages in exc.message_dict.items():
            parts.append(f"{field}: {' '.join(messages)}")
        return "; ".join(parts) or "Invalid template."
    return "; ".join(exc.messages) or "Invalid template."


def import_template_entry(d, overwrite: bool = False) -> tuple[str, str | None]:
    """Create or update one template from an exported dict.

    Returns ``(action, warning)`` where action is one of ``created``,
    ``updated``, ``skipped``, or ``error``. ``full_clean()`` runs before any
    save so invalid pairings cannot enter the database.
    """
    if not isinstance(d, dict):
        return ("error", "Skipped entry: expected a JSON object.")
    name = (d.get("name") or "").strip() if isinstance(d.get("name"), str) else ""
    if not name:
        return ("error", "Skipped entry with missing name.")
    unresolved: list[dict] = []
    try:
        fields = template_fields_from_dict(d, unresolved=unresolved)
    except Exception as exc:
        return ("error", f"Skipped '{name}': {exc}")
    fields["name"] = name

    existing = ImpositionTemplate.objects.filter(name=name).first()
    unresolved_keys = {entry["field"] for entry in unresolved}
    preserved = []
    if existing is not None:
        if not overwrite:
            return ("skipped", None)
        obj = existing
        for key, value in fields.items():
            if key in unresolved_keys:
                preserved.append(key)
                continue
            setattr(obj, key, value)
        for relation in (
            "product_category",
            "cutter_profile",
            "printer_profile",
            "paper_stock",
        ):
            obj._state.fields_cache.pop(relation, None)
    else:
        obj = ImpositionTemplate(**fields)

    try:
        obj.full_clean()
    except ValidationError as exc:
        return ("error", f"Skipped '{name}': {format_validation_error(exc)}")
    except Exception as exc:
        return ("error", f"Skipped '{name}': {exc}")
    try:
        obj.save()
    except Exception as exc:
        return ("error", f"Skipped '{name}': {exc}")

    warning = None
    if unresolved:
        details = ", ".join(
            f"{entry['source']} '{entry['value']}'" for entry in unresolved
        )
        if existing is not None:
            preserved_details = ", ".join(
                _FIELD_DISPLAY.get(key, key) for key in preserved
            )
            suffix = (
                f"; existing link(s) preserved for {preserved_details}"
                if preserved_details
                else ""
            )
        else:
            suffix = "; links left empty"
        warning = f"Template '{name}': unresolved reference(s) {details}{suffix}."
    return ("updated" if existing is not None else "created", warning)
