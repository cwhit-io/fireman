"""Drop the legacy sheet_size FK from PaperStock (schema + safety backfill).

The denormalized sheet dimension columns have been authoritative since the
Size drop lane began; this migration re-verifies them from the FK where
still NULL (historical models only) and then removes the FK. The Size table
itself is deleted in impose 0030, after every referencing FK is gone.
"""

from django.db import migrations

from apps.impose.product_backfill import backfill_paper_stock_dimensions


def forwards(apps, schema_editor):
    backfill_paper_stock_dimensions(apps.get_model("estimates", "PaperStock"))


class Migration(migrations.Migration):
    dependencies = [
        ("estimates", "0006_rewrite_legacy_template_lines"),
        # Run after every migration that still reads the sheet_size FK (job /
        # mailmerge backfills); impose 0029 depends on all of them.
        ("impose", "0029_delete_impositiontemplate"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name="paperstock",
            name="sheet_size",
        ),
    ]
