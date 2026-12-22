"""Apply the Option A curation plan to the Stage 1 models (data only).

Default mode is a read-only dry-run: the plan is computed but nothing is
written. ``--apply`` commits the plan inside one transaction. ``--json``
emits the full plan (changes, warnings, info, counts) as JSON.

The plan comes from the Option A audit (docs/PRINT_ENGINE.md, "Option A
curation"): archive the listed test/duplicate/one-off cutter profiles,
merge orientation-flipped duplicate products, fill ambiguous categories and
unambiguous defaults, and clone sheet-class print presets onto paper stocks
still at field defaults. Post-retirement the command reads only Product,
CutterProfile, PaperStock, and ProductCategory; steps that depended on the
retired Size/ImpositionTemplate/PrinterProfile tables are skipped with an
info note. No rows are ever deleted; local pricing and Fiery catalog
identity are never touched.

Examples::

    manage.py curate_products                 # dry-run summary
    manage.py curate_products --json          # dry-run, full JSON plan
    manage.py curate_products --apply         # commit the plan
    manage.py curate_products --apply --json  # commit, then emit the plan
"""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.impose.curation import apply_curation_plan, build_curation_plan


class Command(BaseCommand):
    help = (
        "Plan (default, read-only) or apply (--apply) the Option A curation: "
        "archive test/duplicate cutter profiles, curate Products, and clone "
        "sheet-class print presets onto PaperStocks still at field defaults."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Commit the plan (default is a read-only dry-run).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Explicit dry-run (the default); mutually exclusive with --apply.",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            dest="json_output",
            help="Emit the full plan as JSON instead of the human summary.",
        )

    def handle(self, *args, **options):
        if options["apply"] and options["dry_run"]:
            raise CommandError("--apply and --dry-run are mutually exclusive")

        apply = options["apply"]
        if apply:
            with transaction.atomic():
                plan = build_curation_plan()
                applied = apply_curation_plan(plan)
        else:
            # Pure read-only: build_curation_plan never writes.
            plan = build_curation_plan()
            applied = {}

        plan["dry_run"] = not apply
        plan["applied"] = applied

        if options["json_output"]:
            self.stdout.write(json.dumps(plan, indent=2, default=str))
            return

        self._write_summary(plan, apply)

    def _write_summary(self, plan: dict, apply: bool) -> None:
        counts = plan["counts"]
        mode = "APPLIED" if apply else "DRY-RUN (no changes written)"
        self.stdout.write(f"curate_products [{mode}]")
        self.stdout.write("")
        self.stdout.write("Planned changes:")
        self.stdout.write(
            f"  cutter profiles to archive:      {counts['profiles_to_archive']}"
            f" ({counts['profiles_already_inactive']} already inactive)"
        )
        self.stdout.write(
            f"  orphan zero-option profiles:     {counts['orphan_profiles_to_archive']}"
        )
        self.stdout.write(
            f"  duplicate products to deactivate: {counts['products_to_deactivate']}"
        )
        self.stdout.write(
            f"  zero-option products to deactivate: "
            f"{counts['zero_option_products_to_deactivate']}"
        )
        self.stdout.write(
            f"  products to update:              {counts['products_to_update']}"
            f" ({counts['product_field_changes']} field changes)"
        )
        self.stdout.write(
            f"  job product FK repoints:         {counts['job_product_repoints']}"
        )
        self.stdout.write(
            f"  stock presets to clone:          {counts['stock_presets_to_clone']}"
        )
        self.stdout.write(
            f"  total field changes:            {counts['total_changes']}"
        )
        if apply:
            self.stdout.write("")
            self.stdout.write(f"Applied: {plan['applied']}")

        for entry in plan["archive_profiles"]:
            if entry["changes"]:
                self.stdout.write(
                    f"  archive profile {entry['id']} {entry['name']!r}: "
                    f"{entry['reason']}"
                )
        for merge in plan["product_merges"]:
            if merge["changes"]:
                self.stdout.write(
                    f"  deactivate product {merge['deactivated_id']} "
                    f"{merge['deactivated_name']!r} (duplicate of "
                    f"{merge['canonical_id']} {merge['canonical_name']!r})"
                )
        for entry in plan.get("zero_option_products", []):
            if entry["changes"]:
                self.stdout.write(
                    f"  deactivate zero-option product {entry['id']} {entry['name']!r}"
                )
        for entry in plan.get("orphan_profiles", []):
            if entry["changes"]:
                self.stdout.write(
                    f"  deactivate orphan profile {entry['id']} {entry['name']!r}: "
                    f"{entry['reason']}"
                )
        for entry in plan.get("job_product_repoints", []):
            self.stdout.write(
                f"  repoint {entry['model']} {entry['job_id']} product "
                f"{entry['from_product_id']} -> {entry['to_product_id']}"
            )
        for update in plan["product_updates"]:
            fields = ", ".join(c["field"] for c in update["changes"])
            self.stdout.write(
                f"  update product {update['id']} {update['name']!r}: {fields}"
            )
        for clone in plan["stock_preset_clones"]:
            self.stdout.write(
                f"  clone preset onto stock {clone['stock_key']!r} from "
                f"{clone['source_stock_key']!r}"
            )
            for adjustment in clone["adjustments"]:
                self.stdout.write(f"    adjustment: {adjustment}")
            for warning in clone["warnings"]:
                self.stdout.write(f"    warning: {warning}")

        self.stdout.write("")
        self.stdout.write(f"Warnings ({len(plan['warnings'])}):")
        for warning in plan["warnings"]:
            self.stdout.write(f"  ! {warning}")
        self.stdout.write("")
        self.stdout.write(f"Info ({len(plan['info'])}):")
        for item in plan["info"]:
            self.stdout.write(f"  - {item}")
        if not apply:
            self.stdout.write("")
            self.stdout.write(
                "Dry-run: nothing was written. Re-run with --apply to commit."
            )
