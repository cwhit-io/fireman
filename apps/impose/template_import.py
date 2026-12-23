"""Import the owner's Ember slots 68-110 template batch and curate the catalog.

The batch is described by three owner files bundled in
``apps/impose/data/slots_68_110``:

* ``Ember_Impose_Templates_Slots68-110.json`` (authoritative names, metadata,
  finished sizes, grid, trim/gutter/cut/crease positions and cells),
* ``Ember_Impose_Templates_Slots68-110.csv`` (flat mirror of the JSON), and
* ``Ember_Impose_Slots68-110.Am646`` (Duplo DC-646 250-record file providing
  exact 0.1 mm line units, machine/slot settings and flags).

Import behavior (idempotent, scoped to JSON ``slot_range``):

* Creates/updates one active ``CutterProfile`` per template with ``duplo_code``
  equal to the three-digit slot/barcode (068-110), exact geometry derived from
  the Am646 units (with the six sparse DIRECT-mode records completed from the
  JSON), exact Duplo settings, crease lines, ``bleed=0`` and auto barcode.
* Archives (``active=False``, never deletes) every other CutterProfile so no
  old layout can feed derived product options.
* Groups the batch by orientation-normalized finished cut size, reuses the
  canonical existing Product where the size matches (including one documented
  0.2 pt rounding reconciliation), creates the missing Products, assigns
  owner categories, clears stale defaults, and hides (``is_active=False`` and
  ``is_published=False``, never deletes) every other Product.

Callers are expected to take a database backup (e.g. ``pg_dump``) before
running the management command with ``--apply``.
"""

from __future__ import annotations

import csv
import io
import json
from collections import defaultdict
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.cutter.duplo import (
    DuploJob,
    duplo_job_to_profile_fields,
    parse_am646_file,
)
from apps.cutter.duplo_geometry import validate_duplo_profile
from apps.cutter.models import CutterProfile
from apps.impose.barcode import (
    artwork_rects_for_geometry,
    resolve_barcode_placement,
)
from apps.impose.jobspec import resolve_profile_geometry
from apps.impose.models import Product, ProductCategory
from apps.impose.options import derive_options, normalized_dims

POINTS_PER_INCH = 72.0
MM_PER_INCH = 25.4

DATA_DIR = Path(__file__).resolve().parent / "data" / "slots_68_110"
DEFAULT_JSON = DATA_DIR / "Ember_Impose_Templates_Slots68-110.json"
DEFAULT_CSV = DATA_DIR / "Ember_Impose_Templates_Slots68-110.csv"
DEFAULT_AM646 = DATA_DIR / "Ember_Impose_Slots68-110.Am646"

CATEGORY_BY_CODE = {
    "BC": "Business Card",
    "BK": "Bookmark",
    "FL": "Flyer",
    "GC": "Greeting Card",
    "PC": "Postcard",
    "RC": "Rack Card",
    "SQ": "Square Card",
}

# Deterministic tie-break when one finished size has templates in two
# categories. The documented conflict is slot 85 (GC_A2_4up) vs slot 98
# (PC_5.5x8.5_4up); the existing 5.5x8.5 Product is "Half Page Postcard", so
# Postcard wins and the folded greeting-card variant stays an option.
CATEGORY_CONFLICT_PRIORITY = {
    "Postcard": 0,
    "Flyer": 1,
    "Greeting Card": 2,
    "Rack Card": 3,
    "Bookmark": 4,
    "Business Card": 5,
    "Square Card": 6,
}

# Existing Product 28 is 396 x 306 pt (old 4.25" = 107.9 mm); the new Am646
# stores 4.25" as 108.0 mm (306.144 pt). Reconcile that rounding difference
# rather than creating a near-duplicate Product.
NEAR_PRODUCT_TOLERANCE_PT = Decimal("0.2")

SOURCE_MODE_WIZARD = "WIZARD"
SOURCE_MODE_DIRECT = "DIRECT"


class TemplateImportError(ValueError):
    """The bundled source files disagree or cannot be represented safely."""


@dataclass(frozen=True)
class TemplateSpec:
    slot: int
    barcode_id: str
    name: str
    category_code: str
    category_name: str
    description: str
    mode: str
    folder: str
    json_data: dict[str, Any]
    profile_values: dict[str, Any]

    @property
    def cut_width(self) -> Decimal:
        return self.profile_values["cut_width"]

    @property
    def cut_height(self) -> Decimal:
        return self.profile_values["cut_height"]


@dataclass(frozen=True)
class TemplateBatch:
    templates: tuple[TemplateSpec, ...]
    json_path: Path
    csv_path: Path
    am646_path: Path

    @property
    def slots(self) -> tuple[int, ...]:
        return tuple(t.slot for t in self.templates)


