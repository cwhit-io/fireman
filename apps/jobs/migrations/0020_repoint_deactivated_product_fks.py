"""Repoint PrintJob.product off deactivated duplicate Products (data only).

Orientation-flipped duplicate Products were deactivated by curation while
jobs still pointed at them (e.g. product 6 = 11x8.5 -> product 32 = Letter).
This migration moves each kept job to the active Product with the same
orientation-normalized final size, leaving cutter_profile, paper_stock and
the JobSpec snapshot untouched. Idempotent: active product FKs are skipped.
"""

from django.db import migrations

from apps.impose.product_backfill import repoint_job_product_fks


def forwards(apps, schema_editor):
    repoint_job_product_fks(
        apps.get_model("jobs", "PrintJob"),
        apps.get_model("impose", "Product"),
    )


class Migration(migrations.Migration):

    dependencies = [
        ("jobs", "0019_remove_printjob_printer_profile"),
        ("impose", "0032_orientation_normalized_curation"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
