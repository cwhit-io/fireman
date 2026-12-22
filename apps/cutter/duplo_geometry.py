"""Duplo DC-646 geometry derivation and consistency checks.

``CutterProfile`` stores geometry in PDF points. The DC-646 PC Controller
formats positions in tenths of a millimetre (0.1 mm units) measured from the
right edge of the sheet (longitudinal cuts/slits) or from the lead edge
(transverse cuts/creases/perforations).

Both imposition/barcode stamping and the ``.Jm646`` codec use the helpers in
this module so there is one source of truth for:

* task/barcode validity (Duplo task numbers are 1–250),
* grid-derived longitudinal and transverse cut positions,
* default midpoint creases and structured line overrides, and
* points → 0.1 mm conversion (truncated, matching the observed sample file).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from typing import Any

POINTS_PER_INCH = 72.0
MM_PER_INCH = 25.4
DUPLO_UNITS_PER_MM = 10.0
DUPLO_UNITS_PER_INCH = 254.0
DUPLO_MIN_TASK = 1
DUPLO_MAX_TASK = 250
DUPLO_MAX_JOB_NAME = 30
DUPLO_MAX_INNER_LONGITUDINAL_SLITS = 4
DUPLO_MAX_TRANSVERSE_CUTS = 25
DUPLO_MAX_CREASES = 24

# Structured override keys accepted by ``parse_line_override``.
POSITION_KEYS = (
    "position",
    "position_pt",
    "position_in",
    "position_mm",
    "position_units",
)
_DISABLED_WORDS = {"none", "disabled", "off", "no", "false"}


class DuploGeometryError(ValueError):
    """A CutterProfile cannot be converted to a valid Duplo line layout."""


# ── Unit conversion helpers ────────────────────────────────────────────────


def _to_decimal(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise DuploGeometryError(f"Invalid numeric geometry value: {value!r}") from exc


def points_to_duplo_units(points: Any) -> int:
    """Convert PDF points to Duplo 0.1 mm units.

    The observed PC Controller sample truncates fractional 0.1 mm units
    (e.g. 0.375 in = 27 pt → 95.25 → 95). We reproduce that truncation so
    decoded/generated files match the known sample values.
    """
    dec = _to_decimal(points)
    return int(dec * Decimal(DUPLO_UNITS_PER_INCH) / Decimal(POINTS_PER_INCH))


def duplo_units_to_mm(units: Any) -> float:
    return float(units) / DUPLO_UNITS_PER_MM


def duplo_units_to_inches(units: Any) -> float:
    return float(units) / DUPLO_UNITS_PER_INCH


def duplo_units_to_points_raw(units: Any) -> float:
    """Exact conversion from 0.1 mm units back to PDF points."""
    return float(units) * POINTS_PER_INCH / DUPLO_UNITS_PER_INCH


def duplo_units_to_clean_points(units: Any) -> float:
    """Convert 0.1 mm units to a clean point value that re-encodes identically.

    ``CutterProfile`` stores geometry as ``DecimalField(..., decimal_places=3)``
    in points. Naively converting 95 units → 26.929 pt and rounding to three
    decimals yields 94.999... → 94 units, losing a tenth of a millimetre.
    This helper prefers common fractional-inch values (1/64 in, which are
    exact to three decimal points) and otherwise picks the first 0.001 in
    value that truncates back to the exact same Duplo unit.
    """
    unit_int = int(units)
    if unit_int == 0:
        return 0.0

    # Prefer a nearby 1/64" value if it re-encodes to the same unit.
    target_in = unit_int / DUPLO_UNITS_PER_INCH
    fraction_step = 1.0 / 64.0
    candidate_in = round(target_in / fraction_step) * fraction_step
    candidate_pt = round(candidate_in * POINTS_PER_INCH, 3)
    if points_to_duplo_units(candidate_pt) == unit_int:
        return candidate_pt

    # Otherwise pick the smallest 0.001" value in [lower, upper) that encodes
    # to the target unit; 0.001" = 0.072 pt is exact to 3 decimal places.
    mils = int(
        (
            Decimal(unit_int) * Decimal(1000) / Decimal(DUPLO_UNITS_PER_INCH)
        ).to_integral_value(rounding=ROUND_CEILING)
    )
    candidate_pt = round(mils * 0.072, 3)
    if points_to_duplo_units(candidate_pt) != unit_int:
        # Extremely defensive fallback (should not happen for 0.1 mm units).
        return round(duplo_units_to_points_raw(unit_int), 3)
    return candidate_pt


def _round_position(value: float) -> float:
    return round(float(value), 6)


def _dedupe_sorted(values: list[float], *, tol: float = 1e-4) -> tuple[float, ...]:
    out: list[float] = []
    for value in sorted(_round_position(v) for v in values):
        if not out or abs(value - out[-1]) > tol:
            out.append(value)
    return tuple(out)


# ── Task / barcode helpers ─────────────────────────────────────────────────


def parse_task_number(value: Any) -> int:
    """Return the numeric Duplo task number (1–250) for *value*."""
    text = str(value if value is not None else "").strip()
    if not text:
        raise DuploGeometryError("Duplo task number is required (1–250).")
    if not text.isdigit():
        raise DuploGeometryError(
            f"Duplo task number {text!r} must be a whole number from 1 to 250."
        )
    number = int(text)
    if not (DUPLO_MIN_TASK <= number <= DUPLO_MAX_TASK):
        raise DuploGeometryError(
            f"Duplo task number {number} is outside the DC-646 range 1–250."
        )
    return number


def try_parse_task_number(value: Any) -> int | None:
    try:
        return parse_task_number(value)
    except DuploGeometryError:
        return None


def format_task_code(number: int) -> str:
    """Canonical zero-padded task code used for Fireman barcode TIFs."""
    if not (DUPLO_MIN_TASK <= int(number) <= DUPLO_MAX_TASK):
        raise DuploGeometryError(
            f"Duplo task number {number} is outside the DC-646 range 1–250."
        )
    return f"{int(number):03d}"


def profile_task_number(profile: Any) -> int | None:
    if profile is None:
        return None
    return try_parse_task_number(getattr(profile, "duplo_code", ""))


def barcode_value_from_code(code: Any) -> str | None:
    """Return a valid barcode/task code string, or ``None`` when invalid."""
    raw = str(code or "").strip()
    if not raw:
        return None
    if try_parse_task_number(raw) is None:
        return None
    return raw


def profile_barcode_value(profile: Any) -> str | None:
    """Return the barcode value stamped on the sheet for *profile*.

    Imposition and the Duplo codec both call this helper. A blank or invalid
    task code yields ``None`` so an invalid value is never silently printed as
    a barcode that does not match a cutter task number.
    """
    if profile is None:
        return None
    return barcode_value_from_code(getattr(profile, "duplo_code", ""))


# ── Structured line overrides ──────────────────────────────────────────────


@dataclass(frozen=True)
class DuploLine:
    """A single Duplo line position measured from its reference edge."""

    orientation: str  # "longitudinal" (from right) or "transverse" (from lead)
    position_pt: float
    source: str = "derived"
    label: str = ""

    @property
    def position_units(self) -> int:
        return points_to_duplo_units(self.position_pt)

    @property
    def position_in(self) -> float:
        return round(self.position_pt / POINTS_PER_INCH, 4)

    @property
    def position_mm(self) -> float:
        return round(self.position_units / DUPLO_UNITS_PER_MM, 1)

    def to_dict(self) -> dict[str, Any]:
        return {
            "orientation": self.orientation,
            "position_pt": round(self.position_pt, 6),
            "position_in": self.position_in,
            "position_mm": self.position_mm,
            "units": self.position_units,
            "source": self.source,
            "label": self.label,
        }


def _is_disabled_marker(entry: Any) -> bool:
    if isinstance(entry, str):
        return entry.strip().lower() in _DISABLED_WORDS
    if isinstance(entry, Mapping):
        if entry.get("enabled") is False or entry.get("disabled") is True:
            return True
        mode = entry.get("mode", entry.get("type"))
        if isinstance(mode, str) and mode.strip().lower() in _DISABLED_WORDS:
            has_position = any(
                key in entry for key in (*POSITION_KEYS, "row", "x", "y")
            )
            return not has_position
    return False


def _entry_number(entry: Mapping, key: str) -> float:
    value = entry.get(key)
    if value is None or value == "":
        raise DuploGeometryError(f"Line entry {key!r} value is missing.")
    if isinstance(value, bool):
        raise DuploGeometryError(f"Line entry {key!r} must be numeric.")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise DuploGeometryError(
            f"Line entry {key!r} must be numeric, got {value!r}."
        ) from exc
    if not math.isfinite(number):
        raise DuploGeometryError(f"Line entry {key!r} must be finite.")
    return number


def _parse_line_position(
    entry: Any,
    *,
    orientation: str,
    geometry: Any,
    allow_row: bool = False,
) -> float:
    """Parse one structured line entry into points from its reference edge."""
    if isinstance(entry, int | float | Decimal) and not isinstance(entry, bool):
        return float(entry)
    if not isinstance(entry, Mapping):
        raise DuploGeometryError(
            'Line entries must be objects like {"position": 351} '
            '(points from the reference edge) or {"position_in": 4.875}.'
        )

    # Row/fraction reference for midpoint/custom creases inside a grid row.
    if (
        allow_row
        and "row" in entry
        and not any(key in entry for key in (*POSITION_KEYS, "x", "y"))
    ):
        try:
            row_index = int(entry["row"])
        except (TypeError, ValueError) as exc:
            raise DuploGeometryError("Crease 'row' must be an integer.") from exc
        cells = [c for c in geometry.cells if c.column == 0 and c.row == row_index]
        if not cells:
            raise DuploGeometryError(
                f"Crease row {row_index} is outside the grid rows 0–"
                f"{geometry.rows - 1}."
            )
        cell = cells[0]
        at = entry.get("at")
        if entry.get("fraction") is not None:
            fraction = _entry_number(entry, "fraction")
        elif isinstance(at, str) and at.strip().lower() == "midpoint":
            fraction = 0.5
        elif at is None:
            fraction = 0.5
        else:
            raise DuploGeometryError(
                "Crease 'at' must be 'midpoint' or use a numeric 'fraction'."
            )
        if not (0.0 <= fraction <= 1.0):
            raise DuploGeometryError("Crease fraction must be between 0 and 1.")
        if orientation == "transverse":
            y_from_bottom = cell.trim_bottom + fraction * cell.trim_height
            return geometry.sheet_height - y_from_bottom
        x_from_left = cell.trim_left + fraction * cell.trim_width
        return geometry.sheet_width - x_from_left

    if "position_units" in entry:
        return (
            _entry_number(entry, "position_units")
            * POINTS_PER_INCH
            / (DUPLO_UNITS_PER_INCH)
        )
    if "position_mm" in entry:
        return _entry_number(entry, "position_mm") * POINTS_PER_INCH / MM_PER_INCH
    if "position_in" in entry:
        return _entry_number(entry, "position_in") * POINTS_PER_INCH
    if "position_pt" in entry:
        return _entry_number(entry, "position_pt")
    if "position" in entry:
        # Default unit for the structured override is points.
        return _entry_number(entry, "position")
    if orientation == "longitudinal" and "x" in entry:
        return _entry_number(entry, "x")
    if orientation == "transverse" and "y" in entry:
        return _entry_number(entry, "y")

    raise DuploGeometryError(
        "Line entry needs a position (position/position_pt/position_in/"
        "position_mm/position_units)."
    )


def _validate_list_type(entries: Any, field_name: str) -> list[Any]:
    if entries is None:
        return []
    if not isinstance(entries, list | tuple):
        raise DuploGeometryError(
            f"{field_name} must be a JSON list of line definitions."
        )
    return list(entries)


def parse_crease_override(
    entries: Any,
    geometry: Any,
) -> tuple[tuple[float, ...] | None, str]:
    """Return ``(positions_from_lead_pt | None, source)``.

    ``None`` means "not overridden: use default row midpoints". An empty tuple
    means the profile explicitly disabled creases (e.g. ``[{"enabled": false}]``).
    """
    raw_entries = _validate_list_type(entries, "crease_lines")
    if not raw_entries:
        return None, "default_midpoints"
    if any(_is_disabled_marker(entry) for entry in raw_entries):
        if len(raw_entries) > 1:
            raise DuploGeometryError(
                "crease_lines cannot combine a disabled marker with other entries."
            )
        return (), "disabled"

    positions: list[float] = []
    for entry in raw_entries:
        if isinstance(entry, Mapping):
            orientation = (
                str(entry.get("orientation", entry.get("axis", "transverse")))
                .strip()
                .lower()
            )
            if orientation not in {"transverse", "horizontal"}:
                raise DuploGeometryError(
                    "Duplo crease lines are perpendicular to the feed direction "
                    "(transverse, measured from the lead edge)."
                )
        position = _parse_line_position(
            entry, orientation="transverse", geometry=geometry, allow_row=True
        )
        if (
            not math.isfinite(position)
            or position <= 0
            or position >= geometry.sheet_height
        ):
            raise DuploGeometryError(
                f"Crease position {position:g} pt must be inside the sheet length "
                f"({geometry.sheet_height:g} pt)."
            )
        positions.append(position)
    return _dedupe_sorted(positions), "custom"


def parse_slit_override(
    entries: Any,
    geometry: Any,
) -> tuple[tuple[float, ...] | None, str]:
    """Return longitudinal cut positions (from right edge) or ``None`` (grid)."""
    raw_entries = _validate_list_type(entries, "slit_lines")
    if not raw_entries:
        return None, "grid"
    positions: list[float] = []
    for entry in raw_entries:
        if isinstance(entry, Mapping):
            orientation = (
                str(entry.get("orientation", entry.get("axis", "longitudinal")))
                .strip()
                .lower()
            )
            if orientation not in {"longitudinal", "vertical"}:
                raise DuploGeometryError(
                    "slit_lines are longitudinal positions measured from the "
                    "right edge."
                )
        position = _parse_line_position(
            entry, orientation="longitudinal", geometry=geometry
        )
        if (
            not math.isfinite(position)
            or position < 0
            or position > geometry.sheet_width
        ):
            raise DuploGeometryError(
                f"Slit position {position:g} pt must be inside the sheet width "
                f"({geometry.sheet_width:g} pt)."
            )
        positions.append(position)
    return _dedupe_sorted(positions), "custom"


def parse_perforation_override(
    entries: Any,
    geometry: Any,
) -> tuple[DuploLine, ...]:
    raw_entries = _validate_list_type(entries, "perforation_lines")
    lines: list[DuploLine] = []
    for entry in raw_entries:
        orientation = "transverse"
        if isinstance(entry, Mapping):
            orientation = (
                str(entry.get("orientation", entry.get("axis", "transverse")))
                .strip()
                .lower()
            )
            if orientation in {"horizontal"}:
                orientation = "transverse"
            if orientation in {"vertical"}:
                orientation = "longitudinal"
        if orientation not in {"longitudinal", "transverse"}:
            raise DuploGeometryError(
                "Perforation lines must be 'longitudinal' or 'transverse'."
            )
        position = _parse_line_position(
            entry, orientation=orientation, geometry=geometry
        )
        limit = (
            geometry.sheet_width
            if orientation == "longitudinal"
            else geometry.sheet_height
        )
        if not math.isfinite(position) or position <= 0 or position >= limit:
            raise DuploGeometryError(
                f"Perforation position {position:g} pt must be inside the sheet "
                f"({limit:g} pt)."
            )
        lines.append(
            DuploLine(
                orientation=orientation,
                position_pt=_round_position(position),
                source="custom",
                label="perforation",
            )
        )
    return tuple(sorted(lines, key=lambda line: (line.orientation, line.position_pt)))


# ── Layout derivation ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class DuploLineLayout:
    """Derived DC-646 line layout for a CutterProfile."""

    sheet_width_pt: float
    sheet_height_pt: float
    cut_width_pt: float | None
    cut_height_pt: float | None
    bleed_pt: float
    margin_top_pt: float
    margin_right_pt: float
    margin_bottom_pt: float
    margin_left_pt: float
    gutter_horizontal_pt: float
    gutter_vertical_pt: float
    columns: int
    rows: int
    longitudinal_cut_positions_pt: tuple[float, ...]
    transverse_cut_positions_pt: tuple[float, ...]
    crease_positions_pt: tuple[float, ...]
    perforation_lines: tuple[DuploLine, ...]
    derived_longitudinal_cuts_pt: tuple[float, ...]
    derived_transverse_cuts_pt: tuple[float, ...]
    derived_crease_positions_pt: tuple[float, ...]
    longitudinal_source: str = "grid"
    crease_source: str = "default_midpoints"
    task_number: int | None = None
    barcode_value: str | None = None
    job_name: str = ""
    warnings: tuple[str, ...] = ()

    @property
    def sheet_width_units(self) -> int:
        return points_to_duplo_units(self.sheet_width_pt)

    @property
    def sheet_length_units(self) -> int:
        return points_to_duplo_units(self.sheet_height_pt)

    @property
    def cut_width_units(self) -> int | None:
        if self.cut_width_pt is None:
            return None
        return points_to_duplo_units(self.cut_width_pt)

    @property
    def cut_height_units(self) -> int | None:
        if self.cut_height_pt is None:
            return None
        return points_to_duplo_units(self.cut_height_pt)

    @property
    def longitudinal_cut_units(self) -> tuple[int, ...]:
        return tuple(
            points_to_duplo_units(p) for p in self.longitudinal_cut_positions_pt
        )

    @property
    def transverse_cut_units(self) -> tuple[int, ...]:
        return tuple(points_to_duplo_units(p) for p in self.transverse_cut_positions_pt)

    @property
    def crease_units(self) -> tuple[int, ...]:
        return tuple(points_to_duplo_units(p) for p in self.crease_positions_pt)

    @property
    def trim_lead_units(self) -> int:
        if not self.transverse_cut_units:
            return 0
        return self.transverse_cut_units[0]

    @property
    def trim_right_units(self) -> int:
        if not self.longitudinal_cut_units:
            return 0
        return self.longitudinal_cut_units[0]

    @property
    def duplo_job_name(self) -> str:
        return self.job_name[:DUPLO_MAX_JOB_NAME]

    def to_dict(self) -> dict[str, Any]:
        def _line(position_pt: float, *, orientation: str, source: str) -> dict:
            return DuploLine(
                orientation=orientation,
                position_pt=position_pt,
                source=source,
            ).to_dict()

        return {
            "sheet": {
                "width_pt": self.sheet_width_pt,
                "height_pt": self.sheet_height_pt,
                "width_in": round(self.sheet_width_pt / POINTS_PER_INCH, 4),
                "height_in": round(self.sheet_height_pt / POINTS_PER_INCH, 4),
                "width_units": self.sheet_width_units,
                "length_units": self.sheet_length_units,
                "width_mm": round(duplo_units_to_mm(self.sheet_width_units), 1),
                "length_mm": round(duplo_units_to_mm(self.sheet_length_units), 1),
            },
            "cut": {
                "width_pt": self.cut_width_pt,
                "height_pt": self.cut_height_pt,
                "width_in": round(self.cut_width_pt / POINTS_PER_INCH, 4)
                if self.cut_width_pt is not None
                else None,
                "height_in": round(self.cut_height_pt / POINTS_PER_INCH, 4)
                if self.cut_height_pt is not None
                else None,
                "width_units": self.cut_width_units,
                "height_units": self.cut_height_units,
            },
            "grid": {"columns": self.columns, "rows": self.rows},
            "margins": {
                "top_pt": self.margin_top_pt,
                "right_pt": self.margin_right_pt,
                "bottom_pt": self.margin_bottom_pt,
                "left_pt": self.margin_left_pt,
                "top_in": round(self.margin_top_pt / POINTS_PER_INCH, 4),
                "right_in": round(self.margin_right_pt / POINTS_PER_INCH, 4),
                "bottom_in": round(self.margin_bottom_pt / POINTS_PER_INCH, 4),
                "left_in": round(self.margin_left_pt / POINTS_PER_INCH, 4),
            },
            "gutters": {
                "horizontal_pt": self.gutter_horizontal_pt,
                "vertical_pt": self.gutter_vertical_pt,
                "horizontal_in": round(self.gutter_horizontal_pt / POINTS_PER_INCH, 4),
                "vertical_in": round(self.gutter_vertical_pt / POINTS_PER_INCH, 4),
            },
            "longitudinal_cuts": [
                _line(
                    position,
                    orientation="longitudinal",
                    source=self.longitudinal_source,
                )
                for position in self.longitudinal_cut_positions_pt
            ],
            "transverse_cuts": [
                _line(position, orientation="transverse", source="grid")
                for position in self.transverse_cut_positions_pt
            ],
            "creases": [
                _line(position, orientation="transverse", source=self.crease_source)
                for position in self.crease_positions_pt
            ],
            "perforations": [line.to_dict() for line in self.perforation_lines],
            "sources": {
                "longitudinal": self.longitudinal_source,
                "creases": self.crease_source,
            },
            "task_number": self.task_number,
            "barcode_value": self.barcode_value,
            "job_name": self.job_name,
            "duplo_job_name": self.duplo_job_name,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class DuploCheck:
    name: str
    ok: bool
    detail: str = ""
    severity: str = "error"  # "error" | "warning" | "info"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "ok": self.ok,
            "detail": self.detail,
            "severity": self.severity,
        }


@dataclass(frozen=True)
class DuploValidation:
    errors: tuple[str, ...]
    warnings: tuple[str, ...]
    checks: tuple[DuploCheck, ...]
    layout: DuploLineLayout | None = None

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def can_export(self) -> bool:
        return self.ok and self.layout is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "can_export": self.can_export,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "checks": [check.to_dict() for check in self.checks],
            "layout": self.layout.to_dict() if self.layout is not None else None,
        }


def _resolve_geometry(profile: Any) -> tuple[Any, list[str]]:
    from apps.impose.jobspec import JobSpecError, resolve_profile_geometry

    try:
        geometry, warnings = resolve_profile_geometry(
            profile, validate_fit=False, warn=True
        )
    except JobSpecError as exc:
        raise DuploGeometryError(str(exc)) from exc
    return geometry, list(warnings)


def _derived_cut_positions(
    geometry: Any,
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    sheet_w = float(geometry.sheet_width)
    sheet_h = float(geometry.sheet_height)
    longitudinal: list[float] = []
    transverse: list[float] = []
    for cell in geometry.cells:
        longitudinal.append(sheet_w - cell.trim_left)
        longitudinal.append(sheet_w - (cell.trim_left + cell.trim_width))
        transverse.append(sheet_h - cell.trim_bottom)
        transverse.append(sheet_h - (cell.trim_bottom + cell.trim_height))
    return _dedupe_sorted(longitudinal), _dedupe_sorted(transverse)


def _default_crease_positions(geometry: Any) -> tuple[float, ...]:
    sheet_h = float(geometry.sheet_height)
    positions: list[float] = []
    for row in range(int(geometry.rows)):
        cells = [c for c in geometry.cells if c.column == 0 and c.row == row]
        if not cells:
            continue
        cell = cells[0]
        y_mid = cell.trim_bottom + cell.trim_height / 2.0
        positions.append(sheet_h - y_mid)
    return _dedupe_sorted(positions)


def _expected_longitudinal_positions(geometry: Any) -> tuple[float, ...]:
    sheet_w = float(geometry.sheet_width)
    bleed = float(geometry.bleed)
    cell_w = float(geometry.cell_width)
    gutter_h = float(geometry.gutter_horizontal)
    positions: list[float] = []
    for col in range(int(geometry.columns)):
        x_left = float(geometry.margin_left) + col * (cell_w + gutter_h) + bleed
        x_right = x_left + (cell_w - 2 * bleed)
        positions.append(sheet_w - x_left)
        positions.append(sheet_w - x_right)
    return _dedupe_sorted(positions)


def _expected_transverse_positions(geometry: Any) -> tuple[float, ...]:
    sheet_h = float(geometry.sheet_height)
    bleed = float(geometry.bleed)
    cell_h = float(geometry.cell_height)
    gutter_v = float(geometry.gutter_vertical)
    positions: list[float] = []
    for row in range(int(geometry.rows)):
        y_bottom = (
            sheet_h
            - float(geometry.margin_top)
            - (row + 1) * cell_h
            - row * gutter_v
            + bleed
        )
        y_top = y_bottom + (cell_h - 2 * bleed)
        positions.append(sheet_h - y_bottom)
        positions.append(sheet_h - y_top)
    return _dedupe_sorted(positions)


def _expected_line_count(columns: int, gap: float) -> int:
    if columns <= 1:
        return 2
    if gap > 1e-6:
        return 2 * columns
    return columns + 1


def _build_layout(
    profile: Any,
    *,
    collect_warnings: bool = True,
    validate_fit: bool = True,
) -> DuploLineLayout:
    geometry, warnings = _resolve_geometry(profile)

    if geometry.sheet_width <= 0 or geometry.sheet_height <= 0:
        raise DuploGeometryError("Sheet dimensions must be greater than zero.")
    if geometry.cut_width is None or geometry.cut_height is None:
        raise DuploGeometryError(
            "CutterProfile needs both sheet and cut Size rows to derive Duplo lines."
        )
    if geometry.cut_width <= 0 or geometry.cut_height <= 0:
        raise DuploGeometryError("Cut dimensions must be greater than zero.")
    if geometry.columns < 1 or geometry.rows < 1:
        raise DuploGeometryError("Grid columns and rows must be at least 1.")
    if validate_fit:
        cell_w = float(geometry.cut_width) + 2 * float(geometry.bleed)
        cell_h = float(geometry.cut_height) + 2 * float(geometry.bleed)
        grid_w = int(geometry.columns) * cell_w + max(
            0, int(geometry.columns) - 1
        ) * float(geometry.gutter_horizontal)
        grid_h = int(geometry.rows) * cell_h + max(0, int(geometry.rows) - 1) * float(
            geometry.gutter_vertical
        )
        if (
            grid_w > float(geometry.sheet_width) + 1e-6
            or grid_h > float(geometry.sheet_height) + 1e-6
        ):
            raise DuploGeometryError(
                f"Grid {geometry.columns}×{geometry.rows} "
                f"({grid_w / POINTS_PER_INCH:g}×{grid_h / POINTS_PER_INCH:g} in) "
                f"does not fit the {geometry.sheet_width / POINTS_PER_INCH:g}×"
                f"{geometry.sheet_height / POINTS_PER_INCH:g} in sheet."
            )

    derived_longitudinal, derived_transverse = _derived_cut_positions(geometry)
    derived_creases = _default_crease_positions(geometry)

    slit_override, longitudinal_source = parse_slit_override(
        getattr(profile, "slit_lines", None) or [], geometry
    )
    crease_override, crease_source = parse_crease_override(
        getattr(profile, "crease_lines", None) or [], geometry
    )
    perforations = parse_perforation_override(
        getattr(profile, "perforation_lines", None) or [], geometry
    )

    longitudinal = slit_override if slit_override is not None else derived_longitudinal
    transverse = derived_transverse
    creases = crease_override if crease_override is not None else derived_creases

    if not longitudinal:
        raise DuploGeometryError("No longitudinal cut lines could be derived.")
    if not transverse:
        raise DuploGeometryError("No transverse cut lines could be derived.")

    task_number = profile_task_number(profile)
    barcode_value = profile_barcode_value(profile)
    job_name = str(getattr(profile, "name", "") or "").strip()

    return DuploLineLayout(
        sheet_width_pt=float(geometry.sheet_width),
        sheet_height_pt=float(geometry.sheet_height),
        cut_width_pt=float(geometry.cut_width),
        cut_height_pt=float(geometry.cut_height),
        bleed_pt=float(geometry.bleed),
        margin_top_pt=float(geometry.margin_top),
        margin_right_pt=float(geometry.margin_right),
        margin_bottom_pt=float(geometry.margin_bottom),
        margin_left_pt=float(geometry.margin_left),
        gutter_horizontal_pt=float(geometry.gutter_horizontal),
        gutter_vertical_pt=float(geometry.gutter_vertical),
        columns=int(geometry.columns),
        rows=int(geometry.rows),
        longitudinal_cut_positions_pt=tuple(longitudinal),
        transverse_cut_positions_pt=tuple(transverse),
        crease_positions_pt=tuple(creases),
        perforation_lines=perforations,
        derived_longitudinal_cuts_pt=derived_longitudinal,
        derived_transverse_cuts_pt=derived_transverse,
        derived_crease_positions_pt=derived_creases,
        longitudinal_source=longitudinal_source,
        crease_source=crease_source,
        task_number=task_number,
        barcode_value=barcode_value,
        job_name=job_name,
        warnings=tuple(warnings) if collect_warnings else (),
    )


def derive_duplo_layout(profile: Any) -> DuploLineLayout:
    """Derive the Duplo line layout for *profile*, raising on invalid input."""
    return _build_layout(profile)


def validate_duplo_profile(
    profile: Any,
    *,
    stamped_barcode_value: str | None = None,
) -> DuploValidation:
    """Validate grid/line/task consistency and return a check report."""
    errors: list[str] = []
    warnings: list[str] = []
    checks: list[DuploCheck] = []
    layout: DuploLineLayout | None = None
    geometry = None

    try:
        geometry, geo_warnings = _resolve_geometry(profile)
    except DuploGeometryError as exc:
        message = str(exc)
        errors.append(message)
        checks.append(DuploCheck("geometry", False, message, "error"))
        return DuploValidation(
            errors=tuple(errors),
            warnings=tuple(warnings),
            checks=tuple(checks),
            layout=None,
        )

    warnings.extend(geo_warnings)
    sheet_ok = (
        geometry.sheet_width > 0
        and geometry.sheet_height > 0
        and geometry.cut_width is not None
        and geometry.cut_height is not None
        and geometry.cut_width > 0
        and geometry.cut_height > 0
    )
    missing_bits = []
    if geometry.sheet_width <= 0 or geometry.sheet_height <= 0:
        missing_bits.append("sheet size")
    if geometry.cut_width is None or geometry.cut_height is None:
        missing_bits.append("cut size")
    checks.append(
        DuploCheck(
            "Sheet and cut sizes",
            sheet_ok,
            "Sheet and cut sizes are set."
            if sheet_ok
            else f"Missing or invalid: {', '.join(missing_bits)}.",
            "error",
        )
    )
    if not sheet_ok:
        errors.append(
            "CutterProfile needs valid sheet and cut sizes to derive Duplo lines."
        )
        return DuploValidation(
            errors=tuple(errors),
            warnings=tuple(warnings),
            checks=tuple(checks),
            layout=None,
        )

    # Grid fit check (independent of the resolver's centring fallback).
    cell_w = float(geometry.cut_width) + 2 * float(geometry.bleed)
    cell_h = float(geometry.cut_height) + 2 * float(geometry.bleed)
    grid_w = int(geometry.columns) * cell_w + max(0, int(geometry.columns) - 1) * float(
        geometry.gutter_horizontal
    )
    grid_h = int(geometry.rows) * cell_h + max(0, int(geometry.rows) - 1) * float(
        geometry.gutter_vertical
    )
    fits = (
        grid_w <= float(geometry.sheet_width) + 1e-6
        and grid_h <= float(geometry.sheet_height) + 1e-6
    )
    grid_detail = (
        f"Grid {geometry.columns}×{geometry.rows} is "
        f"{grid_w / POINTS_PER_INCH:g}×{grid_h / POINTS_PER_INCH:g} in on a "
        f"{geometry.sheet_width / POINTS_PER_INCH:g}×"
        f"{geometry.sheet_height / POINTS_PER_INCH:g} in sheet."
    )
    checks.append(DuploCheck("Grid fits sheet", fits, grid_detail, "error"))
    if not fits:
        errors.append(
            f"Grid {geometry.columns}×{geometry.rows} does not fit the sheet "
            f"({grid_detail})"
        )

    # Build the layout (including structured overrides).
    try:
        layout = _build_layout(profile, validate_fit=False)
    except DuploGeometryError as exc:
        errors.append(str(exc))
        checks.append(DuploCheck("Derived Duplo lines", False, str(exc), "error"))
        layout = None

    if layout is not None:
        # Longitudinal line count/position consistency.
        expected_long = _expected_longitudinal_positions(geometry)
        gap_x = 2 * float(geometry.bleed) + float(geometry.gutter_horizontal)
        expected_long_count = _expected_line_count(int(geometry.columns), gap_x)
        long_count_ok = (
            len(layout.derived_longitudinal_cuts_pt) == expected_long_count
            and layout.derived_longitudinal_cuts_pt == expected_long
        )
        long_detail = (
            f"{len(layout.longitudinal_cut_positions_pt)} longitudinal cut line(s) "
            f"for {geometry.columns} column(s)."
        )
        checks.append(
            DuploCheck(
                "Longitudinal lines match columns",
                long_count_ok,
                long_detail,
                "error",
            )
        )
        if not long_count_ok:
            errors.append(
                "Derived longitudinal cut lines do not match the column grid "
                f"({long_detail})."
            )
        if layout.longitudinal_source == "custom":
            override_ok = tuple(layout.longitudinal_cut_positions_pt) == tuple(
                layout.derived_longitudinal_cuts_pt
            )
            checks.append(
                DuploCheck(
                    "Slit lines override",
                    True,
                    "Custom slit_lines override matches the grid."
                    if override_ok
                    else "Custom slit_lines override differs from the grid-derived "
                    "longitudinal cuts.",
                    "info" if override_ok else "warning",
                )
            )
            if not override_ok:
                warnings.append(
                    "slit_lines override differs from the grid-derived longitudinal cuts."
                )

        # Transverse line count/position consistency.
        expected_trans = _expected_transverse_positions(geometry)
        gap_y = 2 * float(geometry.bleed) + float(geometry.gutter_vertical)
        expected_trans_count = _expected_line_count(int(geometry.rows), gap_y)
        trans_ok = (
            len(layout.transverse_cut_positions_pt) == expected_trans_count
            and layout.transverse_cut_positions_pt == expected_trans
        )
        trans_detail = (
            f"{len(layout.transverse_cut_positions_pt)} transverse cut line(s) "
            f"for {geometry.rows} row(s)."
        )
        checks.append(
            DuploCheck("Transverse lines match rows", trans_ok, trans_detail, "error")
        )
        if not trans_ok:
            errors.append(
                "Derived transverse cut lines do not match the row grid "
                f"({trans_detail})."
            )

        # Creases.
        if layout.crease_source == "disabled":
            checks.append(
                DuploCheck(
                    "Crease lines",
                    True,
                    "Creases explicitly disabled by crease_lines.",
                    "info",
                )
            )
        elif layout.crease_source == "custom":
            checks.append(
                DuploCheck(
                    "Crease lines",
                    True,
                    f"{len(layout.crease_positions_pt)} custom crease line(s) "
                    "from crease_lines.",
                    "info",
                )
            )
        else:
            crease_ok = len(layout.crease_positions_pt) == int(geometry.rows)
            checks.append(
                DuploCheck(
                    "Crease lines",
                    crease_ok,
                    f"{len(layout.crease_positions_pt)} midpoint crease(s) for "
                    f"{geometry.rows} row(s).",
                    "error",
                )
            )
            if not crease_ok:
                errors.append(
                    "Derived midpoint crease lines do not match the row grid."
                )
        # Perforations.
        if layout.perforation_lines:
            checks.append(
                DuploCheck(
                    "Perforation lines",
                    True,
                    f"{len(layout.perforation_lines)} perforation line(s) configured. "
                    "The .Jm646 writer cannot encode perforations yet because the "
                    "optional-module fields are unverified.",
                    "warning",
                )
            )
            warnings.append(
                "Perforation lines are validated but cannot be encoded in .Jm646 "
                "yet (optional module bytes are unverified)."
            )
        else:
            checks.append(
                DuploCheck("Perforation lines", True, "No perforation lines.", "info")
            )

        # .Jm646 capacity checks.
        inner_count = max(0, len(layout.longitudinal_cut_positions_pt) - 2)
        capacity_ok = (
            inner_count <= DUPLO_MAX_INNER_LONGITUDINAL_SLITS
            and len(layout.transverse_cut_positions_pt) <= DUPLO_MAX_TRANSVERSE_CUTS
            and len(layout.crease_positions_pt) <= DUPLO_MAX_CREASES
        )
        capacity_detail = (
            f"{inner_count} inner longitudinal slit(s) (max "
            f"{DUPLO_MAX_INNER_LONGITUDINAL_SLITS}), "
            f"{len(layout.transverse_cut_positions_pt)} transverse cut(s) (max "
            f"{DUPLO_MAX_TRANSVERSE_CUTS}), "
            f"{len(layout.crease_positions_pt)} crease(s) (max "
            f"{DUPLO_MAX_CREASES})."
        )
        checks.append(
            DuploCheck(".Jm646 line capacity", capacity_ok, capacity_detail, "error")
        )
        if not capacity_ok:
            errors.append(f"Too many lines for .Jm646: {capacity_detail}")

        # Duplo job name checks.
        job_name = layout.job_name
        name_ascii = all(ord(ch) < 128 for ch in job_name)
        name_len_ok = bool(job_name) and len(job_name) <= DUPLO_MAX_JOB_NAME
        if not name_ascii or not job_name:
            checks.append(
                DuploCheck(
                    "Job name",
                    False,
                    "Job name must be non-empty ASCII text.",
                    "error",
                )
            )
            errors.append("Duplo job name must be non-empty ASCII text.")
        elif not name_len_ok:
            checks.append(
                DuploCheck(
                    "Job name",
                    False,
                    f"Job name is {len(job_name)} chars; Duplo maximum is "
                    f"{DUPLO_MAX_JOB_NAME} (writer will truncate).",
                    "warning",
                )
            )
            warnings.append(
                f"Job name is longer than {DUPLO_MAX_JOB_NAME} chars; "
                ".Jm646 export will truncate it."
            )
        else:
            checks.append(DuploCheck("Job name", True, job_name, "info"))

    # Task number + barcode consistency checks.
    raw_code = str(getattr(profile, "duplo_code", "") or "").strip()
    task_number = try_parse_task_number(raw_code)
    task_ok = task_number is not None
    if task_ok:
        task_detail = f"Task number {task_number} ({raw_code})."
    elif not raw_code:
        task_detail = "No Duplo code / task number set; .Jm646 export is unavailable."
    else:
        task_detail = f"Duplo code {raw_code!r} is not a whole number from 1 to 250."
    checks.append(
        DuploCheck("Task number valid (1–250)", task_ok, task_detail, "error")
    )
    if not task_ok:
        errors.append(task_detail)

    barcode_value = profile_barcode_value(profile)
    barcode_task = try_parse_task_number(barcode_value) if barcode_value else None
    barcode_matches = task_ok and barcode_task == task_number
    if stamped_barcode_value is not None:
        stamped_task = try_parse_task_number(stamped_barcode_value)
        barcode_matches = barcode_matches and stamped_task == task_number
        if barcode_matches:
            barcode_detail = (
                f"Stamped barcode {stamped_barcode_value!r} matches task "
                f"number {task_number}."
            )
        else:
            barcode_detail = (
                f"Stamped barcode {stamped_barcode_value!r} does not match task "
                f"number {task_number if task_ok else raw_code!r}."
            )
    else:
        barcode_detail = (
            f"Stamped barcode value {barcode_value!r} matches task "
            f"number {task_number}."
            if barcode_matches
            else "No valid barcode value matches a Duplo task number."
        )
    checks.append(
        DuploCheck(
            "Barcode value matches task",
            barcode_matches,
            barcode_detail,
            "error",
        )
    )
    if not barcode_matches:
        errors.append(barcode_detail)

    # Barcode overlay placement check.
    print_barcode = bool(getattr(profile, "print_barcode", True))
    barcode_x = getattr(profile, "barcode_x", None)
    barcode_y = getattr(profile, "barcode_y", None)
    if not print_barcode:
        checks.append(
            DuploCheck(
                "Barcode placement",
                True,
                "Barcode overlay is disabled on this profile.",
                "info",
            )
        )
    elif barcode_x is None or barcode_y is None:
        detail = (
            "Barcode overlay is enabled but barcode_x/barcode_y are not set; "
            "imposition will not stamp a barcode."
        )
        checks.append(DuploCheck("Barcode placement", False, detail, "warning"))
        warnings.append(detail)
    else:
        bx = float(barcode_x)
        by = float(barcode_y)
        bw = float(getattr(profile, "barcode_width", 90.0) or 90.0)
        bh = float(getattr(profile, "barcode_height", 25.2) or 25.2)
        inside = (
            bx >= 0
            and by >= 0
            and bx + bw <= float(geometry.sheet_width) + 1e-6
            and by + bh <= float(geometry.sheet_height) + 1e-6
        )
        detail = (
            f'Barcode at ({bx / POINTS_PER_INCH:g}", '
            f'{by / POINTS_PER_INCH:g}") '
            f'{bw / POINTS_PER_INCH:g}"×{bh / POINTS_PER_INCH:g}".'
        )
        checks.append(
            DuploCheck(
                "Barcode placement",
                inside,
                detail if inside else f"{detail} Barcode box is outside the sheet.",
                "error" if not inside else "info",
            )
        )
        if not inside:
            errors.append("Barcode placement box is outside the sheet.")

    return DuploValidation(
        errors=tuple(errors),
        warnings=tuple(warnings),
        checks=tuple(checks),
        layout=layout,
    )


def duplo_layout_for_template(template: Any) -> DuploLineLayout | None:
    """Convenience helper for callers holding an ImpositionTemplate."""
    profile = getattr(template, "cutter_profile", None)
    if profile is None:
        return None
    try:
        return derive_duplo_layout(profile)
    except DuploGeometryError:
        return None


__all__ = [
    "DUPLO_MAX_CREASES",
    "DUPLO_MAX_INNER_LONGITUDINAL_SLITS",
    "DUPLO_MAX_JOB_NAME",
    "DUPLO_MAX_TASK",
    "DUPLO_MAX_TRANSVERSE_CUTS",
    "DUPLO_MIN_TASK",
    "DuploCheck",
    "DuploGeometryError",
    "DuploLine",
    "DuploLineLayout",
    "DuploValidation",
    "barcode_value_from_code",
    "derive_duplo_layout",
    "duplo_layout_for_template",
    "duplo_units_to_clean_points",
    "duplo_units_to_inches",
    "duplo_units_to_mm",
    "duplo_units_to_points_raw",
    "format_task_code",
    "parse_task_number",
    "points_to_duplo_units",
    "profile_barcode_value",
    "profile_task_number",
    "try_parse_task_number",
    "validate_duplo_profile",
]
