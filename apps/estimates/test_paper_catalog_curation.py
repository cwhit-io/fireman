"""Owner-approved PaperStock curation: mappings, notes, presets, retirements."""

import json
from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.estimates.models import Estimate, PaperStock
from apps.estimates.paper_catalog_curation import (
    A6_24_NOTE,
    A6_70_NOTE,
    BLAZER_COVER_NOTE,
    COVER_100_BLAZER_NOTE,
    COVER_100_PLATINUM_NOTE,
    ENV_10_LYNX_NOTE,
    GLOSS_80_NOTE,
    OMNILUX_NOTE,
    PRINT_PRESET_FIELDS,
    RETIRED_ARCHIVE_NOTE,
    RETIRED_STOCK_KEYS,
)
from apps.jobs.models import PrintJob

pytestmark = pytest.mark.django_db


def _entry(
    *,
    catalog_id,
    name,
    ppd_type,
    weight_gsm,
    weight_bucket,
    print_size,
    dimension,
    page_size=None,
    extra_ppd=None,
):
    ppd_settings = {
        "EFPCMID": str(catalog_id),
        "EFPCName": name,
        "EFMediaHoleType": "None",
        "EFMediaType": ppd_type,
        "EFMediaWeight": weight_bucket,
        "EFMediaColor": "White",
        "EFPrintSize": print_size,
        "PageSize": page_size or print_size,
    }
    if extra_ppd:
        ppd_settings.update(extra_ppd)
    return {
        "id": int(catalog_id),
        "name": name,
        "UniqueName": f"{name}_",
        "MediaType": "Paper",
        "MediaColorName": "White",
        "Weight": f"{weight_gsm:.2f}",
        "Dimension": dimension,
        "TrayNo": "",
        "ppd_settings": ppd_settings,
    }


@pytest.fixture
def curation_catalog():
    return [
        _entry(
            catalog_id=73471,
            name="11x17_086gsm_Text_065#_Plain",
            ppd_type="Plain",
            weight_gsm=86,
            weight_bucket="81_91",
            print_size="Tabloid",
            dimension="792.0 1224.0",
        ),
        _entry(
            catalog_id=1017,
            name="13x19_086gsm_Text_065#_Plain",
            ppd_type="Plain",
            weight_gsm=86,
            weight_bucket="81_91",
            print_size="13x19",
            dimension="936.0 1368.0",
        ),
        _entry(
            catalog_id=127444,
            name="8.5x11S_086gsm_Text_065#_Plain",
            ppd_type="Plain",
            weight_gsm=86,
            weight_bucket="81_91",
            print_size="LetterR",
            dimension="612.0 792.0",
        ),
        _entry(
            catalog_id=1009,
            name="12x18_270gsm_Cover_100#_Satin",
            ppd_type="CoatedMatteOffset",
            weight_gsm=270,
            weight_bucket="257_300",
            print_size="TabloidExtra",
            dimension="864.0 1296.0",
        ),
        _entry(
            catalog_id=82442,
            name="13x19_270gsm_Cover_100#_Satin_13x19",
            ppd_type="CoatedMatteOffset",
            weight_gsm=257,
            weight_bucket="257_300",
            print_size="13x19",
            dimension="936.0 1368.0",
        ),
        _entry(
            catalog_id=700,
            name="Envelope_A6",
            ppd_type="Envelope",
            weight_gsm=99,
            weight_bucket="92_105",
            print_size="CustomPrintSize",
            dimension="341.858276 468.000000",
            page_size="CustomPageSize0",
            extra_ppd={
                "CustomPageSize": "341.858276 468.000000",
                "CustomPrintSize": "341.858276 468.000000",
            },
        ),
        _entry(
            catalog_id=75180,
            name="Envelope_#10",
            ppd_type="Envelope",
            weight_gsm=99,
            weight_bucket="92_105",
            print_size="CustomPrintSize",
            dimension="296.503937 684.000000",
            page_size="CustomPageSize0",
            extra_ppd={
                "CustomPageSize": "296.503937 684.000000",
                "CustomPrintSize": "296.503937 684.000000",
            },
        ),
        _entry(
            catalog_id=127440,
            name="8.5x11S_118gsm_Text_080#_Gloss",
            ppd_type="CoatedGlossOffset",
            weight_gsm=118,
            weight_bucket="106_135",
            print_size="LetterR",
            dimension="612.0 792.0",
        ),
    ]


