"""Unpublish catalogue sizes auto-created by the Duplo job import.

``import_duplo_jobs`` / ``apply_duplo_job_to_profile`` reconstruct exact
0.1 mm sheet and cut dimensions from ``.Am646`` records. Those technical Size
rows are required for byte-exact ``.Jm646`` export, but they are not curated
public print sizes. Earlier imports created them published by default, which
leaked machine-precision sizes (e.g. 3.752 × 8.752 in) onto the public
Templates page. Unpublish those technical rows and infer their role.
"""

from django.db import migrations
from django.db.models import Q


def unpublish_technical_sizes(apps, schema_editor):
    Size = apps.get_model("impose", "Size")
    CutterProfile = apps.get_model("cutter", "CutterProfile")

    for size in Size.objects.filter(
        is_published=True, category_id__isnull=True
    ).order_by("id"):
        profiles = list(
            CutterProfile.objects.filter(
                Q(sheet_size_id=size.pk) | Q(cut_size_id=size.pk)
            )
        )
        if not profiles or not any(profile.duplo_settings for profile in profiles):
            continue
        has_sheet = any(profile.sheet_size_id == size.pk for profile in profiles)
        has_cut = any(profile.cut_size_id == size.pk for profile in profiles)
        if has_sheet and has_cut:
            size.size_type = "both"
        elif has_sheet:
            size.size_type = "sheet"
        else:
            size.size_type = "cut"
        size.is_published = False
        size.save(update_fields=["size_type", "is_published", "updated_at"])


class Migration(migrations.Migration):
    dependencies = [
        ("impose", "0021_drop_legacy_print_engine"),
        ("cutter", "0005_cutterprofile_duplo_settings"),
    ]

    operations = [
        migrations.RunPython(unpublish_technical_sizes, migrations.RunPython.noop),
    ]
