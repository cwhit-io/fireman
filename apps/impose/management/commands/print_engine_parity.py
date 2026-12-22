"""Read-only parity check for the Stage 2a print-engine cutover.

Compares resolved JobSpec geometry against legacy template fields for every
imposition template, checks PaperStock pricing against the approved rate sheet,
reports PrinterProfile/PaperStock resolution state, and verifies every saved
Estimate line stock key resolves to a PaperStock row.

Safe to run before the Stage 2a schema/data migration: it only selects legacy
columns/relations and never writes to the database.
"""

from __future__ import annotations

import json
from decimal import Decimal

from django.core.management.base import BaseCommand

from apps.estimates.models import Estimate, PaperStock
from apps.estimates.pricing import STOCKS, price_estimate
from apps.impose.jobspec import JobSpecError, resolve_job_spec
from apps.impose.models import ImpositionTemplate
from apps.routing.models import PrinterProfile, RoutingPreset
from apps.routing.profile_resolution import resolve_profile_stock

PT = 72.0
TOL = 0.01


def _raw_dims(template, size_attr, width_attr, height_attr):
    size_id = getattr(template, f"{size_attr}_id", None)
    if size_id is not None:
        size = getattr(template, size_attr)
        if size is not None:
            return float(size.width), float(size.height)
    width = getattr(template, width_attr, None)
    height = getattr(template, height_attr, None)
    if width is not None and height is not None:
        return float(width), float(height)
    return None


def _legacy_barcode(template):
    program = (
        getattr(template, "cutter_program", None)
        if template.cutter_program_id
        else None
    )
    if program is not None:
        return {
            "duplo_code": str(program.duplo_code or ""),
            "x": float(program.barcode_x)
            if program.barcode_x is not None
            else (
                float(template.barcode_x) if template.barcode_x is not None else None
            ),
            "y": float(program.barcode_y)
            if program.barcode_y is not None
            else (
                float(template.barcode_y) if template.barcode_y is not None else None
            ),
            "width": float(program.barcode_width)
            if program.barcode_width is not None
            else float(template.barcode_width),
            "height": float(program.barcode_height)
            if program.barcode_height is not None
            else float(template.barcode_height),
        }
    return {
        "duplo_code": "",
        "x": float(template.barcode_x) if template.barcode_x is not None else None,
        "y": float(template.barcode_y) if template.barcode_y is not None else None,
        "width": float(template.barcode_width),
        "height": float(template.barcode_height),
    }


def _legacy_layout(template):
    sheet = _raw_dims(template, "sheet_size", "sheet_width", "sheet_height")
    cut = _raw_dims(template, "cut_size", "cut_width", "cut_height")
    if sheet is None:
        return None
    sheet_w, sheet_h = sheet
    bleed = float(template.bleed or 0)
    cols = int(template.columns or 1)
    rows = int(template.rows or 1)
    if cut is not None:
        cut_w, cut_h = cut
        cell_w = cut_w + 2 * bleed
        cell_h = cut_h + 2 * bleed
        grid_w = cols * cell_w
        grid_h = rows * cell_h
        if grid_w <= sheet_w and grid_h <= sheet_h:
            margin_left = (sheet_w - grid_w) / 2
            margin_right = margin_left
            margin_top = (sheet_h - grid_h) / 2
            margin_bottom = margin_top
        else:
            margin_left = margin_right = margin_top = margin_bottom = 0.0
    else:
        cut_w = cut_h = None
        margin_left = float(template.margin_left or 0)
        margin_right = float(template.margin_right or 0)
        margin_top = float(template.margin_top or 0)
        margin_bottom = float(template.margin_bottom or 0)
        cell_w = (sheet_w - margin_left - margin_right) / cols
        cell_h = (sheet_h - margin_top - margin_bottom) / rows
    return {
        "sheet_width": sheet_w,
        "sheet_height": sheet_h,
        "cut_width": cut_w,
        "cut_height": cut_h,
        "bleed": bleed,
        "columns": cols,
        "rows": rows,
        "cell_width": cell_w,
        "cell_height": cell_h,
        "margin_left": margin_left,
        "margin_right": margin_right,
        "margin_top": margin_top,
        "margin_bottom": margin_bottom,
    }


def _close(a, b) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return abs(float(a) - float(b)) <= TOL


