"""Shadow comparison of PaperStock rows against the live Fiery paper catalog."""

import json

from django.core.management.base import BaseCommand, CommandError

from apps.estimates.paper_catalog import paper_catalog_shadow_report


class Command(BaseCommand):
    help = (
        "Compare local PaperStock rows (and approved rate sheet) against the "
        "read-only Fiery paper catalog: matched, ambiguous, unmatched, and "
        "possible candidates."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--json",
            action="store_true",
            help="Print the full report as JSON.",
        )

    def handle(self, *args, **options):
        try:
            report = paper_catalog_shadow_report()
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            raise CommandError(f"Paper catalog report failed: {exc}") from exc

        if options["json"]:
            self.stdout.write(json.dumps(report, indent=2, sort_keys=True))
            return

        summary = report["summary"]
        self.stdout.write("Fiery paper catalog shadow report")
        self.stdout.write(
            f"  PaperStock rows: {summary['paper_stocks']} | "
            f"catalog entries: {summary['catalog_entries']}"
        )
        self.stdout.write(
            f"  matched: {summary['matched_pairs']} | "
            f"ambiguous: {summary['ambiguous_stocks']} | "
            f"unmatched local: {summary['unmatched_stocks']} | "
            f"unmatched catalog: {summary['unmatched_catalog_entries']}"
        )
        pricing = report.get("local_pricing_check", {})
        pricing_problems = len(pricing.get("missing", [])) + len(
            pricing.get("field_mismatches", [])
        )
        self.stdout.write(
            f"  local pricing check: {pricing_problems} problem(s) against "
            f"{pricing.get('pricing_stocks', 0)} approved rate-sheet stocks"
        )
        coverage = report.get("coverage", {})
        if coverage:
            self.stdout.write(
                f"  pcmid coverage: {coverage['mapped_count']}/{coverage['total']} "
                f"mapped, {coverage['unmapped_count']} unmapped, "
                f"{coverage['needs_manual_mapping_count']} need manual mapping"
            )
            if coverage.get("unmapped"):
                self.stdout.write(
                    "  without pcmid: "
                    + ", ".join(item["key"] for item in coverage["unmapped"])
                )

        self.stdout.write("\nMatched:")
        for item in report["matched"]:
            self.stdout.write(
                f"  - {item['stock_key']} <-> [{item['catalog_id']}] "
                f"{item['catalog_name']}"
            )
        if not report["matched"]:
            self.stdout.write("  (none)")

        self.stdout.write("\nAmbiguous (not linked):")
        for item in report["ambiguous"]:
            names = ", ".join(
                f"[{c['catalog_id']}] {c['name']}" for c in item["candidates"]
            )
            self.stdout.write(
                f"  - {item['stock_key']}: {item['reason']} Candidates: {names}"
            )
        if not report["ambiguous"]:
            self.stdout.write("  (none)")

        self.stdout.write("\nUnmatched local stocks (possible candidates):")
        for item in report["unmatched_stocks"]:
            if item["possible_candidates"]:
                candidates = "; ".join(
                    f"[{c['catalog_id']}] {c['name']} ({', '.join(c['reasons'])})"
                    for c in item["possible_candidates"]
                )
            else:
                candidates = "none"
            self.stdout.write(f"  - {item['stock_key']}: {candidates}")
        if not report["unmatched_stocks"]:
            self.stdout.write("  (none)")

        self.stdout.write("\nUnmatched Fiery catalog entries:")
        for item in report["unmatched_catalog"]:
            stocks = ", ".join(item["possible_stocks"]) or "none"
            self.stdout.write(
                f"  - [{item['catalog_id']}] {item['name']} "
                f"({item['status']}; possible local: {stocks})"
            )
        if not report["unmatched_catalog"]:
            self.stdout.write("  (none)")
