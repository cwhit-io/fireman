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

from apps.impose.barcode import (
    barcode_block_metrics,
    resolve_geometry_barcode_placement,
)

POINTS_PER_INCH = 72.0
MM_PER_INCH = 25.4
DUPLO_UNITS_PER_MM = 10.0
DUPLO_UNITS_PER_INCH = 254.0
DUPLO_MIN_TASK = 1
DUPLO_MAX_TASK = 250
DUPLO_MAX_JOB_NAME = 30
DUPLO_MAX_SLITTERS = 8
DUPLO_MAX_INNER_LONGITUDINAL_SLITS = 6
DUPLO_MAX_TRANSVERSE_CUTS = 25
DUPLO_MAX_CREASES = 20
DUPLO_MAX_RECORD_JOB_NAME = 58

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
    slitter_slot_units: tuple[int, ...] = (0,) * DUPLO_MAX_SLITTERS
    trim_margin_lead_units: int = 0
    trim_margin_right_units: int = 0
    column_gutter_mask: int = 0
    row_gutter_mask: int = 0
    record_job_name: str = ""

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
    def duplo_job_name(self) -> str:
        name = self.record_job_name or self.job_name
        return name[:DUPLO_MAX_JOB_NAME]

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
            "trims": {
                "lead_units": self.trim_margin_lead_units,
                "right_units": self.trim_margin_right_units,
                "lead_in": round(
                    duplo_units_to_clean_points(self.trim_margin_lead_units) / 72.0,
                    4,
                ),
                "right_in": round(
                    duplo_units_to_clean_points(self.trim_margin_right_units) / 72.0,
                    4,
                ),
            },
            "gutter_masks": {
                "columns": self.column_gutter_mask,
                "rows": self.row_gutter_mask,
            },
            "slitters": [
                {
                    "channel": index,
                    "units": units,
                    "mm": round(duplo_units_to_mm(units), 1) if units else 0.0,
                    "in": round(duplo_units_to_clean_points(units) / POINTS_PER_INCH, 4)
                    if units
                    else 0.0,
                    "unused": units == 0,
                }
                for index, units in enumerate(self.slitter_slot_units, start=1)
            ],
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
            "record_job_name": self.record_job_name or self.job_name,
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


@dataclass(frozen=True)
class DuploDerivedLines:
    """Grid-derived Duplo line layout using confirmed PC Controller semantics.

    Longitudinal positions are measured from the **right** sheet edge and
    transverse positions from the **lead** (top) edge. Sheet-edge boundaries
    (margin + bleed == 0) are not real cuts and are omitted, matching the PC
    Controller export. Slitter channels follow the observed hardware channel
    ordering (outer right=1, outer left=2, inner channels 3..8).
    """

    longitudinal_positions_pt: tuple[float, ...]
    transverse_positions_pt: tuple[float, ...]
    slitter_slot_positions_pt: tuple[float | None, ...]
    slitter_slot_units: tuple[int, ...]
    trim_margin_lead_units: int
    trim_margin_right_units: int
    column_gutter_mask: int
    row_gutter_mask: int


def _inner_slitter_channels(
    *,
    columns: int,
    has_gaps: bool,
    outer_channels: set[int],
    inner_count: int,
) -> tuple[int, ...]:
    """Return the PC Controller slitter channels for inner cuts, R -> L.

    The confirmed channel assignment covers 1-4 columns:
    * 2 columns with gutter: [3, 5]
    * 3 columns with gutters: [3, 5, 6, 4]
    * 4 columns with gutters (inferred symmetric extension): [3, 5, 7, 8, 6, 4]
    * 2/3/4 columns with shared cuts: [5], [5, 6], [3, 5, 6]
    Other shapes fall back to the remaining channels in ascending order; they
    should be validated against PC Controller/hardware before reliance.
    """
    if has_gaps:
        table = {
            2: (3, 5),
            3: (3, 5, 6, 4),
            4: (3, 5, 7, 8, 6, 4),
        }
        if columns in table and len(table[columns]) == inner_count:
            return table[columns]
    else:
        table = {
            2: (5,),
            3: (5, 6),
            4: (3, 5, 6),
        }
        if columns in table and len(table[columns]) == inner_count:
            return table[columns]
    available = [
        channel
        for channel in range(1, DUPLO_MAX_SLITTERS + 1)
        if channel not in outer_channels
    ]
    return tuple(available[:inner_count])


