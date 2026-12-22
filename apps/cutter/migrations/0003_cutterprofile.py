"""Add CutterProfile and backfill geometry + barcode placement.

Sources:
- current CutterProgram rows (Duplo code, barcode placement)
- the 60 standard seeded cutter programs (current rows win on duplo_code)
- all existing ImpositionTemplate rows (sheet/cut/grid/bleed/margins/barcode)

Barcode precedence matches live behaviour: when a template links a
CutterProgram, the program's barcode width/height win and its non-blank x/y
coordinates override the template fallback; template-only rows keep their own
barcode values. Template 26's scalar 6x9 cut fallback is captured in Size
without inventing a PrintSize row.
"""

from decimal import Decimal

import django.db.models.deletion
from django.db import migrations, models

POINTS_PER_INCH = 72.0

# The standard DC-646 program list from apps/cutter/management/commands/seed_cutter_programs.py.
SEED_PROGRAMS = (
    ("001", "QTR-8.5x11P-N"),
    ("002", "HLF-8.5X11L-N"),
    ("003", "BIZ Card"),
    ("004", "Thank You Cards"),
    ("005", "Qtr Bleed"),
    ("006", "Half Page Bleed"),
    ("007", "8.5x11 Bleed"),
    ("008", "11x17 Bleed"),
    ("009", "4x6 Bleed"),
    ("010", "Ticket No PERF"),
    ("011", "Ticket 6x2"),
    ("012", "DOORHNG-12x18"),
    ("013", "TBLTENT-12x18"),
    ("014", "Crease Tri Fold"),
    ("015", "Crease Half"),
    ("016", "MemberBallot"),
    ("017", "Give Light"),
    ("018", "Next Steps 2022"),
    ("019", "Small-Notepad"),
    ("020", "5x7 Bleed"),
    ("021", "11x17-Half"),
    ("022", "Large Notepad"),
    ("023", "2.5 x 7.5 Bookmark"),
    ("024", "5.5x8.5"),
    ("025", "Temp-D"),
    ("026", "5.5 Square"),
    ("027", "Give Light 2022"),
    ("028", "2x5.5 Bookmark"),
    ("029", "Bulletin"),
    ("030", "BookmarkLG"),
    ("031", "1319connect"),
    ("032", "13x19-12x18"),
    ("033", "Parking Pass"),
    ("034", "8X5.25"),
    ("035", "4.25x5.5 Bleed"),
    ("036", "NameTag"),
    ("037", "Bookmark Step 1"),
    ("038", "Bookmark Step 2"),
    ("039", "4in Square"),
    ("040", "Crease Half - Booklet Cover"),
    ("041", "Booklet Cover Bleed"),
    ("042", "4x6"),
    ("043", "Half-Page-Canva"),
    ("044", "Poster-Canva"),
    ("045", "11.5x16.5"),
    ("046", "13x19 BMark 2x6"),
    ("047", "erASSTER iNVITE"),
    ("048", "Name Plate"),
    ("049", "13x19 ThankYou"),
    ("050", "communion"),
    ("051", "Cube"),
    ("052", "Bookmark 2.5x6"),
    ("053", "A6 Bleed"),
    ("054", "TBLTENT-8.5x11"),
    ("055", "3.5 x 8.5 Bookmark"),
    ("056", "Wide Card"),
    ("057", "6x9"),
    ("058", "Trading Cards"),
    ("059", "9in card-crese"),
    ("060", "Brochure Crease"),
)


def _dims_name(width, height):
    w = round(float(width) / POINTS_PER_INCH, 4)
    h = round(float(height) / POINTS_PER_INCH, 4)
    return f"{w:g} × {h:g} in"


def _get_or_create_size(Size, width, height, name=None):
    if width is None or height is None:
        return None
    size = Size.objects.filter(width=width, height=height).first()
    if size is not None:
        return size
    return Size.objects.create(
        name=name or _dims_name(width, height),
        width=width,
        height=height,
    )


def _template_size(template, apps, cut):
    PrintSize = apps.get_model("impose", "PrintSize")
    Size = apps.get_model("impose", "Size")
    size_id = template.cut_size_id if cut else template.sheet_size_id
    if size_id is not None:
        ps = PrintSize.objects.filter(pk=size_id).first()
        if ps is not None:
            if ps.size_id is not None:
                size = Size.objects.filter(pk=ps.size_id).first()
                if size is not None:
                    return size
            return _get_or_create_size(Size, ps.width, ps.height, ps.name)
    width = template.cut_width if cut else template.sheet_width
    height = template.cut_height if cut else template.sheet_height
    if width is None or height is None:
        return None
    return _get_or_create_size(Size, width, height)


