"""Add Product.allow_mailmerge (schema only).

Mail-merge eligibility moves from ImpositionTemplate.allow_mailmerge onto the
Product itself. The data backfill lives in the follow-up
0028_product_allow_mailmerge_backfill migration (schema and data migrations
stay separate: on postgres backfill UPDATEs in the same transaction leave
pending RI trigger events that make later index/constraint statements fail).
"""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("impose", "0026_product_backfill"),
    ]

    operations = [
        migrations.AddField(
            model_name="product",
            name="allow_mailmerge",
            field=models.BooleanField(
                default=False,
                help_text="Allow this product's derived options in the mail-merge picker.",
            ),
        ),
    ]