def _decimal(value: Any) -> Decimal:
    return Decimal(f"{float(value):.3f}")


def _close(first: float, second: float, tolerance: float) -> bool:
    return abs(float(first) - float(second)) <= tolerance


def _parse_mm_list(raw: str) -> list[float]:
    text = (raw or "").strip()
    if not text:
        return []
    return [float(part) for part in text.split(",")]


def _expected_profile_name(template: dict[str, Any]) -> str:
    return str(template["name"]).strip()


def load_batch(
    *,
    json_path: Path | str = DEFAULT_JSON,
    csv_path: Path | str = DEFAULT_CSV,
    am646_path: Path | str = DEFAULT_AM646,
) -> TemplateBatch:
    """Load and cross-validate the three source files.

    Raises :class:`TemplateImportError` when the CSV disagrees with the JSON,
    the Am646 records disagree with the JSON, the Am646 file is not the
    250-record file, or any resulting profile fails geometry/Duplo/barcode
    validation.
    """
    json_path = Path(json_path)
    csv_path = Path(csv_path)
    am646_path = Path(am646_path)
    for path in (json_path, csv_path, am646_path):
        if not path.is_file():
            raise TemplateImportError(f"Template source file not found: {path}")

    document = json.loads(json_path.read_text(encoding="utf-8"))
    if document.get("schema_version") != "1.0":
        raise TemplateImportError("Unsupported template JSON schema_version.")
    if document.get("template_count") != len(document.get("templates", [])):
        raise TemplateImportError("Template JSON template_count does not match data.")
    slot_range = document.get("slot_range") or []
    if len(slot_range) != 2:
        raise TemplateImportError("Template JSON slot_range is missing.")
    first_slot, last_slot = int(slot_range[0]), int(slot_range[1])
    expected_slots = list(range(first_slot, last_slot + 1))
    templates_in = list(document.get("templates", []))
    if [int(t.get("slot", -1)) for t in templates_in] != expected_slots:
        raise TemplateImportError(
            f"Template JSON must contain consecutive slots {first_slot}-{last_slot}."
        )

    sheet = document.get("sheet") or {}
    expected_sheet_w = float(sheet.get("width_in", 13.0)) * POINTS_PER_INCH
    expected_sheet_h = float(sheet.get("length_in", 19.0)) * POINTS_PER_INCH
    if not (
        _close(expected_sheet_w, 936.0, 0.01) and _close(expected_sheet_h, 1368.0, 0.01)
    ):
        raise TemplateImportError("Template batch is not designed for the 13x19 sheet.")

    _verify_csv(csv_path, templates_in)

    records = parse_am646_file(am646_path.read_bytes())
    if len(records) != 250:
        raise TemplateImportError(
            f"Am646 file must contain 250 records; found {len(records)}."
        )
    by_task: dict[int, DuploJob] = {}
    for record in records:
        if record.task_number:
            if record.task_number in by_task:
                raise TemplateImportError(
                    f"Am646 contains duplicate task number {record.task_number}."
                )
            by_task[record.task_number] = record

    seen_names: set[str] = set()
    specs: list[TemplateSpec] = []
    barcode_min_lead: float | None = None
    for template in templates_in:
        slot = int(template["slot"])
        barcode_id = str(template["barcode_id"])
        if barcode_id != f"{slot:03d}":
            raise TemplateImportError(
                f"Slot {slot}: barcode_id {barcode_id!r} is not the zero-padded slot."
            )
        name = _expected_profile_name(template)
        if not name or len(name) > 100:
            raise TemplateImportError(f"Slot {slot}: invalid profile name.")
        if name in seen_names:
            raise TemplateImportError(f"Duplicate template name {name!r}.")
        seen_names.add(name)
        mode = str(template["mode"])
        if mode not in (SOURCE_MODE_WIZARD, SOURCE_MODE_DIRECT):
            raise TemplateImportError(f"Slot {slot}: unknown mode {mode!r}.")
        category_code = str(template["category"])
        if category_code not in CATEGORY_BY_CODE:
            raise TemplateImportError(
                f"Slot {slot}: unknown category {category_code!r}."
            )

        record = by_task.get(slot)
        if record is None:
            raise TemplateImportError(f"Slot {slot}: missing Am646 record.")
        _verify_am646_record(template, record, mode)

        fields = _profile_fields_for_template(template, record)
        profile_values = _profile_values(template, fields, category_code)
        _verify_profile_geometry(template, profile_values)
        geometry, warnings = resolve_profile_geometry(
            _profile_namespace(profile_values), validate_fit=False, warn=True
        )
        if warnings:
            raise TemplateImportError(
                f"Slot {slot}: geometry resolver warnings: {'; '.join(warnings)}"
            )
        validation = validate_duplo_profile(_profile_namespace(profile_values))
        if not validation.ok:
            raise TemplateImportError(
                f"Slot {slot}: invalid Duplo profile: " + "; ".join(validation.errors)
            )
        placement = resolve_barcode_placement(
            geometry.sheet_width,
            geometry.sheet_height,
            artwork_rects_for_geometry(geometry),
            None,
            None,
        )
        if not placement.available or placement.source != "auto":
            raise TemplateImportError(
                f"Slot {slot}: barcode placement unavailable: "
                + " ".join(placement.reasons)
            )
        if placement.lead_clearance_mm is not None:
            barcode_min_lead = (
                placement.lead_clearance_mm
                if barcode_min_lead is None
                else min(barcode_min_lead, placement.lead_clearance_mm)
            )
        specs.append(
            TemplateSpec(
                slot=slot,
                barcode_id=barcode_id,
                name=name,
                category_code=category_code,
                category_name=CATEGORY_BY_CODE[category_code],
                description=str(template.get("description") or "").strip(),
                mode=mode,
                folder=str(template.get("folded_size_in") or "").strip(),
                json_data=template,
                profile_values=profile_values,
            )
        )

    if barcode_min_lead is None or barcode_min_lead < 9.0:
        raise TemplateImportError(
            "Batch does not satisfy Duplo barcode lead clearance (minimum 9 mm)."
        )

    return TemplateBatch(
        templates=tuple(specs),
        json_path=json_path,
        csv_path=csv_path,
        am646_path=am646_path,
    )