def _derive_line_geometry(geometry: Any) -> DuploDerivedLines:
    """Derive Duplo longitudinal/transverse cut lines from grid geometry."""
    sheet_w = float(geometry.sheet_width)
    sheet_h = float(geometry.sheet_height)
    bleed = float(geometry.bleed)
    cut_w = float(geometry.cut_width or 0.0)
    cut_h = float(geometry.cut_height or 0.0)
    cell_w = cut_w + 2 * bleed
    cell_h = cut_h + 2 * bleed
    gutter_h = float(geometry.gutter_horizontal)
    gutter_v = float(geometry.gutter_vertical)
    margin_top = float(geometry.margin_top)
    margin_bottom = float(geometry.margin_bottom)
    margin_left = float(geometry.margin_left)
    margin_right = float(geometry.margin_right)
    columns = int(geometry.columns)
    rows = int(geometry.rows)
    # Treat sub-0.01 pt centring/rounding dust as zero so sheet-edge cuts are
    # never invented for a grid that exactly fills the sheet.
    eps = 0.01

    gap_x = 2 * bleed + gutter_h
    gap_y = 2 * bleed + gutter_v
    col_gutter_mask = (1 << (columns - 1)) - 1 if columns > 1 and gap_x > eps else 0
    row_gutter_mask = (1 << (rows - 1)) - 1 if rows > 1 and gap_y > eps else 0

    # ── Longitudinal lines (measured from the right edge) ─────────────────
    right_trim_pt = margin_right + bleed
    left_trim_need = margin_left + bleed
    right_trim_present = right_trim_pt > eps
    left_trim_present = left_trim_need > eps
    left_trim_pt = sheet_w - left_trim_need

    inner_long: list[tuple[float, str, int]] = []
    for boundary in range(columns - 1):
        trim_right_prev = margin_left + boundary * (cell_w + gutter_h) + bleed + cut_w
        pos_right = sheet_w - trim_right_prev
        if gap_x > eps:
            trim_left_next = margin_left + (boundary + 1) * (cell_w + gutter_h) + bleed
            inner_long.append((pos_right, "gap", boundary))
            inner_long.append((sheet_w - trim_left_next, "gap", boundary))
        else:
            inner_long.append((pos_right, "shared", boundary))
    inner_long.sort(key=lambda item: item[0])

    outer_channels: set[int] = set()
    slot_positions: dict[int, float] = {}
    if right_trim_present:
        slot_positions[1] = right_trim_pt
        outer_channels.add(1)
    if left_trim_present:
        slot_positions[2] = left_trim_pt
        outer_channels.add(2)
    channels = _inner_slitter_channels(
        columns=columns,
        has_gaps=gap_x > eps,
        outer_channels=outer_channels,
        inner_count=len(inner_long),
    )
    for (position_pt, _kind, _boundary), channel in zip(
        inner_long, channels, strict=False
    ):
        if channel not in slot_positions:
            slot_positions[channel] = position_pt

    longitudinal = [position for position, _kind, _boundary in inner_long]
    if right_trim_present:
        longitudinal.append(right_trim_pt)
    if left_trim_present:
        longitudinal.append(left_trim_pt)
    longitudinal_sorted = _dedupe_sorted(longitudinal)
    slot_positions_tuple: tuple[float | None, ...] = tuple(
        _round_position(slot_positions[channel]) if channel in slot_positions else None
        for channel in range(1, DUPLO_MAX_SLITTERS + 1)
    )
    slot_units = tuple(
        points_to_duplo_units(position) if position is not None else 0
        for position in slot_positions_tuple
    )

    # ── Transverse lines (measured from the lead/top edge) ────────────────
    transverse: list[float] = []
    if margin_top + bleed > eps:
        transverse.append(margin_top + bleed)
    if margin_bottom + bleed > eps:
        transverse.append(sheet_h - (margin_bottom + bleed))
    for row in range(rows - 1):
        row_top = margin_top + row * (cell_h + gutter_v) + bleed
        row_bottom = row_top + cut_h
        if gap_y > eps:
            transverse.append(row_bottom)
            next_row_top = margin_top + (row + 1) * (cell_h + gutter_v) + bleed
            transverse.append(next_row_top)
        else:
            transverse.append(row_bottom)
    transverse_sorted = _dedupe_sorted(transverse)

    return DuploDerivedLines(
        longitudinal_positions_pt=longitudinal_sorted,
        transverse_positions_pt=transverse_sorted,
        slitter_slot_positions_pt=slot_positions_tuple,
        slitter_slot_units=slot_units,
        trim_margin_lead_units=(
            points_to_duplo_units(margin_top + bleed) if margin_top + bleed > eps else 0
        ),
        trim_margin_right_units=(
            points_to_duplo_units(margin_right + bleed)
            if margin_right + bleed > eps
            else 0
        ),
        column_gutter_mask=col_gutter_mask,
        row_gutter_mask=row_gutter_mask,
    )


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
    return _derive_line_geometry(geometry).longitudinal_positions_pt


