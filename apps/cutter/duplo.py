"""Duplo DC-646 PC Controller ``.Jm646`` / ``.Am646`` codec.

The 696-byte record format was decoded by correlating all 250 records in the
shop's ``jobs.Am646`` ground-truth file with the ``jobs.CSV`` export (69 active
jobs; the other 181 slots are empty zero records). It is intentionally isolated
from hardware: nothing here talks to the DC-646, CUPS, or PC Controller.

Confirmed record structure (little-endian words unless noted)
------------------------------------------------------------
Every record repeats the job/task number (1-250) at five block starts:
``0x000``, ``0x0BE``, ``0x0FE``, ``0x1BC``, ``0x23A``. The standalone
single-job ``.Jm646`` sample is the same 696-byte format (its header word is
job 108, not a magic marker).

* Block A ``0x000..0x0BD``: lock, sheet length/width (0.1 mm), side/lead marks
  (bytes, 0.1 mm), Slitter1-8 (0.1 mm from right edge), Cut1-25 (0.1 mm from
  lead edge), Crease1-20 (0.1 mm from lead edge), machine flag bytes
  ``0x080``/``0x081``/``0x082``, 58-byte ASCII job name at ``0x084``.
* Block B ``0x0BE..0x0FD``: opaque flags ``0x0C0``/``0x0C1``, lead/right trim
  margins, finished cell width/length, grid columns/rows, column/row gutter
  bitmasks, duplicated sheet-length words.
* Blocks C/D/E ``0x0FE`` / ``0x1BC`` / ``0x23A``: Slot2/3/4 module code, left/
  right tool flags and module-specific pattern X/Y positions.

Caveats: hardware validation is still recommended. Bleed and barcode placement
are not encoded. Fold Type/Fold1-3, Side Blow Fan, REG. Mark/Spec, Cut26-30 and
Slot4 X/Y pattern fields were all constant/zero in the ground truth and their
binary offsets are not confirmed. The opaque flag bytes ``0x0C0``/``0x0C1`` and
``0x0EC`` are preserved byte-for-byte but their meaning is unresolved.
"""

from __future__ import annotations

import re
import struct
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from .duplo_geometry import (
    DUPLO_MAX_CREASES,
    DUPLO_MAX_JOB_NAME,
    DUPLO_MAX_SLITTERS,
    DUPLO_MAX_TASK,
    DUPLO_MAX_TRANSVERSE_CUTS,
    DUPLO_MIN_TASK,
    DuploGeometryError,
    derive_duplo_layout,
    duplo_units_to_clean_points,
    duplo_units_to_inches,
    duplo_units_to_mm,
    format_task_code,
    points_to_duplo_units,
    profile_task_number,
    validate_duplo_profile,
)

DUPLO_EXPECTED_SIZE = 696
DUPLO_RECORD_SIZE = 696
DUPLO_BLOCK_OFFSETS = (0x000, 0x0BE, 0x0FE, 0x1BC, 0x23A)
DUPLO_BLOCK_SIZES = (190, 64, 190, 126, 126)
DUPLO_NAME_OFFSET = 0x084
DUPLO_NAME_BUFFER = 58

SLOT_BLOCK_OFFSETS = {2: 0x0FE, 3: 0x1BC, 4: 0x23A}

SLOT2_X_KEYS = tuple(
    f"X{group}-{item}" for group in range(1, 5) for item in range(1, 13)
)
SLOT3_X_KEYS = ("X1-R", "X1-L", "X2-R", "X2-L")
SLOT4_X_KEYS = ("X1-R", "X1-L", "X2-R", "X2-L")
Y_KEYS = tuple(f"Y{index}" for index in range(1, 25))

SLOT_MODULE_CODES: dict[int, dict[int, str]] = {
    2: {
        1: "Standard Module",
        2: "Slitter Module",
        3: "CPM Module",
        6: "RTM Module",
    },
    3: {
        1: "Standard Module",
        2: "Slitter Module",
        3: "CPM Module",
        6: "RTM Module",
    },
    4: {
        4: "Slitter Module",
    },
}

DEFAULT_MODULE_CODES = {2: 3, 3: 2, 4: 4}
DEFAULT_TOOL_FLAGS = {2: (1, 0), 3: (0, 0), 4: (0, 0)}

FAN_REGISTER_CODES = {"Min": 1, "Mid": 2, "Max": 3}
FAN_REGISTER_NAMES = {value: key for key, value in FAN_REGISTER_CODES.items()}
CREASE_DEPTH_CODES = {"Mid": 1, "Max": 2}
CREASE_DEPTH_NAMES = {value: key for key, value in CREASE_DEPTH_CODES.items()}
CUT_TRIM_CODES = {"Full Bleed mode": 1, "Process All": 3}
CUT_TRIM_NAMES = {value: key for key, value in CUT_TRIM_CODES.items()}

DEFAULT_MACHINE: dict[str, Any] = {
    "air_knife": "Disable",
    "fan_register": "Min",
    "slitter_guide": "Disable",
    "crease_depth": "Max",
    "speed": "Fast",
    "cut_trim_setting": "Full Bleed mode",
    "auto_trail_cut": "Enable",
    "side_blow_fan": "Off",
    "reg_mark": "Disable",
    "reg_mark_spec": "Standard",
}
DEFAULT_FOLD = {"fold_type": "No fold", "folds": [0, 0, 0]}
DEFAULT_FLAGS = {"c0": 1, "c1": 1}
DEFAULT_OPAQUE_FLAGS = (1, 1)

MACHINE_ENUM_VALUES = {
    "air_knife": {"Disable", "Enable"},
    "fan_register": {"Min", "Mid", "Max"},
    "slitter_guide": {"Disable", "Enable"},
    "crease_depth": {"Mid", "Max"},
    "speed": {"Fast", "Slow"},
    "cut_trim_setting": {"Full Bleed mode", "Process All"},
    "auto_trail_cut": {"Disable", "Enable"},
    "side_blow_fan": {"Off"},
    "reg_mark": {"Disable"},
    "reg_mark_spec": {"Standard"},
}
MACHINE_FIXED_DEFAULTS = {
    "side_blow_fan": "Off",
    "reg_mark": "Disable",
    "reg_mark_spec": "Standard",
}


class DuploFormatError(ValueError):
    """The uploaded bytes are not a supported .Jm646 / .Am646 Duplo file."""


@dataclass(frozen=True)
class DuploFieldSpec:
    offset: int
    size: int
    name: str
    confidence: str  # confirmed | inferred | unconfirmed | opaque
    description: str


def _spec(
    offset: int, size: int, name: str, confidence: str, description: str
) -> DuploFieldSpec:
    return DuploFieldSpec(offset, size, name, confidence, description)


