"""Read-only parity/audit check for the Option A print engine.

Verifies every CutterProfile resolves press geometry, compares resolved
geometry against the captured golden layouts
(tests/golden/template_layouts.json), checks that every Product derives its
sellable options (cutter profile x paper stock) and that each derived option
resolves a JobSpec, checks PaperStock local pricing against the frozen
approved rate sheet, reports PrinterProfile resolution state (including the
documented needs_review exceptions), verifies every saved Estimate line stock
key resolves, and checks that jobs with a product option resolve a JobSpec
for send.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.cutter.models import CutterProfile
from apps.estimates.models import Estimate, PaperStock
from apps.estimates.pricing import price_estimate
from apps.estimates.rate_sheet import load_rate_sheet
from apps.impose.jobspec import (
    JobSpecError,
    job_spec_from_job,
    resolve_profile_geometry,
)
from apps.impose.models import Product
from apps.impose.options import (
    cutter_sheet_dims,
    derive_option_groups,
    resolve_product_job_spec,
)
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
    """Golden entries indexed by cutter-profile name (template names can differ)."""
    if not GOLDEN_PATH.is_file():
        return {}
    payload = json.loads(GOLDEN_PATH.read_text())
    indexed = {}
    for entry in payload.get("templates", []):
        profile_name = (entry.get("cutter_profile") or {}).get("name") or entry["name"]
        indexed[profile_name] = entry
    return indexed


class Command(BaseCommand):
    help = "Read-only Option A print-engine parity and retirement audit."

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true", dest="as_json")
        parser.add_argument(
            "--live-fiery",
            action="store_true",
            help="Fetch Fiery /v4/properties for live attribute validation.",
        )

    def handle(self, *args, **options):
        report = {
            "cutter_profiles": [],
            "products": [],
            "stocks": {},
            "profiles": [],
            "estimates": {},
        }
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

        # Every CutterProfile with press sheet dimensions must resolve press
        # geometry; golden-shaped profiles are compared against the captured
        # ground truth. Profiles without any sheet dimensions are inert (they
        # derive no product options and cannot be imposed) and are skipped,
        # matching the pre-retirement audit which only saw paired templates.
        profiles = CutterProfile.objects.select_related(
            "sheet_size", "cut_size"
        ).order_by("id")
        skipped_no_dims = 0
        for profile in profiles:
            entry = {
                "id": profile.pk,
                "name": profile.name,
                "active": profile.active,
            }
            if cutter_sheet_dims(profile) is None:
                entry["skipped"] = "no press sheet dimensions"
                skipped_no_dims += 1
                report["cutter_profiles"].append(entry)
                continue
            try:
                geometry, warnings = resolve_profile_geometry(profile)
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
                        "warnings": list(warnings),
                    }
                )
                golden_entry = golden.get(profile.name)
                if golden_entry is not None:
                    seen_golden.add(profile.name)
                    mismatches = _golden_mismatches(
                        geometry, golden_entry.get("resolved_geometry", {})
                    )
                    entry["golden_mismatches"] = mismatches
                    if mismatches:
                        drift.append(
                            f"cutter profile {profile.pk} {profile.name!r}: "
                            + "; ".join(mismatches)
                        )
                elif golden:
                    entry["golden_mismatches"] = []
            except JobSpecError as exc:
                entry["error"] = str(exc)
                drift.append(f"cutter profile {profile.pk} {profile.name!r}: {exc}")
            report["cutter_profiles"].append(entry)

        # Every Product must derive its sellable options, and each derived
        # option (cutter profile x paper stock) must resolve a JobSpec.
        products = Product.objects.order_by("id")
        option_count = 0
        option_errors = []
        for product in products:
            entry = {
                "id": product.pk,
                "name": product.name,
                "active": product.is_active,
            }
            try:
                groups = derive_option_groups(product, include_inactive=True)
            except Exception as exc:  # noqa: BLE001 - audit reports every failure
                entry["error"] = str(exc)
                drift.append(f"product {product.pk} {product.name!r}: {exc}")
                report["products"].append(entry)
                continue
            entry["option_groups"] = len(groups)
            entry["options"] = sum(len(group.options) for group in groups)
            option_count += entry["options"]
            for group in groups:
                for option in group.options:
                    try:
                        resolve_product_job_spec(
                            product,
                            group.cutter_profile,
                            stock_by_key.get(option.paper_stock_key),
                            fiery_properties=fiery_properties,
                            validate_fiery=fiery_properties is not None,
                        )
                    except JobSpecError as exc:
                        option_errors.append(
                            f"product {product.pk} {product.name!r} option "
                            f"{option.label!r}: {exc}"
                        )
            report["products"].append(entry)
        if option_errors:
            drift.extend(option_errors)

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
            "cutter_profiles": len(report["cutter_profiles"]),
            "profiles_without_sheet_dims": skipped_no_dims,
            "products": len(report["products"]),
            "derived_options": option_count,
            "stocks": len(stock_rows),
            "printer_profiles": len(profile_rows),
            "needs_review_profiles": sum(
                1 for p in report["profiles"] if p["needs_review"]
            ),
            "golden_profiles_checked": len(seen_golden),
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

        # Every job with a product option must resolve a JobSpec (send contract).
        jobs = list(
            PrintJob.objects.select_related(
                "product",
                "cutter_profile__sheet_size",
                "cutter_profile__cut_size",
                "paper_stock",
                "printer_profile",
            )
        )
        job_errors = []
        job_specs_resolved = 0
        jobs_without_option = 0
        for job in jobs:
            if not job.has_imposition_source:
                jobs_without_option += 1
                continue
            try:
                job_spec_from_job(job, use_snapshot=False, validate_fiery=False)
                job_specs_resolved += 1
            except JobSpecError as exc:
                job_errors.append(f"job {job.pk}: {exc}")
        report["jobs"] = {
            "count": len(jobs),
            "option_jobs_resolved": job_specs_resolved,
            "jobs_without_option": jobs_without_option,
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
                f"Print engine parity: {counts['cutter_profiles']} cutter profiles, "
                f"{counts['products']} products ({counts['derived_options']} derived "
                f"options), {counts['stocks']} stocks, "
                f"{counts['printer_profiles']} printer profiles, "
                f"{counts['golden_profiles_checked']} golden profile(s) checked"
            )
            self.stdout.write(
                f"  Geometry drift: "
                f"{sum(1 for p in report['cutter_profiles'] if p.get('golden_mismatches') or p.get('error'))}"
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
                f"  Jobs: {report['jobs']['option_jobs_resolved']} option job(s) "
                f"resolve JobSpec, {report['jobs']['jobs_without_option']} without "
                f"an option, {len(job_errors)} error(s)"
            )
            for item in drift:
                self.stdout.write(f"DRIFT: {item}")
            self.stdout.write("OK" if not drift else "FAILED")
        if drift:
            raise SystemExit(1)
