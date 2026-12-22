"""Add PrinterProfile and backfill the 6 existing RoutingPreset rows.

Paper stock is mapped only where the legacy preset is unambiguous:
- 12x18 Cover -> 12x18-80-blazer-cover (only 12x18 cover stock)
- Program Inserts -> 11x17-60-omnilux (only 11x17 stock)
- 8.5x11 -> 8.5x11-60-omnilux (legacy InputSlot Tray2 is unique in STOCKS)

The 13x19 Cover and 13x19 Text presets match several local stocks, so their
PaperStock FK stays null and needs_review is set with an explanatory note.
"""

import django.db.models.deletion
from django.db import migrations, models

PRESET_PAPER_STOCK_MAP = {
    "12x18 Cover": "12x18-80-blazer-cover",
    "Program Inserts": "11x17-60-omnilux",
    "8.5x11": "8.5x11-60-omnilux",
}

REVIEW_REASONS = {
    "13x19 Cover": (
        "Legacy preset options (13x19, Plain, 301_350 gsm) match multiple "
        "13x19 cover stocks; paper stock left null for manual review."
    ),
    "13x19 Text": (
        "Legacy preset options (13x19, CoatedMatteOffset, 177_216 gsm) match "
        "multiple 13x19 stocks; paper stock left null for manual review."
    ),
    "Print to PDF (Debug)": (
        "Legacy preset targets the PDF debug queue; no paper stock mapped."
    ),
}


def _duplex_from_options(options):
    value = str((options or {}).get("EFDuplex", "") or "").strip()
    if value == "TopTop":
        return "duplex_long"
    if value == "TopBottom":
        return "duplex_short"
    if value.lower() in {"false", "simplex", "one-sided"}:
        return "simplex"
    return "auto"


def _color_mode_from_options(options):
    value = str((options or {}).get("EFColorMode", "") or "").strip().lower()
    if value in {"grayscale", "gray", "bw", "black"}:
        return "bw"
    if value in {"cmyk", "rgb", "color"}:
        return "color"
    return "auto"


def _hold_for_queue(queue):
    normalized = (queue or "").strip().lower()
    return normalized in {"fiery", "hold", "fiery_hold"} or "hold" in normalized


def forwards(apps, schema_editor):
    RoutingPreset = apps.get_model("routing", "RoutingPreset")
    PrinterProfile = apps.get_model("routing", "PrinterProfile")
    PaperStock = apps.get_model("estimates", "PaperStock")

    created = 0
    mapped = 0
    flagged = 0
    for preset in RoutingPreset.objects.order_by("id"):
        existing = PrinterProfile.objects.filter(
            legacy_routing_preset_id=preset.pk
        ).first() or PrinterProfile.objects.filter(name=preset.name).first()
        if existing is not None:
            continue
        options = preset.fiery_options or {}
        key = PRESET_PAPER_STOCK_MAP.get(preset.name)
        stock = PaperStock.objects.filter(key=key).first() if key else None
        needs_review = False
        notes = ""
        if stock is not None:
            mapped += 1
            notes = f"Backfilled from RoutingPreset '{preset.name}'."
        elif key and stock is None:
            needs_review = True
            flagged += 1
            notes = (
                f"Backfilled from RoutingPreset '{preset.name}'. Mapped stock "
                f"'{key}' was not found; review paper stock."
            )
        else:
            needs_review = True
            flagged += 1
            notes = REVIEW_REASONS.get(
                preset.name,
                f"Backfilled from RoutingPreset '{preset.name}'. "
                "No unambiguous paper stock mapping; review manually.",
            )
        PrinterProfile.objects.create(
            name=preset.name,
            active=preset.active,
            notes=notes,
            paper_stock=stock,
            copies=preset.copies or 1,
            duplex=_duplex_from_options(options),
            color_mode=_color_mode_from_options(options),
            finishing="",
            fiery_options=options,
            extra_lpr_options=preset.extra_lpr_options or "",
            fiery_preset_id="",
            printer_queue=preset.printer_queue or "fiery_hold",
            hold=_hold_for_queue(preset.printer_queue),
            legacy_routing_preset_id=preset.pk,
            needs_review=needs_review,
        )
        created += 1
    return {
        "created": created,
        "mapped": mapped,
        "flagged": flagged,
        "total": PrinterProfile.objects.count(),
    }


class Migration(migrations.Migration):
    dependencies = [
        ("estimates", "0003_backfill_paper_stocks"),
        ("routing", "0005_remove_routingpreset_color_mode_and_more"),
    ]

    operations = [
        migrations.CreateModel(
            name="PrinterProfile",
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
                ("active", models.BooleanField(default=True)),
                ("notes", models.TextField(blank=True)),
                ("copies", models.PositiveSmallIntegerField(default=1)),
                (
                    "duplex",
                    models.CharField(
                        choices=[
                            ("auto", "Printer default"),
                            ("simplex", "Simplex (one-sided)"),
                            ("duplex_long", "Duplex (long edge)"),
                            ("duplex_short", "Duplex (short edge)"),
                        ],
                        default="auto",
                        max_length=20,
                    ),
                ),
                (
                    "color_mode",
                    models.CharField(
                        choices=[
                            ("auto", "Printer default"),
                            ("color", "Color"),
                            ("bw", "Black & White"),
                        ],
                        default="auto",
                        max_length=10,
                    ),
                ),
                (
                    "finishing",
                    models.CharField(
                        blank=True,
                        help_text=(
                            "Finishing summary (e.g. trim, saddle-stitch). Detailed Fiery "
                            "finishing options live in Fiery options."
                        ),
                        max_length=255,
                    ),
                ),
                (
                    "fiery_options",
                    models.JSONField(
                        blank=True,
                        default=dict,
                        help_text=(
                            "Fiery PPD options sent as attributes "
                            "(e.g. {'EFMediaType': 'CoatedMatteOffset'})"
                        ),
                    ),
                ),
                (
                    "extra_lpr_options",
                    models.TextField(
                        blank=True,
                        help_text="Additional raw -o key=value options, one per line",
                    ),
                ),
                (
                    "fiery_preset_id",
                    models.CharField(
                        blank=True,
                        help_text="Optional Fiery server preset id to apply on submit.",
                        max_length=100,
                    ),
                ),
                (
                    "printer_queue",
                    models.CharField(
                        default="fiery_hold",
                        help_text="CUPS/LPD queue name or IPP URI for the CUPS transport.",
                        max_length=200,
                    ),
                ),
                (
                    "hold",
                    models.BooleanField(
                        default=True,
                        help_text="Submit to the Fiery Hold queue (required by the API transport).",
                    ),
                ),
                (
                    "needs_review",
                    models.BooleanField(
                        default=False,
                        help_text="Backfill could not resolve an unambiguous paper stock or mapping.",
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "legacy_routing_preset",
                    models.ForeignKey(
                        blank=True,
                        help_text="Legacy RoutingPreset this profile was backfilled from.",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="printer_profiles",
                        to="routing.routingpreset",
                    ),
                ),
                (
                    "paper_stock",
                    models.ForeignKey(
                        blank=True,
                        help_text="Paper stock whose Fiery media identity (pcmid/catalog attrs) is used.",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="printer_profiles",
                        to="estimates.paperstock",
                    ),
                ),
            ],
            options={
                "verbose_name": "Printer Profile",
                "verbose_name_plural": "Printer Profiles",
                "ordering": ["name"],
            },
        ),
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
