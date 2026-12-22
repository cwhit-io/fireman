from datetime import UTC, datetime
from decimal import Decimal

from django.db import migrations, models

# Frozen unambiguous matches from the live 56-entry Fiery paper catalog on
# dev-1 (2026-12-22). These are real catalog entries, not invented pcmids.
# Fresh/test databases get the same mapped/unmapped state as the rehearsed
# dev-1 database without doing network I/O inside a migration.
VERIFIED_CATALOG_LINKS = {
    "12x18-80-blazer-text": {
        "fiery_pcmid": "42013",
        "fiery_catalog_name": "12x18_118gsm_Text_080#_Satin",
        "fiery_media_type": "CoatedMatteOffset",
        "fiery_media_weight": "106_135",
        "fiery_weight_gsm": Decimal("118.00"),
        "fiery_media_color": "White",
        "fiery_print_size": "TabloidExtra",
        "fiery_dimension": "864.0 1296.0",
        "sheet_width": Decimal("864.000"),
        "sheet_height": Decimal("1296.000"),
        "fiery_ppd_settings": {
            "EFMediaColor": "White",
            "EFMediaHoleType": "None",
            "EFMediaType": "CoatedMatteOffset",
            "EFMediaWeight": "106_135",
            "EFPCMID": "42013",
            "EFPCName": "12x18_118gsm_Text_080#_Satin",
            "EFPrintSize": "TabloidExtra",
            "PageSize": "TabloidExtra",
        },
    },
    "13x19-100-blazer-text": {
        "fiery_pcmid": "11",
        "fiery_catalog_name": "13x19_146gsm_Text_100#_Satin",
        "fiery_media_type": "CoatedMatteOffset",
        "fiery_media_weight": "136_176",
        "fiery_weight_gsm": Decimal("146.00"),
        "fiery_media_color": "White",
        "fiery_print_size": "13x19",
        "fiery_dimension": "936.0 1368.0",
        "sheet_width": Decimal("936.000"),
        "sheet_height": Decimal("1368.000"),
        "fiery_ppd_settings": {
            "EFMediaColor": "White",
            "EFMediaHoleType": "None",
            "EFMediaType": "CoatedMatteOffset",
            "EFMediaWeight": "136_176",
            "EFPCMID": "11",
            "EFPCName": "13x19_146gsm_Text_100#_Satin",
            "EFPrintSize": "13x19",
            "PageSize": "13x19",
        },
    },
    "13x19-130-finch-cover": {
        "fiery_pcmid": "114569",
        "fiery_catalog_name": "13x19_352gsm_Cover_130#_Plain",
        "fiery_media_type": "Plain",
        "fiery_media_weight": "301_350",
        "fiery_weight_gsm": Decimal("326.00"),
        "fiery_media_color": "White",
        "fiery_print_size": "13x19",
        "fiery_dimension": "936.0 1368.0",
        "sheet_width": Decimal("936.000"),
        "sheet_height": Decimal("1368.000"),
        "fiery_ppd_settings": {
            "EFMediaColor": "White",
            "EFMediaHoleType": "None",
            "EFMediaType": "Plain",
            "EFMediaWeight": "301_350",
            "EFPCMID": "114569",
            "EFPCName": "13x19_352gsm_Cover_130#_Plain",
            "EFPrintSize": "13x19",
            "PageSize": "13x19",
        },
    },
    "13x19-80-blazer-text": {
        "fiery_pcmid": "123691",
        "fiery_catalog_name": "13x19_118gsm_Text_080#_Satin",
        "fiery_media_type": "CoatedMatteOffset",
        "fiery_media_weight": "106_135",
        "fiery_weight_gsm": Decimal("118.00"),
        "fiery_media_color": "White",
        "fiery_print_size": "13x19",
        "fiery_dimension": "936.0 1368.0",
        "sheet_width": Decimal("936.000"),
        "sheet_height": Decimal("1368.000"),
        "fiery_ppd_settings": {
            "EFMediaColor": "White",
            "EFMediaHoleType": "None",
            "EFMediaType": "CoatedMatteOffset",
            "EFMediaWeight": "106_135",
            "EFPCMID": "123691",
            "EFPCName": "13x19_118gsm_Text_080#_Satin",
            "EFPrintSize": "13x19",
            "PageSize": "13x19",
        },
    },
    "env-9-24-wove": {
        "fiery_pcmid": "113654",
        "fiery_catalog_name": "Envelope_#9",
        "fiery_media_type": "Envelope",
        "fiery_media_weight": "92_105",
        "fiery_weight_gsm": Decimal("99.00"),
        "fiery_media_color": "White",
        "fiery_print_size": "CustomPrintSize",
        "fiery_dimension": "278.362213 638.362183",
        "sheet_width": Decimal("278.362"),
        "sheet_height": Decimal("638.362"),
        "fiery_ppd_settings": {
            "CustomPageSize": "278.362213 638.362183",
            "CustomPrintSize": "278.362213 638.362183",
            "EFMediaColor": "White",
            "EFMediaHoleType": "None",
            "EFMediaType": "Envelope",
            "EFMediaWeight": "92_105",
            "EFPCMID": "113654",
            "EFPCName": "Envelope_#9",
            "EFPrintSize": "CustomPrintSize",
            "PageSize": "CustomPageSize0",
        },
    },
    "env-a9-24-wove": {
        "fiery_pcmid": "106293",
        "fiery_catalog_name": "Envelope_A9",
        "fiery_media_type": "Envelope",
        "fiery_media_weight": "92_105",
        "fiery_weight_gsm": Decimal("99.00"),
        "fiery_media_color": "White",
        "fiery_print_size": "CustomPrintSize",
        "fiery_dimension": "576.000000 629.858276",
        "sheet_width": Decimal("576.000"),
        "sheet_height": Decimal("629.858"),
        "fiery_ppd_settings": {
            "CustomPageSize": "629.8583 576.0000",
            "CustomPrintSize": "629.8583 576.0000",
            "EFMediaColor": "White",
            "EFMediaHoleType": "None",
            "EFMediaType": "Envelope",
            "EFMediaWeight": "92_105",
            "EFPCMID": "106293",
            "EFPCName": "Envelope_A9",
            "EFPrintSize": "CustomPrintSize",
            "PageSize": "CustomPageSize0",
        },
    },
}