DUPLO_FIELD_MAP: tuple[DuploFieldSpec, ...] = (
    _spec(0x000, 2, "job_number", "confirmed", "Repeated at all five block starts"),
    _spec(
        0x002, 2, "lock", "unconfirmed", "0 in all ground-truth rows; CSV Lock blank"
    ),
    _spec(0x004, 2, "sheet_length", "confirmed", "CSV Length, 0.1 mm"),
    _spec(0x006, 2, "sheet_width", "confirmed", "CSV Width, 0.1 mm"),
    _spec(0x008, 1, "side_mark", "confirmed", "CSV Side Mark, 0.1 mm byte"),
    _spec(0x009, 1, "lead_mark", "confirmed", "CSV Lead Mark, 0.1 mm byte"),
    _spec(0x00A, 16, "slitters_1_8", "confirmed", "CSV Slitter1-8, 0.1 mm from right"),
    _spec(0x01E, 50, "cuts_1_25", "confirmed", "CSV Cut1-25, 0.1 mm from lead"),
    _spec(0x050, 40, "creases_1_20", "confirmed", "CSV Crease1-20, 0.1 mm from lead"),
    _spec(
        0x080,
        1,
        "machine_flags_80",
        "confirmed",
        "Air Knife/Fan/Slitter Guide/Crease Depth",
    ),
    _spec(0x081, 1, "machine_flags_81", "confirmed", "Speed/Cut Trim Setting bits"),
    _spec(0x082, 1, "auto_trail_cut", "confirmed", "CSV Auto Trail Cut (byte 0/1)"),
    _spec(0x084, 58, "job_name", "confirmed", "CSV JOB Name, ASCII NUL-padded"),
    _spec(0x0BE, 2, "job_number_repeat_b", "confirmed", "Repeated job/task number"),
    _spec(0x0C0, 2, "opaque_flags_c0_c1", "opaque", "Unresolved PC Controller flags"),
    _spec(
        0x0C2, 2, "trim_margin_lead", "confirmed", "Lead trim from lead edge, 0.1 mm"
    ),
    _spec(
        0x0C4,
        2,
        "trim_margin_right",
        "confirmed",
        "Right trim / Slitter1 from right, 0.1 mm",
    ),
    _spec(0x0C6, 2, "finished_width", "confirmed", "Finished cell width, 0.1 mm"),
    _spec(0x0C8, 2, "finished_length", "confirmed", "Finished cell length, 0.1 mm"),
    _spec(0x0CA, 1, "columns", "confirmed", "Cards across / grid columns"),
    _spec(0x0CB, 1, "rows", "confirmed", "Cards along / grid rows"),
    _spec(
        0x0CC,
        1,
        "column_gutter_mask",
        "confirmed",
        "Bitmask of gapped column boundaries",
    ),
    _spec(0x0D0, 1, "row_gutter_mask", "confirmed", "Bitmask of gapped row boundaries"),
    _spec(0x0E6, 2, "duplicate_sheet_length_1", "confirmed", "Equals sheet_length"),
    _spec(0x0E8, 2, "duplicate_sheet_length_2", "confirmed", "Equals sheet_length"),
    _spec(0x0FE, 2, "job_number_repeat_c", "confirmed", "Repeated job/task number"),
    _spec(0x100, 2, "slot2_module_code", "confirmed", "Slot2 module code (1/2/3/6)"),
    _spec(
        0x102,
        1,
        "slot2_tool_left",
        "confirmed",
        "Slot2 Tool L flag (1=Micro, 0=Perf./N/A)",
    ),
    _spec(0x103, 1, "slot2_tool_right", "confirmed", "Slot2 Tool R flag"),
    _spec(0x1BC, 2, "job_number_repeat_d", "confirmed", "Repeated job/task number"),
    _spec(0x1BE, 2, "slot3_module_code", "confirmed", "Slot3 module code (2/6)"),
    _spec(0x1C0, 1, "slot3_tool_left", "confirmed", "Slot3 Tool L flag"),
    _spec(0x1C1, 1, "slot3_tool_right", "confirmed", "Slot3 Tool R flag"),
    _spec(0x23A, 2, "job_number_repeat_e", "confirmed", "Repeated job/task number"),
    _spec(0x23C, 2, "slot4_module_code", "confirmed", "Slot4 module code (4=Slitter)"),
    _spec(0x23E, 1, "slot4_tool_left", "confirmed", "Slot4 Tool L flag"),
    _spec(0x23F, 1, "slot4_tool_right", "confirmed", "Slot4 Tool R flag"),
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
    if isinstance(value, bool) or not isinstance(value, int):
        raise DuploFormatError(f"{name} must be an integer, got {value!r}.")
    if not (0 <= value <= 0xFFFF):
        raise DuploFormatError(
            f"{name}={value} does not fit in an unsigned 16-bit word."
        )
    struct.pack_into("<H", buffer, offset, value)


def _put_u8(buffer: bytearray, offset: int, value: int, name: str = "value") -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DuploFormatError(f"{name} must be an integer, got {value!r}.")
    if not (0 <= value <= 0xFF):
        raise DuploFormatError(f"{name}={value} does not fit in a byte.")
    buffer[offset] = value


def _fixed_slots(
    values: Any,
    count: int,
    *,
    name: str,
    allow_empty: bool = True,
    pad: bool = True,
) -> tuple[int, ...]:
    items = [] if values is None else list(values)
    if not allow_empty and not items:
        raise DuploFormatError(f"{name} must contain at least one value.")
    if len(items) > count:
        raise DuploFormatError(
            f"{name} has {len(items)} entries; the .Jm646 format supports {count}."
        )
    for item in items:
        if isinstance(item, bool) or not isinstance(item, int):
            raise DuploFormatError(f"{name} contains invalid value {item!r}.")
        if not (0 <= item <= 0xFFFF):
            raise DuploFormatError(f"{name} contains invalid value {item!r}.")
    if pad:
        return tuple(items) + (0,) * (count - len(items))
    return tuple(items)


# ── Module/tool/pattern helpers ────────────────────────────────────────────────


def module_name_for_code(slot: int, code: int) -> str:
    names = SLOT_MODULE_CODES.get(int(slot), {})
    return names.get(int(code), f"Unknown Module (code {code})")


def module_code_for_name(slot: int, name: str) -> int:
    names = SLOT_MODULE_CODES.get(int(slot), {})
    for code, label in names.items():
        if label.lower() == str(name).strip().lower():
            return code
    raise DuploFormatError(
        f"Slot {slot} module {name!r} is not a confirmed Duplo module name."
    )


def default_slot_x_keys(slot: int) -> tuple[str, ...]:
    if slot == 2:
        return SLOT2_X_KEYS
    if slot == 3:
        return SLOT3_X_KEYS
    if slot == 4:
        return SLOT4_X_KEYS
    raise DuploFormatError(f"Unsupported Duplo slot {slot}.")


def default_slot_settings(slot: int) -> dict[str, Any]:
    code = DEFAULT_MODULE_CODES[slot]
    left_flag, right_flag = DEFAULT_TOOL_FLAGS[slot]
    return {
        "module": module_name_for_code(slot, code),
        "module_code": code,
        "tools": {
            "left": tool_label_for_flag(slot, code, left_flag),
            "right": tool_label_for_flag(slot, code, right_flag),
        },
        "tool_flags": [left_flag, right_flag],
        "x": dict.fromkeys(default_slot_x_keys(slot), 0),
        "y": [0] * 24,
    }


def tool_label_for_flag(slot: int, module_code: int, flag: int) -> str:
    if int(module_code) == 6:
        return "Micro" if int(flag) else "Perf."
    return "Micro" if int(flag) else "N/A"


def tool_flag_for_label(label: Any) -> int:
    text = str(label or "").strip()
    if text.lower() in {"micro", "1"}:
        return 1
    if text.lower() in {"", "n/a", "na", "perf.", "perf", "0"}:
        return 0
    raise DuploFormatError(f"Unsupported Duplo tool label {label!r}.")


def _pattern_offsets(slot: int, module_code: int) -> dict[str, int]:
    """Return relative byte offsets (from block start) for pattern keys."""
    offsets: dict[str, int] = {}
    if slot == 2 and module_code == 3:
        for index, key in enumerate(SLOT2_X_KEYS):
            offsets[key] = 0x0A + 2 * index
        for index, key in enumerate(Y_KEYS):
            offsets[key] = 0x6A + 2 * index
    elif module_code == 6 and slot in (2, 3):
        if slot == 2:
            x_keys = SLOT2_X_KEYS[:12]
        else:
            x_keys = SLOT3_X_KEYS
        for index, key in enumerate(x_keys):
            offsets[key] = 0x0E + 2 * index
        for index, key in enumerate(Y_KEYS):
            offsets[key] = 0x26 + 2 * index
    return offsets


def _decode_patterns(
    raw: bytes, start: int, slot: int, module_code: int
) -> tuple[dict[str, int], list[int]]:
    keys = default_slot_x_keys(slot)
    x = dict.fromkeys(keys, 0)
    y = [0] * len(Y_KEYS)
    offsets = _pattern_offsets(slot, module_code)
    for key, rel in offsets.items():
        value = _u16(raw, start + rel)
        if key.startswith("Y"):
            y[int(key[1:]) - 1] = value
        elif key in x:
            x[key] = value
    return x, y


def _known_offsets_for_slot(start: int, slot: int, module_code: int) -> set[int]:
    offsets = set(range(start, start + 6))
    for rel in _pattern_offsets(slot, module_code).values():
        offsets.update({start + rel, start + rel + 1})
    return offsets


# ── Machine settings encode/decode ────────────────────────────────────────────


def decode_machine_bytes(b80: int, b81: int, b82: int) -> dict[str, Any]:
    fan_code = (b80 >> 1) & 0x03
    crease_code = (b80 >> 6) & 0x03
    cut_trim_code = (b81 >> 4) & 0x03
    machine: dict[str, Any] = {
        "air_knife": "Enable" if (b80 & 0x01) else "Disable",
        "fan_register": FAN_REGISTER_NAMES.get(fan_code, f"Unknown (code {fan_code})"),
        "slitter_guide": "Enable" if (b80 & 0x10) else "Disable",
        "crease_depth": CREASE_DEPTH_NAMES.get(
            crease_code, f"Unknown (code {crease_code})"
        ),
        "speed": "Fast" if (b81 & 0x02) else "Slow",
        "cut_trim_setting": CUT_TRIM_NAMES.get(
            cut_trim_code, f"Unknown (code {cut_trim_code})"
        ),
        "auto_trail_cut": "Enable" if (b82 & 0x01) else "Disable",
        "side_blow_fan": "Off",
        "reg_mark": "Disable",
        "reg_mark_spec": "Standard",
    }
    need_raw_80 = (
        fan_code not in FAN_REGISTER_CODES
        or crease_code not in CREASE_DEPTH_CODES
        or bool(b80 & (0x08 | 0x20))
    )
    need_raw_81 = cut_trim_code not in CUT_TRIM_NAMES or bool(b81 & (0xFF ^ 0x32))
    need_raw_82 = bool(b82 & 0xFE)
    if need_raw_80:
        machine["raw_80"] = b80
    if need_raw_81:
        machine["raw_81"] = b81
    if need_raw_82:
        machine["raw_82"] = b82
    return machine


def encode_machine_bytes(machine: Mapping[str, Any] | None) -> tuple[int, int, int]:
    m = {**DEFAULT_MACHINE, **(dict(machine or {}))}
    if "raw_80" in m:
        b80 = int(m["raw_80"])
    else:
        air = m.get("air_knife")
        fan = m.get("fan_register")
        guide = m.get("slitter_guide")
        crease = m.get("crease_depth")
        if air not in MACHINE_ENUM_VALUES["air_knife"]:
            raise DuploFormatError(f"Unsupported air_knife value {air!r}.")
        if fan not in FAN_REGISTER_CODES:
            raise DuploFormatError(f"Unsupported fan_register value {fan!r}.")
        if guide not in MACHINE_ENUM_VALUES["slitter_guide"]:
            raise DuploFormatError(f"Unsupported slitter_guide value {guide!r}.")
        if crease not in CREASE_DEPTH_CODES:
            raise DuploFormatError(f"Unsupported crease_depth value {crease!r}.")
        b80 = (
            (1 if air == "Enable" else 0)
            | (FAN_REGISTER_CODES[fan] << 1)
            | ((1 if guide == "Enable" else 0) << 4)
            | (CREASE_DEPTH_CODES[crease] << 6)
        )
    if "raw_81" in m:
        b81 = int(m["raw_81"])
    else:
        speed = m.get("speed")
        cut_trim = m.get("cut_trim_setting")
        if speed not in {"Fast", "Slow"}:
            raise DuploFormatError(f"Unsupported speed value {speed!r}.")
        if cut_trim not in CUT_TRIM_CODES:
            raise DuploFormatError(f"Unsupported cut_trim_setting value {cut_trim!r}.")
        b81 = (1 if speed == "Fast" else 0) << 1
        b81 |= CUT_TRIM_CODES[cut_trim] << 4
    if "raw_82" in m:
        b82 = int(m["raw_82"])
    else:
        auto = m.get("auto_trail_cut")
        if auto not in MACHINE_ENUM_VALUES["auto_trail_cut"]:
            raise DuploFormatError(f"Unsupported auto_trail_cut value {auto!r}.")
        b82 = 1 if auto == "Enable" else 0
    for key, value in (("raw_80", b80), ("raw_81", b81), ("raw_82", b82)):
        if not (0 <= int(value) <= 0xFF):
            raise DuploFormatError(f"{key} must be a byte value.")
    return b80, b81, b82


# ── Duplo job model ────────────────────────────────────────────────────────────


@dataclass
class DuploSlot:
    slot: int
    module_code: int
    tool_left_flag: int = 0
    tool_right_flag: int = 0
    x: dict[str, int] = field(default_factory=dict)
    y: list[int] = field(default_factory=list)

    def __post_init__(self) -> None:
        keys = default_slot_x_keys(self.slot)
        self.x = {key: int(self.x.get(key, 0)) for key in keys}
        padded_y = list(self.y or [])
        self.y = [int(value) for value in padded_y[:24]] + [0] * max(
            0, 24 - len(padded_y)
        )

    @property
    def module_name(self) -> str:
        return module_name_for_code(self.slot, self.module_code)

    @property
    def tool_left(self) -> str:
        return tool_label_for_flag(self.slot, self.module_code, self.tool_left_flag)

    @property
    def tool_right(self) -> str:
        return tool_label_for_flag(self.slot, self.module_code, self.tool_right_flag)

    def to_dict(self) -> dict[str, Any]:
        return {
            "slot": self.slot,
            "module": self.module_name,
            "module_code": self.module_code,
            "tools": {"left": self.tool_left, "right": self.tool_right},
            "tool_flags": [self.tool_left_flag, self.tool_right_flag],
            "x": dict(self.x),
            "y": list(self.y),
        }

    def to_settings(self) -> dict[str, Any]:
        return {
            "module": self.module_name,
            "module_code": self.module_code,
            "tools": {"left": self.tool_left, "right": self.tool_right},
            "tool_flags": [self.tool_left_flag, self.tool_right_flag],
            "x": dict(self.x),
            "y": list(self.y),
        }


def default_slots() -> dict[int, DuploSlot]:
    slots: dict[int, DuploSlot] = {}
    for slot in (2, 3, 4):
        raw = default_slot_settings(slot)
        slots[slot] = DuploSlot(
            slot=slot,
            module_code=raw["module_code"],
            tool_left_flag=raw["tool_flags"][0],
            tool_right_flag=raw["tool_flags"][1],
            x=dict(raw["x"]),
            y=list(raw["y"]),
        )
    return slots


@dataclass
class DuploJob:
    """Decoded contents of a DC-646 696-byte job record."""

    task_number: int = 0
    lock: int = 0
    job_name: str = ""
    sheet_width_units: int = 0
    sheet_length_units: int = 0
    side_mark_units: int = 0
    lead_mark_units: int = 0
    slitter_slots: tuple[int, ...] = (0,) * DUPLO_MAX_SLITTERS
    transverse_cut_slots: tuple[int, ...] = (0,) * DUPLO_MAX_TRANSVERSE_CUTS
    crease_slots: tuple[int, ...] = (0,) * DUPLO_MAX_CREASES
    finished_width_units: int = 0
    finished_length_units: int = 0
    cards_across: int = 0
    cards_along: int = 0
    column_gutter_mask: int = 0
    row_gutter_mask: int = 0
    trim_margin_lead_units: int = 0
    trim_margin_right_units: int = 0
    duplicate_sheet_length_1_units: int = 0
    duplicate_sheet_length_2_units: int = 0
    flags_c0: int = DEFAULT_OPAQUE_FLAGS[0]
    flags_c1: int = DEFAULT_OPAQUE_FLAGS[1]
    machine: dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_MACHINE))
    fold: dict[str, Any] = field(
        default_factory=lambda: {
            "fold_type": DEFAULT_FOLD["fold_type"],
            "folds": list(DEFAULT_FOLD["folds"]),
        }
    )
    slots: dict[int, DuploSlot] = field(default_factory=default_slots)
    opaque_bytes: dict[int, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    unknown_fields: list[UnknownField] = field(default_factory=list)
    raw_record: bytes | None = field(default=None, repr=False, compare=False)

    # ── Convenience decoded views ──────────────────────────────────────────

    @property
    def job_number(self) -> int:
        return self.task_number

    @property
    def inner_slit_positions_units(self) -> tuple[int, ...]:
        return self.longitudinal_cut_units

    @property
    def longitudinal_cut_units(self) -> tuple[int, ...]:
        return tuple(sorted(value for value in self.slitter_slots if value))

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

    @property
    def air_knife(self) -> str:
        return str(self.machine.get("air_knife", DEFAULT_MACHINE["air_knife"]))

    @property
    def fan_register(self) -> str:
        return str(self.machine.get("fan_register", DEFAULT_MACHINE["fan_register"]))

    @property
    def slitter_guide(self) -> str:
        return str(self.machine.get("slitter_guide", DEFAULT_MACHINE["slitter_guide"]))

    @property
    def crease_depth(self) -> str:
        return str(self.machine.get("crease_depth", DEFAULT_MACHINE["crease_depth"]))

    @property
    def speed(self) -> str:
        return str(self.machine.get("speed", DEFAULT_MACHINE["speed"]))

    @property
    def cut_trim_setting(self) -> str:
        return str(
            self.machine.get("cut_trim_setting", DEFAULT_MACHINE["cut_trim_setting"])
        )

    @property
    def auto_trail_cut(self) -> str:
        return str(
            self.machine.get("auto_trail_cut", DEFAULT_MACHINE["auto_trail_cut"])
        )

    def _line_dict(
        self, units: int, orientation: str, *, channel: int | None = None
    ) -> dict[str, Any]:
        clean_pt = duplo_units_to_clean_points(units)
        payload: dict[str, Any] = {
            "units": units,
            "mm": round(duplo_units_to_mm(units), 1),
            "in": round(clean_pt / 72.0, 4),
            "raw_in": round(duplo_units_to_inches(units), 4),
            "orientation": orientation,
        }
        if channel is not None:
            payload["channel"] = channel
        return payload

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_name": self.job_name,
            "task_number": self.task_number,
            "job_number": self.task_number,
            "lock": self.lock,
            "side_mark_units": self.side_mark_units,
            "lead_mark_units": self.lead_mark_units,
            "marks": {
                "side_units": self.side_mark_units,
                "lead_units": self.lead_mark_units,
                "side_mm": round(duplo_units_to_mm(self.side_mark_units), 1),
                "lead_mm": round(duplo_units_to_mm(self.lead_mark_units), 1),
            },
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
                "column_gutter_mask": self.column_gutter_mask,
                "row_gutter_mask": self.row_gutter_mask,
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
            "slitter_slots": list(self.slitter_slots),
            "slitters": [
                self._line_dict(units, "longitudinal", channel=channel)
                for channel, units in enumerate(self.slitter_slots, start=1)
            ],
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
            "machine": dict(self.machine),
            "fold": {
                "fold_type": self.fold.get("fold_type", "No fold"),
                "folds": list(self.fold.get("folds", [0, 0, 0])),
            },
            "flags": {"c0": self.flags_c0, "c1": self.flags_c1},
            "slots": [
                self.slots[slot].to_dict() for slot in (2, 3, 4) if slot in self.slots
            ],
            "opaque": {
                f"0x{offset:03x}": value
                for offset, value in sorted(self.opaque_bytes.items())
            },
            "duplicate_sheet_length_units": [
                self.duplicate_sheet_length_1_units,
                self.duplicate_sheet_length_2_units,
            ],
            "unknown_fields": [item.to_dict() for item in self.unknown_fields],
            "warnings": list(self.warnings),
        }


