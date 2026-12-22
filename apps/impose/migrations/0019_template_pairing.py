"""Add Stage 1 template pairing FKs and backfill from legacy links.

- cutter_profile: legacy CutterProgram profile, else profile matched by the
  template's exact name (covers the 4 templates with no legacy cutter program,
  including template 26's scalar 6x9 fallback).
- printer_profile: PrinterProfile backfilled from the template's RoutingPreset.
- paper_stock: the printer profile's mapped PaperStock when unambiguous; null
  otherwise (no guessed pricing links).

Old geometry/cutter/routing fields remain untouched for Stage 2 retirement.
"""

import django.db.models.deletion
from django.db import migrations, models


def forwards(apps, schema_editor):
    ImpositionTemplate = apps.get_model("impose", "ImpositionTemplate")
    CutterProfile = apps.get_model("cutter", "CutterProfile")
    PrinterProfile = apps.get_model("routing", "PrinterProfile")

    paired = 0
    for template in ImpositionTemplate.objects.order_by("id"):
        cutter_profile = None
        if template.cutter_program_id is not None:
            cutter_profile = CutterProfile.objects.filter(
                legacy_cutter_program_id=template.cutter_program_id
            ).first()
        if cutter_profile is None:
            cutter_profile = CutterProfile.objects.filter(name=template.name).first()
        if cutter_profile is None and template.cutter_profile_id is not None:
            cutter_profile = CutterProfile.objects.filter(
                pk=template.cutter_profile_id
            ).first()

        printer_profile = None
        if template.routing_preset_id is not None:
            printer_profile = PrinterProfile.objects.filter(
                legacy_routing_preset_id=template.routing_preset_id
            ).first()
        if printer_profile is None and template.printer_profile_id is not None:
            printer_profile = PrinterProfile.objects.filter(
                pk=template.printer_profile_id
            ).first()

        paper_stock_id = template.paper_stock_id
        if (
            paper_stock_id is None
            and printer_profile is not None
            and printer_profile.paper_stock_id is not None
        ):
            paper_stock_id = printer_profile.paper_stock_id

        update_fields = []
        if cutter_profile is not None and template.cutter_profile_id != cutter_profile.pk:
            template.cutter_profile_id = cutter_profile.pk
            update_fields.append("cutter_profile")
        if (
            printer_profile is not None
            and template.printer_profile_id != printer_profile.pk
        ):
            template.printer_profile_id = printer_profile.pk
            update_fields.append("printer_profile")
        if template.paper_stock_id != paper_stock_id:
            template.paper_stock_id = paper_stock_id
            update_fields.append("paper_stock")
        if update_fields:
            template.save(update_fields=update_fields)
            paired += 1
    return {"templates": ImpositionTemplate.objects.count(), "updated": paired}


class Migration(migrations.Migration):
    dependencies = [
        ("impose", "0018_size_unification"),
        ("estimates", "0003_backfill_paper_stocks"),
        ("cutter", "0003_cutterprofile"),
        ("routing", "0006_printerprofile"),
    ]

    operations = [
        migrations.AddField(
            model_name="impositiontemplate",
            name="cutter_profile",
            field=models.ForeignKey(
                blank=True,
                help_text="Geometry-only cutter profile paired with this template.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="imposition_templates",
                to="cutter.cutterprofile",
            ),
        ),
        migrations.AddField(
            model_name="impositiontemplate",
            name="paper_stock",
            field=models.ForeignKey(
                blank=True,
                help_text="Default paper stock for jobs from this template.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="imposition_templates",
                to="estimates.paperstock",
            ),
        ),
        migrations.AddField(
            model_name="impositiontemplate",
            name="printer_profile",
            field=models.ForeignKey(
                blank=True,
                help_text="Print settings profile paired with this template.",
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="imposition_templates",
                to="routing.printerprofile",
            ),
        ),
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
