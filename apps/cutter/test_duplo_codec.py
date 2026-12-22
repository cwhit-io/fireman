"""Duplo DC-646 .Jm646/.Am646 codec tests (synthetic fixtures only)."""

import struct
from decimal import Decimal
from types import SimpleNamespace

import pytest

from apps.cutter.duplo import (
    DUPLO_BLOCK_OFFSETS,
    DUPLO_EXPECTED_SIZE,
    DuploFormatError,
    DuploJob,
    apply_duplo_job_to_profile,
    decode_machine_bytes,
    duplo_filename,
    duplo_job_from_profile,
    duplo_job_to_profile_fields,
    encode_machine_bytes,
    parse_am646_file,
    parse_am646_jobs,
    parse_duplo_file,
    serialize_am646_file,
    serialize_duplo_job,
    validate_duplo_settings,
    write_duplo_file,
)
from apps.cutter.duplo_geometry import (
    DuploGeometryError,
    profile_barcode_value,
    validate_duplo_profile,
)
from apps.cutter.models import CutterProfile
from apps.impose.models import Size

pytestmark = pytest.mark.django_db


def _put(buf, offset, value):
    struct.pack_into("<H", buf, offset, value)


def _put_cstr(buf, offset, length, text):
    encoded = text.encode("ascii")
    assert len(encoded) <= length
    buf[offset : offset + length] = encoded.ljust(length, b"\x00")


def synthetic_duplo_record(
    *,
    job_number=3,
    job_name="SYNTHETIC_6x9_4UP",
    creases=(1238, 3587),
    cuts=(95, 2381, 2444, 4730),
    slitters=(95, 3206, 1619, 0, 1682, 0, 0, 0),
    machine=None,
    slots=None,
    extra_bytes=None,
):
    """Build a synthetic 696-byte record for a 13x19 2x2 6x9 layout.

    Every byte is constructed from the documented ground-truth field offsets
    using synthetic values only (no customer job names or data).
    """
    raw = bytearray(DUPLO_EXPECTED_SIZE)
    for offset in DUPLO_BLOCK_OFFSETS:
        _put(raw, offset, job_number)

    # Block A: geometry/lines/name/machine.
    _put(raw, 0x002, 0)  # lock
    _put(raw, 0x004, 4826)  # sheet length 19" (0.1 mm)
    _put(raw, 0x006, 3302)  # sheet width 13"
    raw[0x008] = 0  # side mark
    raw[0x009] = 0  # lead mark
    for index, value in enumerate(slitters):
        _put(raw, 0x00A + index * 2, value)
    for index, value in enumerate(cuts):
        _put(raw, 0x01E + index * 2, value)
    for index, value in enumerate(creases):
        _put(raw, 0x050 + index * 2, value)

    machine = machine or {}
    b80, b81, b82 = encode_machine_bytes(machine)
    raw[0x080] = b80
    raw[0x081] = b81
    raw[0x082] = b82
    _put_cstr(raw, 0x084, 58, job_name)

    # Block B: flags, trims, finished cell, grid, gutter masks, duplicates.
    raw[0x0C0] = 1
    raw[0x0C1] = 1
    _put(raw, 0x0C2, 95)  # lead trim
    _put(raw, 0x0C4, 95)  # right trim / Slitter1
    _put(raw, 0x0C6, 1524)  # finished width 6"
    _put(raw, 0x0C8, 2286)  # finished length 9"
    raw[0x0CA] = 2  # columns
    raw[0x0CB] = 2  # rows
    raw[0x0CC] = 1  # one gapped column boundary
    raw[0x0D0] = 1  # one gapped row boundary
    _put(raw, 0x0E6, 4826)
    _put(raw, 0x0E8, 4826)

    # Block C/D/E: Slot2 CPM, Slot3 Slitter, Slot4 Slitter defaults.
    slot_defaults = {
        2: (0x0FE, 3, 1, 0),
        3: (0x1BC, 2, 0, 0),
        4: (0x23A, 4, 0, 0),
    }
    for slot_number, (start, code, left_flag, right_flag) in slot_defaults.items():
        slot = (slots or {}).get(slot_number, {})
        _put(raw, start + 2, slot.get("module_code", code))
        raw[start + 4] = slot.get("tool_left_flag", left_flag)
        raw[start + 5] = slot.get("tool_right_flag", right_flag)
        for offset, value in slot.get("words", {}).items():
            _put(raw, start + offset, value)

    for offset, value in (extra_bytes or {}).items():
        raw[offset] = value
    return bytes(raw)


