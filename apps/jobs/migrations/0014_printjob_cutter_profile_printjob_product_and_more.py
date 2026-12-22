"""Option A product fields on PrintJob (additive schema only).

Adds product/cutter_profile FKs, the uses_product_option marker, and the
product_option_label snapshot. The legacy-job backfill lives in the follow-up
0015 migration: on postgres Django emits the FK CREATE INDEX statements after
all operations, and backfill UPDATEs in the same transaction leave pending
RI trigger events that make CREATE INDEX fail, so schema and data migrations
must stay separate.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("cutter", "0006_cutterprofile_cut_height_cutterprofile_cut_width_and_more"),
        ("impose", "0026_product_backfill"),
        ("jobs", "0013_drop_legacy_print_engine"),
    ]

    operations = [
        migrations.AddField(
            model_name="printjob",
            name="cutter_profile",
            field=models.ForeignKey(
                blank=True,
                help_text="Cutter profile chosen for this job (derived-option geometry).",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="print_jobs",
                to="cutter.cutterprofile",
            ),
        ),
        migrations.AddField(
            model_name="printjob",
            name="product",
            field=models.ForeignKey(
                blank=True,
                help_text="Product (final cut size) this job belongs to (Option A).",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="print_jobs",
                to="impose.product",
            ),
        ),
        migrations.AddField(
            model_name="printjob",
            name="product_option_label",
            field=models.CharField(
                blank=True,
                help_text="Snapshot of the derived option label chosen at upload time.",
                max_length=512,
            ),
        ),
        migrations.AddField(
            model_name="printjob",
            name="uses_product_option",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "True when this job resolves through a derived product option "
                    "(product + cutter profile + paper stock via "
                    "apps.impose.options.resolve_product_job_spec) instead of a "
                    "legacy ImpositionTemplate pairing."
                ),
            ),
        ),
    ]
