"""Server-side layout preview for the CutterProfile admin."""

import json
from decimal import Decimal

from apps.impose.preview import build_preview_payload, lines_from_duplo_layout

from .duplo import merged_profile_duplo_settings
from .duplo_geometry import validate_duplo_profile

_CUT_FILE_ARRAY_KEYS = ("slitters", "cuts", "creases")
_LINE_OVERRIDE_FIELDS = ("crease_lines", "slit_lines", "perforation_lines")
_LINE_MATCH_TOLERANCE_PT = 0.75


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


def profile_preview_values(profile) -> dict:
    """Return form-style inch values for saved *profile* fields."""
    from apps.impose.forms import points_to_inches_text

    return {
        "name": profile.name,
        "duplo_code": profile.duplo_code or "",
        "sheet_width": points_to_inches_text(profile.sheet_width),
        "sheet_height": points_to_inches_text(profile.sheet_height),
        "cut_width": points_to_inches_text(profile.cut_width),
        "cut_height": points_to_inches_text(profile.cut_height),
        "bleed": points_to_inches_text(profile.bleed),
        "margin_top": points_to_inches_text(profile.margin_top),
        "margin_right": points_to_inches_text(profile.margin_right),
        "margin_bottom": points_to_inches_text(profile.margin_bottom),
        "margin_left": points_to_inches_text(profile.margin_left),
        "gutter_horizontal": points_to_inches_text(profile.gutter_horizontal),
        "gutter_vertical": points_to_inches_text(profile.gutter_vertical),
        "columns": profile.columns,
        "rows": profile.rows,
        "print_barcode": "1" if profile.print_barcode else "0",
        "barcode_x": points_to_inches_text(profile.barcode_x),
        "barcode_y": points_to_inches_text(profile.barcode_y),
        "barcode_width": points_to_inches_text(profile.barcode_width),
        "barcode_height": points_to_inches_text(profile.barcode_height),
        "crease_lines": profile.crease_lines,
        "slit_lines": profile.slit_lines,
        "perforation_lines": profile.perforation_lines,
        "duplo_settings": profile.duplo_settings,
    }


def _merge_values_with_profile(values, profile) -> dict:
    """Overlay submitted *values* on saved profile defaults (when present)."""
    if profile is None:
        if hasattr(values, "items"):
            return dict(values.items())
        return dict(values)
    merged = profile_preview_values(profile)
    if not hasattr(values, "items"):
        return merged
    stored_settings = getattr(profile, "duplo_settings", None)
    for key, value in values.items():
        if key in _LINE_OVERRIDE_FIELDS and value in (None, "", "[]"):
            # Read-only arrays may be omitted or posted blank by the admin form.
            continue
        if key == "duplo_settings" and value in (None, "", "{}", {}):
            if stored_settings:
                continue
        merged[key] = value
    return merged


def _resolve_profile(values, profile):
    if profile is not None or not hasattr(values, "get"):
        return profile
    raw = None
    for key in ("profile_id", "profile", "cutter_profile", "cutter_profile_id"):
        if values.get(key):
            raw = values.get(key)
            break
    if raw is None:
        return None
    try:
        profile_pk = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    from .models import CutterProfile

    return CutterProfile.objects.filter(pk=profile_pk).first()


def geometry_values_changed(profile, values) -> bool:
    """True when submitted geometry fields differ from saved *profile*."""
    if profile is None or not hasattr(values, "items"):
        return False
    for field_name in (
        "sheet_width",
        "sheet_height",
        "cut_width",
        "cut_height",
        "bleed",
        "margin_top",
        "margin_right",
        "margin_bottom",
        "margin_left",
        "gutter_horizontal",
        "gutter_vertical",
        "columns",
        "rows",
    ):
        if field_name not in values:
            continue
        raw = values.get(field_name)
        current = getattr(profile, field_name, None)
        if field_name in {"columns", "rows"}:
            try:
                submitted_int = int(str(raw).strip())
            except (TypeError, ValueError):
                return True
            if submitted_int != int(current or 1):
                return True
            continue
        submitted = _to_float(raw)
        submitted_pt = round(submitted * 72.0, 3) if submitted is not None else None
        current_pt = round(float(current), 3) if current is not None else None
        if submitted_pt is None and current_pt is None:
            continue
        if (submitted_pt is None) != (current_pt is None):
            return True
        if abs(submitted_pt - current_pt) > 0.01:
            return True
    return False


