"""Tests for the import_duplo_jobs management command (synthetic data only)."""

import csv
import io
import json
from decimal import Decimal
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.cutter.models import CutterProfile
from apps.cutter.test_duplo_codec import synthetic_duplo_record
from apps.impose.models import ImpositionTemplate

pytestmark = pytest.mark.django_db


def _write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    header = [
        "JOB No",
        "Lock",
        "JOB Name",
        "Slot2",
        "Slot3",
        "Slot4",
        "Width",
        "Length",
        "Side Mark",
        "Lead Mark",
        "Fold Type",
    ]
    header += [f"Slitter{i}" for i in range(1, 9)]
    header += [f"Cut{i}" for i in range(1, 31)]
    header += [f"Crease{i}" for i in range(1, 21)]
    header += [
        "Air Knife",
        "Side Blow Fan",
        "Fan Register",
        "REG. Mark",
        "REG. Mark Spec",
        "Slitter Guide",
        "Cut Trim Setting",
        "Crease Depth",
        "Speed",
        "Auto Trail Cut",
        "Slot2 Tool(L)",
        "Slot2 Tool(R)",
        "Slot3 Tool(L)",
        "Slot3 Tool(R)",
        "Slot4 Tool(L)",
        "Slot4 Tool(R)",
    ]
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=header, delimiter="\t")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    path.write_bytes(buffer.getvalue().encode("utf-16"))


def _csv_row(job_number: int, name: str) -> dict[str, str]:
    row = {
        "JOB No": str(job_number),
        "Lock": "",
        "JOB Name": name,
        "Slot2": "CPM Module",
        "Slot3": "Slitter Module",
        "Slot4": "Slitter Module",
        "Width": "<330.2>",
        "Length": "<482.6>",
        "Side Mark": "<0.0>",
        "Lead Mark": "<0.0>",
        "Fold Type": "No fold",
        "Air Knife": "Disable",
        "Side Blow Fan": "Off",
        "Fan Register": "Min",
        "REG. Mark": "Disable",
        "REG. Mark Spec": "Standard",
        "Slitter Guide": "Disable",
        "Cut Trim Setting": "Full Bleed mode",
        "Crease Depth": "Max",
        "Speed": "Fast",
        "Auto Trail Cut": "Enable",
        "Slot2 Tool(L)": "Micro",
        "Slot2 Tool(R)": "N/A",
        "Slot3 Tool(L)": "N/A",
        "Slot3 Tool(R)": "N/A",
        "Slot4 Tool(L)": "N/A",
        "Slot4 Tool(R)": "N/A",
    }
    for index, value in enumerate([95, 3206, 1619, 0, 1682, 0, 0, 0], start=1):
        row[f"Slitter{index}"] = f"<{value / 10:.1f}>"
    for index in range(1, 31):
        value = {1: 95, 2: 2381, 3: 2444, 4: 4730}.get(index, 0)
        row[f"Cut{index}"] = f"<{value / 10:.1f}>"
    for index in range(1, 21):
        value = {1: 1238, 2: 3587}.get(index, 0)
        row[f"Crease{index}"] = f"<{value / 10:.1f}>"
    return row


def test_import_creates_updates_and_preserves_pairings(tmp_path):
    CutterProfile.objects.all().delete()
    record1 = synthetic_duplo_record(job_number=1, job_name="SYNTHETIC_ONE")
    record3 = synthetic_duplo_record(job_number=3, job_name="SYNTHETIC_THREE")
    am_path = tmp_path / "jobs.Am646"
    am_path.write_bytes(record1 + b"\x00" * 696 + record3)

    existing = CutterProfile.objects.create(
        name="Existing Synthetic One",
        duplo_code="001",
        notes="keep notes",
        barcode_x=Decimal("18.000"),
        barcode_y=Decimal("18.000"),
        columns=1,
        rows=1,
    )
    template = ImpositionTemplate.objects.create(
        name="Synthetic Pairing", cutter_profile=existing
    )
    summary = json.loads(
        call_command_stdout("import_duplo_jobs", str(am_path), "--json")
    )
    # First run creates job 3 and updates job 1; a second run must be idempotent.
    assert summary["created"] == 1
    assert summary["updated"] == 1
    assert summary["empty_slots_skipped"] == 1
    summary = json.loads(
        call_command_stdout("import_duplo_jobs", str(am_path), "--json")
    )
    assert summary["created"] == 0
    assert summary["updated"] == 2
    assert summary["empty_slots_skipped"] == 1

    existing.refresh_from_db()
    assert existing.name == "Existing Synthetic One"
    assert existing.notes == "keep notes"
    assert existing.barcode_x == Decimal("18.000")
    assert existing.duplo_code == "001"
    assert existing.sheet_size.width == Decimal("936.000")
    assert existing.cut_size.width == Decimal("432.000")
    assert (existing.columns, existing.rows) == (2, 2)
    assert existing.duplo_settings["job_name"] == "SYNTHETIC_ONE"
    template.refresh_from_db()
    assert template.cutter_profile_id == existing.pk

    created = CutterProfile.objects.get(duplo_code="003")
    assert created.name == "SYNTHETIC_THREE"
    assert created.duplo_settings["job_name"] == "SYNTHETIC_THREE"
    assert created.duplo_settings["slitters"][0] == 95
    assert created.duplo_settings["cuts"][:4] == [95, 2381, 2444, 4730]
    assert created.duplo_settings["slots"]["2"]["module"] == "CPM Module"
    assert created.duplo_settings["slots"]["2"]["tools"]["left"] == "Micro"