# ── Reader ─────────────────────────────────────────────────────────────────────


def _validate_job_number(value: int, *, allow_empty: bool = False) -> int:
    if allow_empty and value == 0:
        return 0
    if not (DUPLO_MIN_TASK <= value <= DUPLO_MAX_TASK):
        raise DuploFormatError(
            f"Duplo job/task number {value!r} is outside the DC-646 range 1–250."
        )
    return int(value)


def _scan_unknown_bytes(
    raw: bytes, covered: set[int]
) -> tuple[dict[int, int], list[UnknownField]]:
    opaque: dict[int, int] = {}
    unknown: list[UnknownField] = []
    index = 0
    size = len(raw)
    while index < size:
        if index in covered or raw[index] == 0:
            index += 1
            continue
        start = index
        while index < size and index not in covered and raw[index] != 0:
            index += 1
        end = index
        chunk = raw[start:end]
        for offset, value in zip(range(start, end), chunk, strict=True):
            opaque[offset] = value
        unknown.append(
            UnknownField(
                offset=start,
                length=end - start,
                name="opaque_bytes",
                value=chunk.hex(),
                note=(
                    "Non-zero byte(s) outside the confirmed field map; preserved "
                    "verbatim on rewrite."
                ),
                nonzero=True,
            )
        )
    return opaque, unknown


def parse_duplo_record(
    data: bytes | bytearray | memoryview, *, allow_empty: bool = False
) -> DuploJob:
    """Parse one 696-byte PC Controller Duplo record."""
    if not isinstance(data, bytes | bytearray | memoryview):
        raise DuploFormatError("Uploaded .Jm646/.Am646 content must be bytes.")
    raw = bytes(data)
    if len(raw) != DUPLO_RECORD_SIZE:
        raise DuploFormatError(
            f"Expected a {DUPLO_RECORD_SIZE}-byte Duplo single-job record; "
            f"got {len(raw)} bytes."
        )

    header_words = [_u16(raw, offset) for offset in DUPLO_BLOCK_OFFSETS]
    if len(set(header_words)) != 1:
        raise DuploFormatError(
            "Duplo record job-number words at 0x000/0x0be/0x0fe/0x1bc/0x23a "
            f"do not match: {header_words}."
        )
    job_number = _validate_job_number(header_words[0], allow_empty=allow_empty)
    if allow_empty and job_number == 0:
        return DuploJob(
            task_number=0,
            flags_c0=0,
            flags_c1=0,
            machine={},
            fold={"fold_type": "", "folds": [0, 0, 0]},
            slots={},
            raw_record=raw,
        )

    covered: set[int] = set()
    warnings: list[str] = []

    def mark(start: int, length: int) -> None:
        for offset in range(start, min(DUPLO_RECORD_SIZE, start + length)):
            covered.add(offset)

    # Block starts + lock/geometry fields.
    for offset in DUPLO_BLOCK_OFFSETS:
        mark(offset, 2)
    mark(0x002, 2)
    mark(0x004, 4)
    mark(0x008, 2)
    mark(0x00A, 16)
    mark(0x01E, 50)
    mark(0x050, 40)
    mark(0x080, 3)

    lock = _u16(raw, 0x002)
    sheet_length_units = _u16(raw, 0x004)
    sheet_width_units = _u16(raw, 0x006)
    side_mark_units = raw[0x008]
    lead_mark_units = raw[0x009]
    slitter_slots = tuple(_u16(raw, 0x00A + index * 2) for index in range(8))
    transverse_cut_slots = tuple(
        _u16(raw, 0x01E + index * 2) for index in range(DUPLO_MAX_TRANSVERSE_CUTS)
    )
    crease_slots = tuple(
        _u16(raw, 0x050 + index * 2) for index in range(DUPLO_MAX_CREASES)
    )

    machine = decode_machine_bytes(raw[0x080], raw[0x081], raw[0x082])

    name_region = raw[DUPLO_NAME_OFFSET : DUPLO_NAME_OFFSET + DUPLO_NAME_BUFFER]
    name_bytes, _, _rest = name_region.partition(b"\x00")
    try:
        job_name = name_bytes.decode("ascii")
    except UnicodeDecodeError:
        job_name = name_bytes.decode("ascii", errors="replace")
        warnings.append("Job name contains non-ASCII bytes; decoded with replacement.")
    # Mark only the name text plus its NUL terminator as covered; any trailing
    # non-zero bytes are preserved through opaque_bytes.
    mark(DUPLO_NAME_OFFSET, min(len(name_bytes) + 1, DUPLO_NAME_BUFFER))
    if len(job_name) > DUPLO_MAX_JOB_NAME:
        warnings.append(
            f"Job name is {len(job_name)} chars (PC Controller manual maximum is "
            f"{DUPLO_MAX_JOB_NAME}); preserved as read."
        )

    # Block B.
    mark(0x0C0, 2)
    mark(0x0C2, 12)  # 0xC2..0xCD
    mark(0x0D0, 2)
    mark(0x0E6, 4)
    flags_c0 = raw[0x0C0]
    flags_c1 = raw[0x0C1]
    trim_margin_lead_units = _u16(raw, 0x0C2)
    trim_margin_right_units = _u16(raw, 0x0C4)
    finished_width_units = _u16(raw, 0x0C6)
    finished_length_units = _u16(raw, 0x0C8)
    cards_across = raw[0x0CA]
    cards_along = raw[0x0CB]
    column_gutter_mask = raw[0x0CC]
    row_gutter_mask = raw[0x0D0]
    duplicate_sheet_length_1_units = _u16(raw, 0x0E6)
    duplicate_sheet_length_2_units = _u16(raw, 0x0E8)

    # Blocks C/D/E — Slot2/3/4 modules.
    slots: dict[int, DuploSlot] = {}
    for slot_number, start in SLOT_BLOCK_OFFSETS.items():
        module_code = _u16(raw, start + 2)
        tool_left_flag = raw[start + 4]
        tool_right_flag = raw[start + 5]
        mark(start, 6)
        covered.update(_known_offsets_for_slot(start, slot_number, module_code))
        x_values, y_values = _decode_patterns(raw, start, slot_number, module_code)
        slots[slot_number] = DuploSlot(
            slot=slot_number,
            module_code=module_code,
            tool_left_flag=tool_left_flag,
            tool_right_flag=tool_right_flag,
            x=x_values,
            y=y_values,
        )

    opaque_bytes, unknown_fields = _scan_unknown_bytes(raw, covered)
    warnings.extend(
        [
            "Task/job number is the repeated word at 0x000/0x0BE/0x0FE/0x1BC/0x23A.",
            "Bleed and barcode placement are not encoded in .Jm646.",
            "Fold Type/Fold1-3, Side Blow Fan, REG. Mark/Spec, Cut26-30 and "
            "Slot4 X/Y fields were not exercised by the ground-truth records; "
            "their binary encoding is unconfirmed.",
        ]
    )

    return DuploJob(
        task_number=job_number,
        lock=lock,
        job_name=job_name,
        sheet_width_units=sheet_width_units,
        sheet_length_units=sheet_length_units,
        side_mark_units=side_mark_units,
        lead_mark_units=lead_mark_units,
        slitter_slots=slitter_slots,
        transverse_cut_slots=transverse_cut_slots,
        crease_slots=crease_slots,
        finished_width_units=finished_width_units,
        finished_length_units=finished_length_units,
        cards_across=cards_across,
        cards_along=cards_along,
        column_gutter_mask=column_gutter_mask,
        row_gutter_mask=row_gutter_mask,
        trim_margin_lead_units=trim_margin_lead_units,
        trim_margin_right_units=trim_margin_right_units,
        duplicate_sheet_length_1_units=duplicate_sheet_length_1_units,
        duplicate_sheet_length_2_units=duplicate_sheet_length_2_units,
        flags_c0=flags_c0,
        flags_c1=flags_c1,
        machine=machine,
        fold={"fold_type": "No fold", "folds": [0, 0, 0]},
        slots=slots,
        opaque_bytes=opaque_bytes,
        warnings=warnings,
        unknown_fields=unknown_fields,
        raw_record=raw,
    )


