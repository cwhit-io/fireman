"""Stage 2b: retire CutterProgram after CutterProfile became authoritative."""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("cutter", "0003_cutterprofile"),
        ("impose", "0021_drop_legacy_print_engine"),
        ("jobs", "0013_drop_legacy_print_engine"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="cutterprofile",
            name="legacy_cutter_program",
        ),
        migrations.DeleteModel(
            name="CutterProgram",
        ),
    ]
