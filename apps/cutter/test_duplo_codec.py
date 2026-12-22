"""Stage 3 Duplo DC-646 .Jm646 codec tests (synthetic fixtures only)."""

import struct
from decimal import Decimal
from types import SimpleNamespace

import pytest

from apps.cutter.duplo import (
    DUPLO_EXPECTED_SIZE,
    DuploFormatError,
    apply_duplo_job_to_profile,
    duplo_filename,
    duplo_job_from_profile,
    duplo_job_to_profile_fields,
    parse_duplo_file,
    serialize_duplo_job,
    write_duplo_file,
)
from apps.cutter.duplo_geometry import DuploGeometryError, validate_duplo_profile
from apps.cutter.models import CutterProfile
from apps.impose.models import Size


def _put(buf, offset, value):
    struct.pack_into("<H", buf, offset, value)


def _put_cstr(buf, offset, length, text):
    encoded = text.encode("ascii")
    assert len(encoded) <= length
    buf[offset : offset + length] = encoded.ljust(length, b"\x00")


def synthetic_thankyou_bytes(
    *,
    task_number=1,
    job_name="13x19 ThankYou",
    creases=(1238, 3587),
):
    """Build a synthetic 13x19 2x2 6x9 ThankYou .Jm646 fixture.

    This reproduces the decoded values of the known PC Controller sample
    without committing any customer data. Every byte is constructed from the
    documented field offsets.
    """
    raw = bytearray(DUPLO_EXPECTED_SIZE)
    chunks = (
        (0x000, 190, 0x0000),
        (0x0BE, 64, 0x0101),
        (0x0FE, 190, 0x0003),
        (0x1BC, 126, 0x0002),
        (0x23A, 126, 0x0004),
    )
    for offset, _size, tag in chunks:
        _put(raw, offset, 0x006C)
        _put(raw, offset + 2, tag)

    # Chunk 0: sheet 13x19 in, right/left trims, inner slits, cuts, creases.
    _put(raw, 0x004, 4826)  # sheet length 19"
    _put(raw, 0x006, 3302)  # sheet width 13"
    _put(raw, 0x00A, 95)  # right trim 0.375"
    _put(raw, 0x00C, 3206)  # left trim 12.625" from right
    _put(raw, 0x00E, 1619)  # inner slit 6.375"
    _put(raw, 0x012, 1682)  # inner slit 6.625"
    for index, value in enumerate((95, 2381, 2444, 4730)):
        _put(raw, 0x01E + index * 2, value)
    for index, value in enumerate(creases):
        _put(raw, 0x050 + index * 2, value)
    _put(raw, 0x080, 4738)
    _put(raw, 0x082, 1)
    _put_cstr(raw, 0x084, 58, job_name)

    # Chunk 1: wizard inputs.
    _put(raw, 0x0C2, 95)  # lead trim
    _put(raw, 0x0C4, 95)  # right trim
    _put(raw, 0x0C6, 1524)  # finished width 6"
    _put(raw, 0x0C8, 2286)  # finished length 9"
    raw[0x0CA] = 2  # columns
    raw[0x0CB] = 2  # rows
    _put(raw, 0x0CC, 1)
    _put(raw, 0x0D0, 1)
    _put(raw, 0x0E6, 4826)
    _put(raw, 0x0E8, 4826)

    # Chunk 2: candidate task number word.
    _put(raw, 0x102, task_number)
    return bytes(raw)


