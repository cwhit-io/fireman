"""Server-side layout preview and geometry metrics for the template admin."""

from decimal import Decimal

from django.utils.html import escape

from .models import PrintSize

_DEFAULT_BARCODE_WIDTH = 1.25
_DEFAULT_BARCODE_HEIGHT = 0.35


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


def _to_bool(value, default=True):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in {"", "0", "false", "off", "no"}


def _fmt(value):
    if value is None:
        return "—"
    text = f"{value:.3f}".rstrip("0").rstrip(".")
    return text or "0"


def _dims_label(width, height):
    if width is None or height is None:
        return "—"
    return f"{_fmt(width)} × {_fmt(height)} in"


def _margins_label(left, right, top, bottom):
    if abs(left - right) < 1e-6 and abs(top - bottom) < 1e-6 and abs(left - top) < 1e-6:
        return f"{_fmt(left)} in all sides"
    if abs(left - right) < 1e-6 and abs(top - bottom) < 1e-6:
        return f"L/R {_fmt(left)} in · T/B {_fmt(top)} in"
    return f"L {_fmt(left)} · R {_fmt(right)} · T {_fmt(top)} · B {_fmt(bottom)} in"


def _resolve_print_size(raw):
    if raw is None or raw == "":
        return None
    if isinstance(raw, PrintSize):
        return raw
    try:
        pk = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return PrintSize.objects.filter(pk=pk).first()


def _placeholder_svg(message):
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="240" height="60">'
        f'<text x="10" y="34" fill="#9ca3af" font-size="12">{escape(message)}</text>'
        "</svg>"
    )


def build_preview_payload(values) -> dict:
    """Return ``{"svg", "metrics", "warnings"}`` for a template form state.

    *values* uses the admin form field names. Geometry values are in inches
    (matching the form fields); named PrintSize references win over manual
    dimensions exactly like the model and form.
    """
    cut_size = _resolve_print_size(values.get("cut_size"))
    sheet_size = _resolve_print_size(values.get("sheet_size"))

    if cut_size is not None:
        cut_w, cut_h = cut_size.width_in, cut_size.height_in
    else:
        cut_w = _to_float(values.get("cut_width"))
        cut_h = _to_float(values.get("cut_height"))

    if sheet_size is not None:
        sheet_w, sheet_h = sheet_size.width_in, sheet_size.height_in
    else:
        sheet_w = _to_float(values.get("sheet_width"))
        sheet_h = _to_float(values.get("sheet_height"))

    bleed = _to_float(values.get("bleed")) or 0.0
    columns = _to_int(values.get("columns"), 1)
    rows = _to_int(values.get("rows"), 1)

    margin_left = _to_float(values.get("margin_left")) or 0.0
    margin_right = _to_float(values.get("margin_right")) or 0.0
    margin_top = _to_float(values.get("margin_top")) or 0.0
    margin_bottom = _to_float(values.get("margin_bottom")) or 0.0

    print_barcode = _to_bool(values.get("print_barcode"), True)
    barcode_x = _to_float(values.get("barcode_x"))
    barcode_y = _to_float(values.get("barcode_y"))
    barcode_w = _to_float(values.get("barcode_width")) or _DEFAULT_BARCODE_WIDTH
    barcode_h = _to_float(values.get("barcode_height")) or _DEFAULT_BARCODE_HEIGHT
    has_barcode = print_barcode and barcode_x is not None and barcode_y is not None

    metrics = {
        "cut": _dims_label(cut_w, cut_h),
        "sheet": _dims_label(sheet_w, sheet_h),
        "cell": "—",
        "grid": f"{columns} × {rows} ({columns * rows} cells)",
        "margins": "—",
        "utilization": "—",
        "fits": True,
    }
    warnings: list[str] = []

    if sheet_w is None or sheet_h is None or sheet_w <= 0 or sheet_h <= 0:
        return {
            "svg": _placeholder_svg("Choose a sheet size to preview."),
            "metrics": metrics,
            "warnings": warnings,
        }

    if cut_w is None or cut_h is None or cut_w <= 0 or cut_h <= 0:
        return {
            "svg": _placeholder_svg(
                "Choose a cut size or enter manual cut dimensions to preview."
            ),
            "metrics": metrics,
            "warnings": warnings,
        }

    cell_w = cut_w + 2 * bleed
    cell_h = cut_h + 2 * bleed
    grid_w = columns * cell_w
    grid_h = rows * cell_h
    fits_w = grid_w <= sheet_w + 1e-6
    fits_h = grid_h <= sheet_h + 1e-6
    fits = fits_w and fits_h

    if fits:
        eff_left = eff_right = (sheet_w - grid_w) / 2
        eff_top = eff_bottom = (sheet_h - grid_h) / 2
    else:
        eff_left = eff_right = eff_top = eff_bottom = 0.0
    if not fits_w:
        warnings.append(
            f"Grid overflows the sheet width: {columns} × {_fmt(cell_w)} in = "
            f"{_fmt(grid_w)} in exceeds {_fmt(sheet_w)} in."
        )
    if not fits_h:
        warnings.append(
            f"Grid overflows the sheet height: {rows} × {_fmt(cell_h)} in = "
            f"{_fmt(grid_h)} in exceeds {_fmt(sheet_h)} in."
        )

    utilization = grid_w * grid_h / (sheet_w * sheet_h) * 100 if fits else None
    metrics.update(
        {
            "cell": _dims_label(cell_w, cell_h),
            "margins": _margins_label(eff_left, eff_right, eff_top, eff_bottom),
            "utilization": f"{utilization:.1f}%" if utilization is not None else "—",
            "fits": fits,
        }
    )

    from .views import _build_preview_svg

    def _text(value):
        if value is None:
            return ""
        return f"{value:g}"

    data = {
        "cut_width": _text(cut_w),
        "cut_height": _text(cut_h),
        "sheet_width": _text(sheet_w),
        "sheet_height": _text(sheet_h),
        "bleed": _text(bleed),
        "columns": str(columns),
        "rows": str(rows),
        "margin_top": _text(margin_top),
        "margin_right": _text(margin_right),
        "margin_bottom": _text(margin_bottom),
        "margin_left": _text(margin_left),
        "barcode_x": _text(barcode_x) if has_barcode else "",
        "barcode_y": _text(barcode_y) if has_barcode else "",
        "barcode_width": _text(barcode_w),
        "barcode_height": _text(barcode_h),
    }
    return {
        "svg": _build_preview_svg(data),
        "metrics": metrics,
        "warnings": warnings,
    }


def preview_payload_from_form(form) -> dict:
    """Build preview data from a bound or unbound admin form."""
    if form.is_bound:
        values = form.data.copy()
        values["print_barcode"] = "1" if form.data.get("print_barcode") else "0"
        return build_preview_payload(values)
    return build_preview_payload(form.initial)