def forwards(apps, schema_editor):
    PaperStock = apps.get_model("estimates", "PaperStock")
    now = datetime.now(UTC)
    fields = [
        "fiery_pcmid",
        "fiery_catalog_name",
        "fiery_media_type",
        "fiery_media_weight",
        "fiery_weight_gsm",
        "fiery_media_color",
        "fiery_print_size",
        "fiery_dimension",
        "fiery_ppd_settings",
        "fiery_synced_at",
        "sheet_width",
        "sheet_height",
        "needs_manual_mapping",
        "active",
    ]
    for key, values in VERIFIED_CATALOG_LINKS.items():
        stock = PaperStock.objects.filter(key=key).first()
        if stock is None:
            continue
        if stock.fiery_pcmid and stock.fiery_pcmid != values["fiery_pcmid"]:
            continue
        for field, value in values.items():
            setattr(stock, field, value)
        stock.fiery_synced_at = now
        stock.needs_manual_mapping = False
        stock.active = True
        stock.save(update_fields=fields)

    # Every remaining stock without a catalog link must be inactive and marked
    # for manual mapping through the PaperStock admin lookup. Rows and local
    # pricing/estimate references are preserved.
    PaperStock.objects.filter(fiery_pcmid="").update(
        active=False,
        needs_manual_mapping=True,
    )


def backwards(apps, schema_editor):
    PaperStock = apps.get_model("estimates", "PaperStock")
    PaperStock.objects.filter(
        key__in=list(VERIFIED_CATALOG_LINKS),
    ).update(
        fiery_pcmid="",
        fiery_catalog_name="",
        fiery_media_type="",
        fiery_media_weight="",
        fiery_weight_gsm=None,
        fiery_media_color="",
        fiery_print_size="",
        fiery_dimension="",
        fiery_ppd_settings={},
        fiery_synced_at=None,
        needs_manual_mapping=False,
        active=True,
    )


class Migration(migrations.Migration):
    dependencies = [
        ("estimates", "0008_alter_paperstock_sheet_height_and_more"),
        ("impose", "0032_orientation_normalized_curation"),
        ("jobs", "0020_repoint_deactivated_product_fks"),
        ("mailmerge", "0017_repoint_deactivated_product_fks"),
        ("routing", "0009_delete_printerprofile"),
        ("tracking", "0003_printlog_paper_stock"),
    ]

    operations = [
        migrations.AddField(
            model_name="paperstock",
            name="fiery_ppd_settings",
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text="Raw Fiery paper catalog ppd_settings for the linked entry.",
            ),
        ),
        migrations.AddField(
            model_name="paperstock",
            name="needs_manual_mapping",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "Catalog sync could not link this stock; choose a Fiery "
                    "catalog entry in admin before activating it."
                ),
            ),
        ),
        migrations.RunPython(forwards, backwards),
        migrations.AddConstraint(
            model_name="paperstock",
            constraint=models.CheckConstraint(
                condition=models.Q(active=False) | ~models.Q(fiery_pcmid=""),
                name="paperstock_active_requires_fiery_pcmid",
            ),
        ),
    ]
