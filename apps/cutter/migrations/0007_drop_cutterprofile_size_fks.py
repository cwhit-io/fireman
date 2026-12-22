"""Drop the legacy Size FKs from CutterProfile (schema + safety backfill).

The denormalized dimension columns have been authoritative since the Size
drop lane began; this migration re-verifies them from the FKs where still
NULL (historical models only) and then removes the FKs. The Size table
itself is deleted in impose 0030, after every referencing FK is gone.
"""

from django.db import migrations

from apps.impose.product_backfill import backfill_cutter_profile_dimensions


def forwards(apps, schema_editor):
    backfill_cutter_profile_dimensions(apps.get_model("cutter", "CutterProfile"))


class Migration(migrations.Migration):
    dependencies = [
        ("cutter", "0006_cutterprofile_cut_height_cutterprofile_cut_width_and_more"),
        # Run after every migration that still reads the Size FKs (product /
        # mailmerge / estimate-line backfills); impose 0029 depends on all of
        # them, so this orders the FK drop after those readers.
        ("impose", "0029_delete_impositiontemplate"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name="cutterprofile",
            name="sheet_size",
        ),
        migrations.RemoveField(
            model_name="cutterprofile",
            name="cut_size",
        ),
    ]
