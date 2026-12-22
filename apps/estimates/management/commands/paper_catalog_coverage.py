"""Coverage check/list of PaperStock rows with and without a fiery_pcmid."""

import json

from django.core.management.base import BaseCommand

from apps.estimates.paper_catalog import catalog_coverage


class Command(BaseCommand):
    help = (
        "List PaperStock rows with/without a Fiery catalog pcmid, including "
        "active/unmapped and needs-manual-mapping coverage."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--json",
            action="store_true",
            help="Print the coverage report as JSON.",
        )

    def handle(self, *args, **options):
        coverage = catalog_coverage()
        if options["json"]:
            self.stdout.write(json.dumps(coverage, indent=2, sort_keys=True))
            return
        self.stdout.write("PaperStock Fiery pcmid coverage")
        self.stdout.write(
            f"  total: {coverage['total']} | mapped: {coverage['mapped_count']} | "
            f"unmapped: {coverage['unmapped_count']}"
        )
        self.stdout.write(
            f"  active: {coverage['active_count']} | active+mapped: "
            f"{coverage['active_mapped_count']} | active-unmapped: "
            f"{coverage['active_unmapped_count']} | needs manual mapping: "
            f"{coverage['needs_manual_mapping_count']}"
        )
        self.stdout.write("\nWith pcmid:")
        for item in coverage["mapped"]:
            state = "active" if item["active"] else "inactive"
            self.stdout.write(
                f"  - {item['key']} -> [{item['fiery_pcmid']}] "
                f"{item['fiery_catalog_name']} ({state})"
            )
        if not coverage["mapped"]:
            self.stdout.write("  (none)")
        self.stdout.write("\nWithout pcmid (needs manual mapping):")
        for item in coverage["unmapped"]:
            state = "active" if item["active"] else "inactive"
            manual = "needs-manual-mapping" if item["needs_manual_mapping"] else "—"
            self.stdout.write(f"  - {item['key']}: {item['name']} ({state}, {manual})")
        if not coverage["unmapped"]:
            self.stdout.write("  (none)")
