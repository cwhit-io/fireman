"""Read-only parity/audit check for the Stage 2b print engine.

Verifies every imposition template pairing, compares resolved JobSpec geometry
against the captured golden layouts (tests/golden/template_layouts.json), checks
PaperStock local pricing against the frozen approved rate sheet, reports
PrinterProfile resolution state (including the documented needs_review
exceptions), verifies every saved Estimate line stock key resolves, and checks
that jobs resolve a JobSpec for send.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.estimates.models import Estimate, PaperStock
from apps.estimates.pricing import price_estimate
from apps.estimates.rate_sheet import load_rate_sheet
from apps.impose.jobspec import JobSpecError, job_spec_from_job, resolve_job_spec
from apps.impose.models import ImpositionTemplate
from apps.jobs.models import PrintJob
from apps.routing.models import PrinterProfile
from apps.routing.profile_resolution import resolve_profile_stock

TOL = 0.01
GOLDEN_PATH = Path(settings.BASE_DIR) / "tests" / "golden" / "template_layouts.json"

# Documented Stage 2b needs_review exceptions (no invented stock/pricing links).
DOCUMENTED_NEEDS_REVIEW = {
    "13x19 Text": (
        "No local 13x19 CoatedMatteOffset / 177_216 matching PaperStock; "
        "nullable paper_stock accepted, profile Fiery options carry media."
    ),
    "Print to PDF (Debug)": (
        "Debug queue profile with no paper stock; PDF queue + hold=False."
    ),
}


def _close(a, b) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return abs(float(a) - float(b)) <= TOL


def _golden_mismatches(geometry, expected: dict) -> list[str]:
    mismatches = []
    for key in (
        "sheet_width",
        "sheet_height",
        "cut_width",
        "cut_height",
        "bleed",
        "margin_top",
        "margin_right",
        "margin_bottom",
        "margin_left",
        "gutter_horizontal",
        "gutter_vertical",
        "cell_width",
        "cell_height",
        "barcode_x",
        "barcode_y",
        "barcode_width",
        "barcode_height",
    ):
        if key not in expected:
            continue
        if not _close(getattr(geometry, key), expected[key]):
            mismatches.append(
                f"{key}: resolved={getattr(geometry, key)!r} golden={expected[key]!r}"
            )
    for key in ("columns", "rows"):
        if key in expected and getattr(geometry, key) != expected[key]:
            mismatches.append(
                f"{key}: resolved={getattr(geometry, key)!r} golden={expected[key]!r}"
            )
    for key in ("print_barcode", "duplo_code"):
        if key in expected and getattr(geometry, key) != expected[key]:
            mismatches.append(
                f"{key}: resolved={getattr(geometry, key)!r} golden={expected[key]!r}"
            )
    expected_cells = expected.get("cells")
    if expected_cells is not None:
        actual_cells = [cell.to_dict() for cell in geometry.cells]
        if len(actual_cells) != len(expected_cells):
            mismatches.append(
                f"cells: resolved={len(actual_cells)} golden={len(expected_cells)}"
            )
        else:
            for index, (actual, golden_cell) in enumerate(
                zip(actual_cells, expected_cells, strict=False)
            ):
                for key in (
                    "column",
                    "row",
                    "trim_left",
                    "trim_bottom",
                    "trim_width",
                    "trim_height",
                ):
                    if not _close(actual.get(key), golden_cell.get(key)):
                        mismatches.append(
                            f"cell[{index}].{key}: resolved={actual.get(key)!r} "
                            f"golden={golden_cell.get(key)!r}"
                        )
                        break
    return mismatches


def _load_golden() -> dict:
    if not GOLDEN_PATH.is_file():
        return {}
    payload = json.loads(GOLDEN_PATH.read_text())
    return {entry["name"]: entry for entry in payload.get("templates", [])}


class Command(BaseCommand):
    help = "Read-only Stage 2b print-engine parity and retirement audit."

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

        golden = _load_golden()
        seen_golden = set()
        stock_rows = list(
            PaperStock.objects.select_related("sheet_size").order_by("id")
        )
        stock_by_key = {row.key: row for row in stock_rows}

        templates = ImpositionTemplate.objects.select_related(
            "cutter_profile__sheet_size",
            "cutter_profile__cut_size",
            "printer_profile__paper_stock__sheet_size",
            "paper_stock__sheet_size",
        ).order_by("id")
        for template in templates:
            entry = {
                "id": template.pk,
                "name": template.name,
                "cutter_profile": template.cutter_profile.name
                if template.cutter_profile_id
                else None,
                "printer_profile": template.printer_profile.name
                if template.printer_profile_id
                else None,
                "paper_stock": template.paper_stock.key
                if template.paper_stock_id
                else None,
            }
            if template.cutter_profile_id is None:
                drift.append(
                    f"template {template.pk} {template.name!r} has no cutter_profile"
                )
            profile = template.cutter_profile if template.cutter_profile_id else None
            if profile is not None:
                for label, stock in (
                    ("paper_stock", template.paper_stock),
                    (
                        "printer_profile stock",
                        template.printer_profile.paper_stock
                        if template.printer_profile_id
                        else None,
                    ),
                ):
                    if stock is not None and not profile.sheet_matches_paper_stock(
                        stock
                    ):
                        message = (
                            f"template {template.pk} {template.name!r} cutter sheet "
                            f"does not match {label} {stock.key!r}"
                        )
                        entry.setdefault("pairing_errors", []).append(message)
                        drift.append(message)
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
                        "resolved_paper_stock": spec.media.paper_stock_key,
                        "pcmid": spec.media.pcmid,
                        "print_source": spec.print.source,
                        "warnings": list(spec.warnings),
                    }
                )
                golden_entry = golden.get(template.name)
                if golden_entry is not None:
                    seen_golden.add(template.name)
                    mismatches = _golden_mismatches(
                        geometry, golden_entry.get("resolved_geometry", {})
                    )
                    entry["golden_mismatches"] = mismatches
                    if mismatches:
                        drift.append(
                            f"template {template.pk} {template.name!r}: "
                            + "; ".join(mismatches)
                        )
                elif golden:
                    entry["golden_mismatches"] = []
            except JobSpecError as exc:
                entry["error"] = str(exc)
                drift.append(f"template {template.pk} {template.name!r}: {exc}")
            report["templates"].append(entry)

        # PaperStock local pricing vs the frozen approved rate sheet.
        rate_sheet = load_rate_sheet()
        missing_keys = [
            item["key"] for item in rate_sheet if item["key"] not in stock_by_key
        ]
        rate_keys = {item["key"] for item in rate_sheet}
        extra_keys = [row.key for row in stock_rows if row.key not in rate_keys]
        price_mismatches = []
        field_mismatches = []
        for item in rate_sheet:
            row = stock_by_key.get(item["key"])
            if row is None:
                continue
            expected_price = item["price_per_m"]
            if row.price_per_m != expected_price:
                price_mismatches.append(
                    f"{item['key']}: PaperStock={row.price_per_m} "
                    f"rate_sheet={expected_price}"
                )
            for field, item_key in (
                ("name", "name"),
                ("kind", "kind"),
                ("cmp_item", "cmp_item"),
                ("core", "core"),
                ("carton", "carton"),
                ("notes", "note"),
            ):
                item_value = item.get(item_key) or ("" if field == "notes" else None)
                row_value = getattr(row, field)
                if field == "core":
                    row_value = bool(row_value)
                    item_value = bool(item_value)
                elif field in {"cmp_item", "notes"}:
                    row_value = row_value or ""
                    item_value = item_value or ""
                if row_value != item_value:
                    field_mismatches.append(
                        f"{item['key']}.{field}: PaperStock={row_value!r} "
                        f"rate_sheet={item_value!r}"
                    )
        report["stocks"] = {
            "rows": len(stock_rows),
            "active": sum(1 for row in stock_rows if row.active),
            "rate_sheet": len(rate_sheet),
            "missing_keys": missing_keys,
            "extra_keys": extra_keys,
            "price_mismatches": price_mismatches,
            "field_mismatches": field_mismatches,
            "missing_catalog_identity": [
                row.key for row in stock_rows if not row.fiery_pcmid
            ],
        }
        if missing_keys or extra_keys or price_mismatches or field_mismatches:
            drift.append(
                "PaperStock rows do not match the approved rate sheet keys/pricing"
            )

        # PrinterProfile resolution state + documented needs_review exceptions.
        profile_rows = list(
            PrinterProfile.objects.select_related("paper_stock").order_by("id")
        )
        for profile in profile_rows:
            analysis = resolve_profile_stock(profile.fiery_options or {}, stock_rows)
            if profile.paper_stock_id:
                resolution = f"linked:{profile.paper_stock.key}"
            else:
                resolution = f"unlinked:{analysis['status']}"
            entry = {
                "id": profile.pk,
                "name": profile.name,
                "needs_review": profile.needs_review,
                "paper_stock": profile.paper_stock.key
                if profile.paper_stock_id and profile.paper_stock
                else None,
                "resolution_status": resolution,
                "resolution_candidates": analysis["candidate_keys"],
                "resolution_reason": analysis["reason"],
                "printer_queue": profile.printer_queue,
                "hold": profile.hold,
            }
            if profile.needs_review:
                expected_note = DOCUMENTED_NEEDS_REVIEW.get(profile.name)
                if expected_note is None:
                    drift.append(
                        f"PrinterProfile {profile.pk} {profile.name!r} is needs_review "
                        "(not a documented exception)"
                    )
                    entry["exception"] = None
                else:
                    entry["exception"] = expected_note
            report["profiles"].append(entry)
        report["counts"] = {
            "templates": len(report["templates"]),
            "stocks": len(stock_rows),
            "printer_profiles": len(profile_rows),
            "needs_review_profiles": sum(
                1 for p in report["profiles"] if p["needs_review"]
            ),
            "golden_templates_checked": len(seen_golden),
        }

        # Estimate lines must resolve to PaperStock rows and reprice cleanly.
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
                        f"estimate {estimate.pk}: stored={estimate.total} "
                        f"repriced={quote.total}"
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

        # Every job with a template must resolve a JobSpec (the send contract).
        jobs = list(
            PrintJob.objects.select_related(
                "imposition_template__cutter_profile__sheet_size",
                "imposition_template__cutter_profile__cut_size",
                "imposition_template__printer_profile__paper_stock",
                "printer_profile",
                "paper_stock",
            )
        )
        job_errors = []
        job_specs_resolved = 0
        for job in jobs:
            if not job.imposition_template_id:
                continue
            try:
                job_spec_from_job(job, use_snapshot=False, validate_fiery=False)
                job_specs_resolved += 1
            except JobSpecError as exc:
                job_errors.append(f"job {job.pk}: {exc}")
        report["jobs"] = {
            "count": len(jobs),
            "template_jobs_resolved": job_specs_resolved,
            "errors": job_errors,
        }
        if job_errors:
            drift.append("Some jobs cannot resolve a JobSpec for send")

        report["drift"] = drift
        report["ok"] = not drift

        if options.get("as_json") or options.get("json"):
            self.stdout.write(json.dumps(report, indent=2, default=str))
        else:
            counts = report["counts"]
            self.stdout.write(
                f"Print engine parity: {counts['templates']} templates, "
                f"{counts['stocks']} stocks, {counts['printer_profiles']} printer profiles, "
                f"{counts['golden_templates_checked']} golden template(s) checked"
            )
            self.stdout.write(
                f"  Geometry drift: "
                f"{sum(1 for t in report['templates'] if t.get('golden_mismatches') or t.get('error'))}"
            )
            self.stdout.write(
                f"  PaperStock rate-sheet mismatches: "
                f"{len(missing_keys) + len(extra_keys) + len(price_mismatches) + len(field_mismatches)}"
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
            self.stdout.write(
                f"  Jobs: {report['jobs']['template_jobs_resolved']} template job(s) "
                f"resolve JobSpec, {len(job_errors)} error(s)"
            )
            for item in drift:
                self.stdout.write(f"DRIFT: {item}")
            self.stdout.write("OK" if not drift else "FAILED")
        if drift:
            raise SystemExit(1)
