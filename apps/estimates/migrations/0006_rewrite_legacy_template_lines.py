"""Rewrite legacy template-keyed estimate lines onto Product option keys.

Data-only migration. Saved estimate lines that reference an ImpositionTemplate
pk in their ``template`` JSON key are rewritten to the Option A
``product``/``option`` keys (matched through the template's paired cutter
profile cut dimensions) so they keep resolving after ImpositionTemplate is
retired in impose 0029. Runs before that drop; unmapped lines keep their
stored values with the dangling key removed.
"""

from django.db import migrations

from apps.estimates.line_backfill import rewrite_legacy_template_lines


def forwards(apps, schema_editor):
    rewrite_legacy_template_lines(
        apps.get_model("estimates", "Estimate"),
        apps.get_model("impose", "ImpositionTemplate"),
        apps.get_model("impose", "Product"),
    )


class Migration(migrations.Migration):

    dependencies = [
        ("estimates", "0005_paperstock_color_mode_paperstock_duplex_and_more"),
        ("impose", "0028_product_allow_mailmerge_backfill"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