def forwards(apps, schema_editor):
    CutterProgram = apps.get_model("cutter", "CutterProgram")
    CutterProfile = apps.get_model("cutter", "CutterProfile")
    ImpositionTemplate = apps.get_model("impose", "ImpositionTemplate")

    created = 0
    profiles_by_cp_id = {}
    current_codes = set()

    # 1. One profile per current CutterProgram row, carrying its barcode data.
    for cp in CutterProgram.objects.order_by("id"):
        current_codes.add(cp.duplo_code)
        profile = CutterProfile.objects.filter(legacy_cutter_program_id=cp.pk).first()
        reused_by_code = False
        if profile is None:
            profile = CutterProfile.objects.filter(
                duplo_code=cp.duplo_code
            ).first()
            reused_by_code = profile is not None
        if profile is None:
            profile = CutterProfile.objects.create(
                name=cp.name,
                duplo_code=cp.duplo_code,
                active=cp.active,
                notes=cp.description or "",
                barcode_x=cp.barcode_x,
                barcode_y=cp.barcode_y,
                barcode_width=cp.barcode_width,
                barcode_height=cp.barcode_height,
                print_barcode=True,
                legacy_cutter_program_id=cp.pk,
            )
            created += 1
        elif reused_by_code:
            # Current cutter rows win over the seed catalog by duplo code.
            profile.name = cp.name
            profile.active = cp.active
            profile.notes = cp.description or ""
            profile.barcode_x = cp.barcode_x
            profile.barcode_y = cp.barcode_y
            profile.barcode_width = cp.barcode_width
            profile.barcode_height = cp.barcode_height
            profile.legacy_cutter_program_id = cp.pk
            profile.save(
                update_fields=[
                    "name",
                    "active",
                    "notes",
                    "barcode_x",
                    "barcode_y",
                    "barcode_width",
                    "barcode_height",
                    "legacy_cutter_program",
                ]
            )
        profiles_by_cp_id[cp.pk] = profile

    # 2. Include the full seeded 60-program catalog; current rows win by code.
    for code, name in SEED_PROGRAMS:
        if code in current_codes:
            continue
        if CutterProfile.objects.filter(duplo_code=code).exists():
            continue
        if CutterProfile.objects.filter(name=name).exists():
            continue
        CutterProfile.objects.create(
            name=name,
            duplo_code=code,
            active=True,
            barcode_width=Decimal("90.0"),
            barcode_height=Decimal("25.2"),
            print_barcode=True,
        )
        created += 1

    # 3. Backfill geometry from every ImpositionTemplate row.
    linked_templates = 0
    for template in ImpositionTemplate.objects.order_by("id"):
        legacy_cp = None
        profile = None
        if template.cutter_program_id is not None:
            legacy_cp = CutterProgram.objects.filter(
                pk=template.cutter_program_id
            ).first()
            profile = profiles_by_cp_id.get(template.cutter_program_id)
        if profile is None:
            profile = CutterProfile.objects.filter(name=template.name).first()
        if profile is None:
            profile = CutterProfile.objects.create(
                name=template.name,
                duplo_code="",
                active=True,
                print_barcode=template.print_barcode,
            )
            created += 1

        sheet = _template_size(template, apps, cut=False)
        cut = _template_size(template, apps, cut=True)

        if legacy_cp is not None:
            barcode_x = (
                legacy_cp.barcode_x
                if legacy_cp.barcode_x is not None
                else template.barcode_x
            )
            barcode_y = (
                legacy_cp.barcode_y
                if legacy_cp.barcode_y is not None
                else template.barcode_y
            )
            barcode_width = (
                legacy_cp.barcode_width
                if legacy_cp.barcode_width is not None
                else template.barcode_width
            )
            barcode_height = (
                legacy_cp.barcode_height
                if legacy_cp.barcode_height is not None
                else template.barcode_height
            )
        else:
            barcode_x = template.barcode_x
            barcode_y = template.barcode_y
            barcode_width = template.barcode_width
            barcode_height = template.barcode_height

        fields = {
            "sheet_size_id": sheet.pk if sheet else None,
            "cut_size_id": cut.pk if cut else None,
            "bleed": template.bleed,
            "margin_top": template.margin_top,
            "margin_right": template.margin_right,
            "margin_bottom": template.margin_bottom,
            "margin_left": template.margin_left,
            "columns": template.columns,
            "rows": template.rows,
            "barcode_x": barcode_x,
            "barcode_y": barcode_y,
            "barcode_width": barcode_width,
            "barcode_height": barcode_height,
            "print_barcode": template.print_barcode,
            "updated_at": template.updated_at,
        }
        if not profile.notes and template.notes:
            fields["notes"] = template.notes
        if legacy_cp is not None:
            fields["legacy_cutter_program_id"] = legacy_cp.pk
        for key, value in fields.items():
            setattr(profile, key, value)
        update_fields = [key for key in fields if key != "updated_at"]
        if fields.get("notes"):
            update_fields.append("notes")
        # Keep auto_now updated_at out of update_fields; setting it would be overwritten.
        profile.save(update_fields=update_fields)
        linked_templates += 1

    return {
        "profiles": CutterProfile.objects.count(),
        "created": created,
        "templates_backfilled": linked_templates,
    }


