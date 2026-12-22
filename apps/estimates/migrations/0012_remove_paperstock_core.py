from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("estimates", "0011_paperstock_remaining_catalog_curation"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="paperstock",
            name="core",
        ),
    ]
