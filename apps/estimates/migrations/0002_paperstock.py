import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("estimates", "0001_print_estimates"),
        ("impose", "0018_size_unification"),
    ]

    operations = [
        migrations.CreateModel(
            name="PaperStock",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "key",
                    models.CharField(
                        help_text="Stable stock key/slug used by saved estimate lines.",
                        max_length=100,
                        unique=True,
                    ),
                ),
                ("name", models.CharField(max_length=200)),
                (
                    "kind",
                    models.CharField(
                        choices=[("sheet", "Sheet"), ("envelope", "Envelope")],
                        default="sheet",
                        max_length=12,
                    ),
                ),
                ("active", models.BooleanField(default=True)),
                (
                    "fiery_pcmid",
                    models.CharField(
                        blank=True,
                        db_index=True,
                        help_text="Fiery Paper Catalog media id (pcmid).",
                        max_length=64,
                    ),
                ),
                (
                    "fiery_catalog_name",
                    models.CharField(
                        blank=True,
                        help_text="Catalog entry name from the Fiery paper catalog.",
                        max_length=255,
                    ),
                ),
                (
                    "fiery_media_type",
                    models.CharField(
                        blank=True,
                        help_text="Fiery media type PPD value (e.g. CoatedMatteOffset).",
                        max_length=100,
                    ),
                ),
                (
                    "fiery_media_weight",
                    models.CharField(
                        blank=True,
                        help_text="Fiery media weight bucket (e.g. 136_176).",
                        max_length=50,
                    ),
                ),
                (
                    "fiery_weight_gsm",
                    models.DecimalField(
                        blank=True,
                        decimal_places=2,
                        help_text="Catalog weight in gsm.",
                        max_digits=8,
                        null=True,
                    ),
                ),
                (
                    "fiery_media_color",
                    models.CharField(
                        blank=True,
                        help_text="Fiery media color PPD value.",
                        max_length=100,
                    ),
                ),
                (
                    "fiery_print_size",
                    models.CharField(
                        blank=True,
                        help_text="Fiery print size PPD value (e.g. 13x19, Letter).",
                        max_length=100,
                    ),
                ),
                (
                    "fiery_dimension",
                    models.CharField(
                        blank=True,
                        help_text="Catalog dimension string in points (e.g. '936.0 1368.0').",
                        max_length=100,
                    ),
                ),
                (
                    "fiery_synced_at",
                    models.DateTimeField(
                        blank=True,
                        help_text="When the press identity fields were last synced.",
                        null=True,
                    ),
                ),
                ("cmp_item", models.CharField(blank=True, max_length=100)),
                ("carton", models.PositiveIntegerField(blank=True, null=True)),
                (
                    "price_per_m",
                    models.DecimalField(
                        blank=True,
                        decimal_places=2,
                        help_text="Local CMP carton price per 1,000 sheets/pieces. Leave blank when unknown.",
                        max_digits=10,
                        null=True,
                        verbose_name="Price per 1,000",
                    ),
                ),
                ("core", models.BooleanField(default=False)),
                ("notes", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "sheet_size",
                    models.ForeignKey(
                        blank=True,
                        help_text="Press sheet dimensions. Envelopes leave this blank.",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="paper_stocks",
                        to="impose.size",
                    ),
                ),
            ],
            options={
                "verbose_name": "Paper Stock",
                "verbose_name_plural": "Paper Stocks",
                "ordering": ["name"],
            },
        ),
    ]
