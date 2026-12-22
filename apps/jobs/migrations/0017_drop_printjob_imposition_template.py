"""Drop the legacy PrintJob.imposition_template FK (schema only).

ImpositionTemplate is retired: jobs resolve through their product option
(product + cutter profile + paper stock) and their persisted JobSpec
snapshot (backfilled in jobs 0016). The ImpositionTemplate table itself is
deleted in impose 0029, after every referencing FK is removed.
"""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("jobs", "0016_backfill_job_spec_snapshots"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="printjob",
            name="imposition_template",
        ),
    ]