_RETIRED_FIXTURES = {
    "8.5x11-20-boise": ("8.5×11 20# Boise copy paper", "3BECP-11", "15.17"),
    "8.5x11-65-omnilux-cover": ("8.5×11 65# White Omnilux Cover", "1P232919", "37.01"),
}


def _make_retired_stock(key):
    name, cmp_item, price = _RETIRED_FIXTURES.get(
        key, ("Retired test stock", "", "1.00")
    )
    return PaperStock.objects.create(
        key=key,
        name=name,
        kind=PaperStock.Kind.SHEET,
        active=False,
        needs_manual_mapping=True,
        sheet_width=Decimal("612"),
        sheet_height=Decimal("792"),
        cmp_item=cmp_item,
        price_per_m=Decimal(price),
        core=False,
        notes="",
    )


def _reset_unmapped(stock_key, notes=""):
    PaperStock.objects.filter(key=stock_key).update(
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
        active=False,
        needs_manual_mapping=True,
        notes=notes,
    )


def _patch_catalog(monkeypatch, catalog):
    monkeypatch.setattr(
        "apps.estimates.paper_catalog.fetch_paper_catalog",
        lambda client=None: catalog,
    )


def _preset_values(stock):
    return {field: getattr(stock, field) for field in PRINT_PRESET_FIELDS}