def _verify_csv(csv_path: Path, templates: list[dict[str, Any]]) -> None:
    raw = csv_path.read_bytes()
    text = None
    for encoding in ("utf-8-sig", "utf-8", "utf-16", "latin-1"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise TemplateImportError(f"Could not decode CSV file {csv_path}.")
    rows = list(csv.DictReader(io.StringIO(text)))
    if len(rows) != len(templates):
        raise TemplateImportError(
            f"CSV has {len(rows)} row(s); JSON has {len(templates)} template(s)."
        )
    string_fields = ("barcode_id", "name", "category", "mode", "description")
    numeric_fields = (
        "finished_width_in",
        "finished_length_in",
        "finished_width_mm",
        "finished_length_mm",
        "cols",
        "rows",
        "up",
        "gutter_x_mm",
        "gutter_y_mm",
        "max_bleed_x_mm",
        "max_bleed_y_mm",
        "side_trim_right_mm",
        "side_trim_left_mm",
        "lead_trim_mm",
        "trail_trim_mm",
        "waste_pct",
    )
    list_fields = ("slitters_mm", "cuts_mm", "creases_mm")
    optional_fields = ("folded_size_in", "crease_type")
    for row, template in zip(rows, templates, strict=True):
        slot = int(template["slot"])
        if int(row.get("slot", -1)) != slot:
            raise TemplateImportError(f"Slot {slot}: CSV row order/slot mismatch.")
        for field in string_fields:
            if (row.get(field) or "").strip() != str(template.get(field) or ""):
                raise TemplateImportError(
                    f"Slot {slot}: CSV {field} disagrees with JSON."
                )
        for field in numeric_fields:
            csv_value = float(row[field])
            json_value = float(template[field])
            tolerance = 0.011 if field.endswith("_in") else 0.001
            if not _close(csv_value, json_value, tolerance):
                raise TemplateImportError(
                    f"Slot {slot}: CSV {field}={csv_value} disagrees with "
                    f"JSON={json_value}."
                )
        for field in list_fields:
            csv_values = _parse_mm_list(row.get(field, ""))
            json_values = [float(v) for v in template.get(field) or []]
            if len(csv_values) != len(json_values) or any(
                not _close(a, b, 0.001)
                for a, b in zip(csv_values, json_values, strict=True)
            ):
                raise TemplateImportError(
                    f"Slot {slot}: CSV {field} disagrees with JSON."
                )
        for field in optional_fields:
            csv_value = (row.get(field) or "").strip() or None
            json_value = template.get(field)
            if csv_value != json_value:
                raise TemplateImportError(
                    f"Slot {slot}: CSV {field} disagrees with JSON."
                )


def _verify_am646_record(template: dict[str, Any], record: DuploJob, mode: str) -> None:
    slot = int(template["slot"])
    name = _expected_profile_name(template)
    if record.job_name != name:
        raise TemplateImportError(
            f"Slot {slot}: Am646 job_name {record.job_name!r} != {name!r}."
        )
    expected_sheet_w = round(330.2 * 10)
    expected_sheet_h = round(482.6 * 10)
    if (record.sheet_width_units, record.sheet_length_units) != (
        expected_sheet_w,
        expected_sheet_h,
    ):
        raise TemplateImportError(f"Slot {slot}: Am646 sheet size is not 13x19.")
    expected_flags = (1, 1) if mode == SOURCE_MODE_WIZARD else (0, 0)
    if (record.flags_c0, record.flags_c1) != expected_flags:
        raise TemplateImportError(
            f"Slot {slot}: Am646 mode flags {(record.flags_c0, record.flags_c1)} "
            f"disagree with {mode}."
        )
    expected_slitters = [round(float(v) * 10) for v in template["slitters_mm"]]
    if list(record.slitter_slots) != expected_slitters:
        raise TemplateImportError(
            f"Slot {slot}: Am646 slitter slots disagree with JSON."
        )
    expected_cuts = sorted(
        round(float(v) * 10) for v in template["cuts_mm"] if float(v)
    )
    actual_cuts = sorted(v for v in record.transverse_cut_slots if v)
    if actual_cuts != expected_cuts:
        raise TemplateImportError(f"Slot {slot}: Am646 cuts disagree with JSON.")
    expected_creases = sorted(
        round(float(v) * 10) for v in template["creases_mm"] if float(v)
    )
    actual_creases = sorted(v for v in record.crease_slots if v)
    if actual_creases != expected_creases:
        raise TemplateImportError(f"Slot {slot}: Am646 creases disagree with JSON.")

    if mode == SOURCE_MODE_DIRECT:
        # Sparse DIRECT records leave Block B zero; geometry comes from JSON.
        if (
            record.finished_width_units
            or record.finished_length_units
            or record.cards_across
            or record.cards_along
            or record.trim_margin_lead_units
            or record.trim_margin_right_units
        ):
            raise TemplateImportError(
                f"Slot {slot}: DIRECT record unexpectedly carries Block B data."
            )
        return

    expected_width = round(float(template["finished_width_mm"]) * 10)
    expected_length = round(float(template["finished_length_mm"]) * 10)
    expected_lead = round(float(template["lead_trim_mm"]) * 10)
    expected_right = round(float(template["side_trim_right_mm"]) * 10)
    expected_cols = int(template["cols"])
    expected_rows = int(template["rows"])
    expected_col_mask = (
        (1 << (expected_cols - 1)) - 1
        if expected_cols > 1 and float(template["gutter_x_mm"]) > 0
        else 0
    )
    expected_row_mask = (
        (1 << (expected_rows - 1)) - 1
        if expected_rows > 1 and float(template["gutter_y_mm"]) > 0
        else 0
    )
    expected = {
        "finished_width_units": (record.finished_width_units, expected_width),
        "finished_length_units": (record.finished_length_units, expected_length),
        "cards_across": (record.cards_across, expected_cols),
        "cards_along": (record.cards_along, expected_rows),
        "column_gutter_mask": (record.column_gutter_mask, expected_col_mask),
        "row_gutter_mask": (record.row_gutter_mask, expected_row_mask),
        "trim_margin_lead_units": (record.trim_margin_lead_units, expected_lead),
        "trim_margin_right_units": (
            record.trim_margin_right_units,
            expected_right,
        ),
    }
    for label, (actual, want) in expected.items():
        if actual != want:
            raise TemplateImportError(
                f"Slot {slot}: Am646 {label}={actual} disagrees with JSON ({want})."
            )


def _profile_fields_for_template(
    template: dict[str, Any], record: DuploJob
) -> dict[str, Any]:
    if str(template["mode"]) == SOURCE_MODE_WIZARD:
        return duplo_job_to_profile_fields(record)
    cols = int(template["cols"])
    rows = int(template["rows"])
    gutter_x = float(template["gutter_x_mm"])
    gutter_y = float(template["gutter_y_mm"])
    completed = replace(
        record,
        finished_width_units=round(float(template["finished_width_mm"]) * 10),
        finished_length_units=round(float(template["finished_length_mm"]) * 10),
        cards_across=cols,
        cards_along=rows,
        column_gutter_mask=((1 << (cols - 1)) - 1 if cols > 1 and gutter_x > 0 else 0),
        row_gutter_mask=((1 << (rows - 1)) - 1 if rows > 1 and gutter_y > 0 else 0),
        trim_margin_lead_units=round(float(template["lead_trim_mm"]) * 10),
        trim_margin_right_units=round(float(template["side_trim_right_mm"]) * 10),
    )
    return duplo_job_to_profile_fields(completed)


def _profile_values(
    template: dict[str, Any],
    fields: dict[str, Any],
    category_code: str,
) -> dict[str, Any]:
    if not fields.get("cut_width_pt") or not fields.get("cut_height_pt"):
        raise TemplateImportError(
            f"Slot {template['slot']}: derived geometry has no cut size."
        )
    category_name = CATEGORY_BY_CODE[category_code]
    note = (
        f"Ember slots 68-110 · slot {template['slot']} · {category_name} · "
        f"{template['mode']}"
    )
    description = str(template.get("description") or "").strip()
    if description:
        note = f"{note} · {description}"
    return {
        "name": _expected_profile_name(template),
        "duplo_code": str(template["barcode_id"]),
        "active": True,
        "notes": note,
        "sheet_width": _decimal(fields["sheet_width_pt"]),
        "sheet_height": _decimal(fields["sheet_height_pt"]),
        "cut_width": _decimal(fields["cut_width_pt"]),
        "cut_height": _decimal(fields["cut_height_pt"]),
        "bleed": Decimal("0.000"),
        "margin_top": _decimal(fields["margin_top_pt"]),
        "margin_right": _decimal(fields["margin_right_pt"]),
        "margin_bottom": _decimal(fields["margin_bottom_pt"]),
        "margin_left": _decimal(fields["margin_left_pt"]),
        "gutter_horizontal": _decimal(fields["gutter_horizontal_pt"]),
        "gutter_vertical": _decimal(fields["gutter_vertical_pt"]),
        "columns": int(fields["columns"]),
        "rows": int(fields["rows"]),
        "crease_lines": list(fields["crease_lines"]),
        "slit_lines": list(fields["slit_lines"]),
        "perforation_lines": list(fields["perforation_lines"]),
        "duplo_settings": dict(fields["duplo_settings"]),
        "barcode_x": None,
        "barcode_y": None,
        "barcode_width": Decimal("102.331"),
        "barcode_height": Decimal("17.008"),
        "print_barcode": True,
    }


def _profile_namespace(values: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(**values)


def _verify_profile_geometry(template: dict[str, Any], values: dict[str, Any]) -> None:
    """Verify the derived CutterProfile geometry matches the JSON cells."""
    slot = int(template["slot"])
    geometry, _warnings = resolve_profile_geometry(
        _profile_namespace(values), validate_fit=False, warn=False
    )
    tolerance_mm = 0.25
    margin_tolerance_mm = 0.6
    sheet_w_mm = 330.2
    sheet_h_mm = 482.6

    def mm(points: float) -> float:
        return float(points) * MM_PER_INCH / POINTS_PER_INCH

    checks = [
        ("sheet width", mm(geometry.sheet_width), sheet_w_mm),
        ("sheet height", mm(geometry.sheet_height), sheet_h_mm),
        ("cut width", mm(geometry.cut_width), float(template["finished_width_mm"])),
        ("cut height", mm(geometry.cut_height), float(template["finished_length_mm"])),
        ("margin top", mm(geometry.margin_top), float(template["lead_trim_mm"])),
        ("margin bottom", mm(geometry.margin_bottom), float(template["trail_trim_mm"])),
        (
            "margin right",
            mm(geometry.margin_right),
            float(template["side_trim_right_mm"]),
        ),
        ("margin left", mm(geometry.margin_left), float(template["side_trim_left_mm"])),
        (
            "gutter horizontal",
            mm(geometry.gutter_horizontal),
            float(template["gutter_x_mm"]),
        ),
        (
            "gutter vertical",
            mm(geometry.gutter_vertical),
            float(template["gutter_y_mm"]),
        ),
    ]
    for label, actual, expected in checks:
        limit = margin_tolerance_mm if label.startswith("margin ") else tolerance_mm
        if abs(actual - expected) > limit:
            raise TemplateImportError(
                f"Slot {slot}: derived {label} {actual:.3f} mm != JSON {expected} mm."
            )
    if (int(geometry.columns), int(geometry.rows)) != (
        int(template["cols"]),
        int(template["rows"]),
    ):
        raise TemplateImportError(f"Slot {slot}: derived grid differs from JSON.")

    cells = {(cell.column, cell.row): cell for cell in geometry.cells}
    cols = int(template["cols"])
    for cell in template["cells"]:
        json_col = int(cell["col"])
        row = int(cell["row"])
        # JSON columns run right-to-left; Ember columns run left-to-right.
        resolved = cells.get((cols - 1 - json_col, row))
        if resolved is None:
            raise TemplateImportError(
                f"Slot {slot}: derived geometry missing cell col={json_col} row={row}."
            )
        expected_left = sheet_w_mm - float(cell["x_end_mm"])
        expected_bottom = sheet_h_mm - float(cell["y_end_mm"])
        for label, actual, expected in (
            ("cell left", mm(resolved.trim_left), expected_left),
            ("cell bottom", mm(resolved.trim_bottom), expected_bottom),
            ("cell width", mm(resolved.trim_width), float(cell["width_mm"])),
            ("cell height", mm(resolved.trim_height), float(cell["height_mm"])),
        ):
            if abs(actual - expected) > margin_tolerance_mm:
                raise TemplateImportError(
                    f"Slot {slot}: derived {label} for "
                    f"col={json_col} row={row} ({actual:.3f} mm) != JSON "
                    f"({expected:.3f} mm)."
                )


def _norm_key(cut_width: Decimal, cut_height: Decimal) -> tuple[Decimal, Decimal]:
    dims = normalized_dims((cut_width, cut_height))
    if dims is None:
        raise TemplateImportError("Profile is missing cut dimensions.")
    return dims


def _product_name(specs: list[TemplateSpec], category_name: str) -> str:
    if len(specs) == 1 and specs[0].description:
        return specs[0].description[:100]
    first = specs[0]
    width_in = float(first.cut_width) / POINTS_PER_INCH
    height_in = float(first.cut_height) / POINTS_PER_INCH
    base = f"{width_in:g} × {height_in:g} in {category_name}"
    return base[:100]


def _resolve_category(
    specs: list[TemplateSpec],
    existing_product: Product | None,
) -> tuple[str, dict[str, Any] | None]:
    categories = sorted({spec.category_name for spec in specs})
    if len(categories) == 1:
        return categories[0], None
    chosen = None
    reason = ""
    if (
        existing_product is not None
        and existing_product.category_id
        and existing_product.category.name in categories
    ):
        chosen = existing_product.category.name
        reason = "existing Product category"
    else:
        chosen = min(
            categories,
            key=lambda name: (CATEGORY_CONFLICT_PRIORITY.get(name, 99), name),
        )
        reason = "category priority tie-break"
    conflict = {
        "slots": [spec.slot for spec in specs],
        "categories": categories,
        "chosen": chosen,
        "reason": reason,
    }
    return chosen, conflict


def _canonical_product(candidates: list[Product]) -> Product:
    return max(
        candidates,
        key=lambda product: (
            product.is_active,
            product.is_published,
            product.print_jobs.count(),
            -product.pk,
        ),
    )


def _find_product_for_group(
    all_products: list[Product], norm: tuple[Decimal, Decimal]
) -> tuple[Product | None, bool]:
    exact = [
        product
        for product in all_products
        if normalized_dims((product.final_width, product.final_height)) == norm
    ]
    if exact:
        return _canonical_product(exact), False
    near = []
    for product in all_products:
        product_norm = normalized_dims((product.final_width, product.final_height))
        if product_norm is None:
            continue
        if (
            abs(product_norm[0] - norm[0]) <= NEAR_PRODUCT_TOLERANCE_PT
            and abs(product_norm[1] - norm[1]) <= NEAR_PRODUCT_TOLERANCE_PT
        ):
            near.append(product)
    if near:
        return _canonical_product(near), True
    return None, False


def import_batch(
    batch: TemplateBatch,
    *,
    apply: bool = False,
    archive_others: bool = True,
) -> dict[str, Any]:
    """Plan or apply the batch import and exclusive catalog curation.

    ``apply=False`` runs the same code inside a transaction and rolls it back,
    so dry-run validation exercises every check without writing data.
    """
    with transaction.atomic():
        summary = _import_batch_inner(batch, apply=apply, archive_others=archive_others)
        if not apply:
            transaction.set_rollback(True)
    summary["dry_run"] = not apply
    summary["applied"] = bool(apply)
    return summary


def _import_batch_inner(
    batch: TemplateBatch, *, apply: bool, archive_others: bool
) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "json_file": str(batch.json_path),
        "csv_file": str(batch.csv_path),
        "am646_file": str(batch.am646_path),
        "templates": len(batch.templates),
        "profiles_created": [],
        "profiles_updated": [],
        "profiles_archived": [],
        "categories_created": [],
        "products_created": [],
        "products_updated": [],
        "products_near_reconciled": [],
        "products_hidden": [],
        "category_conflicts": [],
        "category_changes": [],
        "defaults_cleared": [],
        "warnings": [],
    }

    used_category_names = sorted({spec.category_name for spec in batch.templates})
    categories: dict[str, ProductCategory] = {}
    for name in used_category_names:
        category = ProductCategory.objects.filter(name=name).first()
        if category is None:
            category = ProductCategory.objects.create(name=name, description="")
            summary["categories_created"].append(name)
        categories[name] = category

    imported_profiles: dict[int, CutterProfile] = {}
    for spec in batch.templates:
        profile = _find_existing_profile(spec)
        if profile is None:
            profile = CutterProfile(**spec.profile_values)
            profile.full_clean()
            profile.save()
            summary["profiles_created"].append(
                {"slot": spec.slot, "id": profile.pk, "name": profile.name}
            )
        else:
            was_code = profile.duplo_code
            for field, value in spec.profile_values.items():
                setattr(profile, field, value)
            profile.full_clean()
            profile.save()
            summary["profiles_updated"].append(
                {
                    "slot": spec.slot,
                    "id": profile.pk,
                    "name": profile.name,
                    "previous_code": was_code,
                }
            )
        imported_profiles[spec.slot] = profile

    imported_profile_ids = {profile.pk for profile in imported_profiles.values()}
    if archive_others:
        other_profiles = list(
            CutterProfile.objects.exclude(pk__in=imported_profile_ids).order_by("id")
        )
        for profile in other_profiles:
            was_active = profile.active
            if was_active:
                profile.active = False
                profile.save(update_fields=["active", "updated_at"])
            summary["profiles_archived"].append(
                {
                    "id": profile.pk,
                    "name": profile.name,
                    "duplo_code": profile.duplo_code,
                    "was_active": was_active,
                }
            )

    all_products = list(
        Product.objects.select_related("category")
        .prefetch_related("print_jobs")
        .order_by("id")
    )

    groups: dict[tuple[Decimal, Decimal], list[TemplateSpec]] = defaultdict(list)
    for spec in batch.templates:
        groups[_norm_key(spec.cut_width, spec.cut_height)].append(spec)

    included_products: dict[int, Product] = {}
    included_specs_by_product: dict[int, list[TemplateSpec]] = {}
    for norm in sorted(groups.keys()):
        specs = sorted(groups[norm], key=lambda spec: spec.slot)
        existing, near = _find_product_for_group(all_products, norm)
        group_category, conflict = _resolve_category(specs, existing)
        if conflict is not None:
            summary["category_conflicts"].append(conflict)
        first_profile = imported_profiles[specs[0].slot]
        representative_w = first_profile.cut_width
        representative_h = first_profile.cut_height
        if existing is not None:
            product = existing
            changes: dict[str, Any] = {}
            if product.category_id != categories[group_category].pk:
                changes["category"] = (
                    product.category.name if product.category_id else None,
                    group_category,
                )
                product.category = categories[group_category]
            if not product.is_active:
                product.is_active = True
                changes["is_active"] = (False, True)
            if not product.is_published:
                product.is_published = True
                changes["is_published"] = (False, True)
            if near:
                old_w, old_h = product.final_width, product.final_height
                if old_w >= old_h:
                    new_w, new_h = (
                        max(representative_w, representative_h),
                        min(representative_w, representative_h),
                    )
                else:
                    new_w, new_h = (
                        min(representative_w, representative_h),
                        max(representative_w, representative_h),
                    )
                if (new_w, new_h) != (old_w, old_h):
                    product.final_width = new_w
                    product.final_height = new_h
                summary["products_near_reconciled"].append(
                    {
                        "profile_slots": [spec.slot for spec in specs],
                        "product_id": product.pk,
                        "product_name": product.name,
                        "old_dims": [str(old_w), str(old_h)],
                        "new_dims": [
                            str(product.final_width),
                            str(product.final_height),
                        ],
                    }
                )
            if changes:
                product.save()
                for field, (old, new) in changes.items():
                    summary[
                        "category_changes"
                        if field == "category"
                        else "products_updated"
                    ].append(
                        {
                            "product_id": product.pk,
                            "name": product.name,
                            "field": field,
                            "from": old,
                            "to": new,
                        }
                    )
        else:
            product = Product.objects.create(
                name=_product_name(specs, group_category),
                final_width=representative_w,
                final_height=representative_h,
                category=categories[group_category],
                is_published=True,
                is_active=True,
            )
            summary["products_created"].append(
                {
                    "id": product.pk,
                    "name": product.name,
                    "final_width": str(product.final_width),
                    "final_height": str(product.final_height),
                    "category": group_category,
                    "profile_slots": [spec.slot for spec in specs],
                }
            )
        included_products[product.pk] = product
        included_specs_by_product.setdefault(product.pk, []).extend(specs)

    # Clear stale defaults and verify every included Product has options.
    for product in included_products.values():
        options = derive_options(product)
        if not options:
            raise TemplateImportError(
                f"Product {product.pk} {product.name!r} derived zero options."
            )
        valid_pairs = {
            (option.cutter_profile_id, option.paper_stock_id) for option in options
        }
        default_pair = (
            product.default_cutter_profile_id,
            product.default_paper_stock_id,
        )
        if (
            product.default_cutter_profile_id is not None
            or product.default_paper_stock_id is not None
        ) and default_pair not in valid_pairs:
            old_pair = default_pair
            product.default_cutter_profile = None
            product.default_paper_stock = None
            product.save(
                update_fields=[
                    "default_cutter_profile",
                    "default_paper_stock",
                    "updated_at",
                ]
            )
            summary["defaults_cleared"].append(
                {
                    "product_id": product.pk,
                    "name": product.name,
                    "old_pair": [
                        old_pair[0],
                        old_pair[1],
                    ],
                }
            )

    included_ids = set(included_products)
    others = Product.objects.exclude(pk__in=included_ids).filter(
        Q(is_active=True) | Q(is_published=True)
    )
    for product in others.order_by("id"):
        summary["products_hidden"].append(
            {
                "id": product.pk,
                "name": product.name,
                "was_active": product.is_active,
                "was_published": product.is_published,
                "jobs": product.print_jobs.count(),
            }
        )
    if others.exists():
        others.update(is_active=False, is_published=False)

    # Final verification before commit/rollback.
    active_profile_ids = set(
        CutterProfile.objects.filter(active=True).values_list("id", flat=True)
    )
    if active_profile_ids != imported_profile_ids:
        raise TemplateImportError(
            "Active CutterProfiles do not match the imported batch after apply."
        )
    active_products = list(Product.objects.filter(is_active=True))
    if {p.pk for p in active_products} != included_ids:
        raise TemplateImportError(
            "Active Products do not match the imported batch after apply."
        )
    for product in active_products:
        if not product.is_published:
            raise TemplateImportError(
                f"Imported Product {product.pk} {product.name!r} is not published."
            )
        if not derive_options(product):
            raise TemplateImportError(
                f"Imported Product {product.pk} {product.name!r} has zero options."
            )
    if archive_others:
        hidden_active = Product.objects.exclude(pk__in=included_ids).filter(
            Q(is_active=True) | Q(is_published=True)
        )
        if hidden_active.exists():
            raise TemplateImportError(
                "Some non-batch Products remain active or published."
            )

    summary["imported_profile_ids"] = sorted(imported_profile_ids)
    summary["included_product_ids"] = sorted(included_ids)
    summary["active_profile_count"] = len(active_profile_ids)
    summary["active_product_count"] = len(active_products)
    summary["group_count"] = len(groups)
    summary["barcode_all_ok"] = True
    summary["finished_at"] = timezone.now().isoformat()
    return summary


def _find_existing_profile(spec: TemplateSpec) -> CutterProfile | None:
    by_code = list(CutterProfile.objects.filter(duplo_code=spec.barcode_id))
    if len(by_code) > 1:
        raise TemplateImportError(
            f"Multiple CutterProfiles already share duplo_code {spec.barcode_id!r}."
        )
    profile = by_code[0] if by_code else None
    if profile is None:
        by_name = list(CutterProfile.objects.filter(name=spec.name))
        if len(by_name) > 1:
            raise TemplateImportError(
                f"Multiple CutterProfiles already share name {spec.name!r}."
            )
        profile = by_name[0] if by_name else None
    name_conflict = CutterProfile.objects.filter(name=spec.name)
    if profile is not None:
        name_conflict = name_conflict.exclude(pk=profile.pk)
    if name_conflict.exists():
        raise TemplateImportError(
            f"CutterProfile name {spec.name!r} is already used by another profile."
        )
    return profile


def verify_batch_against_database(batch: TemplateBatch) -> dict[str, Any]:
    """Read-only verification of the live DB after an import (for probes)."""
    profiles = {
        profile.duplo_code: profile
        for profile in CutterProfile.objects.filter(active=True)
    }
    missing = [
        spec.barcode_id for spec in batch.templates if spec.barcode_id not in profiles
    ]
    if missing:
        raise TemplateImportError(f"Missing active profiles: {missing}")
    bad_barcode = []
    for spec in batch.templates:
        profile = profiles[spec.barcode_id]
        geometry, _warnings = resolve_profile_geometry(
            profile, validate_fit=False, warn=False
        )
        placement = resolve_barcode_placement(
            geometry.sheet_width,
            geometry.sheet_height,
            artwork_rects_for_geometry(geometry),
            None,
            None,
        )
        if not placement.available or placement.source != "auto":
            bad_barcode.append(spec.slot)
    if bad_barcode:
        raise TemplateImportError(f"Barcode placement failed for slots: {bad_barcode}")
    active_products = Product.objects.filter(is_active=True)
    zero_option = [str(p) for p in active_products if not derive_options(p)]
    if zero_option:
        raise TemplateImportError(f"Active products with zero options: {zero_option}")
    return {
        "active_profiles": len(profiles),
        "active_products": active_products.count(),
        "published_products": active_products.filter(is_published=True).count(),
        "zero_option_products": zero_option,
        "barcode_all_ok": True,
    }