def _expected_transverse_positions(geometry: Any) -> tuple[float, ...]:
    return _derive_line_geometry(geometry).transverse_positions_pt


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

    line_geometry = _derive_line_geometry(geometry)
    derived_longitudinal = line_geometry.longitudinal_positions_pt
    derived_transverse = line_geometry.transverse_positions_pt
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

    task_number = profile_task_number(profile)
    barcode_value = profile_barcode_value(profile)
    job_name = str(getattr(profile, "name", "") or "").strip()
    record_job_name = job_name
    raw_settings = getattr(profile, "duplo_settings", None)
    settings_map = raw_settings if isinstance(raw_settings, Mapping) else {}
    if isinstance(raw_settings, Mapping):
        candidate = raw_settings.get("job_name")
        if isinstance(candidate, str) and candidate.strip():
            record_job_name = candidate.strip()

    slitter_slot_units = line_geometry.slitter_slot_units

    def _int_list(key: str, maximum: int) -> tuple[int, ...] | None:
        value = settings_map.get(key)
        if not isinstance(value, list | tuple) or len(value) > maximum:
            return None
        if any(
            isinstance(item, bool)
            or not isinstance(item, int)
            or not (0 <= item <= 0xFFFF)
            for item in value
        ):
            return None
        return tuple(int(item) for item in value)

    settings_slitters = _int_list("slitters", DUPLO_MAX_SLITTERS)
    if settings_slitters is not None and slit_override is None:
        slitter_slot_units = settings_slitters + (0,) * (
            DUPLO_MAX_SLITTERS - len(settings_slitters)
        )
        longitudinal = _dedupe_sorted(
            [
                duplo_units_to_clean_points(units)
                for units in slitter_slot_units
                if units
            ]
        )
        longitudinal_source = "duplo_settings"

    settings_cuts = _int_list("cuts", DUPLO_MAX_TRANSVERSE_CUTS)
    if settings_cuts is not None:
        transverse = _dedupe_sorted(
            [duplo_units_to_clean_points(units) for units in settings_cuts if units]
        )

    settings_creases = _int_list("creases", DUPLO_MAX_CREASES)
    if settings_creases is not None and crease_override is None:
        creases = _dedupe_sorted(
            [duplo_units_to_clean_points(units) for units in settings_creases if units]
        )
        crease_source = "duplo_settings"

    if slit_override is not None:
        # Custom slit overrides replace the channel-derived slots: use the
        # observed outer/inner channel table for the sorted override lines.
        outer_slots: set[int] = set()
        custom_slots: dict[int, int] = {}
        positions = list(longitudinal)
        if len(positions) >= 2:
            custom_slots[1] = points_to_duplo_units(positions[0])
            custom_slots[2] = points_to_duplo_units(positions[-1])
            outer_slots = {1, 2}
            inner_pt = positions[1:-1]
        else:
            inner_pt = positions
        channels = _inner_slitter_channels(
            columns=max(1, len(inner_pt)),
            has_gaps=True,
            outer_channels=outer_slots,
            inner_count=len(inner_pt),
        )
        for position_pt, channel in zip(inner_pt, channels, strict=False):
            if channel not in custom_slots:
                custom_slots[channel] = points_to_duplo_units(position_pt)
        slitter_slot_units = tuple(
            custom_slots.get(channel, 0) for channel in range(1, DUPLO_MAX_SLITTERS + 1)
        )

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
        slitter_slot_units=slitter_slot_units,
        trim_margin_lead_units=line_geometry.trim_margin_lead_units,
        trim_margin_right_units=line_geometry.trim_margin_right_units,
        column_gutter_mask=line_geometry.column_gutter_mask,
        row_gutter_mask=line_geometry.row_gutter_mask,
        record_job_name=record_job_name,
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
        long_count_ok = layout.derived_longitudinal_cuts_pt == expected_long and len(
            layout.derived_longitudinal_cuts_pt
        ) == len(expected_long)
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
        trans_ok = layout.derived_transverse_cuts_pt == expected_trans and len(
            layout.derived_transverse_cuts_pt
        ) == len(expected_trans)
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
        elif layout.crease_source in {"custom", "duplo_settings"}:
            checks.append(
                DuploCheck(
                    "Crease lines",
                    True,
                    f"{len(layout.crease_positions_pt)} crease line(s) from "
                    f"{'duplo_settings' if layout.crease_source == 'duplo_settings' else 'crease_lines'}.",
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
        slitter_count = len(layout.longitudinal_cut_positions_pt)
        capacity_ok = (
            slitter_count <= DUPLO_MAX_SLITTERS
            and len(layout.transverse_cut_positions_pt) <= DUPLO_MAX_TRANSVERSE_CUTS
            and len(layout.crease_positions_pt) <= DUPLO_MAX_CREASES
        )
        capacity_detail = (
            f"{slitter_count} longitudinal slitter line(s) (max "
            f"{DUPLO_MAX_SLITTERS}), "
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

        # Duplo job settings JSON (marks, modules, machine, opaque bytes).
        raw_settings = getattr(profile, "duplo_settings", None)
        if raw_settings:
            from .duplo import DuploFormatError, validate_duplo_settings

            try:
                validate_duplo_settings(raw_settings)
            except DuploFormatError as exc:
                settings_ok = False
                settings_detail = str(exc)
                errors.append(str(exc))
            else:
                settings_ok = True
                settings_detail = "Duplo job settings JSON is valid."
            checks.append(
                DuploCheck(
                    "Duplo job settings",
                    settings_ok,
                    settings_detail,
                    "error",
                )
            )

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
                f"number {task_number} (Code 39 3-digit + mod-43 check; set "
                "DC-646 BC reader to 3 Digits with check digit enabled)."
            )
        else:
            barcode_detail = (
                f"Stamped barcode {stamped_barcode_value!r} does not match task "
                f"number {task_number if task_ok else raw_code!r}."
            )
    else:
        barcode_detail = (
            f"Stamped barcode value {barcode_value!r} matches task "
            f"number {task_number} (Code 39 3-digit + mod-43 check; set "
            "DC-646 BC reader to 3 Digits with check digit enabled)."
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
    else:
        # Imposition draws the fixed Code 39 block (36.1 × 6 mm including
        # 3 mm quiet zones each side) and enforces the Duplo zone: bars must
        # be 3–20 mm from the lead/top edge and 25–60 mm from the right edge,
        # clear of cell trim/artwork. Stored barcode_x/y are optional
        # overrides; otherwise the canonical auto placement is used. If the
        # layout cannot fit a compliant block, flag it clearly (warning, never
        # silently stamp over artwork; .Jm646 export is unaffected).
        placement = resolve_geometry_barcode_placement(
            geometry,
            stored_x=barcode_x,
            stored_y=barcode_y,
        )
        if placement.available:
            metrics = barcode_block_metrics(
                float(placement.block_x),
                float(placement.block_y),
                geometry.sheet_width,
                geometry.sheet_height,
            )
            if placement.source == "stored":
                source_text = "stored override"
            else:
                source_text = "auto-placed"
            detail = (
                f"Barcode {source_text} at block ({placement.block_x / POINTS_PER_INCH:g} in, "
                f"{placement.block_y / POINTS_PER_INCH:g} in); bars "
                f"{metrics['lead_edge_top_mm']:.1f}–"
                f"{metrics['lead_edge_bottom_mm']:.1f} mm from lead, "
                f"{metrics['right_edge_right_mm']:.1f}–"
                f"{metrics['right_edge_left_mm']:.1f} mm from right "
                "(Duplo zone 3–20 / 25–60 mm; block 36.1 × 6 mm incl. 3 mm "
                "quiet zones)."
            )
            if placement.warnings:
                detail += " " + " ".join(placement.warnings)
                for warning in placement.warnings:
                    if warning not in warnings:
                        warnings.append(warning)
            checks.append(
                DuploCheck(
                    "Barcode placement",
                    True,
                    detail,
                    "warning" if placement.warnings else "info",
                )
            )
        else:
            detail = (
                "Barcode placement refused: "
                + " ".join(placement.reasons)
                + " Imposition will not stamp a non-compliant barcode."
            )
            checks.append(DuploCheck("Barcode placement", False, detail, "warning"))
            warnings.append(detail)

    return DuploValidation(
        errors=tuple(errors),
        warnings=tuple(warnings),
        checks=tuple(checks),
        layout=layout,
    )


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
