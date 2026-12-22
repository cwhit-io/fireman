"""Delete the retired ImpositionTemplate model (schema only).

Option A structure is now the only print structure: Product (one per final
cut size) + derived options (CutterProfile × PaperStock) + ProductCategory.
Every referencing FK was removed first (jobs 0017, mailmerge 0016); the
model's data lives on as backfilled product-option fields and JobSpec
snapshots on jobs.
"""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("impose", "0028_product_allow_mailmerge_backfill"),
        ("jobs", "0017_drop_printjob_imposition_template"),
        ("mailmerge", "0016_drop_mailmergejob_impose_template"),
        # Legacy estimate lines are rewritten onto product/option keys first.
        ("estimates", "0006_rewrite_legacy_template_lines"),
    ]

    operations = [
        migrations.DeleteModel(
            name="ImpositionTemplate",
        ),
    ]
