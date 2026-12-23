"""Ember Code 39 barcode encoder and PDF/SVG geometry helpers.

The Duplo DC-646 reads a Code 39 symbol carrying the 3-digit job/task number
(1–250) plus a modulo-43 check character, wrapped in ``*`` start/stop
characters. The physical dimensions are fixed by the Ember barcode spec:

* bar height: 6 mm
* narrow bar/space (X): 0.35 mm
* wide bar/space: 0.875 mm (2.5 × X)
* inter-character gap: one narrow space (0.35 mm)
* quiet zone: 3 mm on each side of the symbol (block is 36.1 × 6 mm)

All public coordinates produced here are PDF points (1 mm = 72 / 25.4 pt).
Imposition draws the bars as vector rectangles and the admin preview uses the
same encoder/geometry so the preview matches the printed sheet.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import NamedTuple

MM_PER_INCH = 25.4
PT_PER_INCH = 72.0
MM_TO_PT = PT_PER_INCH / MM_PER_INCH

JOB_NUMBER_MIN = 1
JOB_NUMBER_MAX = 250
JOB_NUMBER_DIGITS = 3

# Physical specification in millimetres.
BAR_HEIGHT_MM = 6.0
NARROW_MM = 0.35
WIDE_MM = 0.875
INTER_CHARACTER_GAP_MM = 0.35
QUIET_ZONE_MM = 3.0

# 6 characters (start + 3 digits + check + stop), 9 elements per character
# (3 wide + 6 narrow), plus 5 narrow inter-character gaps. 30.1 mm.
SYMBOL_WIDTH_MM = 6 * (3 * WIDE_MM + 6 * NARROW_MM) + 5 * INTER_CHARACTER_GAP_MM
BARCODE_BLOCK_WIDTH_MM = SYMBOL_WIDTH_MM + 2 * QUIET_ZONE_MM
BARCODE_BLOCK_HEIGHT_MM = BAR_HEIGHT_MM

# The same measurements in PDF points.
BAR_HEIGHT_PT = BAR_HEIGHT_MM * MM_TO_PT
NARROW_PT = NARROW_MM * MM_TO_PT
WIDE_PT = WIDE_MM * MM_TO_PT
INTER_CHARACTER_GAP_PT = INTER_CHARACTER_GAP_MM * MM_TO_PT
QUIET_ZONE_PT = QUIET_ZONE_MM * MM_TO_PT
SYMBOL_WIDTH_PT = SYMBOL_WIDTH_MM * MM_TO_PT
BARCODE_BLOCK_WIDTH_PT = BARCODE_BLOCK_WIDTH_MM * MM_TO_PT
BARCODE_BLOCK_HEIGHT_PT = BARCODE_BLOCK_HEIGHT_MM * MM_TO_PT

# Backwards-friendly aliases for the full block dimensions.
BARCODE_WIDTH_PT = BARCODE_BLOCK_WIDTH_PT
BARCODE_HEIGHT_PT = BARCODE_BLOCK_HEIGHT_PT

# Duplo DC-646 manual barcode placement constraints (lead/top = y=max,
# right = x=max). The printed Code 39 bars must lie within 3–20 mm of the
# lead edge and 25–60 mm of the right edge. The 3 mm quiet zones may extend
# outside that printed-symbol zone but must remain inside the sheet and clear
# of artwork/cell trim.
DUPLO_LEAD_ZONE_MIN_MM = 3.0
DUPLO_LEAD_ZONE_MAX_MM = 20.0
DUPLO_RIGHT_ZONE_MIN_MM = 25.0
DUPLO_RIGHT_ZONE_MAX_MM = 60.0
DUPLO_MIN_BAR_HEIGHT_MM = 4.0
DUPLO_MIN_THIN_WIDTH_MM = 0.254

# Friendly aliases for the zone bounds.
DUPLO_BARCODE_ZONE_LEAD_MIN_MM = DUPLO_LEAD_ZONE_MIN_MM
DUPLO_BARCODE_ZONE_LEAD_MAX_MM = DUPLO_LEAD_ZONE_MAX_MM
DUPLO_BARCODE_ZONE_RIGHT_MIN_MM = DUPLO_RIGHT_ZONE_MIN_MM
DUPLO_BARCODE_ZONE_RIGHT_MAX_MM = DUPLO_RIGHT_ZONE_MAX_MM

# Canonical auto placement: bars' right edge 25 mm from the right edge, bars'
# top edge 5 mm from the lead edge. The full block's lower-left includes the
# 3 mm quiet zones, so it is 58.1 mm from the right edge and 11 mm from the
# lead edge (i.e. y = sheet_height - 11 mm).
DEFAULT_BARCODE_RIGHT_EDGE_MM = 25.0
DEFAULT_BARCODE_LEAD_EDGE_MM = 5.0
MIN_CLEAR_LEAD_WASTE_MM = DUPLO_LEAD_ZONE_MIN_MM + BAR_HEIGHT_MM

DUPLO_LEAD_ZONE_MIN_PT = DUPLO_LEAD_ZONE_MIN_MM * MM_TO_PT
DUPLO_LEAD_ZONE_MAX_PT = DUPLO_LEAD_ZONE_MAX_MM * MM_TO_PT
DUPLO_RIGHT_ZONE_MIN_PT = DUPLO_RIGHT_ZONE_MIN_MM * MM_TO_PT
DUPLO_RIGHT_ZONE_MAX_PT = DUPLO_RIGHT_ZONE_MAX_MM * MM_TO_PT
MIN_CLEAR_LEAD_WASTE_PT = MIN_CLEAR_LEAD_WASTE_MM * MM_TO_PT

_PLACEMENT_EPS_PT = 0.01
_ZONE_EPS_MM = 0.01

START_STOP_CHARACTER = "*"

# Code 39's modulo-43 value order. Digits 0-9, A-Z, then - . space $ / + %.
CODE39_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ-. $/+%"
CODE39_VALUES = {char: value for value, char in enumerate(CODE39_CHARS)}

# Complete Code 39 table: each pattern is 9 elements alternating bar/space,
# starting and ending with a bar. "1" = wide, "0" = narrow; every character
# has exactly three wide elements.
CODE39_PATTERNS: dict[str, str] = {
    "0": "000110100",
    "1": "100100001",
    "2": "001100001",
    "3": "101100000",
    "4": "000110001",
    "5": "100110000",
    "6": "001110000",
    "7": "000100101",
    "8": "100100100",
    "9": "001100100",
    "A": "100001001",
    "B": "001001001",
    "C": "101001000",
    "D": "000011001",
    "E": "100011000",
    "F": "001011000",
    "G": "000001101",
    "H": "100001100",
    "I": "001001100",
    "J": "000011100",
    "K": "100000011",
    "L": "001000011",
    "M": "101000010",
    "N": "000010011",
    "O": "100010010",
    "P": "001010010",
    "Q": "000000111",
    "R": "100000110",
    "S": "001000110",
    "T": "000010110",
    "U": "110000001",
    "V": "011000001",
    "W": "111000000",
    "X": "010010001",
    "Y": "110010000",
    "Z": "011010000",
    "-": "010000101",
    ".": "110000100",
    " ": "011000100",
    "$": "010101000",
    "/": "010100010",
    "+": "010001010",
    "%": "000101010",
    "*": "010010100",
}

# Convenient alias used by some callers/readers.
CODE39_TABLE = CODE39_PATTERNS


class BarRect(NamedTuple):
    """A filled barcode bar in PDF points."""

    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True)
class BarcodePlacement:
    """Resolved placement of the full barcode block (points, bottom-left)."""

    block_x: float | None
    block_y: float | None
    source: str  # "stored", "auto", or "unavailable"
    requested_x: float | None = None
    requested_y: float | None = None
    reasons: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    lead_clearance_mm: float | None = None

    @property
    def available(self) -> bool:
        return self.block_x is not None and self.block_y is not None

    @property
    def usable(self) -> bool:
        """Alias for :attr:`available` used by callers/readers."""
        return self.available

    def to_dict(self) -> dict:
        return {
            "block_x": self.block_x,
            "block_y": self.block_y,
            "source": self.source,
            "requested_x": self.requested_x,
            "requested_y": self.requested_y,
            "reasons": list(self.reasons),
            "warnings": list(self.warnings),
            "lead_clearance_mm": self.lead_clearance_mm,
        }


def parse_job_number(value) -> int | None:
    """Return the numeric job/task number (1–250) for *value*, or ``None``."""
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if not text or not text.isascii() or not text.isdigit():
        return None
    number = int(text)
    if not (JOB_NUMBER_MIN <= number <= JOB_NUMBER_MAX):
        return None
    return number


def normalize_job_number(value) -> str | None:
    """Return the zero-padded 3-digit job number, or ``None`` when invalid."""
    number = parse_job_number(value)
    if number is None:
        return None
    return f"{number:0{JOB_NUMBER_DIGITS}d}"


def code39_check_character(data: str) -> str:
    """Return the modulo-43 Code 39 check character for *data*."""
    total = 0
    for char in str(data):
        if char not in CODE39_VALUES:
            raise ValueError(f"Character {char!r} is not valid Code 39 data.")
        total += CODE39_VALUES[char]
    return CODE39_CHARS[total % 43]


def encode_code39(
    data: str,
    *,
    add_check_digit: bool = True,
    include_start_stop: bool = True,
) -> str:
    """Encode *data* (without ``*``) as Code 39, with check by default."""
    text = str(data)
    for char in text:
        if char not in CODE39_PATTERNS or char == START_STOP_CHARACTER:
            raise ValueError(f"Character {char!r} is not valid Code 39 data.")
    check = code39_check_character(text) if add_check_digit else ""
    body = f"{text}{check}"
    if include_start_stop:
        return f"{START_STOP_CHARACTER}{body}{START_STOP_CHARACTER}"
    return body


def encode_job_number(value) -> str | None:
    """Return the full Code 39 symbol (``*NNNc*``) for job number *value*.

    Returns ``None`` for blank, non-numeric, or out-of-range (not 1–250)
    values so callers can skip stamping, matching ``profile_barcode_value``.
    """
    digits = normalize_job_number(value)
    if digits is None:
        return None
    return encode_code39(digits)


def symbol_elements(encoded: str) -> list[tuple[bool, float]]:
    """Return ``(is_bar, width_pt)`` elements for a full encoded symbol.

    Includes the narrow inter-character gap between adjacent characters.
    """
    elements: list[tuple[bool, float]] = []
    chars = list(str(encoded))
    for index, char in enumerate(chars):
        pattern = CODE39_PATTERNS.get(char)
        if pattern is None:
            raise ValueError(f"Character {char!r} is not valid Code 39.")
        for position, wide in enumerate(pattern):
            is_bar = position % 2 == 0
            width = WIDE_PT if wide == "1" else NARROW_PT
            elements.append((is_bar, width))
        if index < len(chars) - 1:
            elements.append((False, INTER_CHARACTER_GAP_PT))
    return elements


def bar_rects_for_encoded(
    encoded: str,
    block_x: float,
    block_y: float,
) -> list[BarRect]:
    """Return the bar rectangles for *encoded* with block origin in points."""
    x = float(block_x) + QUIET_ZONE_PT
    y = float(block_y)
    rects: list[BarRect] = []
    for is_bar, width in symbol_elements(encoded):
        if is_bar:
            rects.append(BarRect(x, y, width, BAR_HEIGHT_PT))
        x += width
    return rects


def barcode_block_rect(block_x: float, block_y: float) -> BarRect:
    """Return the full block (symbol + quiet zones) rectangle in points."""
    return BarRect(
        float(block_x),
        float(block_y),
        BARCODE_BLOCK_WIDTH_PT,
        BARCODE_BLOCK_HEIGHT_PT,
    )


def barcode_bar_rects(value, block_x: float, block_y: float) -> list[BarRect]:
    """Return the bar rectangles for job number *value*, or ``[]`` if invalid."""
    encoded = encode_job_number(value)
    if encoded is None:
        return []
    return bar_rects_for_encoded(encoded, block_x, block_y)


def barcode_pdf_stream(value, block_x: float, block_y: float) -> bytes:
    """Return PDF content-stream ops drawing the barcode block, or ``b""``.

    The block's lower-left corner is ``(block_x, block_y)`` in PDF points;
    bars start 3 mm to the right (the left quiet zone) and rise 6 mm from
    ``block_y``. Invalid job numbers produce no content so nothing is stamped.
    """
    encoded = encode_job_number(value)
    if encoded is None:
        return b""
    rects = bar_rects_for_encoded(encoded, block_x, block_y)
    commands = [
        b"q",
        b"0 g",
        f"% Code 39 {encoded}".encode("ascii"),
    ]
    for rect in rects:
        commands.append(
            f"{rect.x:.4f} {rect.y:.4f} {rect.width:.4f} {rect.height:.4f} re f".encode(
                "ascii"
            )
        )
    commands.append(b"Q")
    return b"\n".join(commands)


# ── Duplo DC-646 placement rules ───────────────────────────────────────────


def barcode_block_position_for_edges(
    sheet_width: float,
    sheet_height: float,
    *,
    right_edge_mm: float = DEFAULT_BARCODE_RIGHT_EDGE_MM,
    lead_edge_mm: float = DEFAULT_BARCODE_LEAD_EDGE_MM,
) -> tuple[float, float]:
    """Return block lower-left ``(x, y)`` pt for the given bar edge offsets.

    ``right_edge_mm`` is the distance from the sheet right edge to the bars'
    right edge; ``lead_edge_mm`` is the distance from the lead/top edge to the
    bars' top edge. The returned lower-left includes the 3 mm quiet zones.
    """
    block_x = (
        float(sheet_width)
        - (float(right_edge_mm) + SYMBOL_WIDTH_MM + QUIET_ZONE_MM) * MM_TO_PT
    )
    block_y = float(sheet_height) - (float(lead_edge_mm) + BAR_HEIGHT_MM) * MM_TO_PT
    return block_x, block_y


def default_barcode_block_position(
    sheet_width: float,
    sheet_height: float,
) -> tuple[float, float]:
    """Return the canonical auto-placement block lower-left in points.

    Bars' right edge is 25 mm from the sheet right edge and bars' top edge is
    5 mm from the lead/top edge (inside the Duplo 3–20 mm lead zone). The
    quiet zones extend 3 mm beyond the bars on each side.
    """
    return barcode_block_position_for_edges(
        sheet_width,
        sheet_height,
        right_edge_mm=DEFAULT_BARCODE_RIGHT_EDGE_MM,
        lead_edge_mm=DEFAULT_BARCODE_LEAD_EDGE_MM,
    )


def barcode_block_metrics(
    block_x: float,
    block_y: float,
    sheet_width: float,
    sheet_height: float,
) -> dict:
    """Return placement metrics for a full block lower-left in points."""
    bx = float(block_x)
    by = float(block_y)
    sheet_w = float(sheet_width)
    sheet_h = float(sheet_height)
    bars_left = bx + QUIET_ZONE_PT
    bars_right = bars_left + SYMBOL_WIDTH_PT
    bars_bottom = by
    bars_top = by + BAR_HEIGHT_PT
    block_right = bx + BARCODE_BLOCK_WIDTH_PT
    block_top = by + BARCODE_BLOCK_HEIGHT_PT

    lead_top_mm = (sheet_h - bars_top) * 25.4 / PT_PER_INCH
    lead_bottom_mm = (sheet_h - bars_bottom) * 25.4 / PT_PER_INCH
    right_right_mm = (sheet_w - bars_right) * 25.4 / PT_PER_INCH
    right_left_mm = (sheet_w - bars_left) * 25.4 / PT_PER_INCH

    block_in_sheet = (
        bx >= -_PLACEMENT_EPS_PT
        and by >= -_PLACEMENT_EPS_PT
        and block_right <= sheet_w + _PLACEMENT_EPS_PT
        and block_top <= sheet_h + _PLACEMENT_EPS_PT
    )
    lead_ok = (
        lead_top_mm >= DUPLO_LEAD_ZONE_MIN_MM - _ZONE_EPS_MM
        and lead_bottom_mm <= DUPLO_LEAD_ZONE_MAX_MM + _ZONE_EPS_MM
    )
    right_ok = (
        right_right_mm >= DUPLO_RIGHT_ZONE_MIN_MM - _ZONE_EPS_MM
        and right_left_mm <= DUPLO_RIGHT_ZONE_MAX_MM + _ZONE_EPS_MM
    )
    return {
        "block_x": bx,
        "block_y": by,
        "block_right": block_right,
        "block_top": block_top,
        "block_width": BARCODE_BLOCK_WIDTH_PT,
        "block_height": BARCODE_BLOCK_HEIGHT_PT,
        "bars_left": bars_left,
        "bars_right": bars_right,
        "bars_bottom": bars_bottom,
        "bars_top": bars_top,
        "lead_edge_top_mm": lead_top_mm,
        "lead_edge_bottom_mm": lead_bottom_mm,
        "right_edge_right_mm": right_right_mm,
        "right_edge_left_mm": right_left_mm,
        "block_in_sheet": block_in_sheet,
        "lead_edge_in_zone": lead_ok,
        "right_edge_in_zone": right_ok,
        "in_duplo_zone": block_in_sheet and lead_ok and right_ok,
    }


def rects_overlap(
    first: Sequence[float],
    second: Sequence[float],
    *,
    eps: float = 1e-6,
) -> bool:
    """True when two ``(x, y, width, height)`` rects overlap with positive area."""
    ax, ay, aw, ah = (float(v) for v in first)
    bx, by, bw, bh = (float(v) for v in second)
    return (
        ax < bx + bw - eps
        and ax + aw > bx + eps
        and ay < by + bh - eps
        and ay + ah > by + eps
    )


def artwork_rects_from_cells(
    cells: Iterable,
    bleed: float = 0.0,
) -> list[tuple[float, float, float, float]]:
    """Return bleed-inclusive artwork rectangles for geometry cells.

    Each cell must expose ``trim_left``, ``trim_bottom``, ``trim_width`` and
    ``trim_height`` (e.g. :class:`apps.impose.jobspec.CellRect`).
    """
    bleed_pt = float(bleed or 0.0)
    rects: list[tuple[float, float, float, float]] = []
    for cell in cells:
        rects.append(
            (
                float(cell.trim_left) - bleed_pt,
                float(cell.trim_bottom) - bleed_pt,
                float(cell.trim_width) + 2 * bleed_pt,
                float(cell.trim_height) + 2 * bleed_pt,
            )
        )
    return rects


def artwork_rects_for_geometry(geometry) -> list[tuple[float, float, float, float]]:
    """Return bleed-inclusive artwork rects for a JobSpec geometry object."""
    return artwork_rects_from_cells(
        getattr(geometry, "cells", ()) or (),
        getattr(geometry, "bleed", 0.0) or 0.0,
    )


def barcode_block_overlaps_artwork(
    block_x: float,
    block_y: float,
    artwork_rects: Iterable[Sequence[float]] = (),
) -> bool:
    """True when the full block incl. quiet zones overlaps any artwork rect."""
    block = (float(block_x), float(block_y), BARCODE_BLOCK_WIDTH_PT, BAR_HEIGHT_PT)
    return any(rects_overlap(block, rect) for rect in artwork_rects)


def lead_clearance_waste_mm(
    artwork_rects: Iterable[Sequence[float]],
    sheet_height: float,
) -> float:
    """Return the clear distance from the lead/top edge to topmost artwork."""
    top = None
    for rect in artwork_rects:
        _x, y, _w, h = (float(v) for v in rect)
        rect_top = y + h
        if top is None or rect_top > top:
            top = rect_top
    if top is None:
        top = 0.0
    return max(0.0, (float(sheet_height) - top) * 25.4 / PT_PER_INCH)


def barcode_placement_issues(
    block_x: float,
    block_y: float,
    sheet_width: float,
    sheet_height: float,
    artwork_rects: Iterable[Sequence[float]] = (),
) -> list[str]:
    """Return human-readable Duplo placement/clearance issues for a block."""
    rects = list(artwork_rects)
    metrics = barcode_block_metrics(block_x, block_y, sheet_width, sheet_height)
    issues: list[str] = []
    if not metrics["block_in_sheet"]:
        issues.append(
            "Barcode block extends off-sheet (full block including 3 mm quiet "
            "zones does not fit on the sheet)."
        )
    if not metrics["lead_edge_in_zone"]:
        issues.append(
            "Barcode bars are outside the Duplo zone: "
            f"{metrics['lead_edge_top_mm']:.1f}–"
            f"{metrics['lead_edge_bottom_mm']:.1f} mm from the lead edge "
            "(must be within 3–20 mm)."
        )
    if not metrics["right_edge_in_zone"]:
        issues.append(
            "Barcode bars are outside the Duplo zone: "
            f"{metrics['right_edge_right_mm']:.1f}–"
            f"{metrics['right_edge_left_mm']:.1f} mm from the right edge "
            "(must be within 25–60 mm)."
        )
    if barcode_block_overlaps_artwork(block_x, block_y, rects):
        issues.append(
            "Barcode block (including 3 mm quiet zones) overlaps cell trim/artwork."
        )
    return issues


def auto_barcode_block_position(
    sheet_width: float,
    sheet_height: float,
    artwork_rects: Iterable[Sequence[float]] = (),
) -> tuple[float, float] | None:
    """Find a compliant auto-placement block lower-left (or ``None``).

    Prefers the canonical Duplo placement (bars right edge 25 mm from the
    right, top edge 5 mm from the lead). If that overlaps artwork it tries
    other compliant positions inside the Duplo zone (minimum 3 mm lead offset,
    and up to the 60 mm left boundary) before giving up.
    """
    rects = list(artwork_rects)
    max_right = DUPLO_RIGHT_ZONE_MAX_MM - SYMBOL_WIDTH_MM
    candidates = (
        (DEFAULT_BARCODE_RIGHT_EDGE_MM, DEFAULT_BARCODE_LEAD_EDGE_MM),
        (DEFAULT_BARCODE_RIGHT_EDGE_MM, DUPLO_LEAD_ZONE_MIN_MM),
        (max_right, DEFAULT_BARCODE_LEAD_EDGE_MM),
        (max_right, DUPLO_LEAD_ZONE_MIN_MM),
    )
    seen: list[tuple[float, float]] = []
    for right_mm, lead_mm in candidates:
        if any(
            abs(right_mm - prev_r) < 1e-6 and abs(lead_mm - prev_l) < 1e-6
            for prev_r, prev_l in seen
        ):
            continue
        seen.append((right_mm, lead_mm))
        bx, by = barcode_block_position_for_edges(
            sheet_width,
            sheet_height,
            right_edge_mm=right_mm,
            lead_edge_mm=lead_mm,
        )
        if not barcode_placement_issues(bx, by, sheet_width, sheet_height, rects):
            return bx, by
    return None


def resolve_barcode_placement(
    sheet_width: float,
    sheet_height: float,
    artwork_rects: Iterable[Sequence[float]] = (),
    stored_x: float | None = None,
    stored_y: float | None = None,
) -> BarcodePlacement:
    """Resolve the Duplo-compliant barcode block placement.

    Priority:

    1. Stored ``stored_x``/``stored_y`` (full block lower-left including quiet
       zones) when both are set and the bars are inside the Duplo zone with
       the whole block on-sheet and clear of artwork/cell trim.
    2. Otherwise auto-placement: canonical bars right edge 25 mm from the
       right and top edge 5 mm from the lead, with compliant fallbacks inside
       the zone if needed.
    3. Otherwise ``unavailable`` with concrete reasons; callers must refuse to
       stamp rather than print a non-compliant/overlapping barcode.
    """
    sheet_w = float(sheet_width)
    sheet_h = float(sheet_height)
    rects = list(artwork_rects)
    clearance_mm = lead_clearance_waste_mm(rects, sheet_h)
    requested_x = float(stored_x) if stored_x is not None else None
    requested_y = float(stored_y) if stored_y is not None else None

    stored_provided = requested_x is not None or requested_y is not None
    stored_issues: list[str] = []
    if requested_x is not None and requested_y is not None:
        stored_issues = barcode_placement_issues(
            requested_x,
            requested_y,
            sheet_w,
            sheet_h,
            rects,
        )
        if not stored_issues:
            return BarcodePlacement(
                requested_x,
                requested_y,
                "stored",
                requested_x=requested_x,
                requested_y=requested_y,
                lead_clearance_mm=clearance_mm,
            )
    elif stored_provided:
        stored_issues = [
            "Only one of barcode_x/barcode_y is set; partial stored override "
            "is not usable."
        ]

    auto_position = auto_barcode_block_position(sheet_w, sheet_h, rects)
    if auto_position is not None:
        warnings: list[str] = []
        if stored_provided:
            warnings.append(
                "Stored barcode position is not usable ("
                + " ".join(stored_issues)
                + "); using auto placement inside the Duplo zone."
            )
        return BarcodePlacement(
            auto_position[0],
            auto_position[1],
            "auto",
            requested_x=requested_x,
            requested_y=requested_y,
            warnings=tuple(warnings),
            lead_clearance_mm=clearance_mm,
        )

    reasons: list[str] = []
    if stored_provided:
        reasons.append("Stored barcode position rejected: " + " ".join(stored_issues))
    if clearance_mm < MIN_CLEAR_LEAD_WASTE_MM - _ZONE_EPS_MM:
        reasons.append(
            "Barcode placement refused: insufficient clear lead waste for the "
            f"Duplo zone ({clearance_mm:.1f} mm clear from the lead edge; "
            f"need at least {MIN_CLEAR_LEAD_WASTE_MM:.1f} mm = 3 mm lead zone "
            f"+ {BAR_HEIGHT_MM:g} mm bar height; Duplo measures from the lead "
            "edge, not the trailing margin)."
        )
    else:
        canonical = default_barcode_block_position(sheet_w, sheet_h)
        auto_issues = barcode_placement_issues(
            canonical[0], canonical[1], sheet_w, sheet_h, rects
        )
        if auto_issues:
            reasons.extend(auto_issues)
        else:
            reasons.append(
                "Barcode placement refused: no clear Duplo-zone position is "
                "available on the sheet."
            )
    return BarcodePlacement(
        None,
        None,
        "unavailable",
        requested_x=requested_x,
        requested_y=requested_y,
        reasons=tuple(reasons),
        lead_clearance_mm=clearance_mm,
    )


def resolve_geometry_barcode_placement(
    geometry,
    stored_x: float | None = None,
    stored_y: float | None = None,
) -> BarcodePlacement:
    """Resolve placement for a JobSpec geometry object."""
    return resolve_barcode_placement(
        geometry.sheet_width,
        geometry.sheet_height,
        artwork_rects=artwork_rects_for_geometry(geometry),
        stored_x=stored_x,
        stored_y=stored_y,
    )
