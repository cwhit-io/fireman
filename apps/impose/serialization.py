"""JSON serialisation helpers for imposition templates.

Shared by the admin import/export actions so a round trip preserves template
links (product category, cut/sheet sizes, routing preset, cutter program) and
publication/mail-merge flags. References are exported by name and resolved
tolerantly on import so older exports without those keys still load.
"""

from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError

from .models import POINTS_PER_INCH, ImpositionTemplate, PrintSize, ProductCategory

EXPORT_VERSION = 1

_PT_FIELDS = [
    "cut_width",
    "cut_height",
    "sheet_width",
    "sheet_height",
    "bleed",
    "margin_top",
    "margin_right",
    "margin_bottom",
    "margin_left",
    "barcode_x",
    "barcode_y",
    "barcode_width",
    "barcode_height",
]
_PLAIN_FIELDS = [
    "name",
    "columns",
    "rows",
    "notes",
    "print_barcode",
    "allow_mailmerge",
    "is_published",
]
_PT_DECIMAL = Decimal(str(POINTS_PER_INCH))
_PT_QUANT = Decimal("0.001")
_SOURCE_KEYS = {
    "product_category_id": "product_category",
    "cut_size_id": "cut_size",
    "sheet_size_id": "sheet_size",
    "routing_preset_id": "routing_preset",
    "cutter_program_id": "cutter_program",
}


def _inches_to_points(value):
    if value is None:
        return None
    return (Decimal(str(value)) * _PT_DECIMAL).quantize(
        _PT_QUANT, rounding=ROUND_HALF_UP
    )


def template_to_dict(tmpl: ImpositionTemplate) -> dict:
    """Serialize one template, exporting FK links by name."""
    d = {f: getattr(tmpl, f) for f in _PLAIN_FIELDS}
    for f in _PT_FIELDS:
        val = getattr(tmpl, f)
        d[f] = round(float(val) / POINTS_PER_INCH, 6) if val is not None else None

    # Export effective geometry so a linked PrintSize always wins over any
    # stale scalar cache on the template row.
    cut_dims = tmpl.effective_cut_dims
    if cut_dims:
        d["cut_width"] = round(float(cut_dims[0]) / POINTS_PER_INCH, 6)
        d["cut_height"] = round(float(cut_dims[1]) / POINTS_PER_INCH, 6)
    sheet_dims = tmpl.effective_sheet_dims
    if sheet_dims:
        d["sheet_width"] = round(float(sheet_dims[0]) / POINTS_PER_INCH, 6)
        d["sheet_height"] = round(float(sheet_dims[1]) / POINTS_PER_INCH, 6)

    d["product_category"] = (
        tmpl.product_category.name if tmpl.product_category_id else None
    )
    d["cut_size"] = tmpl.cut_size.name if tmpl.cut_size_id else None
    d["sheet_size"] = tmpl.sheet_size.name if tmpl.sheet_size_id else None
    d["routing_preset"] = tmpl.routing_preset.name if tmpl.routing_preset_id else None
    d["cutter_program"] = tmpl.cutter_program.name if tmpl.cutter_program_id else None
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


def template_fields_from_dict(d: dict) -> dict:
    """Convert an exported dict back to model kwargs (dimensions in points)."""
    if not isinstance(d, dict):
        raise ValueError("entry is not a JSON object")

    fields = {f: d.get(f) for f in _PLAIN_FIELDS}
    for f in _PT_FIELDS:
        fields[f] = _inches_to_points(d.get(f))

    for f in ["bleed", "margin_top", "margin_right", "margin_bottom", "margin_left"]:
        if fields[f] is None:
            fields[f] = 0
    for f in ["barcode_width", "barcode_height"]:
        if fields[f] is None:
            fields[f] = Decimal("90.0") if f == "barcode_width" else Decimal("25.2")

    if fields.get("columns") is None:
        fields["columns"] = 1
    if fields.get("rows") is None:
        fields["rows"] = 1
    if fields.get("notes") is None:
        fields["notes"] = ""

    # Booleans default to the model defaults for legacy exports.
    if fields.get("print_barcode") is None:
        fields["print_barcode"] = True
    if fields.get("allow_mailmerge") is None:
        fields["allow_mailmerge"] = False
    if fields.get("is_published") is None:
        fields["is_published"] = True

    category = _resolve_reference(ProductCategory, d.get("product_category"))
    fields["product_category_id"] = category.pk if category else None

    cut_size = _resolve_reference(PrintSize, d.get("cut_size"))
    fields["cut_size_id"] = cut_size.pk if cut_size else None

    sheet_size = _resolve_reference(PrintSize, d.get("sheet_size"))
    fields["sheet_size_id"] = sheet_size.pk if sheet_size else None

    from apps.cutter.models import CutterProgram
    from apps.routing.models import RoutingPreset

    routing_preset = _resolve_reference(RoutingPreset, d.get("routing_preset"))
    fields["routing_preset_id"] = routing_preset.pk if routing_preset else None

    cutter_program = _resolve_reference(
        CutterProgram, d.get("cutter_program"), aliases=("duplo_code",)
    )
    fields["cutter_program_id"] = cutter_program.pk if cutter_program else None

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
    save so invalid geometry cannot enter the database.
    """
    if not isinstance(d, dict):
        return ("error", "Skipped entry: expected a JSON object.")
    name = (d.get("name") or "").strip() if isinstance(d.get("name"), str) else ""
    if not name:
        return ("error", "Skipped entry with missing name.")
    try:
        fields = template_fields_from_dict(d)
    except Exception as exc:
        return ("error", f"Skipped '{name}': {exc}")
    fields["name"] = name

    existing = ImpositionTemplate.objects.filter(name=name).first()
    if existing is not None:
        if not overwrite:
            return ("skipped", None)
        obj = existing
        for key, value in fields.items():
            if _SOURCE_KEYS.get(key, key) in d:
                setattr(obj, key, value)
        for relation in (
            "product_category",
            "cut_size",
            "sheet_size",
            "routing_preset",
            "cutter_program",
        ):
            obj._state.fields_cache.pop(relation, None)
    else:
        obj = ImpositionTemplate(**fields)

    obj.sync_geometry_from_sizes()
    try:
        obj.full_clean()
    except ValidationError as exc:
        return ("error", f"Skipped '{name}': {format_validation_error(exc)}")
    try:
        obj.save()
    except Exception as exc:
        return ("error", f"Skipped '{name}': {exc}")
    return ("updated" if existing is not None else "created", None)
