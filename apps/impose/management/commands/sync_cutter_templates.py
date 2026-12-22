"""Ensure every geometry-valid CutterProfile has a paired ImpositionTemplate."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand
from django.db import transaction

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import ImpositionTemplate, ProductCategory
from apps.impose.template_sync import ensure_templates_for_cutter_profiles
from apps.routing.models import PrinterProfile


class Command(BaseCommand):
    help = (
        "Create missing ImpositionTemplates for geometry-valid CutterProfiles "
        "(idempotent; preserves existing templates/pairings)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would be created without writing templates.",
        )
        parser.add_argument(
            "--json",
            action="store_true",
            dest="as_json",
            help="Emit the sync report as JSON.",
        )

    def handle(self, *args, **options):
        dry_run = bool(options["dry_run"])
        with transaction.atomic():
            result = ensure_templates_for_cutter_profiles(
                cutter_profile_model=CutterProfile,
                template_model=ImpositionTemplate,
                category_model=ProductCategory,
                printer_profile_model=PrinterProfile,
                paper_stock_model=PaperStock,
                dry_run=dry_run,
            )
        if options["as_json"]:
            self.stdout.write(json.dumps(result, indent=2, default=str))
            return
        verb = "Would create" if dry_run else "Created"
        self.stdout.write(
            f"Audited {result['profiles_checked']} cutter profile(s): "
            f"{result['already_paired']} already paired, "
            f"{verb.lower()} {result['created']} template(s), "
            f"{result['skipped']} skipped."
        )
        for entry in result["created_templates"]:
            details = [entry["category"] or "uncategorized"]
            if entry["paper_stock"]:
                details.append(f"stock={entry['paper_stock']}")
            if entry["printer_profile"]:
                details.append(f"printer={entry['printer_profile']}")
            self.stdout.write(
                f"  {entry['profile_id']}: {entry['template_name']} "
                f"({', '.join(details)})"
            )
        for entry in result["skipped_profiles"]:
            self.stdout.write(
                f"  skipped profile {entry['profile_id']} "
                f"{entry['profile_name']!r}: {entry['reason']}"
            )
