"""Backfill Option A product fields on existing legacy MailMergeJobs.

Data-only migration (kept separate from schema migrations: on postgres the
backfill UPDATEs leave pending RI trigger events that make later FK index
statements fail when both run in one transaction).

Pairs each legacy mail-merge job with its Product/CutterProfile/PaperStock
where unambiguous, without changing how old jobs resolve. Idempotent: only
NULL fields are filled; jobs without a template keep their safe NULLs.
"""

from django.db import migrations

from apps.mailmerge.product_backfill import backfill_all_mailmerge_jobs


def forwards(apps, schema_editor):
    backfill_all_mailmerge_jobs(
        apps.get_model("mailmerge", "MailMergeJob"),
        product_model=apps.get_model("impose", "Product"),
        paper_stock_model=apps.get_model("estimates", "PaperStock"),
    )


class Migration(migrations.Migration):

    dependencies = [
        ("mailmerge", "0014_mailmergejob_cutter_profile_mailmergejob_paper_stock_and_more"),
        ("impose", "0028_product_allow_mailmerge_backfill"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
