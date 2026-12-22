"""Duplo DC-646 PC Controller ``.Jm646`` single-job codec.

This module reads and writes the 696-byte PC Controller single-job save file
format decoded from the shop's 13×19 ThankYou sample. It is intentionally
isolated from hardware: nothing here talks to the DC-646, CUPS, or PC
Controller.

IMPORTANT — hardware validation still required
----------------------------------------------
The single sample file was reverse-engineered by byte/field arithmetic, not
from a public Duplo specification. The geometry fields (sheet dimensions, trim
margins, longitudinal/transverse cuts, creases, finished card size and job
name) are high/medium confidence because they agree exactly with the sample's
decoded layout and the Duplo manual's definitions. The chunk tags, task-number
candidate offset, gutter/count words, duplicated sheet-length words,
``0x080``/``0x082``, and the optional-module chunks are **unverified**.

Generated files must be opened in PC Controller and test-downloaded to a real
DC-646 before they are trusted on the press/cutter. Never auto-send a
generated file to hardware.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from .duplo_geometry import (
    DUPLO_MAX_CREASES,
    DUPLO_MAX_INNER_LONGITUDINAL_SLITS,
    DUPLO_MAX_JOB_NAME,
    DUPLO_MAX_TRANSVERSE_CUTS,
    DUPLO_MIN_TASK,
    DuploGeometryError,
    derive_duplo_layout,
    duplo_units_to_clean_points,
    duplo_units_to_inches,
    duplo_units_to_mm,
    format_task_code,
    profile_task_number,
    validate_duplo_profile,
)

DUPLO_MARKER = 0x006C
DUPLO_EXPECTED_SIZE = 696
DUPLO_NAME_BUFFER = 58
DUPLO_CHUNK_HEADER_SIZE = 4


class DuploFormatError(ValueError):
    """The uploaded bytes are not a supported .Jm646 single-job file."""


@dataclass(frozen=True)
class ChunkSpec:
    name: str
    offset: int
    size: int
    tag: int
    description: str


# File order observed in the sample (chunk tags 0, 1, 3, 2, 4).
CHUNK_SPECS: tuple[ChunkSpec, ...] = (
    ChunkSpec(
        "geometry",
        0x000,
        190,
        0x0000,
        "Derived cutter geometry: sheet, trims, slit/cut/crease positions, name",
    ),
    ChunkSpec(
        "wizard_inputs",
        0x0BE,
        64,
        0x0101,
        "PC Controller wizard inputs: trims, finished size, cards per sheet",
    ),
    ChunkSpec(
        "job",
        0x0FE,
        190,
        0x0003,
        "Job/task settings; candidate task-number word plus zero payload",
    ),
    ChunkSpec(
        "module_2",
        0x1BC,
        126,
        0x0002,
        "Unverified optional-module channel (all zero in sample)",
    ),
    ChunkSpec(
        "module_4",
        0x23A,
        126,
        0x0004,
        "Unverified optional-module channel (all zero in sample)",
    ),
)


@dataclass(frozen=True)
class DuploFieldSpec:
    offset: int
    size: int
    name: str
    confidence: str  # high | medium | low | unverified
    description: str


# Field map used by tests/admin/documentation. Confidence reflects the
# investigation report; anything other than "high" still needs a real
# PC Controller/DC-646 round-trip before production reliance.
DUPLO_FIELD_MAP: tuple[DuploFieldSpec, ...] = (
    DuploFieldSpec(
        0x000, 4, "chunk_geometry_header", "high", "0x006c marker + tag 0x0000"
    ),
    DuploFieldSpec(
        0x004, 2, "sheet_length", "high", "Sheet length/feed dimension, 0.1 mm"
    ),
    DuploFieldSpec(
        0x006, 2, "sheet_width", "high", "Sheet width/cross-feed dimension, 0.1 mm"
    ),
    DuploFieldSpec(
        0x008, 2, "unknown_008", "unverified", "Zero in sample; purpose unknown"
    ),
    DuploFieldSpec(
        0x00A, 2, "right_trim", "high", "Longitudinal outer right trim from right edge"
    ),
    DuploFieldSpec(
        0x00C,
        2,
        "left_trim_position",
        "high",
        "Longitudinal outer left trim measured from right edge",
    ),
    DuploFieldSpec(
        0x00E,
        16,
        "inner_longitudinal_slits",
        "medium",
        "4 position+secondary word records; sample slot layout inferred",
    ),
    DuploFieldSpec(
        0x01E,
        50,
        "transverse_cuts",
        "high",
        "Up to 25 positions from lead edge, 0.1 mm",
    ),
    DuploFieldSpec(
        0x050, 48, "creases", "high", "Up to 24 crease positions from lead edge, 0.1 mm"
    ),
    DuploFieldSpec(
        0x080,
        2,
        "unknown_080",
        "unverified",
        "Sample 4738 (= trailing cut + 8 units); purpose unresolved",
    ),
    DuploFieldSpec(
        0x082, 2, "unknown_082", "unverified", "Sample 1; flag/count unresolved"
    ),
    DuploFieldSpec(
        0x084, 58, "job_name", "high", "ASCII job name, NUL padded; manual max 30 chars"
    ),
    DuploFieldSpec(
        0x0BE, 4, "chunk_wizard_header", "high", "0x006c marker + tag 0x0101"
    ),
    DuploFieldSpec(0x0C2, 2, "trim_margin_lead", "medium", "Lead trim margin, 0.1 mm"),
    DuploFieldSpec(
        0x0C4, 2, "trim_margin_right", "medium", "Right trim margin, 0.1 mm"
    ),
    DuploFieldSpec(
        0x0C6, 2, "finished_card_width", "high", "Finished cell width, 0.1 mm"
    ),
    DuploFieldSpec(
        0x0C8, 2, "finished_card_length", "high", "Finished cell length, 0.1 mm"
    ),
    DuploFieldSpec(
        0x0CA,
        2,
        "cards_per_sheet",
        "medium",
        "Two uint8 grid counts (order of axes unverified)",
    ),
    DuploFieldSpec(
        0x0CC,
        2,
        "longitudinal_gutter_count",
        "low",
        "Sample 1 for 2 columns; inferred gutter count",
    ),
    DuploFieldSpec(0x0CE, 2, "unknown_0x0CE", "unverified", "Zero in sample"),
    DuploFieldSpec(
        0x0D0,
        2,
        "transverse_gutter_count",
        "low",
        "Sample 1 for 2 rows; inferred gutter count",
    ),
    DuploFieldSpec(0x0D2, 20, "unknown_0x0D2_padding", "unverified", "Zero in sample"),
    DuploFieldSpec(
        0x0E6,
        2,
        "duplicate_sheet_length_1",
        "unverified",
        "Equals sheet length in sample; purpose unresolved",
    ),
    DuploFieldSpec(
        0x0E8,
        2,
        "duplicate_sheet_length_2",
        "unverified",
        "Equals sheet length in sample; purpose unresolved",
    ),
    DuploFieldSpec(0x0EA, 20, "unknown_0x0EA_padding", "unverified", "Zero in sample"),
    DuploFieldSpec(0x0FE, 4, "chunk_job_header", "high", "0x006c marker + tag 0x0003"),
    DuploFieldSpec(
        0x102,
        2,
        "task_number_candidate",
        "low",
        "Candidate task/job number (1 in sample); unverified on hardware",
    ),
    DuploFieldSpec(
        0x104,
        184,
        "job_chunk_payload",
        "unverified",
        "Zero in sample; optional/task data unknown",
    ),
    DuploFieldSpec(
        0x1BC, 4, "chunk_module_2_header", "high", "0x006c marker + tag 0x0002"
    ),
    DuploFieldSpec(
        0x1C0,
        122,
        "module_2_payload",
        "unverified",
        "All zero in sample; optional module/perforation channels unknown",
    ),
    DuploFieldSpec(
        0x23A, 4, "chunk_module_4_header", "high", "0x006c marker + tag 0x0004"
    ),
    DuploFieldSpec(
        0x23E,
        122,
        "module_4_payload",
        "unverified",
        "All zero in sample; optional module/perforation channels unknown",
    ),
)


@dataclass(frozen=True)
class UnknownField:
    offset: int
    length: int
    name: str
    value: Any
    note: str
    nonzero: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "offset": f"0x{self.offset:03x}",
            "offset_int": self.offset,
            "length": self.length,
            "name": self.name,
            "value": self.value,
            "note": self.note,
            "nonzero": self.nonzero,
        }


def _u16(data: bytes, offset: int) -> int:
    return struct.unpack_from("<H", data, offset)[0]


def _put_u16(buffer: bytearray, offset: int, value: int, name: str = "value") -> None:
    if not isinstance(value, int):
        raise DuploFormatError(f"{name} must be an integer, got {value!r}.")
    if not (0 <= value <= 0xFFFF):
        raise DuploFormatError(
            f"{name}={value} does not fit in an unsigned 16-bit word."
        )
    struct.pack_into("<H", buffer, offset, value)


def _fixed_slots(
    values: Any,
    count: int,
    *,
    name: str,
) -> tuple[int, ...]:
    items = list(values or [])
    if len(items) > count:
        raise DuploFormatError(
            f"{name} has {len(items)} entries; the .Jm646 format supports {count}."
        )
    for item in items:
        if not isinstance(item, int) or not (0 <= item <= 0xFFFF):
            raise DuploFormatError(f"{name} contains invalid value {item!r}.")
    return tuple(items) + (0,) * (count - len(items))


@dataclass
class DuploJob:
    """Decoded contents of a DC-646 ``.Jm646`` single-job file."""

    job_name: str = ""
    sheet_width_units: int = 0
    sheet_length_units: int = 0
    unknown_008: int = 0
    right_trim_units: int = 0
    left_trim_units: int = 0
    inner_slits: tuple[tuple[int, int], ...] = field(
        default_factory=lambda: ((0, 0),) * DUPLO_MAX_INNER_LONGITUDINAL_SLITS
    )
    transverse_cut_slots: tuple[int, ...] = field(
        default_factory=lambda: (0,) * DUPLO_MAX_TRANSVERSE_CUTS
    )
    crease_slots: tuple[int, ...] = field(
        default_factory=lambda: (0,) * DUPLO_MAX_CREASES
    )
    unknown_080: int = 0
    unknown_082: int = 1
    trim_margin_lead_units: int = 0
    trim_margin_right_units: int = 0
    finished_width_units: int = 0
    finished_length_units: int = 0
    cards_across: int = 0
    cards_along: int = 0
    longitudinal_gutter_count: int = 0
    unknown_0x0CE: int = 0
    transverse_gutter_count: int = 0
    duplicate_sheet_length_1_units: int = 0
    duplicate_sheet_length_2_units: int = 0
    task_number: int = 1
    warnings: list[str] = field(default_factory=list)
    unknown_fields: list[UnknownField] = field(default_factory=list)
    raw_payloads: tuple[bytes, ...] | None = None

    # ── Convenience decoded views ──────────────────────────────────────────

    @property
    def inner_slit_positions_units(self) -> tuple[int, ...]:
        return tuple(pos for pos, _secondary in self.inner_slits if pos)

    @property
    def longitudinal_cut_units(self) -> tuple[int, ...]:
        values = [
            value
            for value in (
                self.right_trim_units,
                self.left_trim_units,
                *self.inner_slit_positions_units,
            )
            if value
        ]
        return tuple(sorted(set(values)))

    @property
    def transverse_cut_units(self) -> tuple[int, ...]:
        return tuple(sorted(value for value in self.transverse_cut_slots if value))

    @property
    def crease_units(self) -> tuple[int, ...]:
        return tuple(sorted(value for value in self.crease_slots if value))

    @property
    def sheet_width_pt(self) -> float:
        return duplo_units_to_clean_points(self.sheet_width_units)

    @property
    def sheet_height_pt(self) -> float:
        return duplo_units_to_clean_points(self.sheet_length_units)

    @property
    def finished_width_pt(self) -> float:
        return duplo_units_to_clean_points(self.finished_width_units)

    @property
    def finished_length_pt(self) -> float:
        return duplo_units_to_clean_points(self.finished_length_units)

    def _line_dict(self, units: int, orientation: str) -> dict[str, Any]:
        clean_pt = duplo_units_to_clean_points(units)
        return {
            "units": units,
            "mm": round(duplo_units_to_mm(units), 1),
            "in": round(clean_pt / 72.0, 4),
            "raw_in": round(duplo_units_to_inches(units), 4),
            "orientation": orientation,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_name": self.job_name,
            "task_number": self.task_number,
            "sheet": {
                "width_units": self.sheet_width_units,
                "length_units": self.sheet_length_units,
                "width_mm": round(duplo_units_to_mm(self.sheet_width_units), 1),
                "length_mm": round(duplo_units_to_mm(self.sheet_length_units), 1),
                "width_in": round(self.sheet_width_pt / 72.0, 4),
                "height_in": round(self.sheet_height_pt / 72.0, 4),
            },
            "finished": {
                "width_units": self.finished_width_units,
                "length_units": self.finished_length_units,
                "width_in": round(self.finished_width_pt / 72.0, 4),
                "height_in": round(self.finished_length_pt / 72.0, 4),
            },
            "grid": {
                "columns": self.cards_across,
                "rows": self.cards_along,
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
            "longitudinal_cuts": [
                self._line_dict(units, "longitudinal")
                for units in self.longitudinal_cut_units
            ],
            "transverse_cuts": [
                self._line_dict(units, "transverse")
                for units in self.transverse_cut_units
            ],
            "creases": [
                self._line_dict(units, "transverse") for units in self.crease_units
            ],
            "gutter_counts": {
                "longitudinal": self.longitudinal_gutter_count,
                "transverse": self.transverse_gutter_count,
            },
            "chunk_tags": [
                {"name": spec.name, "offset": spec.offset, "tag": spec.tag}
                for spec in CHUNK_SPECS
            ],
            "unknown_fields": [item.to_dict() for item in self.unknown_fields],
            "warnings": list(self.warnings),
        }


# ── Reader ─────────────────────────────────────────────────────────────────


def parse_duplo_file(data: bytes | bytearray | memoryview) -> DuploJob:
    """Parse a DC-646 PC Controller ``.Jm646`` single-job file."""
    if not isinstance(data, bytes | bytearray | memoryview):
        raise DuploFormatError("Uploaded .Jm646 content must be bytes.")
    raw = bytes(data)
    if len(raw) != DUPLO_EXPECTED_SIZE:
        raise DuploFormatError(
            f"Expected a {DUPLO_EXPECTED_SIZE}-byte .Jm646 single-job file; "
            f"got {len(raw)} bytes."
        )

    for spec in CHUNK_SPECS:
        marker = _u16(raw, spec.offset)
        tag = _u16(raw, spec.offset + 2)
        if marker != DUPLO_MARKER:
            raise DuploFormatError(
                f"Chunk {spec.name!r} at 0x{spec.offset:03x} has marker "
                f"0x{marker:04x}, expected 0x{DUPLO_MARKER:04x}."
            )
        if tag != spec.tag:
            raise DuploFormatError(
                f"Chunk {spec.name!r} at 0x{spec.offset:03x} has tag "
                f"0x{tag:04x}, expected 0x{spec.tag:04x}."
            )

    payloads = tuple(
        raw[spec.offset + DUPLO_CHUNK_HEADER_SIZE : spec.offset + spec.size]
        for spec in CHUNK_SPECS
    )
    p0, p1, p2, _p3, _p4 = payloads

    warnings: list[str] = []
    unknown: list[UnknownField] = []

    # Chunk 0 — geometry.
    sheet_length_units = _u16(p0, 0)
    sheet_width_units = _u16(p0, 2)
    unknown_008 = _u16(p0, 4)
    right_trim_units = _u16(p0, 6)
    left_trim_units = _u16(p0, 8)
    inner_slits: list[tuple[int, int]] = []
    for idx in range(DUPLO_MAX_INNER_LONGITUDINAL_SLITS):
        pos = _u16(p0, 10 + idx * 4)
        secondary = _u16(p0, 12 + idx * 4)
        inner_slits.append((pos, secondary))
        if secondary:
            unknown.append(
                UnknownField(
                    offset=0x010 + idx * 4,
                    length=2,
                    name=f"inner_slit_secondary_{idx}",
                    value=secondary,
                    note=(
                        "Secondary word in an inner longitudinal slit record; "
                        "zero in the sample, purpose unknown."
                    ),
                    nonzero=True,
                )
            )
    transverse_cut_slots = tuple(_u16(p0, 26 + idx * 2) for idx in range(25))
    crease_slots = tuple(_u16(p0, 76 + idx * 2) for idx in range(24))
    unknown_080 = _u16(p0, 124)
    unknown_082 = _u16(p0, 126)

    name_bytes = p0[128 : 128 + DUPLO_NAME_BUFFER]
    name_split = name_bytes.split(b"\x00", 1)
    name_part = name_split[0]
    try:
        job_name = name_part.decode("ascii")
    except UnicodeDecodeError:
        job_name = name_part.decode("ascii", errors="replace")
        warnings.append("Job name contains non-ASCII bytes; decoded with replacement.")
    if len(job_name) > DUPLO_MAX_JOB_NAME:
        warnings.append(
            f"Job name is {len(job_name)} chars (manual maximum is "
            f"{DUPLO_MAX_JOB_NAME}); preserved as read."
        )
    if len(name_split) > 1 and any(name_split[1]):
        unknown.append(
            UnknownField(
                offset=0x084 + len(name_part) + 1,
                length=len(name_bytes) - len(name_part) - 1,
                name="job_name_trailing_bytes",
                value=name_split[1].hex(),
                note="Non-zero data after the job name NUL terminator.",
                nonzero=True,
            )
        )

    # Chunk 1 — wizard inputs.
    trim_margin_lead_units = _u16(p1, 0)
    trim_margin_right_units = _u16(p1, 2)
    finished_width_units = _u16(p1, 4)
    finished_length_units = _u16(p1, 6)
    cards_across = p1[8]
    cards_along = p1[9]
    longitudinal_gutter_count = _u16(p1, 10)
    unknown_0x0CE = _u16(p1, 12)
    transverse_gutter_count = _u16(p1, 14)
    duplicate_sheet_length_1_units = _u16(p1, 36)
    duplicate_sheet_length_2_units = _u16(p1, 38)

    # Chunk 2 — job settings / candidate task number.
    task_number = _u16(p2, 0)

    # Flag unresolved/unverified semantic fields from the sample.
    unknown.extend(
        [
            UnknownField(
                0x008,
                2,
                "unknown_008",
                unknown_008,
                "Zero in sample; purpose unknown.",
                bool(unknown_008),
            ),
            UnknownField(
                0x080,
                2,
                "unknown_080",
                unknown_080,
                "Sample 4738 (≈ trailing transverse cut + 0.8 mm); purpose "
                "unresolved. Writer uses that heuristic.",
                bool(unknown_080),
            ),
            UnknownField(
                0x082,
                2,
                "unknown_082",
                unknown_082,
                "Sample 1; flag/count unresolved.",
                bool(unknown_082),
            ),
            UnknownField(
                0x0CC,
                2,
                "longitudinal_gutter_count",
                longitudinal_gutter_count,
                "Sample 1 for 2 columns; inferred longitudinal gutter count "
                "(low confidence).",
                bool(longitudinal_gutter_count),
            ),
            UnknownField(
                0x0CE,
                2,
                "unknown_0x0CE",
                unknown_0x0CE,
                "Zero in sample; purpose unknown.",
                bool(unknown_0x0CE),
            ),
            UnknownField(
                0x0D0,
                2,
                "transverse_gutter_count",
                transverse_gutter_count,
                "Sample 1 for 2 rows; inferred transverse gutter count "
                "(low confidence).",
                bool(transverse_gutter_count),
            ),
            UnknownField(
                0x0E6,
                2,
                "duplicate_sheet_length_1",
                duplicate_sheet_length_1_units,
                "Equals the sheet length in the sample; purpose unresolved.",
                bool(duplicate_sheet_length_1_units),
            ),
            UnknownField(
                0x0E8,
                2,
                "duplicate_sheet_length_2",
                duplicate_sheet_length_2_units,
                "Equals the sheet length in the sample; purpose unresolved.",
                bool(duplicate_sheet_length_2_units),
            ),
        ]
    )

    # Scan any remaining non-zero bytes outside the mapped fields.
    covered = bytearray(len(raw))

    def _mark(start: int, length: int) -> None:
        end = min(len(raw), start + length)
        for index in range(max(0, start), end):
            covered[index] = 1

    for spec in CHUNK_SPECS:
        _mark(spec.offset, DUPLO_CHUNK_HEADER_SIZE)
    # Chunk 0 is fully decoded above (including unverified words flagged).
    _mark(0x004, 0x0BE - 0x004)
    # Chunk 1 mapped fields (padding regions intentionally left uncovered).
    _mark(0x0C2, 0x10)  # 0x0C2..0x0D1
    _mark(0x0E6, 0x04)  # 0x0E6..0x0E9
    # Chunk 2 task word; remaining job payload left uncovered.
    _mark(0x102, 0x02)

    index = 0
    while index < len(raw):
        if covered[index] or raw[index] == 0:
            index += 1
            continue
        start = index
        while index < len(raw) and not covered[index] and raw[index] != 0:
            index += 1
        end = index
        chunk_name = next(
            (
                spec.name
                for spec in CHUNK_SPECS
                if spec.offset + DUPLO_CHUNK_HEADER_SIZE
                <= start
                < spec.offset + spec.size
            ),
            "unknown",
        )
        unknown.append(
            UnknownField(
                offset=start,
                length=end - start,
                name="unmapped_nonzero_bytes",
                value=raw[start:end].hex(),
                note=f"Unrecognized non-zero data in {chunk_name} chunk.",
                nonzero=True,
            )
        )

    warnings.append(
        "Task number is read from the unverified chunk-3 payload word at 0x102."
    )
    warnings.append(
        "Chunk tags (0, 0x0101, 3, 2, 4), 0x080/0x082, duplicated sheet-length "
        "words, gutter-count words and optional-module chunks are unverified "
        "against real PC Controller/DC-646 hardware."
    )

    return DuploJob(
        job_name=job_name,
        sheet_width_units=sheet_width_units,
        sheet_length_units=sheet_length_units,
        unknown_008=unknown_008,
        right_trim_units=right_trim_units,
        left_trim_units=left_trim_units,
        inner_slits=tuple(inner_slits),
        transverse_cut_slots=transverse_cut_slots,
        crease_slots=crease_slots,
        unknown_080=unknown_080,
        unknown_082=unknown_082,
        trim_margin_lead_units=trim_margin_lead_units,
        trim_margin_right_units=trim_margin_right_units,
        finished_width_units=finished_width_units,
        finished_length_units=finished_length_units,
        cards_across=cards_across,
        cards_along=cards_along,
        longitudinal_gutter_count=longitudinal_gutter_count,
        unknown_0x0CE=unknown_0x0CE,
        transverse_gutter_count=transverse_gutter_count,
        duplicate_sheet_length_1_units=duplicate_sheet_length_1_units,
        duplicate_sheet_length_2_units=duplicate_sheet_length_2_units,
        task_number=task_number,
        warnings=warnings,
        unknown_fields=unknown,
        raw_payloads=payloads,
    )


read_duplo_file = parse_duplo_file


# ── Writer ─────────────────────────────────────────────────────────────────


def serialize_duplo_job(job: DuploJob) -> bytes:
    """Serialize *job* into the observed 696-byte ``.Jm646`` layout."""
    sizes = tuple(spec.size - DUPLO_CHUNK_HEADER_SIZE for spec in CHUNK_SPECS)
    if job.raw_payloads is not None:
        if len(job.raw_payloads) != len(sizes):
            raise DuploFormatError("raw_payloads must contain one payload per chunk.")
        payloads = []
        for raw_payload, size in zip(job.raw_payloads, sizes, strict=True):
            if len(raw_payload) != size:
                raise DuploFormatError(
                    f"raw payload length {len(raw_payload)} != expected {size}."
                )
            payloads.append(bytearray(raw_payload))
    else:
        payloads = [bytearray(size) for size in sizes]

    p0, p1, p2, _p3, _p4 = payloads

    # Chunk 0 — geometry.
    _put_u16(p0, 0, job.sheet_length_units, "sheet_length_units")
    _put_u16(p0, 2, job.sheet_width_units, "sheet_width_units")
    _put_u16(p0, 4, job.unknown_008, "unknown_008")
    _put_u16(p0, 6, job.right_trim_units, "right_trim_units")
    _put_u16(p0, 8, job.left_trim_units, "left_trim_units")

    inner_slits = list(job.inner_slits)
    if len(inner_slits) > DUPLO_MAX_INNER_LONGITUDINAL_SLITS:
        raise DuploFormatError(
            f"At most {DUPLO_MAX_INNER_LONGITUDINAL_SLITS} inner longitudinal "
            "slit records fit in .Jm646."
        )
    inner_slits += [(0, 0)] * (DUPLO_MAX_INNER_LONGITUDINAL_SLITS - len(inner_slits))
    for idx in range(DUPLO_MAX_INNER_LONGITUDINAL_SLITS):
        try:
            pos, secondary = inner_slits[idx]
        except (TypeError, ValueError) as exc:
            raise DuploFormatError(
                f"inner_slits[{idx}] must be a (position, secondary) pair."
            ) from exc
        _put_u16(p0, 10 + idx * 4, pos, f"inner_slits[{idx}].position")
        _put_u16(p0, 12 + idx * 4, secondary, f"inner_slits[{idx}].secondary")

    transverse_slots = _fixed_slots(
        job.transverse_cut_slots, DUPLO_MAX_TRANSVERSE_CUTS, name="transverse_cut_slots"
    )
    for idx, value in enumerate(transverse_slots):
        _put_u16(p0, 26 + idx * 2, value, f"transverse_cut_slots[{idx}]")

    crease_slots = _fixed_slots(
        job.crease_slots, DUPLO_MAX_CREASES, name="crease_slots"
    )
    for idx, value in enumerate(crease_slots):
        _put_u16(p0, 76 + idx * 2, value, f"crease_slots[{idx}]")

    _put_u16(p0, 124, job.unknown_080, "unknown_080")
    _put_u16(p0, 126, job.unknown_082, "unknown_082")

    try:
        name_bytes = job.job_name.encode("ascii")
    except UnicodeEncodeError as exc:
        raise DuploFormatError("Duplo job name must be ASCII.") from exc
    if len(name_bytes) > DUPLO_NAME_BUFFER:
        raise DuploFormatError(
            f"Duplo job name is {len(name_bytes)} bytes; buffer holds "
            f"{DUPLO_NAME_BUFFER}."
        )
    name_region = bytearray(DUPLO_NAME_BUFFER)
    name_region[: len(name_bytes)] = name_bytes
    p0[128 : 128 + DUPLO_NAME_BUFFER] = name_region

    # Chunk 1 — wizard inputs.
    _put_u16(p1, 0, job.trim_margin_lead_units, "trim_margin_lead_units")
    _put_u16(p1, 2, job.trim_margin_right_units, "trim_margin_right_units")
    _put_u16(p1, 4, job.finished_width_units, "finished_width_units")
    _put_u16(p1, 6, job.finished_length_units, "finished_length_units")
    for value, field_name in (
        (job.cards_across, "cards_across"),
        (job.cards_along, "cards_along"),
    ):
        if not isinstance(value, int) or not (0 <= value <= 255):
            raise DuploFormatError(f"{field_name}={value!r} does not fit in a byte.")
    p1[8] = job.cards_across
    p1[9] = job.cards_along
    _put_u16(p1, 10, job.longitudinal_gutter_count, "longitudinal_gutter_count")
    _put_u16(p1, 12, job.unknown_0x0CE, "unknown_0x0CE")
    _put_u16(p1, 14, job.transverse_gutter_count, "transverse_gutter_count")
    _put_u16(p1, 36, job.duplicate_sheet_length_1_units, "duplicate_sheet_length_1")
    _put_u16(p1, 38, job.duplicate_sheet_length_2_units, "duplicate_sheet_length_2")

    # Chunk 2 — candidate task number.
    if not (1 <= int(job.task_number) <= 250):
        raise DuploFormatError(
            f"Duplo task number {job.task_number!r} is outside the DC-646 range 1–250."
        )
    _put_u16(p2, 0, int(job.task_number), "task_number")

    output = bytearray(DUPLO_EXPECTED_SIZE)
    for spec, payload in zip(CHUNK_SPECS, payloads, strict=True):
        _put_u16(output, spec.offset, DUPLO_MARKER, "chunk_marker")
        _put_u16(output, spec.offset + 2, spec.tag, "chunk_tag")
        output[spec.offset + DUPLO_CHUNK_HEADER_SIZE : spec.offset + spec.size] = (
            payload
        )
    return bytes(output)


write_duplo_job = serialize_duplo_job


def _heuristic_unknown_080(transverse_units: tuple[int, ...]) -> int:
    """Observed sample heuristic: 4738 == trailing transverse cut 4730 + 8.

    The field's meaning is unresolved; this only keeps the generated layout
    closest to the one sample and is documented as unverified.
    """
    if not transverse_units:
        return 0
    return min(0xFFFF, transverse_units[-1] + 8)


def duplo_job_from_profile(
    profile: Any,
    *,
    job_name: str | None = None,
    task_number: int | None = None,
) -> DuploJob:
    """Build a ``DuploJob`` from a CutterProfile after validating consistency."""
    validation = validate_duplo_profile(profile)
    if not validation.ok or validation.layout is None:
        raise DuploGeometryError(
            "Cannot generate .Jm646: "
            + "; ".join(validation.errors or ["invalid profile"])
        )
    layout = validation.layout

    layout_task = layout.task_number
    if layout_task is None:
        raise DuploGeometryError("Cannot generate .Jm646 without a Duplo task number.")
    if task_number is not None and int(task_number) != layout_task:
        raise DuploGeometryError(
            f"Task number {task_number} does not match the profile's stamped "
            f"barcode task number {layout_task}."
        )

    name = (job_name if job_name is not None else layout.job_name).strip()
    if not name:
        name = layout.job_name
    try:
        name.encode("ascii")
    except UnicodeEncodeError as exc:
        raise DuploGeometryError("Duplo job name must be ASCII.") from exc
    name = name[:DUPLO_MAX_JOB_NAME]

    longitudinal = list(layout.longitudinal_cut_units)
    if len(longitudinal) < 2:
        raise DuploGeometryError(
            "At least two longitudinal cut positions are required."
        )
    right_trim = longitudinal[0]
    left_trim = longitudinal[-1]
    inner = longitudinal[1:-1]
    if len(inner) > DUPLO_MAX_INNER_LONGITUDINAL_SLITS:
        raise DuploGeometryError(
            f"Too many inner longitudinal cuts ({len(inner)}); .Jm646 supports "
            f"{DUPLO_MAX_INNER_LONGITUDINAL_SLITS}."
        )
    inner_slits = tuple((pos, 0) for pos in inner)

    transverse = tuple(layout.transverse_cut_units)
    if len(transverse) > DUPLO_MAX_TRANSVERSE_CUTS:
        raise DuploGeometryError(
            f"Too many transverse cuts ({len(transverse)}); .Jm646 supports "
            f"{DUPLO_MAX_TRANSVERSE_CUTS}."
        )
    creases = tuple(layout.crease_units)
    if len(creases) > DUPLO_MAX_CREASES:
        raise DuploGeometryError(
            f"Too many creases ({len(creases)}); .Jm646 supports {DUPLO_MAX_CREASES}."
        )

    cut_width_units = layout.cut_width_units
    cut_height_units = layout.cut_height_units
    if cut_width_units is None or cut_height_units is None:
        raise DuploGeometryError("Cut size is required to generate .Jm646.")

    warnings = list(validation.warnings)
    warnings.append(
        "Task number written to the unverified 0x102 candidate word; "
        "unknown fields 0x080/0x082 and chunk tags are heuristics/unverified."
    )
    if layout.perforation_lines:
        raise DuploGeometryError(
            "Cannot generate .Jm646 with perforation_lines: optional-module "
            "perforation fields are not verified in the sample format."
        )

    return DuploJob(
        job_name=name,
        sheet_width_units=layout.sheet_width_units,
        sheet_length_units=layout.sheet_length_units,
        unknown_008=0,
        right_trim_units=right_trim,
        left_trim_units=left_trim,
        inner_slits=inner_slits,
        transverse_cut_slots=_fixed_slots(
            transverse, DUPLO_MAX_TRANSVERSE_CUTS, name="transverse_cut_slots"
        ),
        crease_slots=_fixed_slots(creases, DUPLO_MAX_CREASES, name="crease_slots"),
        unknown_080=_heuristic_unknown_080(transverse),
        unknown_082=1,
        trim_margin_lead_units=layout.trim_lead_units,
        trim_margin_right_units=layout.trim_right_units,
        finished_width_units=cut_width_units,
        finished_length_units=cut_height_units,
        cards_across=layout.columns,
        cards_along=layout.rows,
        longitudinal_gutter_count=max(0, layout.columns - 1),
        unknown_0x0CE=0,
        transverse_gutter_count=max(0, layout.rows - 1),
        duplicate_sheet_length_1_units=layout.sheet_length_units,
        duplicate_sheet_length_2_units=layout.sheet_length_units,
        task_number=layout_task,
        warnings=warnings,
        unknown_fields=[],
        raw_payloads=None,
    )


def write_duplo_file(
    profile: Any,
    *,
    job_name: str | None = None,
    task_number: int | None = None,
) -> bytes:
    """Validate *profile* and return the generated ``.Jm646`` bytes."""
    job = duplo_job_from_profile(profile, job_name=job_name, task_number=task_number)
    return serialize_duplo_job(job)


def duplo_filename(profile_or_job: Any) -> str:
    """Return a safe ``.Jm646`` download filename for a profile or job."""
    if isinstance(profile_or_job, DuploJob):
        task = profile_or_job.task_number
        name = profile_or_job.job_name
    else:
        task = profile_task_number(profile_or_job)
        name = str(getattr(profile_or_job, "name", "") or "")
    task_token = (
        f"{task:03d}" if isinstance(task, int) and 1 <= task <= 250 else "manual"
    )
    safe_name = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip() or "cutter"
    safe_name = safe_name[:DUPLO_MAX_JOB_NAME]
    return f"{task_token}{safe_name}.Jm646"


# ── .Jm646 → CutterProfile conversion ──────────────────────────────────────


def _infer_grid_count(cut_count: int) -> int:
    if cut_count <= 2:
        return 1
    if cut_count % 2 == 0:
        return cut_count // 2
    return cut_count - 1


def duplo_job_to_profile_fields(job: DuploJob) -> dict[str, Any]:
    """Convert decoded *job* geometry into CutterProfile-compatible fields.

    Returns point-valued geometry, grid counts, reconstructed margins/gutters
    (bleed is not encoded in ``.Jm646``, so it is set to 0 and the full trim
    gap is stored as the gutter), structured crease overrides, the candidate
    task code and a list of warnings.
    """
    if job.sheet_width_units <= 0 or job.sheet_length_units <= 0:
        raise DuploGeometryError("Decoded .Jm646 has no valid sheet dimensions.")
    if job.finished_width_units <= 0 or job.finished_length_units <= 0:
        raise DuploGeometryError("Decoded .Jm646 has no valid finished cell size.")

    longitudinal_units = job.longitudinal_cut_units
    transverse_units = job.transverse_cut_units
    if len(longitudinal_units) < 2:
        raise DuploGeometryError(
            "Decoded .Jm646 needs at least two longitudinal cut positions."
        )
    if len(transverse_units) < 2:
        raise DuploGeometryError(
            "Decoded .Jm646 needs at least two transverse cut positions."
        )

    columns = int(job.cards_across) or _infer_grid_count(len(longitudinal_units))
    rows = int(job.cards_along) or _infer_grid_count(len(transverse_units))
    if columns < 1 or rows < 1:
        raise DuploGeometryError("Decoded .Jm646 has an invalid grid count.")

    sheet_w_pt = job.sheet_width_pt
    sheet_h_pt = job.sheet_height_pt
    cut_w_pt = job.finished_width_pt
    cut_h_pt = job.finished_length_pt

    lon_pt = [duplo_units_to_clean_points(u) for u in longitudinal_units]
    trans_pt = [duplo_units_to_clean_points(u) for u in transverse_units]

    margin_right_pt = lon_pt[0]
    margin_left_pt = round(sheet_w_pt - lon_pt[-1], 3)
    margin_top_pt = trans_pt[0]
    margin_bottom_pt = round(sheet_h_pt - trans_pt[-1], 3)
    if min(margin_left_pt, margin_right_pt, margin_top_pt, margin_bottom_pt) < 0:
        raise DuploGeometryError("Decoded .Jm646 cut positions fall outside the sheet.")

    def _gutter(positions: list[float], count: int, axis: str) -> float:
        if count <= 1:
            return 0.0
        if len(positions) == 2 * count:
            # Sequence: trim, cell, gutter, cell, gutter, ... -> first gap is
            # between the first two cut lines around the cell; positions[2]-positions[1]
            # is the gutter between adjacent cells.
            return round(positions[2] - positions[1], 3)
        if len(positions) == count + 1:
            return 0.0  # shared trim boundaries (no bleed/gutter gap)
        raise DuploGeometryError(
            f"Decoded {axis} cut positions ({len(positions)} lines) do not match "
            f"a {count}-cell grid."
        )

    gutter_h_pt = _gutter(lon_pt, columns, "longitudinal")
    gutter_v_pt = _gutter(trans_pt, rows, "transverse")
    if min(gutter_h_pt, gutter_v_pt) < 0:
        raise DuploGeometryError("Decoded .Jm646 has a negative gutter.")

    crease_pt = [duplo_units_to_clean_points(u) for u in job.crease_units]
    if crease_pt:
        crease_lines: list[dict[str, Any]] = [
            {"position": round(pos, 3), "source": "duplo_jm646"} for pos in crease_pt
        ]
    else:
        # Explicitly disable the profile's default midpoint creases so an
        # imported no-crease job writes back with no creases.
        crease_lines = [{"enabled": False}]

    task = job.task_number if DUPLO_MIN_TASK <= int(job.task_number) <= 250 else 0
    duplo_code = format_task_code(task) if task else ""

    fields: dict[str, Any] = {
        "sheet_width_pt": sheet_w_pt,
        "sheet_height_pt": sheet_h_pt,
        "cut_width_pt": cut_w_pt,
        "cut_height_pt": cut_h_pt,
        "bleed_pt": 0.0,
        "margin_top_pt": margin_top_pt,
        "margin_right_pt": margin_right_pt,
        "margin_bottom_pt": margin_bottom_pt,
        "margin_left_pt": margin_left_pt,
        "gutter_horizontal_pt": gutter_h_pt,
        "gutter_vertical_pt": gutter_v_pt,
        "columns": columns,
        "rows": rows,
        "crease_lines": crease_lines,
        "slit_lines": [],
        "perforation_lines": [],
        "duplo_code": duplo_code,
        "job_name": job.job_name,
        "warnings": [],
    }

    # Verify that the reconstructed grid reproduces the decoded cut lines.
    from types import SimpleNamespace

    temp_profile = SimpleNamespace(
        name=job.job_name or "Imported cutter",
        duplo_code=duplo_code,
        sheet_size=SimpleNamespace(
            width=Decimal(str(sheet_w_pt)), height=Decimal(str(sheet_h_pt))
        ),
        cut_size=SimpleNamespace(
            width=Decimal(str(cut_w_pt)), height=Decimal(str(cut_h_pt))
        ),
        bleed=Decimal("0"),
        margin_top=Decimal(str(margin_top_pt)),
        margin_right=Decimal(str(margin_right_pt)),
        margin_bottom=Decimal(str(margin_bottom_pt)),
        margin_left=Decimal(str(margin_left_pt)),
        gutter_horizontal=Decimal(str(gutter_h_pt)),
        gutter_vertical=Decimal(str(gutter_v_pt)),
        columns=columns,
        rows=rows,
        crease_lines=crease_lines,
        slit_lines=[],
        perforation_lines=[],
    )
    try:
        derived = derive_duplo_layout(temp_profile)
    except DuploGeometryError as exc:
        raise DuploGeometryError(
            f"Decoded .Jm646 geometry cannot be represented on a CutterProfile: {exc}"
        ) from exc

    if derived.longitudinal_cut_units != tuple(longitudinal_units):
        # Preserve irregular longitudinal cuts with an explicit override.
        fields["slit_lines"] = [
            {"position": round(pos, 3), "source": "duplo_jm646"} for pos in lon_pt
        ]
        temp_profile.slit_lines = fields["slit_lines"]
        derived = derive_duplo_layout(temp_profile)

    if derived.longitudinal_cut_units != tuple(longitudinal_units):
        raise DuploGeometryError(
            "Decoded longitudinal cuts do not round-trip through CutterProfile geometry."
        )
    if derived.transverse_cut_units != tuple(transverse_units):
        raise DuploGeometryError(
            "Decoded transverse cuts do not match a regular CutterProfile grid."
        )
    if derived.crease_units != tuple(job.crease_units):
        raise DuploGeometryError(
            "Decoded crease positions do not round-trip through CutterProfile geometry."
        )

    warnings = list(job.warnings)
    nonzero_unknown = [item for item in job.unknown_fields if item.nonzero]
    if nonzero_unknown:
        warnings.append(
            "Unverified/non-zero fields in the .Jm646 are not stored on "
            "CutterProfile; export re-derives deterministic defaults/heuristics "
            "(byte-identical for the sample layout only): "
            + ", ".join(
                f"0x{item.offset:03x}={item.value}" for item in nonzero_unknown[:8]
            )
        )
    warnings.append(
        "Bleed is not encoded in .Jm646; imported profiles use bleed=0 with the "
        "full trim gap stored as gutters."
    )
    warnings.append(
        "Barcode placement is not encoded in .Jm646; set barcode_x/barcode_y on "
        "the CutterProfile for imposition."
    )
    fields["warnings"] = warnings
    return fields


def _get_or_create_size(width_pt: float, height_pt: float):
    from apps.impose.models import Size

    width = Decimal(f"{round(float(width_pt), 3):.3f}")
    height = Decimal(f"{round(float(height_pt), 3):.3f}")
    size = Size.objects.filter(width=width, height=height).first()
    if size is not None:
        return size
    w_in = round(float(width) / 72.0, 4)
    h_in = round(float(height) / 72.0, 4)
    return Size.objects.create(
        name=f"{w_in:g} × {h_in:g} in",
        width=width,
        height=height,
    )


def _unique_profile_name(base: str) -> str:
    from apps.cutter.models import CutterProfile

    base = (base or "Imported cutter").strip()[:100] or "Imported cutter"
    if not CutterProfile.objects.filter(name=base).exists():
        return base
    suffix = " (imported)"
    candidate = f"{base[: 100 - len(suffix)]}{suffix}"
    if not CutterProfile.objects.filter(name=candidate).exists():
        return candidate
    counter = 2
    while True:
        suffix = f" (imported {counter})"
        candidate = f"{base[: 100 - len(suffix)]}{suffix}"
        if not CutterProfile.objects.filter(name=candidate).exists():
            return candidate
        counter += 1


def apply_duplo_job_to_profile(
    job: DuploJob,
    *,
    profile: Any = None,
    name: str | None = None,
) -> Any:
    """Create or update a CutterProfile from a decoded ``.Jm646`` job."""
    from django.core.exceptions import ValidationError

    from apps.cutter.models import CutterProfile

    fields = duplo_job_to_profile_fields(job)
    sheet = _get_or_create_size(fields["sheet_width_pt"], fields["sheet_height_pt"])
    cut = _get_or_create_size(fields["cut_width_pt"], fields["cut_height_pt"])

    is_new = profile is None
    if is_new:
        profile = CutterProfile()
        profile.name = _unique_profile_name(
            name or fields["job_name"] or "Imported cutter"
        )
    elif name:
        profile.name = name

    profile.duplo_code = fields["duplo_code"]
    profile.sheet_size = sheet
    profile.cut_size = cut
    profile.bleed = Decimal(f"{fields['bleed_pt']:.3f}")
    profile.margin_top = Decimal(f"{fields['margin_top_pt']:.3f}")
    profile.margin_right = Decimal(f"{fields['margin_right_pt']:.3f}")
    profile.margin_bottom = Decimal(f"{fields['margin_bottom_pt']:.3f}")
    profile.margin_left = Decimal(f"{fields['margin_left_pt']:.3f}")
    profile.gutter_horizontal = Decimal(f"{fields['gutter_horizontal_pt']:.3f}")
    profile.gutter_vertical = Decimal(f"{fields['gutter_vertical_pt']:.3f}")
    profile.columns = fields["columns"]
    profile.rows = fields["rows"]
    profile.crease_lines = fields["crease_lines"]
    profile.slit_lines = fields["slit_lines"]
    profile.perforation_lines = fields["perforation_lines"]
    if is_new:
        profile.active = True

    try:
        profile.full_clean()
    except ValidationError as exc:
        parts = []
        for key, messages in exc.message_dict.items():
            if isinstance(messages, str):
                parts.append(f"{key}: {messages}")
            else:
                parts.append(f"{key}: {', '.join(str(m) for m in messages)}")
        raise DuploGeometryError(
            "Imported .Jm646 does not form a valid CutterProfile: " + "; ".join(parts)
        ) from exc
    profile.save()
    return profile


__all__ = [
    "CHUNK_SPECS",
    "DUPLO_EXPECTED_SIZE",
    "DUPLO_FIELD_MAP",
    "DUPLO_MARKER",
    "ChunkSpec",
    "DuploFieldSpec",
    "DuploFormatError",
    "DuploJob",
    "UnknownField",
    "apply_duplo_job_to_profile",
    "duplo_filename",
    "duplo_job_from_profile",
    "duplo_job_to_profile_fields",
    "parse_duplo_file",
    "read_duplo_file",
    "serialize_duplo_job",
    "write_duplo_file",
    "write_duplo_job",
]
