"""Repoint MailMergeJob.product off deactivated duplicate Products.

Data-only complement to the jobs 0020 repoint: moves any mail-merge job whose
Product was deactivated onto the active Product with the same
orientation-normalized final size, keeping cutter_profile/paper_stock intact.
Jobs with NULL product FKs (the accepted legacy auto-compute/error exception
6a59a5b4-...) are left untouched. Idempotent.
"""

from django.db import migrations

from apps.impose.product_backfill import repoint_job_product_fks


def forwards(apps, schema_editor):
    repoint_job_product_fks(
        apps.get_model("mailmerge", "MailMergeJob"),
        apps.get_model("impose", "Product"),
    )


class Migration(migrations.Migration):

    dependencies = [
        ("mailmerge", "0016_drop_mailmergejob_impose_template"),
        ("impose", "0032_orientation_normalized_curation"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
