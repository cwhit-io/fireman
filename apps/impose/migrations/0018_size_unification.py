"""Introduce the unified Size geometry row and map existing PrintSize rows.

Stage 1 keeps PrintSize as the staff-facing catalogue and adds a nullable
``size`` FK so stock/cutter/catalog records can reference one geometry table
without duplicating dimensions. Template scalar fallbacks (including template
26's 6x9 cut size) are captured as Size rows without inventing PrintSize rows.
"""

from decimal import Decimal

import django.db.models.deletion
from django.db import migrations, models

POINTS_PER_INCH = 72.0

# Press sheet sizes used by the hardcoded STOCKS list. The 12x18 row is not
# present in PrintSize, so the unified Size table creates it here.
STOCK_SHEET_SIZES = (
    ("8.5 × 11 in", Decimal("612"), Decimal("792")),
    ("11 × 17 in", Decimal("792"), Decimal("1224")),
    ("12 × 18 in", Decimal("864"), Decimal("1296")),
    ("13 × 19 in", Decimal("936"), Decimal("1368")),
)


def _dims_name(width, height):
    w = round(float(width) / POINTS_PER_INCH, 4)
    h = round(float(height) / POINTS_PER_INCH, 4)
    return f"{w:g} × {h:g} in"


def _get_or_create_size(Size, width, height, name):
    size = Size.objects.filter(width=width, height=height).first()
    if size is not None:
        return size
    return Size.objects.create(name=name, width=width, height=height)


def forwards(apps, schema_editor):
    PrintSize = apps.get_model("impose", "PrintSize")
    ImpositionTemplate = apps.get_model("impose", "ImpositionTemplate")
    Size = apps.get_model("impose", "Size")

    # 1. Map every existing PrintSize row to a unified Size row.
    for ps in PrintSize.objects.order_by("id"):
        size = _get_or_create_size(Size, ps.width, ps.height, ps.name)
        if ps.size_id != size.pk:
            ps.size_id = size.pk
            ps.save(update_fields=["size_id"])

    # 2. Ensure the canonical sheet sizes used by PaperStock exist.
    for name, width, height in STOCK_SHEET_SIZES:
        _get_or_create_size(Size, width, height, name)

    # 3. Capture template scalar fallbacks (e.g. template 26's 6x9 cut) without
    #    creating or modifying PrintSize rows.
    for template in ImpositionTemplate.objects.order_by("id"):
        if template.cut_size_id is not None:
            cut = PrintSize.objects.filter(pk=template.cut_size_id).first()
            if cut is not None and cut.size_id is None:
                size = _get_or_create_size(Size, cut.width, cut.height, cut.name)
                PrintSize.objects.filter(pk=cut.pk).update(size_id=size.pk)
        elif template.cut_width is not None and template.cut_height is not None:
            _get_or_create_size(
                Size,
                template.cut_width,
                template.cut_height,
                _dims_name(template.cut_width, template.cut_height),
            )

        if template.sheet_size_id is not None:
            sheet = PrintSize.objects.filter(pk=template.sheet_size_id).first()
            if sheet is not None and sheet.size_id is None:
                size = _get_or_create_size(Size, sheet.width, sheet.height, sheet.name)
                PrintSize.objects.filter(pk=sheet.pk).update(size_id=size.pk)
        elif template.sheet_width is not None and template.sheet_height is not None:
            _get_or_create_size(
                Size,
                template.sheet_width,
                template.sheet_height,
                _dims_name(template.sheet_width, template.sheet_height),
            )


class Migration(migrations.Migration):
    dependencies = [
        ("impose", "0017_alter_impositiontemplate_barcode_height"),
    ]

    operations = [
        migrations.CreateModel(
            name="Size",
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
                ("name", models.CharField(max_length=100)),
                (
                    "width",
                    models.DecimalField(
                        decimal_places=3,
                        help_text="Width in points (1 pt = 1/72 in)",
                        max_digits=8,
                    ),
                ),
                (
                    "height",
                    models.DecimalField(
                        decimal_places=3,
                        help_text="Height in points",
                        max_digits=8,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "verbose_name": "Size",
                "verbose_name_plural": "Sizes",
                "ordering": ["name"],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("width", "height"),
                        name="impose_size_unique_dimensions",
                    )
                ],
            },
        ),
        migrations.AddField(
            model_name="printsize",
            name="size",
            field=models.ForeignKey(
                blank=True,
                help_text="Unified geometry row matching these dimensions (Stage 1 bridge).",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="print_sizes",
                to="impose.size",
            ),
        ),
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
