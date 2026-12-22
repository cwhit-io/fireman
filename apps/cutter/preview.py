"""Server-side layout preview for the CutterProfile admin."""

from decimal import Decimal

from apps.impose.models import Size
from apps.impose.preview import build_preview_payload


def _resolve_size(raw):
    if raw is None or raw == "":
        return None
    if isinstance(raw, Size):
        return raw
    try:
        pk = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return Size.objects.filter(pk=pk).first()


def _to_float(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float | Decimal):
        return float(value)
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _to_int(value, default=1):
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return max(1, number)


def _text(value):
    if value is None:
        return ""
    return f"{value:g}"


def build_cutter_preview_payload(values) -> dict:
    """Return ``{"svg", "metrics", "warnings"}`` for CutterProfile form state."""
    sheet = _resolve_size(values.get("sheet_size"))
    cut = _resolve_size(values.get("cut_size"))
    if sheet is not None:
        sheet_w, sheet_h = sheet.width_in, sheet.height_in
    else:
        sheet_w = _to_float(values.get("sheet_width"))
        sheet_h = _to_float(values.get("sheet_height"))
    if cut is not None:
        cut_w, cut_h = cut.width_in, cut.height_in
    else:
        cut_w = _to_float(values.get("cut_width"))
        cut_h = _to_float(values.get("cut_height"))

    bleed = _to_float(values.get("bleed")) or 0.0
    columns = _to_int(values.get("columns"), 1)
    rows = _to_int(values.get("rows"), 1)
    gutter_h = _to_float(values.get("gutter_horizontal")) or 0.0
    gutter_v = _to_float(values.get("gutter_vertical")) or 0.0
    print_barcode = values.get("print_barcode")
    if isinstance(print_barcode, str):
        print_barcode = print_barcode.strip().lower() not in {
            "",
            "0",
            "false",
            "off",
            "no",
        }
    elif print_barcode is None:
        print_barcode = False

    base = {
        "cut_width": _text(cut_w),
        "cut_height": _text(cut_h),
        "sheet_width": _text(sheet_w),
        "sheet_height": _text(sheet_h),
        "bleed": _text(bleed),
        "columns": str(columns),
        "rows": str(rows),
        "margin_top": _text(_to_float(values.get("margin_top")) or 0.0),
        "margin_right": _text(_to_float(values.get("margin_right")) or 0.0),
        "margin_bottom": _text(_to_float(values.get("margin_bottom")) or 0.0),
        "margin_left": _text(_to_float(values.get("margin_left")) or 0.0),
        "barcode_x": _text(_to_float(values.get("barcode_x"))) if print_barcode else "",
        "barcode_y": _text(_to_float(values.get("barcode_y"))) if print_barcode else "",
        "barcode_width": _text(_to_float(values.get("barcode_width")) or 1.25),
        "barcode_height": _text(_to_float(values.get("barcode_height")) or 0.35),
        "print_barcode": "1" if print_barcode else "0",
    }
    payload = build_preview_payload(base)

    # The shared SVG preview does not draw gutters; flag when they overflow.
    if (
        cut_w is not None
        and cut_h is not None
        and sheet_w is not None
        and sheet_h is not None
    ):
        grid_w = columns * (cut_w + 2 * bleed) + max(0, columns - 1) * gutter_h
        grid_h = rows * (cut_h + 2 * bleed) + max(0, rows - 1) * gutter_v
        if grid_w > sheet_w + 1e-6 or grid_h > sheet_h + 1e-6:
            message = (
                f"Grid with gutters is {grid_w:g} × {grid_h:g} in; "
                f"sheet is {sheet_w:g} × {sheet_h:g} in."
            )
            if message not in payload["warnings"]:
                payload["warnings"].append(message)
            payload["metrics"]["fits"] = False
    return payload


def preview_payload_from_cutter_form(form) -> dict:
    if form.is_bound:
        values = form.data.copy()
        values["print_barcode"] = "1" if form.data.get("print_barcode") else "0"
        return build_cutter_preview_payload(values)
    return build_cutter_preview_payload(form.initial)
