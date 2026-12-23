"""Import the Ember slots 68-113 template batch and curate the catalog.

Default mode is a read-only dry-run: source files are validated and the full
plan is computed inside a transaction that is rolled back. Pass ``--apply`` to
commit the import, archive old CutterProfiles, create/update the batch
Products, add the no-barcode Program Insert option, seed valid Product
defaults, and hide every other Product.

Take a database backup before ``--apply``, for example::

    pg_dump "$DATABASE_URL" -Fc -f backups/ember-before-slots68-113.dump
    manage.py import_ember_templates --apply --json
"""

from __future__ import annotations

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.impose.template_import import (
    DEFAULT_AM646,
    DEFAULT_CSV,
    DEFAULT_JSON,
    TemplateImportError,
    import_batch,
    load_batch,
)


class Command(BaseCommand):
    help = (
        "Validation/import for the Ember slots 68-113 template batch "
        "(13x19 Duplo templates) plus the no-barcode Program Inserts option. "
        "Default is a dry-run; --apply commits the import, archives old "
        "CutterProfiles, seeds Product defaults, and hides all other "
        "Products without deleting history."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--json-file",
            default=str(DEFAULT_JSON),
            help="Template JSON file (defaults to the bundled slots 68-113 JSON).",
        )
        parser.add_argument(
            "--csv-file",
            default=str(DEFAULT_CSV),
            help="Template CSV mirror used for cross-checking.",
        )
        parser.add_argument(
            "--am646-file",
            default=str(DEFAULT_AM646),
            help="Duplo DC-646 .Am646 file providing exact line units/settings.",
        )
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Commit the import and exclusive catalog curation.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Explicit dry-run (default); mutually exclusive with --apply.",
        )
        parser.add_argument(
            "--no-archive-others",
            dest="archive_others",
            action="store_false",
            default=True,
            help="Do not archive/show-hide old CutterProfiles/Products.",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            dest="json_output",
            help="Print the import/plan summary as JSON.",
        )

    def handle(self, *args, **options):
        if options["apply"] and options["dry_run"]:
            raise CommandError("--apply and --dry-run are mutually exclusive")
        apply = bool(options["apply"])
        try:
            batch = load_batch(
                json_path=Path(options["json_file"]).expanduser(),
                csv_path=Path(options["csv_file"]).expanduser(),
                am646_path=Path(options["am646_file"]).expanduser(),
            )
            summary = import_batch(
                batch,
                apply=apply,
                archive_others=bool(options["archive_others"]),
            )
        except TemplateImportError as exc:
            raise CommandError(f"Template import failed: {exc}") from exc

        if options["json_output"]:
            self.stdout.write(json.dumps(summary, indent=2, default=str))
            return
        self._write_summary(summary, apply)

    def _write_summary(self, summary: dict, apply: bool) -> None:
        mode = "APPLIED" if apply else "DRY-RUN (no changes written)"
        self.stdout.write(f"import_ember_templates [{mode}]")
        self.stdout.write("")
        self.stdout.write(f"  templates validated:        {summary['templates']}")
        self.stdout.write(
            f"  cutter profiles created:    {len(summary['profiles_created'])}"
        )
        self.stdout.write(
            f"  cutter profiles updated:    {len(summary['profiles_updated'])}"
        )
        archived = summary["profiles_archived"]
        self.stdout.write(
            f"  cutter profiles archived:   "
            f"{sum(1 for row in archived if row['was_active'])} newly inactive "
            f"({len(archived)} non-batch total)"
        )
        self.stdout.write(
            "  categories created:         "
            + (", ".join(summary["categories_created"]) or "(none)")
        )
        self.stdout.write(
            f"  products created:           {len(summary['products_created'])}"
        )
        self.stdout.write(
            f"  products updated/republished: "
            f"{len(summary['products_updated'])} field change(s)"
        )
        self.stdout.write(
            f"  products hidden:            {len(summary['products_hidden'])}"
        )
        program_insert = summary.get("program_insert") or {}
        self.stdout.write(
            f"  program insert profile:     {program_insert.get('action')} "
            f"id={program_insert.get('profile_id')} "
            f"product={program_insert.get('product_id')} "
            f"(print_barcode={program_insert.get('print_barcode')})"
        )
        self.stdout.write(
            f"  product defaults seeded:    {len(summary.get('defaults_seeded', []))}"
        )
        self.stdout.write(
            f"  active profiles after:      {summary['active_profile_count']}"
        )
        self.stdout.write(
            f"  active products after:      {summary['active_product_count']}"
        )
        self.stdout.write(f"  normalized product groups:  {summary['group_count']}")
        self.stdout.write(f"  barcode placement all ok:   {summary['barcode_all_ok']}")
        if summary["category_conflicts"]:
            self.stdout.write("")
            self.stdout.write("Category conflicts resolved:")
            for conflict in summary["category_conflicts"]:
                self.stdout.write(
                    f"  slots {conflict['slots']}: {conflict['categories']} -> "
                    f"{conflict['chosen']} ({conflict['reason']})"
                )
        if summary["products_near_reconciled"]:
            self.stdout.write("")
            self.stdout.write("Near-size Products reconciled:")
            for row in summary["products_near_reconciled"]:
                self.stdout.write(
                    f"  product {row['product_id']} {row['product_name']!r} "
                    f"slots {row['profile_slots']}: {row['old_dims']} -> "
                    f"{row['new_dims']}"
                )
        for warning in summary["warnings"]:
            self.stdout.write(f"WARNING: {warning}")
        if not apply:
            self.stdout.write("")
            self.stdout.write(
                "Dry-run: nothing was written. Re-run with --apply to commit."
            )
