"""Backfill PaperStock rows from the 30 hardcoded STOCKS entries.

The old tray numbers are intentionally not stored; the existing free-text
notes are preserved as-is. No Fiery catalog identity or invented pricing is
written here — the read-only catalog sync matches press identity later.
"""

from decimal import Decimal

from django.db import migrations

# Frozen copy of apps/estimates/pricing.py STOCKS as of Stage 1 (30 entries).
STOCK_ROWS = (
    {
        "key": "8.5x11-60-omnilux",
        "name": "8.5×11 60# White Omnilux Opaque Offset",
        "size": "8.5x11",
        "kind": "sheet",
        "price_per_m": "17.98",
        "cmp_item": "1P232905",
        "core": True,
        "carton": 5000,
        "note": "",
    },
    {
        "key": "11x17-60-omnilux",
        "name": "11×17 60# White Omnilux Opaque Offset",
        "size": "11x17",
        "kind": "sheet",
        "price_per_m": "35.93",
        "cmp_item": "1P232906",
        "core": True,
        "carton": 2500,
        "note": "",
    },
    {
        "key": "8.5x11-80-gloss",
        "name": "8.5×11 80# Premium Digital Gloss Text",
        "size": "8.5x11",
        "kind": "sheet",
        "price_per_m": "28.78",
        "cmp_item": "0C391725",
        "core": True,
        "carton": 5000,
        "note": "Sterling.",
    },
    {
        "key": "13x19-80-blazer-text",
        "name": "13×19 80# Blazer Digital Satin Text",
        "size": "13x19",
        "kind": "sheet",
        "price_per_m": "73.27",
        "cmp_item": "0C279623",
        "core": True,
        "carton": 1000,
        "note": "",
    },
    {
        "key": "13x19-60-omnilux",
        "name": "13×19 60# White Omnilux Opaque Offset",
        "size": "13x19",
        "kind": "sheet",
        "price_per_m": "47.46",
        "cmp_item": "1P232908",
        "core": True,
        "carton": 2000,
        "note": "Pixelle, 96 bright, 90 GSM.",
    },
    {
        "key": "13x19-100-blazer-cover",
        "name": "13×19 100# Blazer Digital Satin Cover",
        "size": "13x19",
        "kind": "sheet",
        "price_per_m": "169.12",
        "cmp_item": "0C279496",
        "core": True,
        "carton": 500,
        "note": "",
    },
    {
        "key": "env-a9-24-wove",
        "name": "A-9 24# White Wove envelope",
        "size": "envelope",
        "kind": "envelope",
        "price_per_m": "84.65",
        "cmp_item": "6LEWW875M",
        "core": True,
        "carton": 2000,
        "note": "",
    },
    {
        "key": "env-9-24-wove",
        "name": "#9 24# White Wove envelope",
        "size": "envelope",
        "kind": "envelope",
        "price_per_m": "59.62",
        "cmp_item": "6LEWW475",
        "core": True,
        "carton": 1000,
        "note": "",
    },
    {
        "key": "env-a6-70-lynx",
        "name": "A-6 70# White Lynx envelope",
        "size": "envelope",
        "kind": "envelope",
        "price_per_m": "74.42",
        "cmp_item": "6LWELS650",
        "core": True,
        "carton": 1000,
        "note": "",
    },
    {
        "key": "env-a6-24-wove",
        "name": "A-6 24# White Wove envelope",
        "size": "envelope",
        "kind": "envelope",
        "price_per_m": "59.45",
        "cmp_item": "6LEWW650M",
        "core": False,
        "carton": None,
        "note": "Substitute for the 70# Lynx.",
    },
    {
        "key": "env-10-60-lynx",
        "name": "#10 60# White Lynx envelope",
        "size": "envelope",
        "kind": "envelope",
        "price_per_m": "64.31",
        "cmp_item": "6LWELS325",
        "core": False,
        "carton": None,
        "note": "",
    },
    {
        "key": "env-10-window",
        "name": "#10 window envelope",
        "size": "envelope",
        "kind": "envelope",
        "price_per_m": None,
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "No #10 window envelope in CMP sales history for 2022–2026.",
    },
    {
        "key": "12x18-80-blazer-text",
        "name": "12×18 80# Blazer Digital Satin Text",
        "size": "12x18",
        "kind": "sheet",
        "price_per_m": "62.80",
        "cmp_item": "0C279622",
        "core": False,
        "carton": None,
        "note": "",
    },
    {
        "key": "13x19-100-blazer-text",
        "name": "13×19 100# Blazer Digital Satin Text",
        "size": "13x19",
        "kind": "sheet",
        "price_per_m": "90.72",
        "cmp_item": "0C279627",
        "core": False,
        "carton": None,
        "note": "",
    },
    {
        "key": "8.5x11-20-boise",
        "name": "8.5×11 20# Boise copy paper",
        "size": "8.5x11",
        "kind": "sheet",
        "price_per_m": "15.17",
        "cmp_item": "3BECP-11",
        "core": False,
        "carton": None,
        "note": "",
    },
    {
        "key": "12x18-80-blazer-cover",
        "name": "12×18 80# Blazer Digital Satin Cover",
        "size": "12x18",
        "kind": "sheet",
        "price_per_m": "117.50",
        "cmp_item": "0C279631",
        "core": False,
        "carton": 500,
        "note": "Was tray 3.",
    },
    {
        "key": "8.5x11-65-omnilux-cover",
        "name": "8.5×11 65# White Omnilux Cover",
        "size": "8.5x11",
        "kind": "sheet",
        "price_per_m": "37.01",
        "cmp_item": "1P232919",
        "core": False,
        "carton": None,
        "note": "",
    },
    {
        "key": "8.5x11-20-eagle-canary",
        "name": "8.5×11 20# Eagle Premium Canary",
        "size": "8.5x11",
        "kind": "sheet",
        "price_per_m": "14.61",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "Eagle Premium colors share this carton price.",
    },
    {
        "key": "8.5x11-20-eagle-gray",
        "name": "8.5×11 20# Eagle Premium Gray",
        "size": "8.5x11",
        "kind": "sheet",
        "price_per_m": "14.61",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "Eagle Premium colors share this carton price.",
    },
    {
        "key": "8.5x11-20-eagle-salmon",
        "name": "8.5×11 20# Eagle Premium Salmon",
        "size": "8.5x11",
        "kind": "sheet",
        "price_per_m": "14.61",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "Eagle Premium colors share this carton price.",
    },
    {
        "key": "8.5x11-20-eagle-lavender",
        "name": "8.5×11 20# Eagle Premium Lavender",
        "size": "8.5x11",
        "kind": "sheet",
        "price_per_m": "14.61",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "Eagle Premium colors share this carton price.",
    },
    {
        "key": "8.5x11-20-eagle-ivory",
        "name": "8.5×11 20# Eagle Premium Ivory",
        "size": "8.5x11",
        "kind": "sheet",
        "price_per_m": "14.61",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "Eagle Premium colors share this carton price.",
    },
    {
        "key": "8.5x11-20-eagle-gold",
        "name": "8.5×11 20# Eagle Premium Gold",
        "size": "8.5x11",
        "kind": "sheet",
        "price_per_m": "14.61",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "Eagle Premium colors share this carton price.",
    },
    {
        "key": "8.5x11-20-eagle-pink",
        "name": "8.5×11 20# Eagle Premium Pink",
        "size": "8.5x11",
        "kind": "sheet",
        "price_per_m": "14.61",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "Eagle Premium colors share this carton price.",
    },
    {
        "key": "8.5x11-20-eagle-blue",
        "name": "8.5×11 20# Eagle Premium Blue",
        "size": "8.5x11",
        "kind": "sheet",
        "price_per_m": "14.61",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "Eagle Premium colors share this carton price.",
    },
    {
        "key": "8.5x11-20-eagle-green",
        "name": "8.5×11 20# Eagle Premium Green",
        "size": "8.5x11",
        "kind": "sheet",
        "price_per_m": "14.61",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "Eagle Premium colors share this carton price.",
    },
    {
        "key": "8.5x11-astro-martian-green",
        "name": "8.5×11 60# Astrobrights Martian Green",
        "size": "8.5x11",
        "kind": "sheet",
        "price_per_m": "32.05",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "",
    },
    {
        "key": "8.5x11-astro-solar-yellow",
        "name": "8.5×11 65# Astrobrights Solar Yellow Cover",
        "size": "8.5x11",
        "kind": "sheet",
        "price_per_m": "63.44",
        "cmp_item": "",
        "core": False,
        "carton": None,
        "note": "",
    },
    {
        "key": "13x19-100-platinum-silk-cover",
        "name": "13×19 100# Platinum Digital Silk Cover",
        "size": "13x19",
        "kind": "sheet",
        "price_per_m": "176.99",
        "cmp_item": "0L166314",
        "core": False,
        "carton": None,
        "note": "",
    },
    {
        "key": "13x19-130-finch-cover",
        "name": "13×19 130# Finch Fine iD Cover",
        "size": "13x19",
        "kind": "sheet",
        "price_per_m": "358.90",
        "cmp_item": "3F30331312",
        "core": False,
        "carton": None,
        "note": "",
    },
)

