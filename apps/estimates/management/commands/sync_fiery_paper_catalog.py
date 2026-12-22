"""Read-only sync of Fiery paper catalog identity fields onto PaperStock."""

import json

from django.core.management.base import BaseCommand, CommandError

from apps.estimates.paper_catalog import sync_paper_catalog


class Command(BaseCommand):
    help = (
        "Upsert Fiery paper catalog identity fields (pcmid/media attrs) onto "
        "matched PaperStock rows. Local pricing and rows are never touched."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show what would be matched/updated without writing.",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            help="Print the full result as JSON.",
        )

    def handle(self, *args, **options):
        try:
            result = sync_paper_catalog(dry_run=options["dry_run"])
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            raise CommandError(f"Paper catalog sync failed: {exc}") from exc

        if options["json"]:
            self.stdout.write(json.dumps(result, indent=2, sort_keys=True))
            return

        summary = result["report"]["summary"]
        mode = "DRY RUN" if result["dry_run"] else "SYNC"
        self.stdout.write(
            f"{mode}: {summary['paper_stocks']} PaperStock rows vs "
            f"{summary['catalog_entries']} Fiery catalog entries"
        )
        self.stdout.write(
            f"  matched pairs: {summary['matched_pairs']} | "
            f"ambiguous: {summary['ambiguous_stocks']} | "
            f"unmatched local: {summary['unmatched_stocks']}"
        )
        if result.get("deactivated") or result.get("needs_manual_mapping"):
            verb = "Would deactivate" if result["dry_run"] else "Deactivated"
            keys = result.get("deactivated") or []
            self.stdout.write(
                f"{verb} (unmapped, needs manual mapping): {', '.join(keys) or '(none)'}"
            )
            if result.get("needs_manual_mapping"):
                self.stdout.write(
                    "Needs manual mapping: " + ", ".join(result["needs_manual_mapping"])
                )
        if result.get("missing_catalog"):
            self.stdout.write(
                "Linked stocks with missing catalog entries: "
                + ", ".join(result["missing_catalog"])
            )
        if result["updated"]:
            verb = "Would update" if result["dry_run"] else "Updated"
            self.stdout.write(f"{verb}: {', '.join(result['updated'])}")
        else:
            self.stdout.write("No unambiguous matches to update.")
        coverage = result["report"].get("coverage", {})
        if coverage:
            self.stdout.write(
                f"pcmid coverage: {coverage['mapped_count']}/{coverage['total']} mapped, "
                f"{coverage['unmapped_count']} unmapped, "
                f"{coverage['active_unmapped_count']} active-unmapped"
            )
        self.stdout.write(
            "Local pricing fields were not modified; run "
            "`manage.py paper_catalog_shadow_report` for full candidates."
        )
