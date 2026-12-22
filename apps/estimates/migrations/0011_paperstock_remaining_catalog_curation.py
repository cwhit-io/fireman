from datetime import UTC, datetime
from decimal import Decimal

from django.db import migrations

# Remaining owner-approved mappings (dev-1, 2026-12-22) frozen from the live
# Fiery paper catalog entries 82442, 700, 75180, and 127440. Fresh/test
# databases get the same mapped/active state as dev-1 without network I/O
# inside a migration; `manage.py curate_paper_stocks --apply` re-applies them
# from the live catalog.
COVER_100_BLAZER_NOTE = (
    "Mapped to Fiery catalog 13x19_270gsm_Cover_100#_Satin_13x19 "
    "(pcmid 82442, raw 257 gsm / 100# satin); Blazer and Platinum covers "
    "share print settings."
)
COVER_100_PLATINUM_NOTE = (
    "Mapped to Fiery catalog 13x19_270gsm_Cover_100#_Satin_13x19 "
    "(pcmid 82442, shared with Blazer cover); kept inactive because Blazer "
    "is the carried brand."
)
A6_24_NOTE = (
    "Mapped to Fiery catalog Envelope_A6 (pcmid 700, generic 99 gsm, shared "
    "with A6 70# Lynx); 24# Wove is the carried A6 stock."
)
A6_70_NOTE = (
    "Mapped to Fiery catalog Envelope_A6 (pcmid 700, generic 99 gsm, shared "
    "with A6 24# Wove); kept inactive because 24# Wove is carried."
)
ENV_10_LYNX_NOTE = (
    "Mapped to Fiery catalog Envelope_#10 (pcmid 75180, generic 99 gsm, "
    "shared with #10 window row); active carried #10 stock."
)
GLOSS_80_NOTE = (
    "Mapped to Fiery catalog 8.5x11S_118gsm_Text_080#_Gloss "
    "(pcmid 127440, LetterR/SEF)."
)
RETIRED_ARCHIVE_NOTE = (
    "Retired from the PaperStock catalog; kept inactive because saved data "
    "references it."
)

COVER_100_FIELDS = {
    "fiery_pcmid": "82442",
    "fiery_catalog_name": "13x19_270gsm_Cover_100#_Satin_13x19",
    "fiery_media_type": "CoatedMatteOffset",
    "fiery_media_weight": "257_300",
    "fiery_weight_gsm": Decimal("257.00"),
    "fiery_media_color": "White",
    "fiery_print_size": "13x19",
    "fiery_dimension": "936.0 1368.0",
    "sheet_width": Decimal("936.000"),
    "sheet_height": Decimal("1368.000"),
    "fiery_ppd_settings": {
        "EFMediaColor": "White",
        "EFMediaHoleType": "None",
        "EFMediaType": "CoatedMatteOffset",
        "EFMediaWeight": "257_300",
        "EFPCMID": "82442",
        "EFPCName": "13x19_270gsm_Cover_100#_Satin_13x19",
        "EFPrintSize": "13x19",
        "PageSize": "13x19",
    },
}
A6_FIELDS = {
    "fiery_pcmid": "700",
    "fiery_catalog_name": "Envelope_A6",
    "fiery_media_type": "Envelope",
    "fiery_media_weight": "92_105",
    "fiery_weight_gsm": Decimal("99.00"),
    "fiery_media_color": "White",
    "fiery_print_size": "CustomPrintSize",
    "fiery_dimension": "341.858276 468.000000",
    "sheet_width": Decimal("341.858"),
    "sheet_height": Decimal("468.000"),
    "fiery_ppd_settings": {
        "CustomPageSize": "341.858276 468.000000",
        "CustomPrintSize": "341.858276 468.000000",
        "EFMediaColor": "White",
        "EFMediaHoleType": "None",
        "EFMediaType": "Envelope",
        "EFMediaWeight": "92_105",
        "EFPCMID": "700",
        "EFPCName": "Envelope_A6",
        "EFPrintSize": "CustomPrintSize",
        "PageSize": "CustomPageSize0",
    },
}
ENV_10_FIELDS = {
    "fiery_pcmid": "75180",
    "fiery_catalog_name": "Envelope_#10",
    "fiery_media_type": "Envelope",
    "fiery_media_weight": "92_105",
    "fiery_weight_gsm": Decimal("99.00"),
    "fiery_media_color": "White",
    "fiery_print_size": "CustomPrintSize",
    "fiery_dimension": "296.503937 684.000000",
    "sheet_width": Decimal("296.504"),
    "sheet_height": Decimal("684.000"),
    "fiery_ppd_settings": {
        "CustomPageSize": "296.503937 684.000000",
        "CustomPrintSize": "296.503937 684.000000",
        "EFMediaColor": "White",
        "EFMediaHoleType": "None",
        "EFMediaType": "Envelope",
        "EFMediaWeight": "92_105",
        "EFPCMID": "75180",
        "EFPCName": "Envelope_#10",
        "EFPrintSize": "CustomPrintSize",
        "PageSize": "CustomPageSize0",
    },
}
GLOSS_80_FIELDS = {
    "fiery_pcmid": "127440",
    "fiery_catalog_name": "8.5x11S_118gsm_Text_080#_Gloss",
    "fiery_media_type": "CoatedGlossOffset",
    "fiery_media_weight": "106_135",
    "fiery_weight_gsm": Decimal("118.00"),
    "fiery_media_color": "White",
    "fiery_print_size": "LetterR",
    "fiery_dimension": "612.0 792.0",
    "sheet_width": Decimal("612.000"),
    "sheet_height": Decimal("792.000"),
    "fiery_ppd_settings": {
        "EFMediaColor": "White",
        "EFMediaHoleType": "None",
        "EFMediaType": "CoatedGlossOffset",
        "EFMediaWeight": "106_135",
        "EFPCMID": "127440",
        "EFPCName": "8.5x11S_118gsm_Text_080#_Gloss",
        "EFPrintSize": "LetterR",
        "PageSize": "LetterR",
    },
}