def _has_nonzero_units(entries) -> bool:
    if not isinstance(entries, list | tuple):
        return False
    return any(
        isinstance(entry, int) and not isinstance(entry, bool) and entry != 0
        for entry in entries
    )


def _has_stored_line_sources(duplo_settings, line_values) -> bool:
    if isinstance(duplo_settings, dict) and any(
        _has_nonzero_units(duplo_settings.get(key)) for key in _CUT_FILE_ARRAY_KEYS
    ):
        return True
    return any(bool(line_values.get(field)) for field in _LINE_OVERRIDE_FIELDS)


def _positions_close(left, right, *, tolerance_pt=_LINE_MATCH_TOLERANCE_PT) -> bool:
    left_positions = [float(position) for position in left]
    right_positions = [float(position) for position in right]
    if len(left_positions) != len(right_positions):
        return False
    return all(
        abs(left_pt - right_pt) <= tolerance_pt
        for left_pt, right_pt in zip(left_positions, right_positions, strict=True)
    )


def _positions_in_inches(positions) -> list[float]:
    return [round(float(position) / 72.0, 4) for position in positions]


def _compare_layouts(file_layout, derived_layout) -> list[dict]:
    """Return line categories where cut-file positions differ from geometry."""
    mismatches: list[dict] = []
    checks = (
        (
            "slitter",
            "longitudinal",
            file_layout.longitudinal_cut_positions_pt,
            derived_layout.longitudinal_cut_positions_pt,
        ),
        (
            "cut",
            "transverse",
            file_layout.transverse_cut_positions_pt,
            derived_layout.transverse_cut_positions_pt,
        ),
        (
            "crease",
            "transverse",
            file_layout.crease_positions_pt,
            derived_layout.crease_positions_pt,
        ),
    )
    for kind, orientation, file_positions, derived_positions in checks:
        if not _positions_close(file_positions, derived_positions):
            mismatches.append(
                {
                    "kind": kind,
                    "orientation": orientation,
                    "file_in": _positions_in_inches(file_positions),
                    "derived_in": _positions_in_inches(derived_positions),
                }
            )
    file_perforations = sorted(
        (line.orientation, round(float(line.position_pt), 3))
        for line in getattr(file_layout, "perforation_lines", ())
    )
    derived_perforations = sorted(
        (line.orientation, round(float(line.position_pt), 3))
        for line in getattr(derived_layout, "perforation_lines", ())
    )
    if len(file_perforations) != len(derived_perforations) or any(
        orientation != other_orientation
        or abs(file_pt - derived_pt) > _LINE_MATCH_TOLERANCE_PT
        for (orientation, file_pt), (other_orientation, derived_pt) in zip(
            file_perforations, derived_perforations, strict=True
        )
    ):
        mismatches.append(
            {
                "kind": "perforation",
                "orientation": "mixed",
                "file_in": [
                    round(position / 72.0, 4) for _, position in file_perforations
                ],
                "derived_in": [
                    round(position / 72.0, 4) for _, position in derived_perforations
                ],
            }
        )
    return mismatches


