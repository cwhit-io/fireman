"""
Data migration: backfill ImpositionTemplate.cut_size / sheet_size FKs where
the stored scalar dimensions match exactly one eligible PrintSize, and sync
the scalar geometry columns from any linked PrintSize.

Ambiguous or missing PrintSize matches are left untouched so no catalog rows
are invented. Reverse is a no-op because linked rows remain valid.
"""

from django.db import migrations

CUT_TYPES = ("cut", "both")
SHEET_TYPES = ("sheet", "both")


def forwards(apps, schema_editor):
    PrintSize = apps.get_model("impose", "PrintSize")
    ImpositionTemplate = apps.get_model("impose", "ImpositionTemplate")

    sizes = list(PrintSize.objects.all())
    sizes_by_id = {size.pk: size for size in sizes}

    def unique_match(width, height, size_types):
        if width is None or height is None:
            return None
        matches = [
            size
            for size in sizes
            if size.width == width
            and size.height == height
            and size.size_type in size_types
        ]
        return matches[0] if len(matches) == 1 else None

    for template in ImpositionTemplate.objects.all():
        cut_id = template.cut_size_id
        sheet_id = template.sheet_size_id

        if cut_id is None:
            match = unique_match(
                template.cut_width, template.cut_height, CUT_TYPES
            )
            if match is not None:
                cut_id = match.pk

        if sheet_id is None:
            match = unique_match(
                template.sheet_width, template.sheet_height, SHEET_TYPES
            )
            if match is not None:
                sheet_id = match.pk

        updates = set()
        cut = sizes_by_id.get(cut_id)
        if cut is not None:
            if template.cut_size_id != cut.pk:
                template.cut_size = cut
                updates.add("cut_size")
            if template.cut_width != cut.width:
                template.cut_width = cut.width
                updates.add("cut_width")
            if template.cut_height != cut.height:
                template.cut_height = cut.height
                updates.add("cut_height")

        sheet = sizes_by_id.get(sheet_id)
        if sheet is not None:
            if template.sheet_size_id != sheet.pk:
                template.sheet_size = sheet
                updates.add("sheet_size")
            if template.sheet_width != sheet.width:
                template.sheet_width = sheet.width
                updates.add("sheet_width")
            if template.sheet_height != sheet.height:
                template.sheet_height = sheet.height
                updates.add("sheet_height")

        if updates:
            template.save(update_fields=sorted(updates))


class Migration(migrations.Migration):

    dependencies = [
        ("impose", "0015_add_is_published"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
