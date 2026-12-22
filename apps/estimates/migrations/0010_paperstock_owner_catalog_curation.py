from datetime import UTC, datetime
from decimal import Decimal

from django.db import migrations

# Owner-approved mappings (dev-1, 2026-12-22) frozen from the live Fiery paper
# catalog entries 73471, 1017, 127444, and 1009. Fresh/test databases get the
# same mapped/active state as dev-1 without network I/O inside a migration;
# `manage.py curate_paper_stocks --apply` re-applies them from the live catalog.
OMNILUX_NOTE = (
    "Carried Fiery catalog stock is 65#/86gsm replacing 60#; "
    "price may need owner update."
)
BLAZER_COVER_NOTE = (
    "Carried Fiery catalog stock is 100# satin replacing 80#; "
    "price may need owner update."
)
RETIRED_ARCHIVE_NOTE = (
    "Retired from the PaperStock catalog; kept inactive because saved data "
    "references it."
)

APPROVED_LINKS = {
    "11x17-60-omnilux": {
        "note": OMNILUX_NOTE,
        "original_note": "",
        "fields": {
            "fiery_pcmid": "73471",
            "fiery_catalog_name": "11x17_086gsm_Text_065#_Plain",
            "fiery_media_type": "Plain",
            "fiery_media_weight": "81_91",
            "fiery_weight_gsm": Decimal("86.00"),
            "fiery_media_color": "White",
            "fiery_print_size": "Tabloid",
            "fiery_dimension": "792.0 1224.0",
            "sheet_width": Decimal("792.000"),
            "sheet_height": Decimal("1224.000"),
            "fiery_ppd_settings": {
                "EFMediaColor": "White",
                "EFMediaHoleType": "None",
                "EFMediaType": "Plain",
                "EFMediaWeight": "81_91",
                "EFPCMID": "73471",
                "EFPCName": "11x17_086gsm_Text_065#_Plain",
                "EFPrintSize": "Tabloid",
                "PageSize": "Tabloid",
            },
        },
    },
    "13x19-60-omnilux": {
        "note": OMNILUX_NOTE,
        "original_note": "Pixelle, 96 bright, 90 GSM.",
        "fields": {
            "fiery_pcmid": "1017",
            "fiery_catalog_name": "13x19_086gsm_Text_065#_Plain",
            "fiery_media_type": "Plain",
            "fiery_media_weight": "81_91",
            "fiery_weight_gsm": Decimal("86.00"),
            "fiery_media_color": "White",
            "fiery_print_size": "13x19",
            "fiery_dimension": "936.0 1368.0",
            "sheet_width": Decimal("936.000"),
            "sheet_height": Decimal("1368.000"),
            "fiery_ppd_settings": {
                "EFMediaColor": "White",
                "EFMediaHoleType": "None",
                "EFMediaType": "Plain",
                "EFMediaWeight": "81_91",
                "EFPCMID": "1017",
                "EFPCName": "13x19_086gsm_Text_065#_Plain",
                "EFPrintSize": "13x19",
                "PageSize": "13x19",
            },
        },
    },
    "8.5x11-60-omnilux": {
        "note": OMNILUX_NOTE,
        "original_note": "",
        "fields": {
            "fiery_pcmid": "127444",
            "fiery_catalog_name": "8.5x11S_086gsm_Text_065#_Plain",
            "fiery_media_type": "Plain",
            "fiery_media_weight": "81_91",
            "fiery_weight_gsm": Decimal("86.00"),
            "fiery_media_color": "White",
            "fiery_print_size": "LetterR",
            "fiery_dimension": "612.0 792.0",
            "sheet_width": Decimal("612.000"),
            "sheet_height": Decimal("792.000"),
            "fiery_ppd_settings": {
                "EFMediaColor": "White",
                "EFMediaHoleType": "None",
                "EFMediaType": "Plain",
                "EFMediaWeight": "81_91",
                "EFPCMID": "127444",
                "EFPCName": "8.5x11S_086gsm_Text_065#_Plain",
                "EFPrintSize": "LetterR",
                "PageSize": "LetterR",
            },
        },
    },
    "12x18-80-blazer-cover": {
        "note": BLAZER_COVER_NOTE,
        "original_note": "Was tray 3.",
        "fields": {
            "fiery_pcmid": "1009",
            "fiery_catalog_name": "12x18_270gsm_Cover_100#_Satin",
            "fiery_media_type": "CoatedMatteOffset",
            "fiery_media_weight": "257_300",
            "fiery_weight_gsm": Decimal("270.00"),
            "fiery_media_color": "White",
            "fiery_print_size": "TabloidExtra",
            "fiery_dimension": "864.0 1296.0",
            "sheet_width": Decimal("864.000"),
            "sheet_height": Decimal("1296.000"),
            "fiery_ppd_settings": {
                "EFMediaColor": "White",
                "EFMediaHoleType": "None",
                "EFMediaType": "CoatedMatteOffset",
                "EFMediaWeight": "257_300",
                "EFPCMID": "1009",
                "EFPCName": "12x18_270gsm_Cover_100#_Satin",
                "EFPrintSize": "TabloidExtra",
                "PageSize": "TabloidExtra",
            },
        },
    },
}