def parse_duplo_file(data: bytes | bytearray | memoryview) -> DuploJob:
    """Parse a 696-byte ``.Jm646`` single-job file (or one Am646 record)."""
    return parse_duplo_record(data, allow_empty=False)


read_duplo_file = parse_duplo_file


def parse_am646_file(data: bytes | bytearray | memoryview) -> list[DuploJob]:
    """Parse an ``.Am646`` multi-record file into 696-byte DuploJob records."""
    if not isinstance(data, bytes | bytearray | memoryview):
        raise DuploFormatError("Uploaded .Am646 content must be bytes.")
    raw = bytes(data)
    if not raw or len(raw) % DUPLO_RECORD_SIZE != 0:
        raise DuploFormatError(
            f"Expected an .Am646 file made of 696-byte records; got {len(raw)} bytes."
        )
    return [
        parse_duplo_record(raw[index : index + DUPLO_RECORD_SIZE], allow_empty=True)
        for index in range(0, len(raw), DUPLO_RECORD_SIZE)
    ]


read_am646_file = parse_am646_file


def parse_am646_jobs(data: bytes | bytearray | memoryview) -> list[DuploJob]:
    """Return only the populated (job number 1-250) records in an .Am646."""
    return [job for job in parse_am646_file(data) if job.task_number]


# ── Writer ─────────────────────────────────────────────────────────────────────


def _write_slot_patterns(
    buffer: bytearray, job: DuploJob, slot: DuploSlot, start: int
) -> None:
    offsets = _pattern_offsets(slot.slot, slot.module_code)
    for key, rel in offsets.items():
        if key.startswith("Y"):
            value = slot.y[int(key[1:]) - 1]
        else:
            value = slot.x.get(key, 0)
        _put_u16(buffer, start + rel, int(value), f"slot{slot.slot}_{key}")


def _build_record_bytes(job: DuploJob) -> bytes:
    if job.raw_record is not None and len(job.raw_record) == DUPLO_RECORD_SIZE:
        buffer = bytearray(job.raw_record)
    else:
        buffer = bytearray(DUPLO_RECORD_SIZE)

    if job.task_number:
        _validate_job_number(job.task_number)
    for offset in DUPLO_BLOCK_OFFSETS:
        _put_u16(buffer, offset, job.task_number, "job_number")
    _put_u16(buffer, 0x002, job.lock, "lock")
    _put_u16(buffer, 0x004, job.sheet_length_units, "sheet_length_units")
    _put_u16(buffer, 0x006, job.sheet_width_units, "sheet_width_units")
    _put_u8(buffer, 0x008, job.side_mark_units, "side_mark_units")
    _put_u8(buffer, 0x009, job.lead_mark_units, "lead_mark_units")
    slitters = _fixed_slots(
        job.slitter_slots,
        DUPLO_MAX_SLITTERS,
        name="slitter_slots",
        allow_empty=True,
    )
    for index, value in enumerate(slitters):
        _put_u16(buffer, 0x00A + index * 2, value, f"slitter_slots[{index}]")
    cuts = _fixed_slots(
        job.transverse_cut_slots,
        DUPLO_MAX_TRANSVERSE_CUTS,
        name="transverse_cut_slots",
    )
    for index, value in enumerate(cuts):
        _put_u16(buffer, 0x01E + index * 2, value, f"transverse_cut_slots[{index}]")
    creases = _fixed_slots(job.crease_slots, DUPLO_MAX_CREASES, name="crease_slots")
    for index, value in enumerate(creases):
        _put_u16(buffer, 0x050 + index * 2, value, f"crease_slots[{index}]")

    b80, b81, b82 = encode_machine_bytes(job.machine)
    _put_u8(buffer, 0x080, b80, "machine_flags_80")
    _put_u8(buffer, 0x081, b81, "machine_flags_81")
    _put_u8(buffer, 0x082, b82, "auto_trail_cut")

    try:
        name_bytes = job.job_name.encode("ascii")
    except UnicodeEncodeError as exc:
        raise DuploFormatError("Duplo job name must be ASCII.") from exc
    if len(name_bytes) > DUPLO_NAME_BUFFER:
        raise DuploFormatError(
            f"Duplo job name is {len(name_bytes)} bytes; buffer holds "
            f"{DUPLO_NAME_BUFFER}."
        )
    buffer[DUPLO_NAME_OFFSET : DUPLO_NAME_OFFSET + DUPLO_NAME_BUFFER] = (
        b"\x00" * DUPLO_NAME_BUFFER
    )
    buffer[DUPLO_NAME_OFFSET : DUPLO_NAME_OFFSET + len(name_bytes)] = name_bytes

    _put_u8(buffer, 0x0C0, job.flags_c0, "flags_c0")
    _put_u8(buffer, 0x0C1, job.flags_c1, "flags_c1")
    _put_u16(buffer, 0x0C2, job.trim_margin_lead_units, "trim_margin_lead_units")
    _put_u16(buffer, 0x0C4, job.trim_margin_right_units, "trim_margin_right_units")
    _put_u16(buffer, 0x0C6, job.finished_width_units, "finished_width_units")
    _put_u16(buffer, 0x0C8, job.finished_length_units, "finished_length_units")
    _put_u8(buffer, 0x0CA, job.cards_across, "cards_across")
    _put_u8(buffer, 0x0CB, job.cards_along, "cards_along")
    _put_u8(buffer, 0x0CC, job.column_gutter_mask, "column_gutter_mask")
    _put_u8(buffer, 0x0D0, job.row_gutter_mask, "row_gutter_mask")
    _put_u16(
        buffer,
        0x0E6,
        job.duplicate_sheet_length_1_units,
        "duplicate_sheet_length_1",
    )
    _put_u16(
        buffer,
        0x0E8,
        job.duplicate_sheet_length_2_units,
        "duplicate_sheet_length_2",
    )

    slots = job.slots or {}
    for slot_number, start in SLOT_BLOCK_OFFSETS.items():
        slot = slots.get(slot_number)
        if slot is None:
            slot = default_slots()[slot_number]
        _put_u16(buffer, start, job.task_number, "slot_job_number")
        _put_u16(buffer, start + 2, slot.module_code, "slot_module_code")
        _put_u8(buffer, start + 4, slot.tool_left_flag, "slot_tool_left")
        _put_u8(buffer, start + 5, slot.tool_right_flag, "slot_tool_right")
        _write_slot_patterns(buffer, job, slot, start)

    for offset, value in sorted(job.opaque_bytes.items()):
        _put_u8(buffer, offset, value, f"opaque_bytes[0x{offset:03x}]")
    return bytes(buffer)


def serialize_duplo_job(job: DuploJob) -> bytes:
    """Serialize one DuploJob into the 696-byte PC Controller layout.

    Unknown/opaque bytes from the parsed record (or ``opaque_bytes``) are
    preserved verbatim.
    """
    if job.task_number == 0 and job.raw_record is not None:
        if len(job.raw_record) != DUPLO_RECORD_SIZE:
            raise DuploFormatError("raw_record must be 696 bytes.")
        return bytes(job.raw_record)
    return _build_record_bytes(job)


write_duplo_job = serialize_duplo_job
serialize_duplo_record = serialize_duplo_job


def serialize_am646_file(
    jobs: list[DuploJob], *, record_count: int | None = None
) -> bytes:
    """Serialize records into an ``.Am646`` multi-record database file."""
    jobs_list = list(jobs)
    if not jobs_list:
        raise DuploFormatError("At least one DuploJob is required.")
    max_slot = max((job.task_number for job in jobs_list), default=0)
    count = record_count if record_count is not None else max(len(jobs_list), max_slot)
    if count < 1:
        raise DuploFormatError("record_count must be at least 1.")
    records: dict[int, DuploJob] = {}
    for index, job in enumerate(jobs_list):
        slot = job.task_number if job.task_number else index + 1
        if not (1 <= slot <= count):
            raise DuploFormatError(
                f"Duplo job number {slot} is outside the {count}-record file."
            )
        if slot in records:
            raise DuploFormatError(f"Duplicate Duplo job number {slot}.")
        records[slot] = job
    output = bytearray(count * DUPLO_RECORD_SIZE)
    for slot, job in sorted(records.items()):
        if job.task_number == 0:
            continue
        record = serialize_duplo_job(job)
        output[(slot - 1) * DUPLO_RECORD_SIZE : slot * DUPLO_RECORD_SIZE] = record
    return bytes(output)


