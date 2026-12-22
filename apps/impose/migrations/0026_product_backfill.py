"""Backfill one Product per distinct cutter cut size (Stage 1, additive).

Idempotent: existing Products are never modified, so re-running is a no-op.
Old Size/ImpositionTemplate pairings stay authoritative.
"""

from django.db import migrations

from apps.impose.product_backfill import backfill_products


def forwards(apps, schema_editor):
    backfill_products(
        product_model=apps.get_model("impose", "Product"),
        cutter_profile_model=apps.get_model("cutter", "CutterProfile"),
        size_model=apps.get_model("impose", "Size"),
        template_model=apps.get_model("impose", "ImpositionTemplate"),
    )


class Migration(migrations.Migration):
    dependencies = [
        ("impose", "0025_product"),
        ("cutter", "0006_cutterprofile_cut_height_cutterprofile_cut_width_and_more"),
        ("estimates", "0005_paperstock_color_mode_paperstock_duplex_and_more"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
