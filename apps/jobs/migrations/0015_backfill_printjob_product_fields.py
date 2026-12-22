"""Backfill Option A product fields on existing legacy PrintJobs.

Data-only migration (kept separate from the 0014 schema migration: on
postgres the backfill UPDATEs leave pending RI trigger events that make the
FK CREATE INDEX statements fail when both run in one transaction).

Pairs each legacy job with its Product/CutterProfile/PaperStock/
PrinterProfile where unambiguous, without changing how old jobs resolve
(uses_product_option stays False). Idempotent: only NULL fields are filled.
"""

from django.db import migrations

from apps.jobs.product_backfill import backfill_all_jobs


def forwards(apps, schema_editor):
    backfill_all_jobs(
        apps.get_model("jobs", "PrintJob"),
        product_model=apps.get_model("impose", "Product"),
        paper_stock_model=apps.get_model("estimates", "PaperStock"),
    )


class Migration(migrations.Migration):

    dependencies = [
        ("jobs", "0014_printjob_cutter_profile_printjob_product_and_more"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
