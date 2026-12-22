"""Drop the legacy MailMergeJob.impose_template FK (schema only).

Mail-merge jobs resolve through their product option (product + cutter
profile + paper stock), backfilled from the legacy template pairing in
mailmerge 0015. The ImpositionTemplate table itself is deleted in impose
0029, after every referencing FK is removed.
"""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("mailmerge", "0015_backfill_mailmergejob_product_fields"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="mailmergejob",
            name="impose_template",
        ),
    ]
