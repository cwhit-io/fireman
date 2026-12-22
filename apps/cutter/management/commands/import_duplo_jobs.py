"""Import Duplo jobs from an ``.Am646`` file (optionally cross-checked with CSV)."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.cutter.duplo import (
    DEFAULT_FOLD,
    DEFAULT_MACHINE,
    SLOT2_X_KEYS,
    SLOT3_X_KEYS,
    Y_KEYS,
    DuploFormatError,
    DuploGeometryError,
    apply_duplo_job_to_profile,
    parse_am646_file,
)
from apps.cutter.duplo_geometry import try_parse_task_number
from apps.cutter.models import CutterProfile

_CSV_ENCODINGS = ("utf-16", "utf-16-le", "utf-8-sig", "utf-8", "latin-1")


def _parse_csv_number_units(value: str) -> int | None:
    text = (value or "").strip()
    if not text or text in {"--", "-", "N/A"}:
        return None
    if text.startswith("<") and text.endswith(">"):
        text = text[1:-1]
    text = text.split("(", 1)[0].strip()
    if not text:
        return None
    try:
        return round(float(text) * 10)
    except (TypeError, ValueError):
        return None


def _read_csv_jobs(path: Path) -> tuple[list[str], dict[int, dict[str, str]]]:
    raw = path.read_bytes()
    text = None
    for encoding in _CSV_ENCODINGS:
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise CommandError(f"Could not decode CSV file {path}.")
    rows = list(csv.reader(io.StringIO(text), delimiter="\t"))
    if not rows:
        raise CommandError("CSV file is empty.")
    header = [column.strip() for column in rows[0]]
    if "JOB No" not in header or "JOB Name" not in header:
        raise CommandError("CSV file does not look like a Duplo jobs export.")
    index = {name: position for position, name in enumerate(header)}
    jobs: dict[int, dict[str, str]] = {}
    for row in rows[1:]:
        if not row or not any(cell.strip() for cell in row):
            continue
        if len(row) < len(header):
            row = row + [""] * (len(header) - len(row))
        job_no_text = row[index["JOB No"]].strip()
        if not job_no_text.isdigit():
            continue
        job_no = int(job_no_text)
        if row[index["JOB Name"]].strip() == "NO DATA":
            continue
        if row[index.get("Width", 6)].strip() in {"", "--"}:
            continue
        jobs[job_no] = {name: row[pos].strip() for name, pos in index.items()}
    return header, jobs


def _compare_job_to_csv(job: Any, csv_row: dict[str, str]) -> list[str]:
    """Return human-readable mismatches between decoded binary and CSV row."""
    mismatches: list[str] = []

    def check(label: str, expected: Any, actual: Any) -> None:
        if expected != actual:
            mismatches.append(f"{label}: CSV={expected!r} binary={actual!r}")

    check("JOB Name", csv_row.get("JOB Name", "").strip(), job.job_name)
    for label, units in (
        ("Width", job.sheet_width_units),
        ("Length", job.sheet_length_units),
    ):
        value = _parse_csv_number_units(csv_row.get(label, ""))
        if value is not None:
            check(label, value, units)
    for label, units in (
        ("Side Mark", job.side_mark_units),
        ("Lead Mark", job.lead_mark_units),
    ):
        value = _parse_csv_number_units(csv_row.get(label, ""))
        if value is not None:
            check(label, value, units)
    for index in range(8):
        value = _parse_csv_number_units(csv_row.get(f"Slitter{index + 1}", ""))
        if value is not None:
            check(f"Slitter{index + 1}", value, job.slitter_slots[index])
    for index in range(25):
        value = _parse_csv_number_units(csv_row.get(f"Cut{index + 1}", ""))
        if value is not None:
            check(f"Cut{index + 1}", value, job.transverse_cut_slots[index])
    for index in range(26, 31):
        value = _parse_csv_number_units(csv_row.get(f"Cut{index}", ""))
        if value:
            mismatches.append(
                f"Cut{index}: CSV={value} has no slot in the 696-byte format (CSV-only)."
            )
    for index in range(20):
        value = _parse_csv_number_units(csv_row.get(f"Crease{index + 1}", ""))
        if value is not None:
            check(f"Crease{index + 1}", value, job.crease_slots[index])

    for slot in (2, 3, 4):
        module = csv_row.get(f"Slot{slot}", "").strip()
        if module and module not in {"--", "N/A"}:
            check(f"Slot{slot}", module, job.slots[slot].module_name)
        for side, attr in (("L", "tool_left"), ("R", "tool_right")):
            tool = csv_row.get(f"Slot{slot} Tool({side})", "").strip()
            if tool and tool != "--":
                check(
                    f"Slot{slot} Tool({side})",
                    tool,
                    getattr(job.slots[slot], attr),
                )

    for csv_name, key in (
        ("Air Knife", "air_knife"),
        ("Fan Register", "fan_register"),
        ("Slitter Guide", "slitter_guide"),
        ("Crease Depth", "crease_depth"),
        ("Speed", "speed"),
        ("Cut Trim Setting", "cut_trim_setting"),
        ("Auto Trail Cut", "auto_trail_cut"),
    ):
        value = csv_row.get(csv_name, "").strip()
        if value and value not in {"--", "N/A"}:
            check(csv_name, value, job.machine.get(key))

    slot2_keys = list(SLOT2_X_KEYS) + list(Y_KEYS)
    slot2_headers = [
        "SLOT2 X1-1(X1-R)",
        "SLOT2 X1-2(X1-L)",
        "SLOT2 X1-3(X2-R)",
        "SLOT2 X1-4(X2-L)",
    ] + [f"SLOT2 X1-{index}" for index in range(5, 13)]
    slot2_headers += [
        f"SLOT2 X{group}-{item}" for group in range(2, 5) for item in range(1, 13)
    ]
    slot2_headers += [f"SLOT2 Y{index}(Pattern)" for index in range(1, 25)]
    for key, header_name in zip(slot2_keys, slot2_headers, strict=True):
        value = _parse_csv_number_units(csv_row.get(header_name, ""))
        if value is None:
            continue
        if key.startswith("Y"):
            actual = job.slots[2].y[int(key[1:]) - 1]
        else:
            actual = job.slots[2].x.get(key, 0)
        check(header_name, value, actual)

    slot3_headers = ["SLOT3 X1-R", "SLOT3 X1-L", "SLOT3 X2-R", "SLOT3 X2-L"]
    slot3_headers += [f"SLOT3 Y{index}(Pattern)" for index in range(1, 25)]
    slot3_keys = list(SLOT3_X_KEYS) + list(Y_KEYS)
    for key, header_name in zip(slot3_keys, slot3_headers, strict=True):
        value = _parse_csv_number_units(csv_row.get(header_name, ""))
        if value is None:
            continue
        if key.startswith("Y"):
            actual = job.slots[3].y[int(key[1:]) - 1]
        else:
            actual = job.slots[3].x.get(key, 0)
        check(header_name, value, actual)

    fold_type = csv_row.get("Fold Type", "").strip()
    if fold_type and fold_type not in {"--", DEFAULT_FOLD["fold_type"]}:
        mismatches.append(
            f"Fold Type: CSV={fold_type!r} is not encoded (only 'No fold' known)."
        )
    side_blow = csv_row.get("Side Blow Fan", "").strip()
    if side_blow and side_blow not in {"--", DEFAULT_MACHINE["side_blow_fan"]}:
        mismatches.append(
            f"Side Blow Fan: CSV={side_blow!r} is not confirmed in the binary."
        )
    reg_mark = csv_row.get("REG. Mark", "").strip()
    if reg_mark and reg_mark not in {"--", DEFAULT_MACHINE["reg_mark"]}:
        mismatches.append(
            f"REG. Mark: CSV={reg_mark!r} is not confirmed in the binary."
        )
    reg_spec = csv_row.get("REG. Mark Spec", "").strip()
    if reg_spec and reg_spec not in {"--", DEFAULT_MACHINE["reg_mark_spec"]}:
        mismatches.append(
            f"REG. Mark Spec: CSV={reg_spec!r} is not confirmed in the binary."
        )
    return mismatches


def _geometry_signature(profile: CutterProfile) -> tuple[Any, ...]:
    return (
        profile.sheet_width,
        profile.sheet_height,
        profile.cut_width,
        profile.cut_height,
        profile.bleed,
        profile.margin_top,
        profile.margin_right,
        profile.margin_bottom,
        profile.margin_left,
        profile.gutter_horizontal,
        profile.gutter_vertical,
        profile.columns,
        profile.rows,
        list(profile.crease_lines or []),
        list(profile.slit_lines or []),
        list(profile.perforation_lines or []),
    )


class Command(BaseCommand):
    help = (
        "Import Duplo DC-646 jobs from an .Am646 file into CutterProfiles, "
        "matching existing profiles by duplo_code/job number and preserving "
        "template pairing FKs."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "am646_file",
            help="Path to the Duplo .Am646 multi-record file.",
        )
        parser.add_argument(
            "--csv",
            dest="csv_file",
            default="",
            help="Optional jobs.CSV export to cross-check/enrich job fields.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Validate and report without saving changes.",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            dest="json_output",
            help="Print the import summary as JSON.",
        )

    def handle(self, *args, **options):
        am_path = Path(options["am646_file"]).expanduser()
        if not am_path.is_file():
            raise CommandError(f"Am646 file not found: {am_path}")
        try:
            records = parse_am646_file(am_path.read_bytes())
        except DuploFormatError as exc:
            raise CommandError(str(exc)) from exc

        active_jobs = [job for job in records if job.task_number]
        skipped_empty = len(records) - len(active_jobs)

        csv_jobs: dict[int, dict[str, str]] = {}
        csv_path = options.get("csv_file") or ""
        if csv_path:
            csv_file = Path(csv_path).expanduser()
            if not csv_file.is_file():
                raise CommandError(f"CSV file not found: {csv_file}")
            _header, csv_jobs = _read_csv_jobs(csv_file)

        csv_mismatches: list[str] = []
        csv_only_jobs: list[int] = []

        existing_by_number: dict[int, list[CutterProfile]] = {}
        for profile in CutterProfile.objects.all().order_by("id"):
            number = try_parse_task_number(profile.duplo_code)
            if number is not None:
                existing_by_number.setdefault(number, []).append(profile)

        summary: dict[str, Any] = {
            "file": str(am_path),
            "records": len(records),
            "active_jobs": len(active_jobs),
            "empty_slots_skipped": skipped_empty,
            "created": 0,
            "updated": 0,
            "geometry_fixed": [],
            "renamed": [],
            "csv_checked": bool(csv_jobs),
            "csv_only_jobs": [],
            "csv_mismatches": [],
            "warnings": [],
            "dry_run": bool(options.get("dry_run")),
        }

        if csv_jobs:
            binary_job_numbers = {job.task_number for job in active_jobs}
            csv_only_jobs = sorted(set(csv_jobs) - binary_job_numbers)
            summary["csv_only_jobs"] = csv_only_jobs

        def _run_import():
            for job in active_jobs:
                jn = job.task_number
                csv_row = csv_jobs.get(jn)
                if csv_row is not None:
                    for mismatch in _compare_job_to_csv(job, csv_row):
                        csv_mismatches.append(f"job {jn}: {mismatch}")
                matches = existing_by_number.get(jn, [])
                if len(matches) > 1:
                    summary["warnings"].append(
                        f"Job {jn}: multiple existing profiles share this "
                        f"duplo_code ({', '.join(str(p.pk) for p in matches)}); "
                        "using the first."
                    )
                profile = matches[0] if matches else None
                if profile is not None:
                    before_sig = _geometry_signature(profile)
                    before_name = profile.name
                    try:
                        updated = apply_duplo_job_to_profile(job, profile=profile)
                    except (DuploFormatError, DuploGeometryError) as exc:
                        summary["warnings"].append(
                            f"Job {jn}: skipped existing profile update: {exc}"
                        )
                        continue
                    summary["updated"] += 1
                    if _geometry_signature(updated) != before_sig:
                        summary["geometry_fixed"].append(
                            {
                                "job": jn,
                                "profile_id": updated.pk,
                                "profile_name": updated.name,
                                "before": {
                                    "sheet_width": before_sig[0],
                                    "sheet_height": before_sig[1],
                                    "cut_width": before_sig[2],
                                    "cut_height": before_sig[3],
                                    "columns": before_sig[11],
                                    "rows": before_sig[12],
                                },
                                "after": {
                                    "sheet_width": updated.sheet_width,
                                    "sheet_height": updated.sheet_height,
                                    "cut_width": updated.cut_width,
                                    "cut_height": updated.cut_height,
                                    "columns": updated.columns,
                                    "rows": updated.rows,
                                },
                            }
                        )
                    if updated.name != before_name:
                        summary["renamed"].append(
                            {"job": jn, "before": before_name, "after": updated.name}
                        )
                else:
                    try:
                        created = apply_duplo_job_to_profile(job)
                    except (DuploFormatError, DuploGeometryError) as exc:
                        summary["warnings"].append(
                            f"Job {jn}: skipped new profile: {exc}"
                        )
                        continue
                    summary["created"] += 1
                    existing_by_number[jn] = [created]

        try:
            with transaction.atomic():
                _run_import()
                if options.get("dry_run"):
                    transaction.set_rollback(True)
        except Exception as exc:
            raise CommandError(f"Import failed: {exc}") from exc

        summary["csv_mismatches"] = csv_mismatches
        if options.get("json_output"):
            self.stdout.write(json.dumps(summary, indent=2, default=str))
            return
        self.stdout.write(
            f"Read {summary['records']} record(s): {summary['active_jobs']} active "
            f"job(s), {summary['empty_slots_skipped']} empty slot(s) skipped."
        )
        verb = "Would create" if summary["dry_run"] else "Created"
        self.stdout.write(f"{verb} {summary['created']} cutter profile(s).")
        verb = "Would update" if summary["dry_run"] else "Updated"
        self.stdout.write(f"{verb} {summary['updated']} cutter profile(s).")
        if summary["geometry_fixed"]:
            self.stdout.write(
                "Existing profile geometry fixed: "
                + ", ".join(
                    f"job {row['job']} (profile {row['profile_id']})"
                    for row in summary["geometry_fixed"]
                )
            )
        else:
            self.stdout.write("No existing profile geometry needed correction.")
        if summary["renamed"]:
            self.stdout.write(f"Renamed {len(summary['renamed'])} existing profile(s).")
        if csv_jobs:
            self.stdout.write(
                f"CSV cross-check: {len(csv_mismatches)} mismatch(es); "
                f"{len(csv_only_jobs)} CSV-only active job(s)."
            )
        for warning in summary["warnings"]:
            self.stdout.write(f"WARNING: {warning}")
        for mismatch in csv_mismatches[:20]:
            self.stdout.write(f"CSV mismatch: {mismatch}")