def call_command_stdout(*args):
    from io import StringIO

    out = StringIO()
    call_command(*args, stdout=out)
    return out.getvalue()


def test_import_dry_run_does_not_save_and_reports_geometry_fix(tmp_path):
    CutterProfile.objects.all().delete()
    am_path = tmp_path / "jobs.Am646"
    am_path.write_bytes(synthetic_duplo_record(job_number=1))
    existing = CutterProfile.objects.create(
        name="Wrong Geometry", duplo_code="001", columns=1, rows=1
    )
    out = call_command_stdout("import_duplo_jobs", str(am_path), "--dry-run", "--json")
    summary = json.loads(out)
    assert summary["dry_run"] is True
    assert summary["updated"] == 1
    assert len(summary["geometry_fixed"]) == 1
    existing.refresh_from_db()
    assert existing.columns == 1
    assert existing.sheet_size_id is None

    out2 = call_command_stdout("import_duplo_jobs", str(am_path), "--json")
    summary2 = json.loads(out2)
    assert summary2["dry_run"] is False
    assert len(summary2["geometry_fixed"]) == 1
    existing.refresh_from_db()
    assert (existing.columns, existing.rows) == (2, 2)
    assert existing.sheet_size.width == Decimal("936.000")


def test_import_csv_cross_check_and_errors(tmp_path):
    CutterProfile.objects.all().delete()
    record1 = synthetic_duplo_record(job_number=1, job_name="SYNTHETIC_ONE")
    am_path = tmp_path / "jobs.Am646"
    am_path.write_bytes(record1)
    csv_path = tmp_path / "jobs.CSV"
    _write_csv(csv_path, [_csv_row(1, "SYNTHETIC_ONE")])

    out = call_command_stdout(
        "import_duplo_jobs", str(am_path), "--csv", str(csv_path), "--json"
    )
    summary = json.loads(out)
    assert summary["created"] == 1
    assert summary["csv_checked"] is True
    assert summary["csv_mismatches"] == []

    mismatched = _csv_row(1, "DIFFERENT_NAME")
    _write_csv(csv_path, [mismatched])
    out = call_command_stdout(
        "import_duplo_jobs", str(am_path), "--csv", str(csv_path), "--json"
    )
    summary = json.loads(out)
    assert any("JOB Name" in item for item in summary["csv_mismatches"])

    with pytest.raises(CommandError, match="not found"):
        call_command("import_duplo_jobs", str(tmp_path / "missing.Am646"))
    bad_path = tmp_path / "bad.Am646"
    bad_path.write_bytes(b"bad")
    with pytest.raises(CommandError):
        call_command("import_duplo_jobs", str(bad_path))


def test_import_does_not_publish_new_technically_derived_sizes(tmp_path):
    import struct

    from apps.cutter.duplo import _get_or_create_size
    from apps.impose.models import Size

    CutterProfile.objects.all().delete()
    raw = bytearray(
        synthetic_duplo_record(job_number=1, job_name="SYNTHETIC_NEW_SHEET")
    )
    struct.pack_into("<H", raw, 0x006, 3300)  # 13.0in minus 0.2mm -> new Size
    am_path = tmp_path / "jobs.Am646"
    am_path.write_bytes(bytes(raw))

    summary = json.loads(
        call_command_stdout("import_duplo_jobs", str(am_path), "--json")
    )
    assert summary["created"] == 1
    profile = CutterProfile.objects.get(duplo_code="001")
    assert profile.sheet_size.is_published is False
    assert profile.sheet_size.size_type == Size.SizeType.SHEET

    new_sheet = _get_or_create_size(
        Decimal("777.000"), Decimal("888.000"), size_type="sheet"
    )
    assert new_sheet.is_published is False
    assert new_sheet.size_type == Size.SizeType.SHEET
    new_cut = _get_or_create_size(
        Decimal("111.000"), Decimal("222.000"), size_type="cut"
    )
    assert new_cut.is_published is False
    assert new_cut.size_type == Size.SizeType.CUT


def test_import_preserves_nonzero_existing_bleed(tmp_path):
    CutterProfile.objects.all().delete()
    raw = synthetic_duplo_record(job_number=1, job_name="SYNTHETIC_ONE")
    am_path = tmp_path / "jobs.Am646"
    am_path.write_bytes(raw)
    existing = CutterProfile.objects.create(
        name="Bleed Preserving Profile",
        duplo_code="001",
        notes="keep notes",
        print_barcode=False,
        bleed=Decimal("9.000"),
    )
    summary = json.loads(
        call_command_stdout("import_duplo_jobs", str(am_path), "--json")
    )
    assert summary["updated"] == 1
    existing.refresh_from_db()
    assert existing.bleed == Decimal("9.000")
    assert existing.margin_top == Decimal("18.000")
    assert existing.gutter_horizontal == Decimal("0.000")
    assert existing.notes == "keep notes"
    assert existing.print_barcode is False
    from apps.cutter.duplo import write_duplo_file

    assert write_duplo_file(existing) == raw
