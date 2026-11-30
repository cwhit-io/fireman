from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("mailmerge", "0012_add_address_template"),
    ]

    operations = [
        migrations.AddField(
            model_name="mailmergejob",
            name="thumbnail",
            field=models.ImageField(
                blank=True,
                help_text="Small JPEG of the first artwork page, used in the job list.",
                null=True,
                upload_to="mailmerge/thumbnails/",
            ),
        ),
    ]