def test_migration_applies_owner_curation_and_preserves_local_fields():
    assert PaperStock.objects.count() == 17
    for key in RETIRED_STOCK_KEYS:
        assert not PaperStock.objects.filter(key=key).exists()

    expected = {
        "11x17-60-omnilux": {
            "pcmid": "73471",
            "active": True,
            "catalog_name": "11x17_086gsm_Text_065#_Plain",
            "print_size": "Tabloid",
            "dimension": "792.0 1224.0",
            "price": Decimal("35.93"),
            "cmp": "1P232906",
            "carton": 2500,
            "core": True,
            "notes": OMNILUX_NOTE,
        },
        "13x19-60-omnilux": {
            "pcmid": "1017",
            "active": True,
            "catalog_name": "13x19_086gsm_Text_065#_Plain",
            "print_size": "13x19",
            "dimension": "936.0 1368.0",
            "price": Decimal("47.46"),
            "cmp": "1P232908",
            "carton": 2000,
            "core": True,
            "notes": f"Pixelle, 96 bright, 90 GSM. {OMNILUX_NOTE}",
        },
        "8.5x11-60-omnilux": {
            "pcmid": "127444",
            "active": True,
            "catalog_name": "8.5x11S_086gsm_Text_065#_Plain",
            "print_size": "LetterR",
            "dimension": "612.0 792.0",
            "price": Decimal("17.98"),
            "cmp": "1P232905",
            "carton": 5000,
            "core": True,
            "notes": OMNILUX_NOTE,
        },
        "12x18-80-blazer-cover": {
            "pcmid": "1009",
            "active": True,
            "catalog_name": "12x18_270gsm_Cover_100#_Satin",
            "print_size": "TabloidExtra",
            "dimension": "864.0 1296.0",
            "price": Decimal("117.50"),
            "cmp": "0C279631",
            "carton": 500,
            "core": False,
            "notes": f"Was tray 3. {BLAZER_COVER_NOTE}",
        },
        "13x19-100-blazer-cover": {
            "pcmid": "82442",
            "active": True,
            "catalog_name": "13x19_270gsm_Cover_100#_Satin_13x19",
            "print_size": "13x19",
            "dimension": "936.0 1368.0",
            "price": Decimal("169.12"),
            "cmp": "0C279496",
            "carton": 500,
            "core": True,
            "notes": COVER_100_BLAZER_NOTE,
        },
        "13x19-100-platinum-silk-cover": {
            "pcmid": "82442",
            "active": False,
            "catalog_name": "13x19_270gsm_Cover_100#_Satin_13x19",
            "print_size": "13x19",
            "dimension": "936.0 1368.0",
            "price": Decimal("176.99"),
            "cmp": "0L166314",
            "carton": None,
            "core": False,
            "notes": COVER_100_PLATINUM_NOTE,
        },
        "env-a6-24-wove": {
            "pcmid": "700",
            "active": True,
            "catalog_name": "Envelope_A6",
            "print_size": "CustomPrintSize",
            "dimension": "341.858276 468.000000",
            "price": Decimal("59.45"),
            "cmp": "6LEWW650M",
            "carton": None,
            "core": False,
            "notes": f"Substitute for the 70# Lynx. {A6_24_NOTE}",
        },
        "env-a6-70-lynx": {
            "pcmid": "700",
            "active": False,
            "catalog_name": "Envelope_A6",
            "print_size": "CustomPrintSize",
            "dimension": "341.858276 468.000000",
            "price": Decimal("74.42"),
            "cmp": "6LWELS650",
            "carton": 1000,
            "core": True,
            "notes": A6_70_NOTE,
        },
        "env-10-60-lynx": {
            "pcmid": "75180",
            "active": True,
            "catalog_name": "Envelope_#10",
            "print_size": "CustomPrintSize",
            "dimension": "296.503937 684.000000",
            "price": Decimal("64.31"),
            "cmp": "6LWELS325",
            "carton": None,
            "core": False,
            "notes": ENV_10_LYNX_NOTE,
        },
        "env-10-window": {
            "pcmid": "75180",
            "active": False,
            "catalog_name": "Envelope_#10",
            "print_size": "CustomPrintSize",
            "dimension": "296.503937 684.000000",
            "price": None,
            "cmp": "",
            "carton": None,
            "core": False,
            "notes": "No #10 window envelope in CMP sales history for 2022–2026.",
        },
        "8.5x11-80-gloss": {
            "pcmid": "127440",
            "active": True,
            "catalog_name": "8.5x11S_118gsm_Text_080#_Gloss",
            "print_size": "LetterR",
            "dimension": "612.0 792.0",
            "price": Decimal("28.78"),
            "cmp": "0C391725",
            "carton": 5000,
            "core": True,
            "notes": f"Sterling. {GLOSS_80_NOTE}",
        },
    }
    for key, values in expected.items():
        stock = PaperStock.objects.get(key=key)
        assert stock.active is values["active"]
        assert stock.needs_manual_mapping is False
        assert stock.fiery_pcmid == values["pcmid"]
        assert stock.fiery_catalog_name == values["catalog_name"]
        assert stock.fiery_print_size == values["print_size"]
        assert stock.fiery_dimension == values["dimension"]
        assert stock.fiery_weight_gsm is not None
        assert stock.fiery_media_color == "White"
        assert stock.fiery_ppd_settings["EFPCMID"] == values["pcmid"]
        assert stock.fiery_synced_at is not None
        assert stock.notes == values["notes"]
        # Local identity/pricing/CMP fields are preserved.
        assert stock.price_per_m == values["price"]
        assert stock.cmp_item == values["cmp"]
        assert stock.carton == values["carton"]
        assert stock.core is values["core"]
        assert stock.sheet_width is not None and stock.sheet_width > 0
        assert stock.sheet_height is not None and stock.sheet_height > 0

    for key, pcmid in (
        ("13x19-60-omnilux", "1017"),
        ("12x18-80-blazer-cover", "1009"),
        ("13x19-100-blazer-cover", "82442"),
        ("8.5x11-80-gloss", "127440"),
    ):
        stock = PaperStock.objects.get(key=key)
        assert stock.fiery_ppd_settings["EFPCMID"] == pcmid
    assert PaperStock.objects.get(key="13x19-60-omnilux").fiery_media_type == "Plain"
    assert (
        PaperStock.objects.get(key="12x18-80-blazer-cover").fiery_media_type
        == "CoatedMatteOffset"
    )
    assert (
        PaperStock.objects.get(key="13x19-100-blazer-cover").fiery_media_type
        == "CoatedMatteOffset"
    )
    assert PaperStock.objects.get(key="env-a6-24-wove").fiery_media_type == "Envelope"
    assert PaperStock.objects.get(key="8.5x11-80-gloss").fiery_media_type == (
        "CoatedGlossOffset"
    )
    # Brand partners sharing a pcmid have identical print preset fields.
    for pair in (
        ("13x19-100-blazer-cover", "13x19-100-platinum-silk-cover"),
        ("env-a6-24-wove", "env-a6-70-lynx"),
        ("env-10-60-lynx", "env-10-window"),
    ):
        left = _preset_values(PaperStock.objects.get(key=pair[0]))
        right = _preset_values(PaperStock.objects.get(key=pair[1]))
        assert left == right


