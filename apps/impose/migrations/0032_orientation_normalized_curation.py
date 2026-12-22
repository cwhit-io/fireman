"""Orientation-normalized Option A cleanup (data only).

- Deactivate/unpublish active Products that derive zero options once cut and
  sheet dimensions match in either orientation (the four flipped duplicate
  Products stay inactive; canonical Products keep all options, including
  Product 8 which gains its option through the flipped orientation match).
- Deactivate active CutterProfiles that derive zero options (no active
  Product match in either cut orientation or no active PaperStock match in
  either sheet orientation), skipping any profile referenced by a job.

Rows are never deleted; existing columns are only toggled. Idempotent.
"""

from django.db import migrations

from apps.impose.product_backfill import (
    deactivate_zero_option_products,
    deactivate_zero_option_profiles,
)


def forwards(apps, schema_editor):
    product_model = apps.get_model("impose", "Product")
    cutter_profile_model = apps.get_model("cutter", "CutterProfile")
    paper_stock_model = apps.get_model("estimates", "PaperStock")
    deactivate_zero_option_products(
        product_model,
        cutter_profile_model,
        paper_stock_model,
    )
    deactivate_zero_option_profiles(
        cutter_profile_model,
        product_model,
        paper_stock_model,
        job_model=apps.get_model("jobs", "PrintJob"),
        mailmerge_job_model=apps.get_model("mailmerge", "MailMergeJob"),
    )


class Migration(migrations.Migration):

    dependencies = [
        ("impose", "0031_alter_product_thumbnail"),
        ("cutter", "0008_alter_cutterprofile_cut_height_and_more"),
        ("estimates", "0008_alter_paperstock_sheet_height_and_more"),
        ("jobs", "0019_remove_printjob_printer_profile"),
        ("mailmerge", "0016_drop_mailmergejob_impose_template"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