def build_cutter_preview_payload(
    values, *, geometry_changed=False, profile=None
) -> dict:
    """Return ``{"svg", "metrics", "warnings"}`` for CutterProfile form state.

    Dimension values are inches under the ``sheet_width`` / ``sheet_height`` /
    ``cut_width`` / ``cut_height`` keys (the Size FK pickers are retired).
    *profile* supplies saved geometry and cut-file arrays when the form POST
    does not resubmit read-only fields.
    """
    profile = _resolve_profile(values, profile)
    values = _merge_values_with_profile(values, profile)
    sheet_w = _to_float(values.get("sheet_width"))
    sheet_h = _to_float(values.get("sheet_height"))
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
        "gutter_horizontal": _text(gutter_h),
        "gutter_vertical": _text(gutter_v),
        "barcode_x": _text(_to_float(values.get("barcode_x"))) if print_barcode else "",
        "barcode_y": _text(_to_float(values.get("barcode_y"))) if print_barcode else "",
        "barcode_width": _text(_to_float(values.get("barcode_width")) or 1.25),
        "barcode_height": _text(_to_float(values.get("barcode_height")) or 0.35),
        "print_barcode": "1" if print_barcode else "0",
    }
    duplo = build_duplo_preview_payload(
        values,
        print_barcode=print_barcode,
        geometry_changed=geometry_changed,
        profile=profile,
    )
    payload = build_preview_payload(
        base, lines=lines_from_duplo_layout(duplo.get("layout"))
    )

    for warning in duplo.get("line_warnings") or []:
        if warning not in payload["warnings"]:
            payload["warnings"].append(warning)
    payload["duplo"] = duplo
    payload["line_source"] = duplo.get("line_source")
    payload["derived_lines_differ"] = duplo.get("derived_lines_differ", False)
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
    print_barcode=None,
    geometry_changed=False,
    profile=None,
) -> dict:
    """Return the derived Duplo layout + consistency checks for form values.

    Dimensions are read from the inch-valued ``sheet_width`` / ``sheet_height``
    / ``cut_width`` / ``cut_height`` keys and stored as point columns on the
    unsaved profile (the Size FKs are retired).
    """
    from .models import CutterProfile

    profile = _resolve_profile(values, profile)
    values = _merge_values_with_profile(values, profile)
    line_values: dict[str, list] = {}
    line_errors: list[str] = []
    for field_name in _LINE_OVERRIDE_FIELDS:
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

    stored_duplo_settings = (
        dict(duplo_settings) if isinstance(duplo_settings, dict) else {}
    )
    has_stored_lines = _has_stored_line_sources(stored_duplo_settings, line_values)
    if geometry_changed and duplo_settings:
        # Mirror CutterProfileAdmin.save_model: when geometry fields change,
        # imported exact line arrays are dropped so the codec re-derives them
        # from the edited geometry while preserving marks/modules/machine.
        duplo_settings = {
            key: value
            for key, value in duplo_settings.items()
            if key not in set(_CUT_FILE_ARRAY_KEYS)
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

    def _unsaved_profile(settings):
        return CutterProfile(
            name=str(values.get("name") or "").strip() or "Cutter profile",
            duplo_code=str(values.get("duplo_code") or "").strip(),
            sheet_width=_inches_to_pts_decimal(values.get("sheet_width"), None),
            sheet_height=_inches_to_pts_decimal(values.get("sheet_height"), None),
            cut_width=_inches_to_pts_decimal(values.get("cut_width"), None),
            cut_height=_inches_to_pts_decimal(values.get("cut_height"), None),
            bleed=_inches_to_pts_decimal(values.get("bleed"), Decimal("0.000")),
            margin_top=_inches_to_pts_decimal(
                values.get("margin_top"), Decimal("0.000")
            ),
            margin_right=_inches_to_pts_decimal(
                values.get("margin_right"), Decimal("0.000")
            ),
            margin_bottom=_inches_to_pts_decimal(
                values.get("margin_bottom"), Decimal("0.000")
            ),
            margin_left=_inches_to_pts_decimal(
                values.get("margin_left"), Decimal("0.000")
            ),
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
            duplo_settings=settings,
        )

    profile = _unsaved_profile(duplo_settings)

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

    line_warnings: list[str] = []
    mismatches: list[dict] = []
    if validation.layout is not None:
        if geometry_changed:
            derived_layout = validation.layout
        else:
            derived_settings = {
                key: value
                for key, value in stored_duplo_settings.items()
                if key not in set(_CUT_FILE_ARRAY_KEYS)
            }
            derived_validation = validate_duplo_profile(
                _unsaved_profile(derived_settings)
            )
            derived_layout = derived_validation.layout
        if derived_layout is not None:
            mismatches = _compare_layouts(validation.layout, derived_layout)

    if geometry_changed:
        line_source = "derived_geometry"
        line_warnings.append(
            "Geometry changed: preview cutter lines are re-derived from the "
            "current geometry instead of the saved Duplo cut file."
        )
    else:
        line_source = "cut_file" if has_stored_lines else "derived_geometry"
    derived_lines_differ = bool(mismatches) and line_source == "cut_file"
    if line_source == "cut_file" and mismatches:
        names = []
        for mismatch in mismatches:
            kind = mismatch["kind"]
            if kind == "slitter":
                names.append("slitter lines")
            elif kind == "cut":
                names.append("transverse cuts")
            elif kind == "crease":
                names.append("creases")
            elif kind == "perforation":
                names.append("perforations")
        line_warnings.append(
            "Saved Duplo cut-file lines differ from geometry-derived lines "
            f"({', '.join(names)}); preview draws the saved cut file. Edit "
            "geometry to re-derive."
        )
    for warning in line_warnings:
        if warning not in warnings:
            warnings.append(warning)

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
        "line_source": line_source,
        "geometry_changed": bool(geometry_changed),
        "derived_lines_differ": derived_lines_differ,
        "derived_mismatches": mismatches,
        "line_warnings": line_warnings,
    }