SIZE_DIMENSIONS = {
    "8.5x11": (Decimal("612"), Decimal("792"), "8.5 × 11 in"),
    "11x17": (Decimal("792"), Decimal("1224"), "11 × 17 in"),
    "12x18": (Decimal("864"), Decimal("1296"), "12 × 18 in"),
    "13x19": (Decimal("936"), Decimal("1368"), "13 × 19 in"),
}


def forwards(apps, schema_editor):
    PaperStock = apps.get_model("estimates", "PaperStock")
    Size = apps.get_model("impose", "Size")

    def get_size(code):
        dims = SIZE_DIMENSIONS.get(code)
        if dims is None:
            return None
        width, height, name = dims
        size = Size.objects.filter(width=width, height=height).first()
        if size is None:
            size = Size.objects.create(name=name, width=width, height=height)
        return size

    created = 0
    existing = 0
    for row in STOCK_ROWS:
        sheet_size = get_size(row["size"]) if row["kind"] == "sheet" else None
        price = row["price_per_m"]
        defaults = {
            "name": row["name"],
            "kind": row["kind"],
            "active": True,
            "sheet_size": sheet_size,
            "cmp_item": row["cmp_item"],
            "carton": row["carton"],
            "price_per_m": Decimal(price) if price is not None else None,
            "core": row["core"],
            "notes": row["note"],
        }
        _, was_created = PaperStock.objects.get_or_create(
            key=row["key"], defaults=defaults
        )
        if was_created:
            created += 1
        else:
            existing += 1
    return {"created": created, "existing": existing, "total": len(STOCK_ROWS)}


class Migration(migrations.Migration):
    dependencies = [
        ("estimates", "0002_paperstock"),
        ("impose", "0018_size_unification"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