def test_curate_command_dry_run_then_apply_from_live_catalog_and_idempotent(
    monkeypatch, curation_catalog
):
    _reset_unmapped("8.5x11-80-gloss", notes="Sterling.")
    _make_retired_stock("8.5x11-20-boise")
    _patch_catalog(monkeypatch, curation_catalog)

    out = StringIO()
    call_command("curate_paper_stocks", "--json", stdout=out)
    dry = json.loads(out.getvalue())
    assert dry["dry_run"] is True
    assert dry["summary"]["mappings"] == 11
    assert dry["summary"]["mapping_changes"] == 1
    assert dry["summary"]["preset_syncs"] == 0
    assert dry["summary"]["retired_delete"] == 1
    assert dry["summary"]["retired_absent"] == 12
    assert dry["errors"] == []
    assert dry["updated"] == []
    # Dry run wrote nothing.
    assert PaperStock.objects.get(key="8.5x11-80-gloss").fiery_pcmid == ""
    assert PaperStock.objects.get(key="8.5x11-80-gloss").active is False
    assert PaperStock.objects.filter(key="8.5x11-20-boise").exists()

    out = StringIO()
    call_command("curate_paper_stocks", "--apply", "--json", stdout=out)
    applied = json.loads(out.getvalue())
    assert applied["dry_run"] is False
    assert applied["updated"] == ["8.5x11-80-gloss"]
    assert applied["deleted"] == ["8.5x11-20-boise"]
    assert applied["archived"] == []
    assert applied["preset_synced"] == []
    stock = PaperStock.objects.get(key="8.5x11-80-gloss")
    assert stock.active is True
    assert stock.needs_manual_mapping is False
    assert stock.fiery_pcmid == "127440"
    assert stock.fiery_catalog_name == "8.5x11S_118gsm_Text_080#_Gloss"
    assert stock.fiery_media_type == "CoatedGlossOffset"
    assert stock.fiery_media_weight == "106_135"
    assert stock.fiery_weight_gsm == Decimal("118.00")
    assert stock.fiery_media_color == "White"
    assert stock.fiery_print_size == "LetterR"
    assert stock.fiery_dimension == "612.0 792.0"
    assert stock.fiery_ppd_settings["EFPCMID"] == "127440"
    assert stock.sheet_width == Decimal("612.000")
    assert stock.sheet_height == Decimal("792.000")
    assert stock.notes == f"Sterling. {GLOSS_80_NOTE}"
    assert stock.price_per_m == Decimal("28.78")
    assert stock.cmp_item == "0C391725"
    assert stock.carton == 5000
    assert stock.core is True
    assert not PaperStock.objects.filter(key="8.5x11-20-boise").exists()

    # Applying again is idempotent (no duplicate notes, no extra deletes).
    out = StringIO()
    call_command("curate_paper_stocks", "--apply", "--json", stdout=out)
    second = json.loads(out.getvalue())
    assert second["updated"] == []
    assert second["deleted"] == []
    assert second["archived"] == []
    assert second["preset_synced"] == []
    assert second["summary"]["retired_absent"] == 13
    assert PaperStock.objects.get(key="8.5x11-80-gloss").notes == (
        f"Sterling. {GLOSS_80_NOTE}"
    )
    assert PaperStock.objects.count() == 17

    out = StringIO()
    call_command("curate_paper_stocks", "--json", stdout=out)
    after = json.loads(out.getvalue())
    assert after["summary"]["mapping_changes"] == 0
    assert after["summary"]["preset_syncs"] == 0
    assert after["summary"]["retired_delete"] == 0

    text_out = StringIO()
    call_command("curate_paper_stocks", stdout=text_out)
    text = text_out.getvalue()
    assert "curate_paper_stocks [DRY RUN]" in text
    assert "8.5x11-80-gloss -> [127440]" in text
    assert "No changes written" in text


