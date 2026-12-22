"""Create missing ImpositionTemplates for geometry-valid CutterProfiles."""

from django.db import migrations

from apps.impose.template_sync import ensure_templates_for_cutter_profiles


def forwards(apps, schema_editor):
    ensure_templates_for_cutter_profiles(
        cutter_profile_model=apps.get_model("cutter", "CutterProfile"),
        template_model=apps.get_model("impose", "ImpositionTemplate"),
        category_model=apps.get_model("impose", "ProductCategory"),
        printer_profile_model=apps.get_model("routing", "PrinterProfile"),
        paper_stock_model=apps.get_model("estimates", "PaperStock"),
    )


class Migration(migrations.Migration):
    dependencies = [
        ("impose", "0023_restore_duplo_bleed"),
        ("cutter", "0005_cutterprofile_duplo_settings"),
        ("estimates", "0004_estimate_paper_stock"),
        ("routing", "0008_drop_legacy_routing_preset"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