class Command(BaseCommand):
    help = "Read-only Stage 2a print-engine parity check."

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true", dest="as_json")
        parser.add_argument(
            "--live-fiery",
            action="store_true",
            help="Fetch Fiery /v4/properties for live attribute validation.",
        )

    def handle(self, *args, **options):
        report = {"templates": [], "stocks": {}, "profiles": [], "estimates": {}}
        drift: list[str] = []

        fiery_properties = None
        if options["live_fiery"]:
            from apps.routing.fiery_api import FieryClient

            try:
                with FieryClient.from_settings() as client:
                    fiery_properties = client.list_properties()
                report["fiery_properties"] = (
                    len(fiery_properties)
                    if isinstance(fiery_properties, list)
                    else None
                )
            except Exception as exc:
                report["fiery_properties_error"] = str(exc)

        templates = ImpositionTemplate.objects.select_related(
            "cutter_profile__sheet_size",
            "cutter_profile__cut_size",
            "cutter_profile__legacy_cutter_program",
            "printer_profile__paper_stock__sheet_size",
            "printer_profile__legacy_routing_preset",
            "paper_stock__sheet_size",
            "routing_preset",
            "cutter_program",
            "cut_size",
            "sheet_size",
        ).order_by("id")
        for template in templates:
            legacy = _legacy_layout(template)
            legacy_barcode = _legacy_barcode(template)
            entry = {
                "id": template.pk,
                "name": template.name,
                "cutter_profile": template.cutter_profile.name
                if template.cutter_profile_id
                else None,
                "printer_profile": template.printer_profile.name
                if template.printer_profile_id
                else None,
                "legacy_fallback": not bool(template.cutter_profile_id),
            }
            if template.cutter_profile_id is None:
                drift.append(
                    f"template {template.pk} {template.name!r} has no cutter_profile"
                )
            try:
                spec = resolve_job_spec(
                    template,
                    fiery_properties=fiery_properties,
                    validate_fiery=fiery_properties is not None,
                )
                geometry = spec.geometry
                entry.update(
                    {
                        "sheet": [geometry.sheet_width, geometry.sheet_height],
                        "cut": [geometry.cut_width, geometry.cut_height],
                        "grid": [geometry.columns, geometry.rows],
                        "cell": [
                            round(geometry.cell_width, 4),
                            round(geometry.cell_height, 4),
                        ],
                        "margins": [
                            round(geometry.margin_left, 4),
                            round(geometry.margin_top, 4),
                            round(geometry.margin_right, 4),
                            round(geometry.margin_bottom, 4),
                        ],
                        "duplo_code": geometry.duplo_code,
                        "paper_stock": spec.media.paper_stock_key,
                        "pcmid": spec.media.pcmid,
                        "print_source": spec.print.source,
                        "warnings": list(spec.warnings),
                    }
                )
                mismatches = []
                if legacy is None:
                    mismatches.append("legacy layout missing")
                else:
                    for key in (
                        "sheet_width",
                        "sheet_height",
                        "cut_width",
                        "cut_height",
                        "bleed",
                        "cell_width",
                        "cell_height",
                        "margin_left",
                        "margin_right",
                        "margin_top",
                        "margin_bottom",
                    ):
                        if not _close(getattr(geometry, key), legacy[key]):
                            mismatches.append(
                                f"{key}: resolved={getattr(geometry, key)!r} "
                                f"legacy={legacy[key]!r}"
                            )
                    if (
                        geometry.columns != legacy["columns"]
                        or geometry.rows != legacy["rows"]
                    ):
                        mismatches.append(
                            f"grid: resolved={geometry.columns}x{geometry.rows} "
                            f"legacy={legacy['columns']}x{legacy['rows']}"
                        )
                if not _close(geometry.barcode_x, legacy_barcode["x"]):
                    mismatches.append(
                        f"barcode_x: resolved={geometry.barcode_x} legacy={legacy_barcode['x']}"
                    )
                if not _close(geometry.barcode_y, legacy_barcode["y"]):
                    mismatches.append(
                        f"barcode_y: resolved={geometry.barcode_y} legacy={legacy_barcode['y']}"
                    )
                if not _close(geometry.barcode_width, legacy_barcode["width"]):
                    mismatches.append(
                        f"barcode_width: resolved={geometry.barcode_width} "
                        f"legacy={legacy_barcode['width']}"
                    )
                if not _close(geometry.barcode_height, legacy_barcode["height"]):
                    mismatches.append(
                        f"barcode_height: resolved={geometry.barcode_height} "
                        f"legacy={legacy_barcode['height']}"
                    )
                entry["legacy_duplo_code"] = legacy_barcode["duplo_code"]
                entry["drift"] = mismatches
                if mismatches:
                    drift.append(
                        f"template {template.pk} {template.name!r}: "
                        + "; ".join(mismatches)
                    )
            except JobSpecError as exc:
                entry["error"] = str(exc)
                drift.append(f"template {template.pk} {template.name!r}: {exc}")
            report["templates"].append(entry)

        stock_rows = list(
            PaperStock.objects.select_related("sheet_size").order_by("id")
        )
        stock_by_key = {row.key: row for row in stock_rows}
        missing_keys = [item.key for item in STOCKS if item.key not in stock_by_key]
        extra_keys = [
            row.key for row in stock_rows if row.key not in {s.key for s in STOCKS}
        ]
        price_mismatches = []
        field_mismatches = []
        for item in STOCKS:
            row = stock_by_key.get(item.key)
            if row is None:
                continue
            expected = (
                Decimal(str(item.price_per_m)) if item.price_per_m is not None else None
            )
            if row.price_per_m != expected:
                price_mismatches.append(
                    f"{item.key}: PaperStock={row.price_per_m} rate_sheet={expected}"
                )
            for field in ("name", "kind", "cmp_item", "core", "carton"):
                if getattr(row, field) != getattr(item, field):
                    field_mismatches.append(
                        f"{item.key}.{field}: PaperStock={getattr(row, field)!r} "
                        f"rate_sheet={getattr(item, field)!r}"
                    )
        report["stocks"] = {
            "rows": len(stock_rows),
            "active": sum(1 for row in stock_rows if row.active),
            "rate_sheet": len(STOCKS),
            "missing_keys": missing_keys,
            "extra_keys": extra_keys,
            "price_mismatches": price_mismatches,
            "field_mismatches": field_mismatches,
            "missing_catalog_identity": [
                row.key for row in stock_rows if not row.fiery_pcmid
            ],
        }
        if missing_keys or extra_keys or price_mismatches:
            drift.append(
                "PaperStock rows do not match the approved rate sheet keys/pricing"
            )

        presets = list(RoutingPreset.objects.order_by("id"))
        profile_rows = list(
            PrinterProfile.objects.select_related(
                "paper_stock", "legacy_routing_preset"
            ).order_by("id")
        )
        for profile in profile_rows:
            options = (
                profile.legacy_routing_preset.fiery_options or {}
                if profile.legacy_routing_preset_id
                else {}
            )
            analysis = resolve_profile_stock(options, stock_rows)
            report["profiles"].append(
                {
                    "id": profile.pk,
                    "name": profile.name,
                    "needs_review": profile.needs_review,
                    "paper_stock": profile.paper_stock.key
                    if profile.paper_stock_id and profile.paper_stock
                    else None,
                    "legacy_preset": profile.legacy_routing_preset.name
                    if profile.legacy_routing_preset_id
                    and profile.legacy_routing_preset
                    else None,
                    "resolution_status": analysis["status"],
                    "resolution_candidates": analysis["candidate_keys"],
                    "resolution_reason": analysis["reason"],
                }
            )
        report["counts"] = {
            "templates": len(report["templates"]),
            "stocks": len(stock_rows),
            "routing_presets": len(presets),
            "printer_profiles": len(profile_rows),
            "needs_review_profiles": sum(
                1 for p in report["profiles"] if p["needs_review"]
            ),
        }

        stock_keys = set(stock_by_key)
        estimate_lines = 0
        resolved_lines = 0
        unresolved = []
        reprice_mismatches = []
        estimates = list(Estimate.objects.only("pk", "title", "lines", "total"))
        for estimate in estimates:
            lines = estimate.lines or []
            for index, line in enumerate(lines):
                if not isinstance(line, dict):
                    continue
                estimate_lines += 1
                for field in (
                    "stock_key",
                    "cut_stock_key",
                    "inside_stock_key",
                    "cover_stock_key",
                ):
                    key = str(line.get(field) or "").strip()
                    if not key or key == "custom":
                        continue
                    if key in stock_keys:
                        resolved_lines += 1
                    else:
                        unresolved.append(
                            f"estimate {estimate.pk} line {index} {field}={key}"
                        )
            try:
                quote = price_estimate(lines)
                if estimate.total is not None and abs(
                    Decimal(quote.total) - Decimal(estimate.total)
                ) > Decimal("0.005"):
                    reprice_mismatches.append(
                        f"estimate {estimate.pk}: stored={estimate.total} repriced={quote.total}"
                    )
            except Exception as exc:
                reprice_mismatches.append(f"estimate {estimate.pk}: {exc}")
        report["estimates"] = {
            "count": len(estimates),
            "line_count": estimate_lines,
            "resolved_stock_references": resolved_lines,
            "unresolved": unresolved,
            "reprice_mismatches": reprice_mismatches,
        }
        if unresolved or reprice_mismatches:
            drift.append("Saved Estimate lines have unresolved stocks or price drift")

        report["drift"] = drift
        report["ok"] = not drift

        if options.get("as_json") or options.get("json"):
            self.stdout.write(json.dumps(report, indent=2, default=str))
        else:
            counts = report["counts"]
            self.stdout.write(
                f"Print engine parity: {counts['templates']} templates, "
                f"{counts['stocks']} stocks, {counts['routing_presets']} presets, "
                f"{counts['printer_profiles']} printer profiles"
            )
            self.stdout.write(
                f"  Geometry drift: {sum(1 for t in report['templates'] if t.get('drift') or t.get('error'))}"
            )
            self.stdout.write(
                f"  PaperStock rate-sheet mismatches: "
                f"{len(missing_keys) + len(extra_keys) + len(price_mismatches)}"
            )
            self.stdout.write(
                f"  Needs-review profiles: {counts['needs_review_profiles']} "
                f"({', '.join(p['name'] + ' -> ' + p['resolution_status'] for p in report['profiles'] if p['needs_review']) or 'none'})"
            )
            self.stdout.write(
                f"  Estimates: {len(estimates)} with {estimate_lines} line(s), "
                f"{resolved_lines} resolved stock reference(s), "
                f"{len(unresolved)} unresolved"
            )
            for item in drift:
                self.stdout.write(f"DRIFT: {item}")
            self.stdout.write("OK" if not drift else "FAILED")
        if drift:
            raise SystemExit(1)