APPROVED_LINKS = {
    "13x19-100-blazer-cover": {
        "fields": COVER_100_FIELDS,
        "active": True,
        "note": COVER_100_BLAZER_NOTE,
        "original_note": "",
    },
    "13x19-100-platinum-silk-cover": {
        "fields": COVER_100_FIELDS,
        "active": False,
        "note": COVER_100_PLATINUM_NOTE,
        "original_note": "",
    },
    "env-a6-24-wove": {
        "fields": A6_FIELDS,
        "active": True,
        "note": A6_24_NOTE,
        "original_note": "Substitute for the 70# Lynx.",
    },
    "env-a6-70-lynx": {
        "fields": A6_FIELDS,
        "active": False,
        "note": A6_70_NOTE,
        "original_note": "",
    },
    "env-10-60-lynx": {
        "fields": ENV_10_FIELDS,
        "active": True,
        "note": ENV_10_LYNX_NOTE,
        "original_note": "",
    },
    "env-10-window": {
        "fields": ENV_10_FIELDS,
        "active": False,
        "note": "",
        "original_note": "No #10 window envelope in CMP sales history for 2022–2026.",
    },
    "8.5x11-80-gloss": {
        "fields": GLOSS_80_FIELDS,
        "active": True,
        "note": GLOSS_80_NOTE,
        "original_note": "Sterling.",
    },
}

RETIRED_KEYS = ("8.5x11-65-omnilux-cover",)

PRINT_PRESET_FIELDS = (
    "duplex",
    "color_mode",
    "finishing",
    "fiery_options",
    "extra_lpr_options",
    "fiery_preset_id",
    "printer_queue",
    "hold",
)


def _append_note(existing, addition):
    existing = (existing or "").strip()
    addition = (addition or "").strip()
    if not addition or addition in existing:
        return existing
    if not existing:
        return addition
    return f"{existing} {addition}"


def _json_contains_key(value, stock_key):
    if isinstance(value, str):
        return value == stock_key
    if isinstance(value, dict):
        return any(_json_contains_key(item, stock_key) for item in value.values())
    if isinstance(value, list | tuple):
        return any(_json_contains_key(item, stock_key) for item in value)
    return False


def _is_referenced(apps, stock):
    for model in apps.get_models():
        if (
            model._meta.app_label == "estimates"
            and model._meta.model_name == "paperstock"
        ):
            continue
        for field in model._meta.get_fields():
            if not getattr(field, "is_relation", False):
                continue
            if not getattr(field, "many_to_one", False):
                continue
            related = getattr(field, "related_model", None)
            if related is None:
                continue
            if (
                related._meta.app_label != "estimates"
                or related._meta.model_name != "paperstock"
            ):
                continue
            if model._default_manager.filter(**{field.name: stock.pk}).exists():
                return True

    Estimate = apps.get_model("estimates", "Estimate")
    for lines in Estimate.objects.values_list("lines", flat=True).iterator():
        if _json_contains_key(lines, stock.key):
            return True
    PrintJob = apps.get_model("jobs", "PrintJob")
    for spec in PrintJob.objects.values_list("job_spec", flat=True).iterator():
        if _json_contains_key(spec, stock.key):
            return True
    PrintLog = apps.get_model("tracking", "PrintLog")
    for raw in PrintLog.objects.values_list("raw_data", flat=True).iterator():
        if _json_contains_key(raw, stock.key):
            return True
    return False


