"""Apply owner-approved PaperStock catalog mappings and retirements."""

import json

from django.core.management.base import BaseCommand, CommandError

from apps.estimates.paper_catalog_curation import curate_paper_stocks


class Command(BaseCommand):
    help = (
        "Plan (default, read-only) or apply (--apply) the owner-approved "
        "PaperStock catalog mappings and retirement of unused stock rows. "
        "Mappings are populated from the live Fiery paper catalog."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Write the curation plan (default is a read-only dry run).",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            help="Print the full plan/result as JSON.",
        )

    def handle(self, *args, **options):
        try:
            result = curate_paper_stocks(dry_run=not options["apply"])
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            raise CommandError(f"PaperStock curation failed: {exc}") from exc

        public = {
            key: value for key, value in result.items() if not key.startswith("_")
        }
        if options["json"]:
            self.stdout.write(json.dumps(public, indent=2, sort_keys=True))
            return

        mode = "DRY RUN" if result["dry_run"] else "APPLY"
        summary = result["summary"]
        self.stdout.write(f"curate_paper_stocks [{mode}]")
        self.stdout.write(
            f"  mappings: {summary['mappings']} "
            f"({summary['mapping_changes']} change(s) needed)"
        )
        for item in result["mappings"]:
            state = "update" if item["changed"] else "unchanged"
            collisions = (
                " | collisions: " + ", ".join(item["collisions"])
                if item["collisions"]
                else ""
            )
            self.stdout.write(
                f"  - {item['stock_key']} -> [{item['pcmid']}] "
                f"{item['catalog_name']} ({state}){collisions}"
            )
            if item["changed"]:
                self.stdout.write(
                    f"      active {item['active_before']} -> {item['active_after']} | "
                    f"pcmid {item['pcmid_before'] or '(none)'} -> {item['pcmid']}"
                )
                self.stdout.write(
                    f"      notes {item['note_before']!r} -> {item['note_after']!r}"
                )
        self.stdout.write(f"  preset syncs: {summary['preset_syncs']}")
        for item in result.get("preset_sync", []):
            fields = ", ".join(sorted(item["changes"]))
            self.stdout.write(
                f"  - [{item['pcmid']}] {item['source_key']} -> "
                f"{item['target_key']}: {fields}"
            )
        self.stdout.write(
            f"  retirements: delete={summary['retired_delete']} "
            f"archive={summary['retired_archive']} "
            f"absent={summary['retired_absent']}"
        )
        for item in result["retirements"]:
            if item["action"] == "absent":
                continue
            refs = ", ".join(f"{k}={v}" for k, v in sorted(item["references"].items()))
            self.stdout.write(
                f"  - {item['key']} ({item['action']})"
                + (f" references: {refs}" if refs else "")
            )
        if result["errors"]:
            self.stdout.write("  errors:")
            for error in result["errors"]:
                self.stdout.write(f"  - {error}")
        if not result["dry_run"]:
            self.stdout.write(f"  updated: {', '.join(result['updated']) or '(none)'}")
            self.stdout.write(f"  deleted: {', '.join(result['deleted']) or '(none)'}")
            self.stdout.write(
                f"  archived: {', '.join(result['archived']) or '(none)'}"
            )
            synced = [item["target_key"] for item in result.get("preset_synced", [])]
            self.stdout.write(f"  preset synced: {', '.join(synced) or '(none)'}")
        else:
            self.stdout.write("  No changes written (run with --apply to commit).")
