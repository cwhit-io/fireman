"""Server-side layout preview for the CutterProfile admin."""

import json
from decimal import Decimal

from apps.impose.models import Size
from apps.impose.preview import build_preview_payload, lines_from_duplo_layout

from .duplo import merged_profile_duplo_settings
from .duplo_geometry import validate_duplo_profile
from .forms import GEOMETRY_FIELDS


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


def build_cutter_preview_payload(values, *, geometry_changed=False) -> dict:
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
    duplo = build_duplo_preview_payload(
        values,
        sheet=sheet,
        cut=cut,
        print_barcode=print_barcode,
        geometry_changed=geometry_changed,
    )
    payload = build_preview_payload(
        base, lines=lines_from_duplo_layout(duplo.get("layout"))
    )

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
    payload["duplo"] = duplo
    return payload


def _parse_json_line_list(raw, field_name: str) -> tuple[list, list[str]]:
    """Return ``(entries, errors)`` for a JSON list form/profile value."""
    if raw is None or raw == "":
        return [], []
    if isinstance(raw, list | tuple):
        return list(raw), []
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError) as exc:
        return [], [f"{field_name}: invalid JSON ({exc})."]
    if not isinstance(parsed, list):
        return [], [f"{field_name}: must be a JSON list."]
    return parsed, []


def _inches_to_pts_decimal(raw, default=None):
    value = _to_float(raw)
    if value is None:
        return default
    return Decimal(f"{round(value * 72.0, 3):.3f}")


def build_duplo_preview_payload(
    values,
    *,
    sheet=None,
    cut=None,
    print_barcode=None,
    geometry_changed=False,
) -> dict:
    """Return the derived Duplo layout + consistency checks for form values."""
    from .models import CutterProfile

    if sheet is None:
        sheet = _resolve_size(values.get("sheet_size"))
    if cut is None:
        cut = _resolve_size(values.get("cut_size"))

    line_values: dict[str, list] = {}
    line_errors: list[str] = []
    for field_name in ("crease_lines", "slit_lines", "perforation_lines"):
        entries, errors = _parse_json_line_list(values.get(field_name), field_name)
        line_values[field_name] = entries
        line_errors.extend(errors)

    duplo_settings_raw = values.get("duplo_settings")
    duplo_settings: dict = {}
    if isinstance(duplo_settings_raw, dict):
        duplo_settings = duplo_settings_raw
    elif isinstance(duplo_settings_raw, str) and duplo_settings_raw.strip():
        try:
            parsed_settings = json.loads(duplo_settings_raw)
        except (TypeError, ValueError) as exc:
            line_errors.append(f"duplo_settings: invalid JSON ({exc}).")
        else:
            if isinstance(parsed_settings, dict):
                duplo_settings = parsed_settings
            else:
                line_errors.append("duplo_settings: must be a JSON object.")
    elif duplo_settings_raw not in (None, ""):
        line_errors.append("duplo_settings: must be a JSON object.")

    if geometry_changed and duplo_settings:
        # Mirror CutterProfileAdmin.save_model: when geometry fields change,
        # imported exact line arrays are dropped so the codec re-derives them
        # from the edited geometry while preserving marks/modules/machine.
        duplo_settings = {
            key: value
            for key, value in duplo_settings.items()
            if key not in {"slitters", "cuts", "creases"}
        }

    if print_barcode is None:
        raw_print = values.get("print_barcode")
        if isinstance(raw_print, str):
            print_barcode = raw_print.strip().lower() not in {
                "",
                "0",
                "false",
                "off",
                "no",
            }
        else:
            print_barcode = bool(raw_print) if raw_print is not None else False

    profile = CutterProfile(
        name=str(values.get("name") or "").strip() or "Cutter profile",
        duplo_code=str(values.get("duplo_code") or "").strip(),
        sheet_size=sheet,
        cut_size=cut,
        bleed=_inches_to_pts_decimal(values.get("bleed"), Decimal("0.000")),
        margin_top=_inches_to_pts_decimal(values.get("margin_top"), Decimal("0.000")),
        margin_right=_inches_to_pts_decimal(
            values.get("margin_right"), Decimal("0.000")
        ),
        margin_bottom=_inches_to_pts_decimal(
            values.get("margin_bottom"), Decimal("0.000")
        ),
        margin_left=_inches_to_pts_decimal(values.get("margin_left"), Decimal("0.000")),
        gutter_horizontal=_inches_to_pts_decimal(
            values.get("gutter_horizontal"), Decimal("0.000")
        ),
        gutter_vertical=_inches_to_pts_decimal(
            values.get("gutter_vertical"), Decimal("0.000")
        ),
        columns=_to_int(values.get("columns"), 1),
        rows=_to_int(values.get("rows"), 1),
        barcode_x=_inches_to_pts_decimal(values.get("barcode_x"), None),
        barcode_y=_inches_to_pts_decimal(values.get("barcode_y"), None),
        barcode_width=_inches_to_pts_decimal(
            values.get("barcode_width"), Decimal("90.000")
        ),
        barcode_height=_inches_to_pts_decimal(
            values.get("barcode_height"), Decimal("25.200")
        ),
        print_barcode=bool(print_barcode),
        crease_lines=line_values["crease_lines"],
        slit_lines=line_values["slit_lines"],
        perforation_lines=line_values["perforation_lines"],
        duplo_settings=duplo_settings,
    )

    validation = validate_duplo_profile(profile)
    errors = list(line_errors) + list(validation.errors)
    warnings = list(validation.warnings)
    checks = [check.to_dict() for check in validation.checks]
    if line_errors:
        checks.insert(
            0,
            {
                "name": "Line JSON",
                "ok": False,
                "detail": "; ".join(line_errors),
                "severity": "error",
            },
        )

    return {
        "available": validation.layout is not None,
        "ok": not errors,
        "can_export": validation.can_export and not line_errors,
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
        "layout": (
            validation.layout.to_dict() if validation.layout is not None else None
        ),
        "settings": merged_profile_duplo_settings(profile),
        "job_name": str(values.get("name") or "").strip(),
        "duplo_code": str(values.get("duplo_code") or "").strip(),
    }


def preview_payload_from_cutter_form(form) -> dict:
    if form.is_bound:
        values = form.data.copy()
        values["print_barcode"] = "1" if form.data.get("print_barcode") else "0"
        geometry_changed = any(field in form.changed_data for field in GEOMETRY_FIELDS)
        return build_cutter_preview_payload(values, geometry_changed=geometry_changed)
    return build_cutter_preview_payload(form.initial)