# Backwards-compatible alias used by older test helpers.
synthetic_thankyou_bytes = synthetic_duplo_record


def _profile(**overrides):
    values = {
        "name": "SYNTHETIC_6x9_4UP",
        "duplo_code": "003",
        "sheet_size": SimpleNamespace(
            width=Decimal("936.000"), height=Decimal("1368.000")
        ),
        "cut_size": SimpleNamespace(
            width=Decimal("432.000"), height=Decimal("648.000")
        ),
        "bleed": Decimal("0.000"),
        "margin_top": Decimal("27.000"),
        "margin_right": Decimal("27.000"),
        "margin_bottom": Decimal("27.000"),
        "margin_left": Decimal("27.000"),
        "gutter_horizontal": Decimal("18.000"),
        "gutter_vertical": Decimal("18.000"),
        "columns": 2,
        "rows": 2,
        "barcode_x": Decimal("14.184"),
        "barcode_y": Decimal("14.184"),
        "barcode_width": Decimal("57.600"),
        "barcode_height": Decimal("18.000"),
        "print_barcode": True,
        "crease_lines": [],
        "slit_lines": [],
        "perforation_lines": [],
        "duplo_settings": {},
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_parse_synthetic_record_decodes_all_confirmed_fields():
    raw = synthetic_duplo_record(
        job_number=7,
        job_name="SYNTHETIC_6x9_4UP",
        extra_bytes={0x01A: 0x11, 0x01C: 0x22, 0x0EC: 20},
        slots={
            2: {
                "module_code": 3,
                "tool_left_flag": 1,
                "tool_right_flag": 0,
                "words": {0x0A: 580, 0x0C: 1140, 0x6A: 409, 0x6C: 1488},
            },
            3: {
                "module_code": 6,
                "tool_left_flag": 1,
                "tool_right_flag": 1,
                "words": {0x0E: 630, 0x10: 1110, 0x26: 339, 0x28: 1009},
            },
            4: {"module_code": 4, "tool_left_flag": 0, "tool_right_flag": 0},
        },
    )
    job = parse_duplo_file(raw)
    assert job.task_number == 7
    assert job.job_name == "SYNTHETIC_6x9_4UP"
    assert (job.sheet_width_units, job.sheet_length_units) == (3302, 4826)
    assert (job.finished_width_units, job.finished_length_units) == (1524, 2286)
    assert (job.cards_across, job.cards_along) == (2, 2)
    assert (job.trim_margin_lead_units, job.trim_margin_right_units) == (95, 95)
    assert job.slitter_slots == (95, 3206, 1619, 0, 1682, 0, 0, 0)
    assert job.longitudinal_cut_units == (95, 1619, 1682, 3206)
    assert job.transverse_cut_units == (95, 2381, 2444, 4730)
    assert job.crease_units == (1238, 3587)
    assert (job.column_gutter_mask, job.row_gutter_mask) == (1, 1)
    assert job.machine["air_knife"] == "Disable"
    assert job.machine["fan_register"] == "Min"
    assert job.machine["slitter_guide"] == "Disable"
    assert job.machine["crease_depth"] == "Max"
    assert job.machine["speed"] == "Fast"
    assert job.machine["cut_trim_setting"] == "Full Bleed mode"
    assert job.machine["auto_trail_cut"] == "Enable"
    assert (job.flags_c0, job.flags_c1) == (1, 1)
    assert job.opaque_bytes[0x01A] == 0x11
    assert job.opaque_bytes[0x0EC] == 20
    assert any(item.offset == 0x0EC for item in job.unknown_fields)

    assert job.slots[2].module_name == "CPM Module"
    assert (job.slots[2].tool_left, job.slots[2].tool_right) == ("Micro", "N/A")
    assert job.slots[2].x["X1-1"] == 580
    assert job.slots[2].x["X1-2"] == 1140
    assert job.slots[2].y[0] == 409
    assert job.slots[2].y[1] == 1488
    assert job.slots[3].module_name == "RTM Module"
    assert job.slots[3].x["X1-R"] == 630
    assert job.slots[3].x["X1-L"] == 1110
    assert job.slots[3].y[0] == 339
    assert job.slots[4].module_name == "Slitter Module"
    assert job.slots[4].module_code == 4

    payload = job.to_dict()
    assert payload["task_number"] == 7
    assert payload["sheet"]["width_in"] == 13.0
    assert payload["sheet"]["height_in"] == 19.0
    assert payload["finished"]["width_in"] == 6.0
    assert payload["finished"]["height_in"] == 9.0
    assert payload["slitters"][0]["channel"] == 1
    assert payload["slitters"][0]["in"] == 0.375
    assert payload["slitters"][4]["units"] == 1682
    assert [line["in"] for line in payload["transverse_cuts"]] == [
        0.375,
        9.375,
        9.625,
        18.625,
    ]
    assert [line["mm"] for line in payload["creases"]] == [123.8, 358.7]
    assert any("unconfirmed" in warning.lower() for warning in job.warnings)


def test_parse_machine_and_module_round_trips():
    for b80, expected in (
        (0x82, ("Disable", "Min", "Disable", "Max")),
        (0x93, ("Enable", "Min", "Enable", "Max")),
        (0x97, ("Enable", "Max", "Enable", "Max")),
        (0x54, ("Disable", "Mid", "Enable", "Mid")),
    ):
        machine = decode_machine_bytes(b80, 0x12, 1)
        assert (
            machine["air_knife"],
            machine["fan_register"],
            machine["slitter_guide"],
            machine["crease_depth"],
        ) == expected
        assert encode_machine_bytes(machine) == (b80, 0x12, 1)

    for raw80, raw81, raw82 in ((0x00, 0x10, 0), (0x82, 0x30, 0), (0x97, 0x32, 1)):
        machine = decode_machine_bytes(raw80, raw81, raw82)
        assert encode_machine_bytes(machine) == (raw80, raw81, raw82)


def test_synthetic_record_read_profile_write_round_trips_byte_exact():
    raw = synthetic_duplo_record(
        job_number=4,
        job_name="SYNTHETIC_6x9_4UP",
        extra_bytes={0x01A: 0x55, 0x0EC: 20},
    )
    job = parse_duplo_file(raw)
    fields = duplo_job_to_profile_fields(job)
    assert fields["sheet_width_pt"] == pytest.approx(936.0)
    assert fields["sheet_height_pt"] == pytest.approx(1368.0)
    assert fields["cut_width_pt"] == pytest.approx(432.0)
    assert fields["cut_height_pt"] == pytest.approx(648.0)
    assert fields["bleed_pt"] == pytest.approx(0.0)
    assert fields["margin_top_pt"] == pytest.approx(27.0)
    assert fields["margin_right_pt"] == pytest.approx(27.0)
    assert fields["margin_bottom_pt"] == pytest.approx(27.0)
    assert fields["margin_left_pt"] == pytest.approx(27.0)
    assert fields["gutter_horizontal_pt"] == pytest.approx(18.0)
    assert fields["gutter_vertical_pt"] == pytest.approx(18.0)
    assert (fields["columns"], fields["rows"]) == (2, 2)
    assert fields["duplo_code"] == "004"
    assert fields["job_name"] == "SYNTHETIC_6x9_4UP"
    assert fields["crease_lines"] == [
        {"position": 351.0, "source": "duplo_jm646"},
        {"position": 1017.0, "source": "duplo_jm646"},
    ]
    assert fields["duplo_settings"]["slitters"] == [95, 3206, 1619, 0, 1682, 0, 0, 0]
    assert fields["duplo_settings"]["opaque"]["0x01a"] == 0x55
    assert fields["duplo_settings"]["opaque"]["0x0ec"] == 20

    profile = _profile(
        name="Profile Name Different From Record",
        duplo_code=fields["duplo_code"],
        crease_lines=fields["crease_lines"],
        slit_lines=fields["slit_lines"],
        duplo_settings=fields["duplo_settings"],
    )
    written = write_duplo_file(profile)
    assert written == raw
    reread = parse_duplo_file(written)
    assert reread.to_dict() == job.to_dict()


def test_generated_profile_without_settings_matches_pc_semantics():
    fixture = synthetic_duplo_record(job_number=3, job_name="SYNTHETIC_6x9_4UP")
    written = write_duplo_file(_profile())
    assert written == fixture
    parsed = parse_duplo_file(written)
    assert parsed.task_number == 3
    assert parsed.slitter_slots == (95, 3206, 1619, 0, 1682, 0, 0, 0)
    assert parsed.transverse_cut_units == (95, 2381, 2444, 4730)
    assert parsed.crease_units == (1238, 3587)
    assert parsed.cards_across == 2
    assert parsed.cards_along == 2
    assert parsed.column_gutter_mask == 1
    assert parsed.row_gutter_mask == 1
    assert parsed.slots[2].module_name == "CPM Module"
    assert parsed.slots[3].module_name == "Slitter Module"
    assert parsed.slots[4].module_name == "Slitter Module"


def test_am646_multi_record_round_trip_and_empty_slots():
    record1 = synthetic_duplo_record(job_number=1, job_name="SYNTHETIC_ONE")
    record3 = synthetic_duplo_record(job_number=3, job_name="SYNTHETIC_THREE")
    raw = record1 + b"\x00" * 696 + record3
    jobs = parse_am646_file(raw)
    assert [job.task_number for job in jobs] == [1, 0, 3]
    assert jobs[1].raw_record == b"\x00" * 696
    assert serialize_duplo_job(jobs[1]) == b"\x00" * 696
    assert serialize_am646_file(jobs, record_count=3) == raw

    active = parse_am646_jobs(raw)
    assert [job.task_number for job in active] == [1, 3]

    # Rewriting a changed field keeps the record slot and other bytes intact.
    jobs[2].job_name = "SYNTHETIC_THREE_EDITED"[:30]
    rebuilt = serialize_am646_file(jobs, record_count=3)
    assert rebuilt[:696] == record1
    assert rebuilt[696:1392] == b"\x00" * 696
    changed = parse_duplo_file(rebuilt[1392:])
    assert changed.job_name == "SYNTHETIC_THREE_EDITED"

    with pytest.raises(DuploFormatError, match="696-byte records"):
        parse_am646_file(b"\x00" * 100)
    with pytest.raises(DuploFormatError):
        parse_am646_file(b"")


def test_parse_preserves_opaque_bytes_and_rejects_corrupt_records():
    raw = bytearray(
        synthetic_duplo_record(
            extra_bytes={
                0x01A: 0x34,
                0x01B: 0x12,
                0x0D4: 0xAB,
                0x0D5: 0xCD,
                0x0EC: 20,
                0x250: 0x7F,
            }
        )
    )
    modified = bytes(raw)
    job = parse_duplo_file(modified)
    flagged_offsets = {item.offset for item in job.unknown_fields if item.nonzero}
    assert {0x01A, 0x0D4, 0x0EC, 0x250}.issubset(flagged_offsets)
    assert serialize_duplo_job(job) == modified

    # Rewriting a known field preserves unknown fields.
    job.job_name = "CHANGED_NAME"
    rewritten = serialize_duplo_job(job)
    changed = parse_duplo_file(rewritten)
    assert changed.job_name == "CHANGED_NAME"
    for offset, value in ((0x01A, 0x34), (0x0D4, 0xAB), (0x0EC, 20), (0x250, 0x7F)):
        assert rewritten[offset] == value

    with pytest.raises(DuploFormatError, match="Expected a 696-byte"):
        parse_duplo_file(b"\x00" * 100)
    bad_header = bytearray(modified)
    _put(bad_header, 0x0BE, 99)
    with pytest.raises(DuploFormatError, match="do not match"):
        parse_duplo_file(bytes(bad_header))
    zero_record = bytes(696)
    with pytest.raises(DuploFormatError, match="1–250"):
        parse_duplo_file(zero_record)
    out_of_range = bytearray(modified)
    for offset in DUPLO_BLOCK_OFFSETS:
        _put(out_of_range, offset, 251)
    with pytest.raises(DuploFormatError, match="1–250"):
        parse_duplo_file(bytes(out_of_range))
    with pytest.raises(DuploFormatError, match="bytes"):
        parse_duplo_file("not-bytes")  # type: ignore[arg-type]


def test_writer_validates_task_name_capacity_and_perforations():
    bad_task = _profile(duplo_code="999")
    with pytest.raises(DuploGeometryError):
        duplo_job_from_profile(bad_task)

    mismatch = _profile(duplo_code="003")
    with pytest.raises(DuploGeometryError, match="does not match"):
        duplo_job_from_profile(mismatch, task_number=4)

    perforated = _profile(perforation_lines=[{"position_in": 3.0}])
    validation = validate_duplo_profile(perforated)
    assert validation.ok is True
    with pytest.raises(DuploGeometryError, match="perforation"):
        duplo_job_from_profile(perforated)

    long_name = "X" * 45
    validation = validate_duplo_profile(_profile(name=long_name))
    assert validation.ok is True
    assert any("truncate" in warning for warning in validation.warnings)
    written = write_duplo_file(_profile(name=long_name))
    parsed = parse_duplo_file(written)
    assert parsed.job_name == "X" * 30

    non_ascii = _profile(name="Café cutter")
    validation = validate_duplo_profile(non_ascii)
    assert validation.ok is False


def test_duplo_settings_validation_and_model_clean():
    ok = validate_duplo_settings(
        {
            "job_name": "SYNTHETIC",
            "side_mark_units": 30,
            "lead_mark_units": 30,
            "flags": {"c0": 1, "c1": 0},
            "machine": {"air_knife": "Enable", "fan_register": "Max"},
            "slots": {
                "2": {
                    "module": "RTM Module",
                    "tools": {"left": "Micro", "right": "Micro"},
                    "x": {"X1-1": 1250, "X1-2": 2826},
                    "y": {"Y1": 60, "Y2": 4763},
                },
                "3": {"module": "Slitter Module"},
                "4": {"module": "Slitter Module"},
            },
            "slitters": [95, 3206, 1619, 0, 1682],
            "cuts": [95, 2381],
            "creases": [1238],
            "opaque": {"0x0c0": 0, "0xec": 20},
        }
    )
    assert ok["slots"]["2"]["module_code"] == 6
    assert ok["slots"]["2"]["tool_flags"] == [1, 1]
    assert len(ok["slitters"]) == 8
    assert len(ok["cuts"]) == 25
    assert len(ok["creases"]) == 20
    assert ok["opaque"]["0x0ec"] == 20

    for bad in (
        [],
        {"unknown": 1},
        {"side_mark_units": 256},
        {"flags": {"c0": 300}},
        {"fold": {"fold_type": "Half fold"}},
        {"machine": {"air_knife": "Maybe"}},
        {"machine": {"side_blow_fan": "Enable"}},
        {"slots": {"2": {"module": "RTM Module", "module_code": 3}}},
        {"slots": {"2": {"module": "Slitter Module", "x": {"X1-1": 5}}}},
        {"opaque": {"zz": 1}},
        {"opaque": {"0x1000": 1}},
        {"slitters": [1] * 9},
        {"cuts": [1] * 26},
        {"creases": [1] * 21},
    ):
        with pytest.raises(DuploFormatError):
            validate_duplo_settings(bad)

    profile = CutterProfile(
        name="Invalid settings profile",
        duplo_code="003",
        duplo_settings={"side_mark_units": 999},
    )
    from django.core.exceptions import ValidationError

    with pytest.raises(ValidationError) as exc_info:
        profile.full_clean()
    assert "duplo_settings" in exc_info.value.message_dict


def test_duplo_filename_contains_task_code_and_safe_name():
    assert duplo_filename(_profile(duplo_code="049")) == ("049SYNTHETIC_6x9_4UP.Jm646")
    assert duplo_filename(_profile(duplo_code="049", name="bad/name")) == (
        "049bad_name.Jm646"
    )
    assert duplo_filename(_profile(duplo_code="")).startswith("manual")
    job = parse_duplo_file(synthetic_duplo_record(job_number=7))
    assert duplo_filename(job) == "007SYNTHETIC_6x9_4UP.Jm646"


def test_apply_duplo_job_creates_and_populates_cutter_profile():
    name = "Stage3 Synthetic 13x19"
    raw = synthetic_duplo_record(job_number=3, job_name=name)
    job = parse_duplo_file(raw)
    existing_sheet = Size.objects.get(
        width=Decimal("936.000"), height=Decimal("1368.000")
    )

    profile = apply_duplo_job_to_profile(job)
    assert profile.name == name
    assert profile.duplo_code == "003"
    assert profile.sheet_size_id == existing_sheet.pk
    assert profile.cut_size.width == Decimal("432.000")
    assert profile.cut_size.height == Decimal("648.000")
    assert profile.bleed == Decimal("0.000")
    assert profile.margin_top == Decimal("27.000")
    assert profile.margin_right == Decimal("27.000")
    assert profile.margin_bottom == Decimal("27.000")
    assert profile.margin_left == Decimal("27.000")
    assert profile.gutter_horizontal == Decimal("18.000")
    assert profile.gutter_vertical == Decimal("18.000")
    assert (profile.columns, profile.rows) == (2, 2)
    assert profile.barcode_x is None
    assert profile.barcode_y is None
    assert profile.crease_lines == [
        {"position": 351.0, "source": "duplo_jm646"},
        {"position": 1017.0, "source": "duplo_jm646"},
    ]
    assert profile.duplo_settings["job_name"] == name
    assert write_duplo_file(profile) == raw

    second = apply_duplo_job_to_profile(job)
    assert second.name == f"{name} (imported)"

    target = CutterProfile.objects.create(
        name="Existing Profile",
        duplo_code="099",
        notes="keep these notes",
        barcode_x=Decimal("18.000"),
        barcode_y=Decimal("18.000"),
        print_barcode=True,
    )
    updated = apply_duplo_job_to_profile(job, profile=target)
    updated.refresh_from_db()
    assert updated.pk == target.pk
    assert updated.name == "Existing Profile"
    assert updated.notes == "keep these notes"
    assert updated.barcode_x == Decimal("18.000")
    assert updated.barcode_y == Decimal("18.000")
    assert updated.duplo_code == "003"
    assert updated.margin_top == Decimal("27.000")
    assert updated.gutter_horizontal == Decimal("18.000")
    assert updated.duplo_settings["job_name"] == name
    # Existing profile name is preserved in settings.job_name, so export is exact.
    assert write_duplo_file(updated) == raw


def test_apply_duplo_job_preserves_existing_bleed_and_unencoded_fields():
    raw = synthetic_duplo_record(job_number=3, job_name="SYNTHETIC_6x9_4UP")
    job = parse_duplo_file(raw)
    existing = CutterProfile.objects.create(
        name="Existing Bleed Profile",
        duplo_code="099",
        notes="keep these notes",
        active=False,
        print_barcode=False,
        barcode_x=Decimal("18.000"),
        barcode_y=Decimal("27.000"),
        barcode_width=Decimal("90.000"),
        barcode_height=Decimal("25.200"),
        bleed=Decimal("9.000"),
    )

    updated = apply_duplo_job_to_profile(job, profile=existing)
    updated.refresh_from_db()
    assert updated.pk == existing.pk
    assert updated.bleed == Decimal("9.000")
    # Trim grid stays at the decoded positions: margins shrink by the bleed
    # and internal gutters shrink by 2 * bleed.
    assert (
        updated.margin_top,
        updated.margin_right,
        updated.margin_bottom,
        updated.margin_left,
    ) == (Decimal("18.000"), Decimal("18.000"), Decimal("18.000"), Decimal("18.000"))
    assert updated.gutter_horizontal == Decimal("0.000")
    assert updated.gutter_vertical == Decimal("0.000")
    assert updated.columns == 2 and updated.rows == 2
    assert updated.name == "Existing Bleed Profile"
    assert updated.notes == "keep these notes"
    assert updated.active is False
    assert updated.print_barcode is False
    assert updated.barcode_x == Decimal("18.000")
    assert updated.barcode_y == Decimal("27.000")
    assert updated.barcode_width == Decimal("90.000")
    assert updated.barcode_height == Decimal("25.200")
    assert write_duplo_file(updated) == raw
    assert (
        validate_duplo_profile(
            updated, stamped_barcode_value=profile_barcode_value(updated)
        ).ok
        is True
    )
    # Re-importing is idempotent and keeps the same bleed/geometry.
    apply_duplo_job_to_profile(job, profile=updated)
    updated.refresh_from_db()
    assert updated.bleed == Decimal("9.000")
    assert updated.margin_left == Decimal("18.000")
    assert updated.gutter_horizontal == Decimal("0.000")
    assert write_duplo_file(updated) == raw


def test_apply_duplo_job_rejects_preserved_bleed_that_does_not_fit():
    job = DuploJob(
        task_number=3,
        job_name="SYNTHETIC_6x9_4UP",
        sheet_width_units=3302,
        sheet_length_units=4826,
        finished_width_units=3302,
        finished_length_units=4826,
        cards_across=1,
        cards_along=1,
    )
    # The full-sheet 1x1 trim grid has zero outer margin, so a preserved 9 pt
    # bleed cannot fit inside the sheet without moving the trim lines.
    existing = CutterProfile.objects.create(
        name="Tight Bleed Profile",
        duplo_code="099",
        bleed=Decimal("9.000"),
    )
    with pytest.raises(DuploGeometryError, match="Cannot preserve"):
        apply_duplo_job_to_profile(job, profile=existing)


def test_import_no_crease_file_disables_default_midpoint_creases():
    raw = synthetic_duplo_record(job_number=3, job_name="Stage3 No Crease", creases=())
    job = parse_duplo_file(raw)
    fields = duplo_job_to_profile_fields(job)
    assert fields["crease_lines"] == [{"enabled": False}]
    profile = apply_duplo_job_to_profile(job)
    assert profile.crease_lines == [{"enabled": False}]
    assert write_duplo_file(profile) == raw
    reread = parse_duplo_file(write_duplo_file(profile))
    assert reread.crease_units == ()


def test_empty_job_from_profile_serialization_is_rejected_or_zero():
    empty = DuploJob(task_number=0, raw_record=b"\x00" * 696)
    assert serialize_duplo_job(empty) == b"\x00" * 696
    assert serialize_am646_file(
        [empty, parse_duplo_file(synthetic_duplo_record(job_number=2))]
    ) == (b"\x00" * 696 + synthetic_duplo_record(job_number=2))
