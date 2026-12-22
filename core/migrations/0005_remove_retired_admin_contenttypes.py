"""Remove stale admin metadata for retired print-engine models.

The Stage 2b migrations deleted CutterProgram, PrintSize, and RoutingPreset,
but their ContentType, Permission, and LogEntry rows stayed in existing
databases. That left retired permissions in user/group forms and dead
"history" links in the admin.
"""

from django.db import migrations

RETIRED_MODELS = (
    ("cutter", "cutterprogram"),
    ("impose", "printsize"),
    ("routing", "routingpreset"),
)


def remove_retired_admin_metadata(apps, schema_editor):
    ContentType = apps.get_model("contenttypes", "ContentType")
    LogEntry = apps.get_model("admin", "LogEntry")

    for app_label, model_name in RETIRED_MODELS:
        content_types = ContentType.objects.filter(
            app_label=app_label, model=model_name
        )
        if not content_types.exists():
            continue
        LogEntry.objects.filter(content_type__in=content_types).delete()
        content_types.delete()


class Migration(migrations.Migration):
    dependencies = [
        ("admin", "0003_logentry_add_action_flag_choices"),
        ("contenttypes", "0002_remove_content_type_name"),
        ("core", "0004_askemberconversation"),
    ]

    operations = [
        migrations.RunPython(remove_retired_admin_metadata, migrations.RunPython.noop),
    ]
