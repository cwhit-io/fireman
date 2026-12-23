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