class Migration(migrations.Migration):
    dependencies = [
        ("cutter", "0002_cutterprogram_barcode_fields"),
        ("impose", "0018_size_unification"),
    ]

    operations = [
        migrations.CreateModel(
            name="CutterProfile",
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
                ("name", models.CharField(max_length=100, unique=True)),
                (
                    "duplo_code",
                    models.CharField(
                        blank=True,
                        help_text="Duplo DC-646 task number / barcode value.",
                        max_length=50,
                    ),
                ),
                ("active", models.BooleanField(default=True)),
                ("notes", models.TextField(blank=True)),
                (
                    "bleed",
                    models.DecimalField(
                        decimal_places=3, default=Decimal("0"), max_digits=6
                    ),
                ),
                (
                    "margin_top",
                    models.DecimalField(
                        decimal_places=3, default=Decimal("0"), max_digits=6
                    ),
                ),
                (
                    "margin_right",
                    models.DecimalField(
                        decimal_places=3, default=Decimal("0"), max_digits=6
                    ),
                ),
                (
                    "margin_bottom",
                    models.DecimalField(
                        decimal_places=3, default=Decimal("0"), max_digits=6
                    ),
                ),
                (
                    "margin_left",
                    models.DecimalField(
                        decimal_places=3, default=Decimal("0"), max_digits=6
                    ),
                ),
                (
                    "gutter_horizontal",
                    models.DecimalField(
                        decimal_places=3,
                        default=Decimal("0"),
                        help_text="Gap between adjacent columns, in points.",
                        max_digits=6,
                    ),
                ),
                (
                    "gutter_vertical",
                    models.DecimalField(
                        decimal_places=3,
                        default=Decimal("0"),
                        help_text="Gap between adjacent rows, in points.",
                        max_digits=6,
                    ),
                ),
                ("columns", models.PositiveSmallIntegerField(default=1)),
                ("rows", models.PositiveSmallIntegerField(default=1)),
                (
                    "barcode_x",
                    models.DecimalField(
                        blank=True,
                        decimal_places=3,
                        help_text="Barcode left edge from the sheet left, in points.",
                        max_digits=8,
                        null=True,
                    ),
                ),
                (
                    "barcode_y",
                    models.DecimalField(
                        blank=True,
                        decimal_places=3,
                        help_text="Barcode bottom edge from the sheet bottom, in points.",
                        max_digits=8,
                        null=True,
                    ),
                ),
                (
                    "barcode_width",
                    models.DecimalField(
                        decimal_places=3,
                        default=Decimal("90.0"),
                        help_text='Code 39 barcode block width in points (DC-646 default 90 pt = 1.25").',
                        max_digits=8,
                    ),
                ),
                (
                    "barcode_height",
                    models.DecimalField(
                        decimal_places=3,
                        default=Decimal("25.2"),
                        help_text='Code 39 barcode block height in points (DC-646 default 25.2 pt = 0.35").',
                        max_digits=8,
                    ),
                ),
                (
                    "print_barcode",
                    models.BooleanField(
                        default=True,
                        help_text="Stamp the barcode overlay during imposition.",
                    ),
                ),
                ("crease_lines", models.JSONField(blank=True, default=list)),
                ("slit_lines", models.JSONField(blank=True, default=list)),
                ("perforation_lines", models.JSONField(blank=True, default=list)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "cut_size",
                    models.ForeignKey(
                        blank=True,
                        help_text="Finished/trimmed cell size (excluding bleed).",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="cutter_profiles_cut",
                        to="impose.size",
                    ),
                ),
                (
                    "legacy_cutter_program",
                    models.ForeignKey(
                        blank=True,
                        help_text="Legacy CutterProgram this profile was backfilled from.",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="cutter_profiles",
                        to="cutter.cutterprogram",
                    ),
                ),
                (
                    "sheet_size",
                    models.ForeignKey(
                        blank=True,
                        help_text="Press sheet size.",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="cutter_profiles_sheet",
                        to="impose.size",
                    ),
                ),
            ],
            options={
                "verbose_name": "Cutter Profile",
                "verbose_name_plural": "Cutter Profiles",
                "ordering": ["name"],
            },
        ),
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