write_am646_file = serialize_am646_file


# ── duplo_settings JSON validation/normalization ───────────────────────────────


def _require_mapping(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise DuploFormatError(f"{name} must be a JSON object.")
    return dict(value)


def _validate_int(
    value: Any,
    name: str,
    *,
    minimum: int = 0,
    maximum: int = 0xFFFF,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise DuploFormatError(f"{name} must be an integer, got {value!r}.")
    if not (minimum <= value <= maximum):
        raise DuploFormatError(
            f"{name}={value} must be between {minimum} and {maximum}."
        )
    return int(value)


def _normalize_machine_settings(raw: Any) -> dict[str, Any]:
    machine = _require_mapping(raw, "duplo_settings.machine")
    allowed = set(DEFAULT_MACHINE) | {"raw_80", "raw_81", "raw_82"}
    unknown_keys = sorted(set(machine) - allowed)
    if unknown_keys:
        raise DuploFormatError(
            "Unknown duplo_settings.machine key(s): " + ", ".join(unknown_keys)
        )
    result: dict[str, Any] = {}
    for key, default in DEFAULT_MACHINE.items():
        value = machine.get(key, default)
        is_unknown_code = (
            isinstance(value, str)
            and value.startswith("Unknown (code ")
            and value.endswith(")")
        )
        raw_key = {"80": "raw_80", "81": "raw_81", "82": "raw_82"}.get(
            {
                "air_knife": "80",
                "fan_register": "80",
                "slitter_guide": "80",
                "crease_depth": "80",
                "speed": "81",
                "cut_trim_setting": "81",
                "auto_trail_cut": "82",
                "side_blow_fan": "80",
                "reg_mark": "81",
                "reg_mark_spec": "81",
            }.get(key, ""),
            "",
        )
        if is_unknown_code and raw_key in machine:
            result[key] = value
            continue
        if not isinstance(value, str) or value not in MACHINE_ENUM_VALUES[key]:
            raise DuploFormatError(f"Unsupported machine.{key} value {value!r}.")
        if key in MACHINE_FIXED_DEFAULTS and value != MACHINE_FIXED_DEFAULTS[key]:
            raise DuploFormatError(
                f"machine.{key}={value!r} is not confirmed in the .Jm646 "
                f"ground truth (only {MACHINE_FIXED_DEFAULTS[key]!r} is known)."
            )
        result[key] = value
    for key in ("raw_80", "raw_81", "raw_82"):
        if key in machine:
            result[key] = _validate_int(machine[key], f"machine.{key}", maximum=255)
    return result


def _normalize_slot_settings(slot: int, raw: Any) -> dict[str, Any]:
    data = _require_mapping(raw, f"duplo_settings.slots.{slot}")
    allowed = {"module", "module_code", "tools", "tool_flags", "x", "y"}
    unknown_keys = sorted(set(data) - allowed)
    if unknown_keys:
        raise DuploFormatError(
            f"Unknown duplo_settings.slots.{slot} key(s): " + ", ".join(unknown_keys)
        )
    default = default_slot_settings(slot)
    module_code_value = data.get("module_code", default["module_code"])
    module_code = _validate_int(
        module_code_value, f"slots.{slot}.module_code", maximum=0xFFFF
    )
    if module_code not in SLOT_MODULE_CODES.get(slot, {}):
        # Keep unknown raw codes from parsed records; label from code.
        module_name = module_name_for_code(slot, module_code)
    else:
        module_name = module_name_for_code(slot, module_code)
    if "module" in data:
        provided = str(data.get("module") or "").strip()
        if provided:
            if provided != module_name:
                # Allow explicit name only when consistent with code (or derive
                # code when only name was provided).
                if "module_code" not in data:
                    module_code = module_code_for_name(slot, provided)
                    module_name = module_name_for_code(slot, module_code)
                else:
                    raise DuploFormatError(
                        f"Slot {slot} module {provided!r} disagrees with "
                        f"module_code {module_code}."
                    )
    flags_raw = data.get("tool_flags")
    if flags_raw is not None:
        if not isinstance(flags_raw, list | tuple) or len(flags_raw) != 2:
            raise DuploFormatError(f"slots.{slot}.tool_flags must be [left, right].")
        flags = [
            _validate_int(flags_raw[0], f"slots.{slot}.tool_flags[0]", maximum=1),
            _validate_int(flags_raw[1], f"slots.{slot}.tool_flags[1]", maximum=1),
        ]
    else:
        flags = list(default["tool_flags"])
    tools_raw = data.get("tools")
    if tools_raw is not None:
        tools = _require_mapping(tools_raw, f"slots.{slot}.tools")
        unknown_tools = sorted(set(tools) - {"left", "right"})
        if unknown_tools:
            raise DuploFormatError(
                f"Unknown slots.{slot}.tools key(s): " + ", ".join(unknown_tools)
            )
        left_label = tools.get("left")
        right_label = tools.get("right")
        if "tool_flags" not in data:
            if left_label is not None:
                flags[0] = tool_flag_for_label(left_label)
            if right_label is not None:
                flags[1] = tool_flag_for_label(right_label)
        else:
            if left_label is not None:
                label_flag = tool_flag_for_label(left_label)
                if left_label not in {"N/A", "Perf.", "Micro"}:
                    raise DuploFormatError(
                        f"Unsupported slot {slot} left tool {left_label!r}."
                    )
                if label_flag != flags[0] and not (
                    flags[0] == 0 and left_label == "N/A"
                ):
                    raise DuploFormatError(
                        f"Slot {slot} left tool {left_label!r} disagrees with "
                        f"tool_flags[0]={flags[0]}."
                    )
            if right_label is not None:
                label_flag = tool_flag_for_label(right_label)
                if right_label not in {"N/A", "Perf.", "Micro"}:
                    raise DuploFormatError(
                        f"Unsupported slot {slot} right tool {right_label!r}."
                    )
                if label_flag != flags[1] and not (
                    flags[1] == 0 and right_label == "N/A"
                ):
                    raise DuploFormatError(
                        f"Slot {slot} right tool {right_label!r} disagrees with "
                        f"tool_flags[1]={flags[1]}."
                    )
    expected_labels = {
        "left": tool_label_for_flag(slot, module_code, flags[0]),
        "right": tool_label_for_flag(slot, module_code, flags[1]),
    }
    if tools_raw is not None:
        # Prefer the CSV-facing labels when they are compatible (Perf. vs N/A).
        for side in ("left", "right"):
            provided = tools.get(side)
            if provided is not None:
                if side == "left":
                    flags[0] = tool_flag_for_label(provided)
                else:
                    flags[1] = tool_flag_for_label(provided)
                expected_labels[side] = str(provided)

    keys = default_slot_x_keys(slot)
    x_raw = data.get("x")
    x_values = dict.fromkeys(keys, 0)
    if x_raw is not None:
        if isinstance(x_raw, Mapping):
            unknown_x = sorted(set(x_raw) - set(keys))
            if unknown_x:
                raise DuploFormatError(
                    f"Unknown slots.{slot}.x key(s): " + ", ".join(unknown_x)
                )
            for key, value in x_raw.items():
                x_values[key] = _validate_int(
                    value, f"slots.{slot}.x.{key}", maximum=0xFFFF
                )
        elif isinstance(x_raw, list | tuple):
            if len(x_raw) > len(keys):
                raise DuploFormatError(
                    f"slots.{slot}.x supports at most {len(keys)} values."
                )
            for key, value in zip(keys, x_raw, strict=False):
                x_values[key] = _validate_int(
                    value, f"slots.{slot}.x.{key}", maximum=0xFFFF
                )
        else:
            raise DuploFormatError(f"slots.{slot}.x must be an object or list.")

    y_raw = data.get("y")
    y_values = [0] * len(Y_KEYS)
    if y_raw is not None:
        if isinstance(y_raw, Mapping):
            unknown_y = sorted(set(y_raw) - set(Y_KEYS))
            if unknown_y:
                raise DuploFormatError(
                    f"Unknown slots.{slot}.y key(s): " + ", ".join(unknown_y)
                )
            for key in Y_KEYS:
                if key in y_raw:
                    y_values[int(key[1:]) - 1] = _validate_int(
                        y_raw[key], f"slots.{slot}.y.{key}", maximum=0xFFFF
                    )
        elif isinstance(y_raw, list | tuple):
            if len(y_raw) > len(Y_KEYS):
                raise DuploFormatError(
                    f"slots.{slot}.y supports at most {len(Y_KEYS)} values."
                )
            for index, value in enumerate(y_raw):
                y_values[index] = _validate_int(
                    value, f"slots.{slot}.y[{index}]", maximum=0xFFFF
                )
        else:
            raise DuploFormatError(f"slots.{slot}.y must be an object or list.")

    supported = _pattern_offsets(slot, module_code)
    unsupported_nonzero = [
        key
        for key, value in x_values.items()
        if value and key not in supported and not key.startswith("Y")
    ] + [
        f"Y{index + 1}"
        for index, value in enumerate(y_values)
        if value and f"Y{index + 1}" not in supported
    ]
    if unsupported_nonzero:
        raise DuploFormatError(
            f"Slot {slot} module {module_name!r} pattern field(s) "
            f"{', '.join(unsupported_nonzero[:6])} are not confirmed in the "
            ".Jm646 layout."
        )

    return {
        "module": module_name,
        "module_code": module_code,
        "tools": {
            "left": expected_labels["left"],
            "right": expected_labels["right"],
        },
        "tool_flags": flags,
        "x": x_values,
        "y": y_values,
    }


def _normalize_opaque(raw: Any) -> dict[str, int]:
    data = _require_mapping(raw, "duplo_settings.opaque")
    result: dict[str, int] = {}
    for key, value in data.items():
        if isinstance(key, str):
            text = key.strip().lower()
            try:
                offset = int(text, 16) if text.startswith("0x") else int(text)
            except ValueError as exc:
                raise DuploFormatError(
                    f"duplo_settings.opaque key {key!r} is not a byte offset."
                ) from exc
        elif isinstance(key, int) and not isinstance(key, bool):
            offset = key
        else:
            raise DuploFormatError(
                f"duplo_settings.opaque key {key!r} is not a byte offset."
            )
        offset = _validate_int(
            offset, "opaque offset", minimum=0, maximum=DUPLO_RECORD_SIZE - 1
        )
        result[f"0x{offset:03x}"] = _validate_int(
            value, f"opaque[0x{offset:03x}]", maximum=255
        )
    return result


def validate_duplo_settings(raw: Any) -> dict[str, Any]:
    """Validate and normalize a CutterProfile ``duplo_settings`` JSON object."""
    if raw in (None, ""):
        return {}
    data = _require_mapping(raw, "duplo_settings")
    allowed = {
        "version",
        "job_name",
        "lock",
        "side_mark_units",
        "lead_mark_units",
        "flags",
        "fold",
        "machine",
        "slots",
        "opaque",
        "slitters",
        "cuts",
        "creases",
    }
    unknown_keys = sorted(set(data) - allowed)
    if unknown_keys:
        raise DuploFormatError(
            "Unknown duplo_settings key(s): " + ", ".join(unknown_keys)
        )
    result: dict[str, Any] = {"version": 1}
    if "version" in data:
        if data["version"] != 1:
            raise DuploFormatError("duplo_settings.version must be 1.")
    if "job_name" in data:
        name = data["job_name"]
        if not isinstance(name, str):
            raise DuploFormatError("duplo_settings.job_name must be a string.")
        try:
            encoded = name.encode("ascii")
        except UnicodeEncodeError as exc:
            raise DuploFormatError("duplo_settings.job_name must be ASCII.") from exc
        if len(encoded) > DUPLO_NAME_BUFFER:
            raise DuploFormatError(
                f"duplo_settings.job_name is {len(encoded)} bytes; maximum "
                f"{DUPLO_NAME_BUFFER}."
            )
        result["job_name"] = name
    if "lock" in data:
        result["lock"] = _validate_int(data["lock"], "duplo_settings.lock")
    if "side_mark_units" in data:
        result["side_mark_units"] = _validate_int(
            data["side_mark_units"], "duplo_settings.side_mark_units", maximum=255
        )
    if "lead_mark_units" in data:
        result["lead_mark_units"] = _validate_int(
            data["lead_mark_units"], "duplo_settings.lead_mark_units", maximum=255
        )
    if "flags" in data:
        flags = _require_mapping(data["flags"], "duplo_settings.flags")
        unknown_flags = sorted(set(flags) - {"c0", "c1"})
        if unknown_flags:
            raise DuploFormatError(
                "Unknown duplo_settings.flags key(s): " + ", ".join(unknown_flags)
            )
        result["flags"] = {
            "c0": _validate_int(
                flags.get("c0", DEFAULT_FLAGS["c0"]),
                "duplo_settings.flags.c0",
                maximum=255,
            ),
            "c1": _validate_int(
                flags.get("c1", DEFAULT_FLAGS["c1"]),
                "duplo_settings.flags.c1",
                maximum=255,
            ),
        }
    if "fold" in data:
        fold = _require_mapping(data["fold"], "duplo_settings.fold")
        unknown_fold = sorted(set(fold) - {"fold_type", "folds"})
        if unknown_fold:
            raise DuploFormatError(
                "Unknown duplo_settings.fold key(s): " + ", ".join(unknown_fold)
            )
        fold_type = fold.get("fold_type", DEFAULT_FOLD["fold_type"])
        if not isinstance(fold_type, str) or not fold_type.strip():
            raise DuploFormatError("duplo_settings.fold.fold_type must be text.")
        if fold_type.strip().lower() not in {"no fold", "none"}:
            raise DuploFormatError(
                f"Fold type {fold_type!r} is not confirmed in the .Jm646 "
                "ground truth (only 'No fold' is known)."
            )
        folds_raw = fold.get("folds", [0, 0, 0])
        if not isinstance(folds_raw, list | tuple) or len(folds_raw) > 3:
            raise DuploFormatError(
                "duplo_settings.fold.folds must contain at most 3 values."
            )
        folds = [
            _validate_int(value, f"duplo_settings.fold.folds[{index}]")
            for index, value in enumerate(folds_raw)
        ] + [0] * (3 - len(folds_raw))
        if any(folds):
            raise DuploFormatError(
                "Non-zero fold positions are not confirmed in the .Jm646 ground truth."
            )
        result["fold"] = {"fold_type": "No fold", "folds": folds}
    if "machine" in data:
        result["machine"] = _normalize_machine_settings(data["machine"])
    if "slots" in data:
        slots_raw = _require_mapping(data["slots"], "duplo_settings.slots")
        allowed_slots = {"2", "3", "4"}
        unknown_slots = sorted(set(slots_raw) - allowed_slots)
        if unknown_slots:
            raise DuploFormatError(
                "Unknown duplo_settings.slots key(s): " + ", ".join(unknown_slots)
            )
        result["slots"] = {
            slot_key: _normalize_slot_settings(int(slot_key), slot_raw)
            for slot_key, slot_raw in slots_raw.items()
        }
    if "opaque" in data:
        result["opaque"] = _normalize_opaque(data["opaque"])
    if "slitters" in data:
        slitters = _fixed_slots(
            data["slitters"], DUPLO_MAX_SLITTERS, name="duplo_settings.slitters"
        )
        result["slitters"] = list(slitters)
    if "cuts" in data:
        cuts = _fixed_slots(
            data["cuts"], DUPLO_MAX_TRANSVERSE_CUTS, name="duplo_settings.cuts"
        )
        result["cuts"] = list(cuts)
    if "creases" in data:
        creases = _fixed_slots(
            data["creases"], DUPLO_MAX_CREASES, name="duplo_settings.creases"
        )
        result["creases"] = list(creases)
    return result


def merged_duplo_settings(raw: Any = None) -> dict[str, Any]:
    """Return validated settings with canonical defaults filled in."""
    validated = validate_duplo_settings(raw)
    merged: dict[str, Any] = {
        "version": 1,
        "job_name": validated.get("job_name"),
        "lock": validated.get("lock", 0),
        "side_mark_units": validated.get("side_mark_units", 0),
        "lead_mark_units": validated.get("lead_mark_units", 0),
        "flags": dict(validated.get("flags", DEFAULT_FLAGS)),
        "fold": {
            "fold_type": validated.get("fold", {}).get(
                "fold_type", DEFAULT_FOLD["fold_type"]
            ),
            "folds": list(
                validated.get("fold", {}).get("folds", DEFAULT_FOLD["folds"])
            ),
        },
        "machine": {
            **DEFAULT_MACHINE,
            **dict(validated.get("machine", {})),
        },
        "slots": {
            str(slot): validated.get("slots", {}).get(
                str(slot), default_slot_settings(slot)
            )
            for slot in (2, 3, 4)
        },
        "opaque": dict(validated.get("opaque", {})),
    }
    for key in ("slitters", "cuts", "creases"):
        if key in validated:
            merged[key] = list(validated[key])
    return merged


def duplo_settings_from_job(job: DuploJob) -> dict[str, Any]:
    """Return the full validated duplo_settings JSON for *job*."""
    slots: dict[str, Any] = {}
    for slot in (2, 3, 4):
        slot_obj = job.slots.get(slot) or default_slots()[slot]
        slots[str(slot)] = slot_obj.to_settings()
    return {
        "version": 1,
        "job_name": job.job_name,
        "lock": job.lock,
        "side_mark_units": job.side_mark_units,
        "lead_mark_units": job.lead_mark_units,
        "flags": {"c0": job.flags_c0, "c1": job.flags_c1},
        "fold": {
            "fold_type": job.fold.get("fold_type", "No fold"),
            "folds": list(job.fold.get("folds", [0, 0, 0])),
        },
        "machine": dict(job.machine),
        "slots": slots,
        "slitters": list(job.slitter_slots),
        "cuts": list(job.transverse_cut_slots),
        "creases": list(job.crease_slots),
        "opaque": {
            f"0x{offset:03x}": value
            for offset, value in sorted(job.opaque_bytes.items())
        },
    }


# ── Profile ↔ job conversion ───────────────────────────────────────────────────


def _slots_from_settings(settings: Mapping[str, Any]) -> dict[int, DuploSlot]:
    slots: dict[int, DuploSlot] = {}
    for slot_number in (2, 3, 4):
        raw = settings.get("slots", {}).get(
            str(slot_number), default_slot_settings(slot_number)
        )
        flags = raw.get("tool_flags", DEFAULT_TOOL_FLAGS[slot_number])
        slots[slot_number] = DuploSlot(
            slot=slot_number,
            module_code=int(raw["module_code"]),
            tool_left_flag=int(flags[0]),
            tool_right_flag=int(flags[1]),
            x=dict(raw.get("x", {})),
            y=list(raw.get("y", [])),
        )
    return slots


def _opaque_from_settings(settings: Mapping[str, Any]) -> dict[int, int]:
    result: dict[int, int] = {}
    for key, value in dict(settings.get("opaque", {})).items():
        result[int(str(key), 16)] = int(value)
    return result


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

    warnings = list(validation.warnings)
    settings = merged_duplo_settings(getattr(profile, "duplo_settings", None) or {})
    explicit_job_name = "job_name" in (getattr(profile, "duplo_settings", None) or {})

    if job_name is not None:
        name = str(job_name).strip() or layout.job_name
        try:
            name.encode("ascii")
        except UnicodeEncodeError as exc:
            raise DuploGeometryError("Duplo job name must be ASCII.") from exc
        if len(name) > DUPLO_MAX_JOB_NAME:
            name = name[:DUPLO_MAX_JOB_NAME]
            warnings.append(
                f"Job name truncated to {DUPLO_MAX_JOB_NAME} chars for .Jm646."
            )
    elif explicit_job_name:
        name = str(settings.get("job_name") or "")
        try:
            name.encode("ascii")
        except UnicodeEncodeError as exc:
            raise DuploGeometryError("Duplo job name must be ASCII.") from exc
    else:
        name = layout.job_name.strip() or layout.job_name
        try:
            name.encode("ascii")
        except UnicodeEncodeError as exc:
            raise DuploGeometryError("Duplo job name must be ASCII.") from exc
        if len(name) > DUPLO_MAX_JOB_NAME:
            name = name[:DUPLO_MAX_JOB_NAME]
            warnings.append(
                f"Job name truncated to {DUPLO_MAX_JOB_NAME} chars for .Jm646."
            )
    if len(name) > DUPLO_NAME_BUFFER:
        raise DuploGeometryError(
            f"Duplo job name is {len(name)} chars; buffer holds {DUPLO_NAME_BUFFER}."
        )

    if layout.perforation_lines:
        raise DuploGeometryError(
            "Cannot generate .Jm646 with perforation_lines: optional-module "
            "perforation fields are not confirmed in the grounded format; use "
            "duplo_settings slot module/pattern fields instead."
        )

    # Geometry-derived line arrays (with exact overrides from duplo_settings).
    derived_slitters = tuple(layout.slitter_slot_units)
    derived_cuts = tuple(
        points_to_duplo_units(position)
        for position in layout.transverse_cut_positions_pt
    )
    derived_creases = tuple(
        points_to_duplo_units(position) for position in layout.crease_positions_pt
    )
    slitter_slots = (
        tuple(settings["slitters"]) if "slitters" in settings else derived_slitters
    )
    transverse_cut_slots = (
        tuple(settings["cuts"]) if "cuts" in settings else derived_cuts
    )
    crease_slots = (
        tuple(settings["creases"]) if "creases" in settings else derived_creases
    )
    if "slitters" in settings and tuple(settings["slitters"]) != derived_slitters:
        warnings.append(
            "duplo_settings.slitters differs from geometry-derived Slitter slots; "
            "using duplo_settings."
        )
    if (
        "cuts" in settings
        and tuple(settings["cuts"][: len(derived_cuts)]) != derived_cuts
    ):
        # Settings cuts are padded to 25 words, so compare trimmed.
        warnings.append(
            "duplo_settings.cuts differs from geometry-derived Cut slots; "
            "using duplo_settings."
        )
    if (
        "creases" in settings
        and tuple(settings["creases"][: len(derived_creases)]) != derived_creases
    ):
        warnings.append(
            "duplo_settings.creases differs from geometry-derived Crease slots; "
            "using duplo_settings."
        )

    slots = _slots_from_settings(settings)
    machine = dict(settings.get("machine", DEFAULT_MACHINE))
    fold = dict(settings.get("fold", DEFAULT_FOLD))
    flags = settings.get("flags", DEFAULT_FLAGS)
    opaque_bytes = _opaque_from_settings(settings)

    warnings.append(
        "Generated .Jm646 record; validate in PC Controller and on the DC-646 "
        "before production reliance. Bleed and barcode placement are not encoded."
    )

    return DuploJob(
        task_number=layout_task,
        lock=int(settings.get("lock", 0)),
        job_name=name,
        sheet_width_units=layout.sheet_width_units,
        sheet_length_units=layout.sheet_length_units,
        side_mark_units=int(settings.get("side_mark_units", 0)),
        lead_mark_units=int(settings.get("lead_mark_units", 0)),
        slitter_slots=tuple(slitter_slots),
        transverse_cut_slots=tuple(transverse_cut_slots),
        crease_slots=tuple(crease_slots),
        finished_width_units=layout.cut_width_units or 0,
        finished_length_units=layout.cut_height_units or 0,
        cards_across=layout.columns,
        cards_along=layout.rows,
        column_gutter_mask=layout.column_gutter_mask,
        row_gutter_mask=layout.row_gutter_mask,
        trim_margin_lead_units=layout.trim_margin_lead_units,
        trim_margin_right_units=(
            int(slitter_slots[0])
            if slitter_slots and int(slitter_slots[0])
            else layout.trim_margin_right_units
        ),
        duplicate_sheet_length_1_units=layout.sheet_length_units,
        duplicate_sheet_length_2_units=layout.sheet_length_units,
        flags_c0=int(flags.get("c0", DEFAULT_FLAGS["c0"])),
        flags_c1=int(flags.get("c1", DEFAULT_FLAGS["c1"])),
        machine=machine,
        fold=fold,
        slots=slots,
        opaque_bytes=opaque_bytes,
        warnings=warnings,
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


# ── .Jm646/.Am646 → CutterProfile conversion ──────────────────────────────────


def _nonzero_sorted(values: Any) -> list[int]:
    return sorted(value for value in values if value)


def _gaps_from_positions(
    positions: list[int], mask: int, boundary_count: int, *, name: str
) -> list[int]:
    gaps: list[int] = []
    cursor = 0
    for boundary in range(max(0, boundary_count - 1)):
        if mask & (1 << boundary):
            if cursor + 1 >= len(positions):
                raise DuploGeometryError(
                    f"{name} gutter mask expects a line pair at boundary "
                    f"{boundary}, but only {len(positions)} line(s) are set."
                )
            gaps.append(positions[cursor + 1] - positions[cursor])
            cursor += 2
        else:
            cursor += 1
    if cursor != len(positions):
        raise DuploGeometryError(
            f"{name} has {len(positions)} internal line(s), but the gutter mask "
            f"expects {cursor}."
        )
    return gaps


def _point_gap_between_units(low_units: int, high_units: int) -> float:
    return round(
        duplo_units_to_clean_points(high_units)
        - duplo_units_to_clean_points(low_units),
        3,
    )


def duplo_job_to_profile_fields(job: DuploJob) -> dict[str, Any]:
    """Convert decoded *job* into CutterProfile-compatible fields.

    Reconstructs the press geometry in PDF points (bleed is not encoded and is
    set to 0 for new profiles; ``apply_duplo_job_to_profile`` rebases it around
    any existing non-zero profile bleed), explicit crease positions, and the
    full validated ``duplo_settings`` JSON needed for byte-exact round-trips.
    """
    if (
        job.sheet_width_units <= 0
        or job.sheet_length_units <= 0
        or job.finished_width_units <= 0
        or job.finished_length_units <= 0
    ):
        raise DuploGeometryError(
            "Decoded .Jm646 record has no valid sheet or finished size."
        )
    columns = int(job.cards_across)
    rows = int(job.cards_along)
    if columns < 1 or rows < 1:
        raise DuploGeometryError("Decoded .Jm646 record has an invalid grid count.")

    sheet_w_pt = duplo_units_to_clean_points(job.sheet_width_units)
    sheet_h_pt = duplo_units_to_clean_points(job.sheet_length_units)
    cut_w_pt = duplo_units_to_clean_points(job.finished_width_units)
    cut_h_pt = duplo_units_to_clean_points(job.finished_length_units)

    # Longitudinal slitter lines.
    slitter_positions = _nonzero_sorted(job.slitter_slots)
    right_trim_units = int(job.trim_margin_right_units or 0)
    remaining_long = list(slitter_positions)
    if right_trim_units:
        if right_trim_units not in remaining_long:
            raise DuploGeometryError(
                "Decoded right trim margin is not present in Slitter1-8."
            )
        remaining_long.remove(right_trim_units)
    long_mask = int(job.column_gutter_mask or 0)
    inner_long_count = sum(
        2 if long_mask & (1 << boundary) else 1 for boundary in range(columns - 1)
    )
    left_trim_units = 0
    if len(remaining_long) == inner_long_count:
        inner_slitter_units = remaining_long
    elif len(remaining_long) == inner_long_count + 1:
        left_trim_units = remaining_long[-1]
        inner_slitter_units = remaining_long[:-1]
    else:
        raise DuploGeometryError(
            f"Decoded longitudinal cut lines ({len(slitter_positions)}) do not "
            f"match a {columns}-column grid with gutter mask {long_mask}."
        )
    long_gaps = _gaps_from_positions(
        inner_slitter_units, long_mask, columns, name="column"
    )
    margin_right_pt = (
        duplo_units_to_clean_points(right_trim_units) if right_trim_units else 0.0
    )
    margin_left_pt = (
        round(sheet_w_pt - duplo_units_to_clean_points(left_trim_units), 3)
        if left_trim_units
        else 0.0
    )
    gutter_horizontal_pt = 0.0
    if long_gaps:
        # Individual lines are truncated to 0.1 mm, so observed gutter gaps can
        # differ by one unit. Round the mean gap to the nearest 0.1 mm and use
        # the clean-point helper for the uniform CutterProfile gutter;
        # duplo_settings keeps the exact per-line positions.
        gutter_horizontal_pt = duplo_units_to_clean_points(
            round(sum(long_gaps) / len(long_gaps))
        )

    # Transverse cut lines.
    cut_positions = _nonzero_sorted(job.transverse_cut_slots)
    lead_trim_units = int(job.trim_margin_lead_units or 0)
    remaining_trans = list(cut_positions)
    if lead_trim_units:
        if lead_trim_units not in remaining_trans:
            raise DuploGeometryError(
                "Decoded lead trim margin is not present in Cut1-25."
            )
        remaining_trans.remove(lead_trim_units)
    row_mask = int(job.row_gutter_mask or 0)
    inner_trans_count = sum(
        2 if row_mask & (1 << boundary) else 1 for boundary in range(rows - 1)
    )
    bottom_trim_units = 0
    if len(remaining_trans) == inner_trans_count:
        inner_cut_units = remaining_trans
    elif len(remaining_trans) == inner_trans_count + 1:
        bottom_trim_units = remaining_trans[-1]
        inner_cut_units = remaining_trans[:-1]
    else:
        raise DuploGeometryError(
            f"Decoded transverse cut lines ({len(cut_positions)}) do not match a "
            f"{rows}-row grid with gutter mask {row_mask}."
        )
    row_gaps = _gaps_from_positions(inner_cut_units, row_mask, rows, name="row")
    margin_top_pt = (
        duplo_units_to_clean_points(lead_trim_units) if lead_trim_units else 0.0
    )
    margin_bottom_pt = (
        round(sheet_h_pt - duplo_units_to_clean_points(bottom_trim_units), 3)
        if bottom_trim_units
        else 0.0
    )
    gutter_vertical_pt = 0.0
    if row_gaps:
        gutter_vertical_pt = duplo_units_to_clean_points(
            round(sum(row_gaps) / len(row_gaps))
        )

    if (
        min(
            margin_left_pt,
            margin_right_pt,
            margin_top_pt,
            margin_bottom_pt,
            gutter_horizontal_pt,
            gutter_vertical_pt,
        )
        < 0
    ):
        raise DuploGeometryError("Decoded .Jm646 geometry falls outside the sheet.")

    # Guard against sub-0.001-point rounding from clean-point reconstruction:
    # if the separately converted margins + grid exceed the sheet by rounding
    # dust, shave the gutter/margins so the CutterProfile grid fits. Exact line
    # units remain in duplo_settings.
    def _fit_axis(
        sheet_pt: float,
        cut_pt: float,
        count: int,
        gutter_pt: float,
        margin_start: float,
        margin_end: float,
    ) -> tuple[float, float, float]:
        grid_pt = count * cut_pt + max(0, count - 1) * gutter_pt
        if grid_pt > sheet_pt + 1e-9 and count > 1 and gutter_pt > 0:
            max_gutter = (sheet_pt - count * cut_pt) / (count - 1)
            if max_gutter >= 0:
                gutter_pt = int(max_gutter * 1000) / 1000.0
                grid_pt = count * cut_pt + (count - 1) * gutter_pt
        if margin_start + grid_pt + margin_end > sheet_pt + 1e-9:
            if margin_end > 0:
                margin_end = round(max(0.0, sheet_pt - grid_pt - margin_start), 3)
            elif margin_start > 0:
                margin_start = round(max(0.0, sheet_pt - grid_pt), 3)
        return gutter_pt, margin_start, margin_end

    if columns > 0:
        gutter_horizontal_pt, margin_left_pt, margin_right_pt = _fit_axis(
            sheet_w_pt,
            cut_w_pt,
            columns,
            gutter_horizontal_pt,
            margin_left_pt,
            margin_right_pt,
        )
    if rows > 0:
        gutter_vertical_pt, margin_top_pt, margin_bottom_pt = _fit_axis(
            sheet_h_pt,
            cut_h_pt,
            rows,
            gutter_vertical_pt,
            margin_top_pt,
            margin_bottom_pt,
        )

    crease_units = _nonzero_sorted(job.crease_slots)
    if crease_units:
        crease_lines: list[dict[str, Any]] = [
            {
                "position": round(duplo_units_to_clean_points(units), 3),
                "source": "duplo_jm646",
            }
            for units in crease_units
        ]
    else:
        crease_lines = [{"enabled": False}]

    task = job.task_number if DUPLO_MIN_TASK <= int(job.task_number) <= 250 else 0
    duplo_code = format_task_code(task) if task else ""
    duplicate_short = {
        job.duplicate_sheet_length_1_units,
        job.duplicate_sheet_length_2_units,
    } - {job.sheet_length_units, 0}
    duplo_settings = duplo_settings_from_job(job)
    validate_duplo_settings(duplo_settings)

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
        "gutter_horizontal_pt": gutter_horizontal_pt,
        "gutter_vertical_pt": gutter_vertical_pt,
        "columns": columns,
        "rows": rows,
        "crease_lines": crease_lines,
        "slit_lines": [],
        "perforation_lines": [],
        "duplo_code": duplo_code,
        "job_name": job.job_name,
        "duplo_settings": duplo_settings,
        "warnings": [],
    }

    # Verify the reconstructed geometry reproduces the decoded line positions.
    from types import SimpleNamespace

    def _temp_profile() -> SimpleNamespace:
        return SimpleNamespace(
            name=job.job_name or "Imported cutter",
            duplo_code=duplo_code,
            sheet_size=SimpleNamespace(
                width=Decimal(str(sheet_w_pt)), height=Decimal(str(sheet_h_pt))
            ),
            cut_size=SimpleNamespace(
                width=Decimal(str(cut_w_pt)), height=Decimal(str(cut_h_pt))
            ),
            bleed=Decimal("0"),
            margin_top=Decimal(f"{margin_top_pt:.3f}"),
            margin_right=Decimal(f"{margin_right_pt:.3f}"),
            margin_bottom=Decimal(f"{margin_bottom_pt:.3f}"),
            margin_left=Decimal(f"{margin_left_pt:.3f}"),
            gutter_horizontal=Decimal(f"{gutter_horizontal_pt:.3f}"),
            gutter_vertical=Decimal(f"{gutter_vertical_pt:.3f}"),
            columns=columns,
            rows=rows,
            crease_lines=crease_lines,
            slit_lines=fields["slit_lines"],
            perforation_lines=[],
            duplo_settings=duplo_settings,
        )

    temp_profile = _temp_profile()
    try:
        derived = derive_duplo_layout(temp_profile)
    except DuploGeometryError as exc:
        raise DuploGeometryError(
            f"Decoded .Jm646 geometry cannot be represented on a CutterProfile: {exc}"
        ) from exc

    expected_long = tuple(slitter_positions)
    expected_trans = tuple(cut_positions)

    def _close_units(actual: tuple[int, ...], expected: tuple[int, ...]) -> bool:
        return len(actual) == len(expected) and all(
            # PC Controller stores each line independently truncated to 0.1 mm,
            # so a uniform CutterProfile grid can differ by a few tenths of a
            # millimetre after point conversion. duplo_settings keeps the exact
            # per-line units for byte-exact rewrites.
            abs(a - b) <= 10
            for a, b in zip(actual, expected, strict=True)
        )

    if not _close_units(derived.longitudinal_cut_units, expected_long):
        # Preserve irregular longitudinal cut positions with an explicit list.
        fields["slit_lines"] = [
            {
                "position": round(duplo_units_to_clean_points(units), 3),
                "source": "duplo_jm646",
            }
            for units in slitter_positions
        ]
        temp_profile.slit_lines = fields["slit_lines"]
        derived = derive_duplo_layout(temp_profile)
    if not _close_units(derived.longitudinal_cut_units, expected_long):
        raise DuploGeometryError(
            "Decoded longitudinal cut positions do not round-trip through "
            "CutterProfile geometry."
        )
    if not _close_units(derived.transverse_cut_units, expected_trans):
        raise DuploGeometryError(
            "Decoded transverse cut positions do not round-trip through "
            f"CutterProfile geometry (derived={derived.transverse_cut_units}, "
            f"expected={expected_trans})."
        )
    if not _close_units(derived.crease_units, tuple(crease_units)):
        raise DuploGeometryError(
            "Decoded crease positions do not round-trip through CutterProfile geometry."
        )

    warnings = list(job.warnings)
    if duplicate_short:
        warnings.append(
            "Duplicated sheet-length words differ from the sheet length; "
            "preserved in duplo_settings/metadata but not treated as geometry."
        )
    if job.opaque_bytes:
        warnings.append(
            "Opaque PC Controller byte(s) preserved in duplo_settings.opaque: "
            + ", ".join(
                f"0x{offset:03x}={value}"
                for offset, value in sorted(job.opaque_bytes.items())[:8]
            )
        )
    warnings.append(
        "Bleed is not encoded in .Jm646; new imported profiles use bleed=0 "
        "with trim positions reconstructed as margins and gutters (existing "
        "profile bleed is preserved)."
    )
    warnings.append(
        "Barcode placement is not encoded in .Jm646; set barcode_x/barcode_y on "
        "the CutterProfile for imposition."
    )
    fields["warnings"] = warnings
    return fields


def _rebase_fields_for_preserved_bleed(
    fields: dict[str, Any], bleed_pt: Any
) -> dict[str, Any]:
    """Rebase a bleed=0 reconstruction around existing non-zero artwork bleed.

    Duplo records encode trim/cut lines but not artwork bleed. When updating an
    existing profile that already has bleed, keep the trim grid at the decoded
    positions: expand every cell by ``2 * bleed`` and shave the bleed out of
    the outer margins and internal gutters.
    """
    try:
        bleed = Decimal(f"{float(bleed_pt):.3f}")
    except (TypeError, ValueError) as exc:
        raise DuploGeometryError(
            f"Existing cutter bleed {bleed_pt!r} is not a numeric value."
        ) from exc
    if bleed <= 0:
        return fields

    columns = int(fields["columns"])
    rows = int(fields["rows"])

    def _dimension(key: str) -> Decimal:
        return Decimal(f"{float(fields[key]):.3f}")

    margin_left = _dimension("margin_left_pt") - bleed
    margin_right = _dimension("margin_right_pt") - bleed
    margin_top = _dimension("margin_top_pt") - bleed
    margin_bottom = _dimension("margin_bottom_pt") - bleed
    gutter_h = (
        _dimension("gutter_horizontal_pt") - 2 * bleed
        if columns > 1
        else Decimal("0.000")
    )
    gutter_v = (
        _dimension("gutter_vertical_pt") - 2 * bleed if rows > 1 else Decimal("0.000")
    )
    if (
        min(margin_left, margin_right, margin_top, margin_bottom, gutter_h, gutter_v)
        < 0
    ):
        raise DuploGeometryError(
            f"Cannot preserve existing {bleed / Decimal(72):g} in artwork bleed: "
            "the decoded trim grid/margins do not leave room for it."
        )

    result = dict(fields)
    result.update(
        {
            "bleed_pt": float(bleed),
            "margin_left_pt": float(margin_left),
            "margin_right_pt": float(margin_right),
            "margin_top_pt": float(margin_top),
            "margin_bottom_pt": float(margin_bottom),
            "gutter_horizontal_pt": float(gutter_h),
            "gutter_vertical_pt": float(gutter_v),
        }
    )
    warnings = list(fields.get("warnings") or [])
    warnings.append(
        f"Preserved existing {bleed / Decimal(72):g} in artwork bleed; margins "
        "and gutters were rebased around it so decoded trim lines stay exact."
    )
    result["warnings"] = warnings
    return result


def _get_or_create_size(width_pt: float, height_pt: float, *, size_type: str = "both"):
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
        size_type=size_type,
        is_published=False,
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
    """Create or update a CutterProfile from a decoded Duplo record."""
    from django.core.exceptions import ValidationError

    from apps.cutter.models import CutterProfile

    if job.task_number == 0:
        raise DuploGeometryError("Cannot apply an empty Duplo record.")
    fields = duplo_job_to_profile_fields(job)
    is_new = profile is None
    if not is_new:
        existing_bleed = getattr(profile, "bleed", None)
        if existing_bleed is not None and Decimal(str(existing_bleed)) > 0:
            fields = _rebase_fields_for_preserved_bleed(fields, existing_bleed)
    sheet = _get_or_create_size(
        fields["sheet_width_pt"], fields["sheet_height_pt"], size_type="sheet"
    )
    cut = _get_or_create_size(
        fields["cut_width_pt"], fields["cut_height_pt"], size_type="cut"
    )

    if is_new:
        profile = CutterProfile()
        fallback = f"Duplo job {job.task_number:03d}"
        profile.name = _unique_profile_name(name or fields["job_name"] or fallback)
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
    profile.duplo_settings = fields["duplo_settings"]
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


def merged_profile_duplo_settings(profile_or_values: Any) -> dict[str, Any]:
    """Best-effort normalized settings summary for admin/preview display."""
    raw = None
    if isinstance(profile_or_values, Mapping):
        raw = profile_or_values.get("duplo_settings")
    else:
        raw = getattr(profile_or_values, "duplo_settings", None)
    try:
        return merged_duplo_settings(raw or {})
    except DuploFormatError:
        # Preview validation reports the real error separately.
        return merged_duplo_settings({})


__all__ = [
    "DEFAULT_FLAGS",
    "DEFAULT_FOLD",
    "DEFAULT_MACHINE",
    "DUPLO_BLOCK_OFFSETS",
    "DUPLO_BLOCK_SIZES",
    "DUPLO_EXPECTED_SIZE",
    "DUPLO_FIELD_MAP",
    "DUPLO_NAME_BUFFER",
    "DUPLO_NAME_OFFSET",
    "DUPLO_RECORD_SIZE",
    "SLOT2_X_KEYS",
    "SLOT3_X_KEYS",
    "SLOT4_X_KEYS",
    "Y_KEYS",
    "DuploFieldSpec",
    "DuploFormatError",
    "DuploJob",
    "DuploSlot",
    "UnknownField",
    "apply_duplo_job_to_profile",
    "decode_machine_bytes",
    "default_slot_settings",
    "duplo_filename",
    "duplo_job_from_profile",
    "duplo_job_to_profile_fields",
    "duplo_settings_from_job",
    "encode_machine_bytes",
    "merged_duplo_settings",
    "merged_profile_duplo_settings",
    "module_code_for_name",
    "module_name_for_code",
    "parse_am646_file",
    "parse_am646_jobs",
    "parse_duplo_file",
    "parse_duplo_record",
    "read_am646_file",
    "read_duplo_file",
    "serialize_am646_file",
    "serialize_duplo_job",
    "serialize_duplo_record",
    "validate_duplo_settings",
    "write_am646_file",
    "write_duplo_file",
    "write_duplo_job",
]
