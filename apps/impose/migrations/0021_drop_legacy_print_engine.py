"""Stage 2b: drop legacy template geometry/barcode/routing fields and PrintSize.

Geometry now lives on the paired CutterProfile, print settings on
PrinterProfile/PaperStock, and size presentation metadata on Size (moved in
0020). The legacy PrintSize table is no longer needed.
"""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("jobs", "0012_stage2b_presentation"),
        ("impose", "0020_stage2b_presentation"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="cutter_program",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="routing_preset",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="cut_size",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="sheet_size",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="cut_width",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="cut_height",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="sheet_width",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="sheet_height",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="bleed",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="margin_top",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="margin_right",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="margin_bottom",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="margin_left",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="barcode_x",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="barcode_y",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="barcode_width",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="barcode_height",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="columns",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="rows",
        ),
        migrations.RemoveField(
            model_name="impositiontemplate",
            name="print_barcode",
        ),
        migrations.DeleteModel(
            name="PrintSize",
        ),
    ]
