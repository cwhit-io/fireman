"""Persist JobSpec snapshots on jobs that lack one (data only).

Runs before the legacy imposition_template FK is dropped (jobs 0017) so
historical jobs keep resolving through their persisted snapshot. Jobs that
cannot resolve are skipped and reported, never blocked. Idempotent: jobs
with an existing snapshot are left untouched.
"""

from django.db import migrations

from apps.jobs.product_backfill import backfill_job_spec_snapshots


def forwards(apps, schema_editor):
    backfill_job_spec_snapshots(apps.get_model("jobs", "PrintJob"))


class Migration(migrations.Migration):

    dependencies = [
        ("jobs", "0015_backfill_printjob_product_fields"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
