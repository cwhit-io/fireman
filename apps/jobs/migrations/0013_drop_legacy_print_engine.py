"""Stage 2b: drop legacy PrintJob cutter/routing preset links.

Jobs now resolve geometry/media through their template pairing + persisted
JobSpec snapshot, with an optional per-job PrinterProfile override.
"""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("jobs", "0012_stage2b_presentation"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="printjob",
            name="cutter_program",
        ),
        migrations.RemoveField(
            model_name="printjob",
            name="routing_preset",
        ),
    ]