def _profile(**overrides):
    values = {
        "name": "13x19 ThankYou",
        "duplo_code": "001",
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
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_parse_synthetic_fixture_decodes_known_sample_values():
    job = parse_duplo_file(synthetic_thankyou_bytes())
    payload = job.to_dict()
    assert job.job_name == "13x19 ThankYou"
    assert job.task_number == 1
    assert (job.sheet_width_units, job.sheet_length_units) == (3302, 4826)
    assert (payload["sheet"]["width_in"], payload["sheet"]["height_in"]) == (
        13.0,
        19.0,
    )
    assert (job.finished_width_units, job.finished_length_units) == (1524, 2286)
    assert (payload["finished"]["width_in"], payload["finished"]["height_in"]) == (
        6.0,
        9.0,
    )
    assert (job.cards_across, job.cards_along) == (2, 2)
    assert (job.trim_margin_lead_units, job.trim_margin_right_units) == (95, 95)
    assert job.longitudinal_cut_units == (95, 1619, 1682, 3206)
    assert job.transverse_cut_units == (95, 2381, 2444, 4730)
    assert job.crease_units == (1238, 3587)
    assert [line["in"] for line in payload["longitudinal_cuts"]] == [
        0.375,
        6.375,
        6.625,
        12.625,
    ]
    assert [line["in"] for line in payload["transverse_cuts"]] == [
        0.375,
        9.375,
        9.625,
        18.625,
    ]
    assert [line["in"] for line in payload["creases"]] == [4.875, 14.125]
    assert [line["mm"] for line in payload["creases"]] == [123.8, 358.7]
    assert job.unknown_fields
    assert any(
        item.offset == 0x080 and item.value == 4738 and item.nonzero
        for item in job.unknown_fields
    )
    assert any(item.offset == 0x082 and item.value == 1 for item in job.unknown_fields)
    assert any("unverified" in warning.lower() for warning in job.warnings)


def test_synthetic_fixture_read_profile_write_read_round_trips_identically():
    raw = synthetic_thankyou_bytes(task_number=3, job_name="13x19 ThankYou")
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
    assert fields["duplo_code"] == "003"
    assert fields["crease_lines"] == [
        {"position": 351.0, "source": "duplo_jm646"},
        {"position": 1017.0, "source": "duplo_jm646"},
    ]

    profile = _profile(
        name=fields["job_name"],
        duplo_code=fields["duplo_code"],
        sheet_size=SimpleNamespace(
            width=Decimal("936.000"), height=Decimal("1368.000")
        ),
        cut_size=SimpleNamespace(width=Decimal("432.000"), height=Decimal("648.000")),
        bleed=Decimal("0.000"),
        margin_top=Decimal("27.000"),
        margin_right=Decimal("27.000"),
        margin_bottom=Decimal("27.000"),
        margin_left=Decimal("27.000"),
        gutter_horizontal=Decimal("18.000"),
        gutter_vertical=Decimal("18.000"),
        crease_lines=fields["crease_lines"],
    )
    written = write_duplo_file(profile)
    reread = parse_duplo_file(written)
    assert reread.to_dict() == job.to_dict()
    assert written == raw


def test_writer_reproduces_synthetic_fixture_byte_for_byte():
    fixture = synthetic_thankyou_bytes(task_number=1)
    profile = _profile()
    written = write_duplo_file(profile)
    assert len(written) == 696
    assert written == fixture

    # Template-26-shaped profile (bleed 9, centred margins) writes same layout.
    t26 = _profile(
        name="S13_6x9_4up_Half_Crease_Bleed",
        duplo_code="049",
        bleed=Decimal("9.000"),
        margin_top=Decimal("0.000"),
        margin_right=Decimal("0.000"),
        margin_bottom=Decimal("0.000"),
        margin_left=Decimal("0.000"),
        gutter_horizontal=Decimal("0.000"),
        gutter_vertical=Decimal("0.000"),
        barcode_x=Decimal("14.184"),
        barcode_y=Decimal("14.184"),
    )
    t26_bytes = write_duplo_file(t26)
    t26_parsed = parse_duplo_file(t26_bytes)
    assert t26_parsed.job_name == "S13_6x9_4up_Half_Crease_Bleed"
    assert t26_parsed.task_number == 49
    assert t26_parsed.longitudinal_cut_units == (95, 1619, 1682, 3206)
    assert t26_parsed.transverse_cut_units == (95, 2381, 2444, 4730)
    assert t26_parsed.crease_units == (1238, 3587)
    # Known fields are identical to the sample-shaped fixture; only job-config
    # metadata (name/task) and layout-dependent unknown_080 stay the same here.
    diffs = [
        index
        for index, (a, b) in enumerate(zip(t26_bytes, fixture, strict=True))
        if a != b
    ]
    assert all(index >= 0x080 for index in diffs)


def test_parse_preserves_unknown_fields_and_rejects_corrupt_files():
    raw = bytearray(synthetic_thankyou_bytes())
    raw[0x0D4] = 0xAB  # unmapped chunk-1 padding
    raw[0x0D5] = 0xCD
    raw[0x010] = 0x34  # secondary word in inner slit record
    raw[0x011] = 0x12
    raw[0x1C0] = 0x7F  # unverified module-2 payload
    modified = bytes(raw)

    job = parse_duplo_file(modified)
    flagged = {(item.offset, item.name) for item in job.unknown_fields if item.nonzero}
    assert (0x0D4, "unmapped_nonzero_bytes") in flagged
    assert (0x010, "inner_slit_secondary_0") in flagged
    assert (0x1C0, "unmapped_nonzero_bytes") in flagged
    assert serialize_duplo_job(job) == modified

    with pytest.raises(DuploFormatError, match="696"):
        parse_duplo_file(b"\x00" * 100)
    bad_marker = bytearray(synthetic_thankyou_bytes())
    bad_marker[0] = 0x00
    with pytest.raises(DuploFormatError, match="marker"):
        parse_duplo_file(bytes(bad_marker))
    bad_tag = bytearray(synthetic_thankyou_bytes())
    bad_tag[0x100] = 0x09  # chunk tag 0x0003 low byte
    with pytest.raises(DuploFormatError, match="tag"):
        parse_duplo_file(bytes(bad_tag))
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


def test_duplo_filename_contains_task_code_and_safe_name():
    assert duplo_filename(_profile(duplo_code="049")) == "04913x19 ThankYou.Jm646"
    assert duplo_filename(_profile(duplo_code="049", name="bad/name")) == (
        "049bad_name.Jm646"
    )
    assert duplo_filename(_profile(duplo_code="")).startswith("manual")
    job = parse_duplo_file(synthetic_thankyou_bytes(task_number=7))
    assert duplo_filename(job) == "00713x19 ThankYou.Jm646"


@pytest.mark.django_db
def test_apply_duplo_job_creates_and_populates_cutter_profile():
    name = "Stage3 ThankYou 13x19"
    raw = synthetic_thankyou_bytes(task_number=3, job_name=name)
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
    assert write_duplo_file(profile) == raw

    # A second import gets a unique name rather than violating uniqueness.
    second = apply_duplo_job_to_profile(job)
    assert second.name == f"{name} (imported)"

    # Populating an existing profile preserves name, notes and barcode placement.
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


@pytest.mark.django_db
def test_import_no_crease_file_disables_default_midpoint_creases():
    raw = synthetic_thankyou_bytes(
        task_number=3, job_name="Stage3 No Crease", creases=()
    )
    job = parse_duplo_file(raw)
    fields = duplo_job_to_profile_fields(job)
    assert fields["crease_lines"] == [{"enabled": False}]
    profile = apply_duplo_job_to_profile(job)
    assert profile.crease_lines == [{"enabled": False}]
    assert write_duplo_file(profile) == raw
    reread = parse_duplo_file(write_duplo_file(profile))
    assert reread.crease_units == ()
