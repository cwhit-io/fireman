"""Backfill Product.allow_mailmerge from mail-merge-enabled templates.

Data-only migration. Flags every Product whose final dimensions match the
cut dimensions of a CutterProfile paired with an ImpositionTemplate that has
``allow_mailmerge=True`` (exact match first, then 0.01 pt tolerance). Products
are only ever flagged True, never cleared, so the backfill is idempotent.
"""

from django.db import migrations

from apps.impose.product_backfill import backfill_product_allow_mailmerge


def forwards(apps, schema_editor):
    backfill_product_allow_mailmerge(
        apps.get_model("impose", "Product"),
        apps.get_model("impose", "ImpositionTemplate"),
    )


class Migration(migrations.Migration):

    dependencies = [
        ("impose", "0027_product_allow_mailmerge"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
