"""Server-side layout preview and geometry metrics for the cutter admin."""

from decimal import Decimal

from django.utils.html import escape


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


def _gutters_label(horizontal, vertical):
    if abs(horizontal) < 1e-6 and abs(vertical) < 1e-6:
        return "none"
    return f"H {_fmt(horizontal)} · V {_fmt(vertical)} in"


def _placeholder_svg(message):
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="240" height="60">'
        f'<text x="10" y="34" fill="#9ca3af" font-size="12">{escape(message)}</text>'
        "</svg>"
    )


def build_preview_payload(values, *, lines=None) -> dict:
    """Return ``{"svg", "metrics", "warnings"}`` for geometry form values.

    Values are in inches, matching the cutter profile form. Named Size rows are
    already reflected in those values; this function only lays out the grid.
    *lines* is an optional list of cutter-line overlay specs (``kind``,
    ``orientation``, ``position_in``) drawn on the SVG at absolute sheet
    positions; transverse positions are inches from the lead (top) edge and
    longitudinal positions inches from the right edge.
    """
    cut_w = _to_float(values.get("cut_width"))
    cut_h = _to_float(values.get("cut_height"))
    sheet_w = _to_float(values.get("sheet_width"))
    sheet_h = _to_float(values.get("sheet_height"))

    bleed = _to_float(values.get("bleed")) or 0.0
    columns = _to_int(values.get("columns"), 1)
    rows = _to_int(values.get("rows"), 1)

    margin_left = _to_float(values.get("margin_left")) or 0.0
    margin_right = _to_float(values.get("margin_right")) or 0.0
    margin_top = _to_float(values.get("margin_top")) or 0.0
    margin_bottom = _to_float(values.get("margin_bottom")) or 0.0
    gutter_h = _to_float(values.get("gutter_horizontal")) or 0.0
    gutter_v = _to_float(values.get("gutter_vertical")) or 0.0

    print_barcode = _to_bool(values.get("print_barcode"), True)
    barcode_x = _to_float(values.get("barcode_x"))
    barcode_y = _to_float(values.get("barcode_y"))
    barcode_value = (
        values.get("barcode_value")
        if values.get("barcode_value") not in (None, "")
        else values.get("duplo_code")
    )
    has_barcode_config = print_barcode and (
        barcode_x is not None
        or barcode_y is not None
        or bool(str(barcode_value or "").strip())
    )

    metrics = {
        "cut": _dims_label(cut_w, cut_h),
        "sheet": _dims_label(sheet_w, sheet_h),
        "cell": "—",
        "grid": f"{columns} × {rows} ({columns * rows} cells)",
        "gutters": _gutters_label(gutter_h, gutter_v),
        "margins": "—",
        "utilization": "—",
        "fits": True,
    }
    warnings: list[str] = []

    if sheet_w is None or sheet_h is None or sheet_w <= 0 or sheet_h <= 0:
        return {
            "svg": _placeholder_svg("Choose a cutter profile with a sheet size."),
            "metrics": metrics,
            "warnings": warnings,
        }

    if cut_w is None or cut_h is None or cut_w <= 0 or cut_h <= 0:
        return {
            "svg": _placeholder_svg("Choose a cutter profile with a cut size."),
            "metrics": metrics,
            "warnings": warnings,
        }

    cell_w = cut_w + 2 * bleed
    cell_h = cut_h + 2 * bleed
    grid_w = columns * cell_w + max(0, columns - 1) * gutter_h
    grid_h = rows * cell_h + max(0, rows - 1) * gutter_v
    fits_w = grid_w <= sheet_w + 1e-6
    fits_h = grid_h <= sheet_h + 1e-6
    fits = fits_w and fits_h

    if fits:
        margins_zero = not any((margin_left, margin_right, margin_top, margin_bottom))
        if margins_zero:
            offset_x = (sheet_w - grid_w) / 2
            offset_y = (sheet_h - grid_h) / 2
        elif (
            margin_left + grid_w + margin_right <= sheet_w + 1e-6
            and margin_top + grid_h + margin_bottom <= sheet_h + 1e-6
        ):
            # Honour explicit margins exactly like resolve_profile_geometry so
            # the drawn grid lines up with the imposed sheet and cutter lines.
            offset_x = margin_left
            offset_y = margin_top
        else:
            warnings.append(
                "Margins plus the grid exceed the sheet; centring the grid instead."
            )
            offset_x = (sheet_w - grid_w) / 2
            offset_y = (sheet_h - grid_h) / 2
        eff_left = offset_x
        eff_right = max(0.0, sheet_w - grid_w - offset_x)
        eff_top = offset_y
        eff_bottom = max(0.0, sheet_h - grid_h - offset_y)
    else:
        # Match the impose engine: anchor overflows at the sheet origin.
        offset_x = offset_y = 0.0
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
        "gutter_horizontal": _text(gutter_h),
        "gutter_vertical": _text(gutter_v),
        "grid_offset_x": _text(offset_x),
        "grid_offset_y": _text(offset_y),
        "lines": list(lines or []),
        "print_barcode": "1" if print_barcode else "0",
        "barcode_x": (
            _text(barcode_x) if has_barcode_config and barcode_x is not None else ""
        ),
        "barcode_y": (
            _text(barcode_y) if has_barcode_config and barcode_y is not None else ""
        ),
        "barcode_value": str(barcode_value or ""),
        "duplo_code": str(values.get("duplo_code") or ""),
    }
    barcode_warnings: list[str] = []
    svg = _build_preview_svg(data, warnings_out=barcode_warnings)
    for warning in barcode_warnings:
        if warning not in warnings:
            warnings.append(warning)
    return {
        "svg": svg,
        "metrics": metrics,
        "warnings": warnings,
    }


_DUPLO_LAYOUT_KINDS = {
    "longitudinal_cuts": "slitter",
    "transverse_cuts": "cut",
    "creases": "crease",
    "perforations": "perforation",
    "slitters": "slitter",
    "cuts": "cut",
    "slits": "slitter",
    "perfs": "perforation",
}

_DEFAULT_DUPLO_LAYOUT_KEYS = (
    "longitudinal_cuts",
    "transverse_cuts",
    "creases",
    "perforations",
)


def lines_from_duplo_layout(layout: dict | None, *, keys=None) -> list[dict]:
    """Flatten derived Duplo layout lines into SVG overlay specs.

    Positions keep the derivation conventions: transverse lines are inches
    from the lead (top) edge, longitudinal lines inches from the right edge.
    By default every cutter line type from the Duplo layout is returned:
    longitudinal slits/slitters, transverse cuts, creases, and perforations.
    """
    specs: list[dict] = []
    if not layout:
        return specs
    for key in keys or _DEFAULT_DUPLO_LAYOUT_KEYS:
        kind = _DUPLO_LAYOUT_KINDS.get(key, key.rstrip("s"))
        for entry in layout.get(key) or []:
            position_in = entry.get("position_in")
            if position_in is None:
                continue
            spec = {
                "kind": kind,
                "orientation": entry.get("orientation") or "transverse",
                "position_in": float(position_in),
            }
            for extra in ("position_mm", "units", "source", "label"):
                if entry.get(extra) is not None:
                    spec[extra] = entry[extra]
            specs.append(spec)
    return specs