def test_curate_command_keeps_brand_partner_inactive_and_syncs_presets(
    monkeypatch, curation_catalog
):
    _reset_unmapped("env-a6-70-lynx")
    PaperStock.objects.filter(key="13x19-100-platinum-silk-cover").update(
        duplex=PaperStock.Duplex.SIMPLEX,
        color_mode=PaperStock.ColorMode.COLOR,
        finishing="wrong finish",
        fiery_options={"InputSlot": "Tray3"},
        extra_lpr_options="-o Sort=Reverse",
        fiery_preset_id="999",
        printer_queue="other_queue",
        hold=False,
    )
    PaperStock.objects.filter(key="env-a6-70-lynx").update(
        duplex=PaperStock.Duplex.SIMPLEX,
        color_mode=PaperStock.ColorMode.COLOR,
        fiery_options={"EFDuplex": "TopBottom"},
        fiery_preset_id="77",
        hold=False,
    )
    PaperStock.objects.filter(key="env-10-window").update(
        duplex=PaperStock.Duplex.SIMPLEX,
        finishing="window finish",
        fiery_options={"InputSlot": "Tray4"},
    )
    _patch_catalog(monkeypatch, curation_catalog)

    out = StringIO()
    call_command("curate_paper_stocks", "--json", stdout=out)
    dry = json.loads(out.getvalue())
    assert dry["summary"]["mapping_changes"] == 1
    assert dry["summary"]["preset_syncs"] == 3
    assert {item["target_key"] for item in dry["preset_sync"]} == {
        "13x19-100-platinum-silk-cover",
        "env-a6-70-lynx",
        "env-10-window",
    }
    # Dry run wrote nothing.
    assert PaperStock.objects.get(key="env-a6-70-lynx").fiery_pcmid == ""
    assert (
        PaperStock.objects.get(key="13x19-100-platinum-silk-cover").duplex
        == PaperStock.Duplex.SIMPLEX
    )

    out = StringIO()
    call_command("curate_paper_stocks", "--apply", "--json", stdout=out)
    applied = json.loads(out.getvalue())
    assert applied["updated"] == ["env-a6-70-lynx"]
    assert {item["target_key"] for item in applied["preset_synced"]} == {
        "13x19-100-platinum-silk-cover",
        "env-a6-70-lynx",
        "env-10-window",
    }
    partner = PaperStock.objects.get(key="env-a6-70-lynx")
    assert partner.active is False
    assert partner.needs_manual_mapping is False
    assert partner.fiery_pcmid == "700"
    assert partner.fiery_catalog_name == "Envelope_A6"
    assert partner.notes == A6_70_NOTE

    for target_key, source_key in (
        ("13x19-100-platinum-silk-cover", "13x19-100-blazer-cover"),
        ("env-a6-70-lynx", "env-a6-24-wove"),
        ("env-10-window", "env-10-60-lynx"),
    ):
        target = PaperStock.objects.get(key=target_key)
        source = PaperStock.objects.get(key=source_key)
        assert _preset_values(target) == _preset_values(source)
    assert PaperStock.objects.get(key="13x19-100-blazer-cover").active is True
    assert PaperStock.objects.get(key="13x19-100-platinum-silk-cover").active is False
    assert PaperStock.objects.get(key="env-a6-24-wove").active is True
    assert PaperStock.objects.get(key="env-10-60-lynx").active is True
    assert PaperStock.objects.get(key="env-10-window").active is False

    out = StringIO()
    call_command("curate_paper_stocks", "--json", stdout=out)
    after = json.loads(out.getvalue())
    assert after["summary"]["mapping_changes"] == 0
    assert after["summary"]["preset_syncs"] == 0


