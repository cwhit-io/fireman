"""Stage 2b: retire RoutingPreset after PrinterProfile became authoritative."""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("routing", "0007_resolve_printer_profiles"),
        ("impose", "0021_drop_legacy_print_engine"),
        ("jobs", "0013_drop_legacy_print_engine"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="printerprofile",
            name="legacy_routing_preset",
        ),
        migrations.DeleteModel(
            name="RoutingPreset",
        ),
    ]