# Unused Boise copy + 9 Eagle Premium colors + 2 Astrobrights colors.
RETIRED_ROWS = (
    {
        "key": "8.5x11-20-boise",
        "name": "8.5×11 20# Boise copy paper",
        "price_per_m": "15.17",
        "cmp_item": "3BECP-11",
        "core": False,
        "carton": None,
        "note": "",
    },
    {
        "key": "8.5x11-20-eagle-canary",
        "name": "8.5×11 20# Eagle Premium Canary",
        "price_per_m": "14.61",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "Eagle Premium colors share this carton price.",
    },
    {
        "key": "8.5x11-20-eagle-gray",
        "name": "8.5×11 20# Eagle Premium Gray",
        "price_per_m": "14.61",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "Eagle Premium colors share this carton price.",
    },
    {
        "key": "8.5x11-20-eagle-salmon",
        "name": "8.5×11 20# Eagle Premium Salmon",
        "price_per_m": "14.61",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "Eagle Premium colors share this carton price.",
    },
    {
        "key": "8.5x11-20-eagle-lavender",
        "name": "8.5×11 20# Eagle Premium Lavender",
        "price_per_m": "14.61",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "Eagle Premium colors share this carton price.",
    },
    {
        "key": "8.5x11-20-eagle-ivory",
        "name": "8.5×11 20# Eagle Premium Ivory",
        "price_per_m": "14.61",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "Eagle Premium colors share this carton price.",
    },
    {
        "key": "8.5x11-20-eagle-gold",
        "name": "8.5×11 20# Eagle Premium Gold",
        "price_per_m": "14.61",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "Eagle Premium colors share this carton price.",
    },
    {
        "key": "8.5x11-20-eagle-pink",
        "name": "8.5×11 20# Eagle Premium Pink",
        "price_per_m": "14.61",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "Eagle Premium colors share this carton price.",
    },
    {
        "key": "8.5x11-20-eagle-blue",
        "name": "8.5×11 20# Eagle Premium Blue",
        "price_per_m": "14.61",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "Eagle Premium colors share this carton price.",
    },
    {
        "key": "8.5x11-20-eagle-green",
        "name": "8.5×11 20# Eagle Premium Green",
        "price_per_m": "14.61",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "Eagle Premium colors share this carton price.",
    },
    {
        "key": "8.5x11-astro-martian-green",
        "name": "8.5×11 60# Astrobrights Martian Green",
        "price_per_m": "32.05",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "",
    },
    {
        "key": "8.5x11-astro-solar-yellow",
        "name": "8.5×11 65# Astrobrights Solar Yellow Cover",
        "price_per_m": "63.44",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "",
    },
)
RETIRED_STOCK_KEYS = tuple(row["key"] for row in RETIRED_ROWS)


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
    if isinstance(value, (list, tuple)):
        return any(_json_contains_key(item, stock_key) for item in value)
    return False


def _is_referenced(apps, stock):
    for model in apps.get_models():
        if model._meta.app_label == "estimates" and model._meta.model_name == "paperstock":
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
        stock.active = True
        update_fields.extend(
            [
                "notes",
                "fiery_synced_at",
                "needs_manual_mapping",
                "active",
            ]
        )
        stock.save(update_fields=update_fields)

    for key in RETIRED_STOCK_KEYS:
        stock = PaperStock.objects.filter(key=key).first()
        if stock is None:
            continue
        if _is_referenced(apps, stock):
            stock.active = False
            stock.needs_manual_mapping = False
            stock.notes = _append_note(stock.notes, RETIRED_ARCHIVE_NOTE)
            stock.save(
                update_fields=["active", "needs_manual_mapping", "notes"]
            )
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

    for row in RETIRED_ROWS:
        PaperStock.objects.update_or_create(
            key=row["key"],
            defaults={
                "name": row["name"],
                "kind": "sheet",
                "active": False,
                "needs_manual_mapping": True,
                "sheet_width": Decimal("612.000"),
                "sheet_height": Decimal("792.000"),
                "cmp_item": row["cmp_item"],
                "carton": row["carton"],
                "price_per_m": Decimal(row["price_per_m"]),
                "core": row["core"],
                "notes": row["note"],
            },
        )


class Migration(migrations.Migration):
    dependencies = [
        ("estimates", "0009_paperstock_fiery_catalog_link_required"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