def test_curate_command_archives_referenced_retired_rows_instead_of_deleting(
    monkeypatch, curation_catalog
):
    json_stock = _make_retired_stock("8.5x11-20-boise")
    fk_stock = _make_retired_stock("8.5x11-65-omnilux-cover")
    Estimate.objects.create(
        title="Saved estimate",
        lines=[{"stock_key": json_stock.key, "quantity": 100}],
    )
    PrintJob.objects.create(name="history.pdf", paper_stock=fk_stock)
    _patch_catalog(monkeypatch, curation_catalog)

    out = StringIO()
    call_command("curate_paper_stocks", "--apply", "--json", stdout=out)
    applied = json.loads(out.getvalue())
    assert applied["deleted"] == []
    assert set(applied["archived"]) == {
        "8.5x11-20-boise",
        "8.5x11-65-omnilux-cover",
    }
    actions = {
        item["key"]: (item["action"], item["references"])
        for item in applied["retirements"]
    }
    assert actions["8.5x11-20-boise"][0] == "archive"
    assert actions["8.5x11-20-boise"][1]["Estimate.lines"] == 1
    assert actions["8.5x11-65-omnilux-cover"][0] == "archive"
    assert actions["8.5x11-65-omnilux-cover"][1]["jobs.PrintJob.paper_stock"] == 1

    kept_json = PaperStock.objects.get(key="8.5x11-20-boise")
    assert kept_json.active is False
    assert kept_json.needs_manual_mapping is False
    assert RETIRED_ARCHIVE_NOTE in kept_json.notes
    kept_fk = PaperStock.objects.get(key="8.5x11-65-omnilux-cover")
    assert kept_fk.active is False
    assert RETIRED_ARCHIVE_NOTE in kept_fk.notes
    assert Estimate.objects.get().lines[0]["stock_key"] == "8.5x11-20-boise"
    assert PrintJob.objects.get(name="history.pdf").paper_stock_id == kept_fk.pk


def test_curate_command_missing_catalog_entry_fails_closed_without_writes(
    monkeypatch, curation_catalog
):
    _reset_unmapped("8.5x11-80-gloss", notes="Sterling.")
    _make_retired_stock("8.5x11-20-boise")
    incomplete = [e for e in curation_catalog if str(e["id"]) != "127440"]
    _patch_catalog(monkeypatch, incomplete)

    out = StringIO()
    call_command("curate_paper_stocks", "--json", stdout=out)
    dry = json.loads(out.getvalue())
    assert dry["dry_run"] is True
    assert dry["summary"]["errors"] == 1
    assert "127440" in dry["errors"][0]
    assert dry["updated"] == []
    assert PaperStock.objects.get(key="8.5x11-80-gloss").fiery_pcmid == ""

    with pytest.raises(CommandError, match="127440"):
        call_command("curate_paper_stocks", "--apply", stdout=StringIO())
    # No partial writes: the other mappings are not applied and retired rows stay.
    assert PaperStock.objects.get(key="8.5x11-80-gloss").fiery_pcmid == ""
    assert PaperStock.objects.get(key="8.5x11-80-gloss").active is False
    assert PaperStock.objects.filter(key="8.5x11-20-boise").exists()


def test_curate_plan_rejects_mismatched_catalog_dimension(
    monkeypatch, curation_catalog
):
    wrong = []
    for entry in curation_catalog:
        if str(entry["id"]) == "127440":
            entry = {**entry, "Dimension": "936.0 1368.0"}
        wrong.append(entry)
    _patch_catalog(monkeypatch, wrong)

    out = StringIO()
    call_command("curate_paper_stocks", "--json", stdout=out)
    dry = json.loads(out.getvalue())
    assert dry["summary"]["errors"] == 1
    assert "dimension" in dry["errors"][0].lower()