def _sync_shared_presets(PaperStock):
    stocks = list(PaperStock.objects.order_by("key"))
    groups = {}
    for stock in stocks:
        pcmid = stock.fiery_pcmid or ""
        if pcmid:
            groups.setdefault(pcmid, []).append(stock)
    for _pcmid, group in sorted(groups.items()):
        if len(group) < 2:
            continue
        source = sorted(group, key=lambda item: (not bool(item.active), item.key))[0]
        for target in sorted(
            (item for item in group if item.pk != source.pk),
            key=lambda item: item.key,
        ):
            update_fields = []
            for field in PRINT_PRESET_FIELDS:
                desired = getattr(source, field)
                if getattr(target, field) != desired:
                    setattr(target, field, desired)
                    update_fields.append(field)
            if update_fields:
                target.save(update_fields=update_fields)


def forwards(apps, schema_editor):
    PaperStock = apps.get_model("estimates", "PaperStock")
    now = datetime.now(UTC)
    for key, spec in APPROVED_LINKS.items():
        stock = PaperStock.objects.filter(key=key).first()
        if stock is None:
            continue
        update_fields = []
        for field, value in spec["fields"].items():
            setattr(stock, field, value)
            update_fields.append(field)
        stock.notes = _append_note(stock.notes, spec["note"])
        stock.fiery_synced_at = now
        stock.needs_manual_mapping = False
        stock.active = bool(spec["active"])
        update_fields.extend(
            [
                "notes",
                "fiery_synced_at",
                "needs_manual_mapping",
                "active",
            ]
        )
        stock.save(update_fields=update_fields)

    _sync_shared_presets(PaperStock)

    for key in RETIRED_KEYS:
        stock = PaperStock.objects.filter(key=key).first()
        if stock is None:
            continue
        if _is_referenced(apps, stock):
            stock.active = False
            stock.needs_manual_mapping = False
            stock.notes = _append_note(stock.notes, RETIRED_ARCHIVE_NOTE)
            stock.save(update_fields=["active", "needs_manual_mapping", "notes"])
        else:
            stock.delete()


def backwards(apps, schema_editor):
    PaperStock = apps.get_model("estimates", "PaperStock")
    for key, spec in APPROVED_LINKS.items():
        stock = PaperStock.objects.filter(key=key).first()
        if stock is None:
            continue
        stock.fiery_pcmid = ""
        stock.fiery_catalog_name = ""
        stock.fiery_media_type = ""
        stock.fiery_media_weight = ""
        stock.fiery_weight_gsm = None
        stock.fiery_media_color = ""
        stock.fiery_print_size = ""
        stock.fiery_dimension = ""
        stock.fiery_ppd_settings = {}
        stock.fiery_synced_at = None
        stock.notes = spec["original_note"]
        stock.needs_manual_mapping = True
        stock.active = False
        stock.save(
            update_fields=[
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
                "notes",
                "needs_manual_mapping",
                "active",
            ]
        )

    PaperStock.objects.update_or_create(
        key="8.5x11-65-omnilux-cover",
        defaults={
            "name": "8.5×11 65# White Omnilux Cover",
            "kind": "sheet",
            "active": False,
            "needs_manual_mapping": True,
            "sheet_width": Decimal("612.000"),
            "sheet_height": Decimal("792.000"),
            "duplex": "auto",
            "color_mode": "auto",
            "finishing": "",
            "fiery_options": {
                "EFMediaHoleType": "None",
                "EFMediaType": "Plain",
                "EFPrintSize": "LetterR",
                "EFRaster": "True",
                "InputSlot": "AutoSelect",
            },
            "extra_lpr_options": "",
            "fiery_preset_id": "",
            "printer_queue": "fiery_hold",
            "hold": True,
            "cmp_item": "1P232919",
            "carton": None,
            "price_per_m": Decimal("37.01"),
            "core": False,
            "notes": "",
        },
    )


class Migration(migrations.Migration):
    dependencies = [
        ("estimates", "0010_paperstock_owner_catalog_curation"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
