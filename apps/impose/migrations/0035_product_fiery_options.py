from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("impose", "0034_product_is_featured"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="fiery_options",
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text=(
                    "Optional Fiery PPD attributes forced for this product "
                    "(e.g. EFStapler, EFPunchEdge, EFPunchHoleType). Overrides "
                    "PaperStock defaults when resolving JobSpec and submitting to Fiery."
                ),
            ),
        ),
    ]
