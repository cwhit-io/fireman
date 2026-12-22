import json
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.estimates.models import PaperStock
from apps.estimates.paper_catalog import (
    build_match_report,
    paper_catalog_shadow_report,
    parse_catalog_entry,
    sync_paper_catalog,
)
from apps.estimates.tasks import sync_fiery_paper_catalog_task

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
    finish_name=None,
    media_color="White",
    media_type="Paper",
    tray="",
):
    entry_name = name
    if finish_name and finish_name not in entry_name:
        entry_name = f"{entry_name}_{finish_name}"
    return {
        "id": int(catalog_id),
        "name": entry_name,
        "UniqueName": f"{entry_name}_",
        "MediaType": media_type,
        "MediaColorName": media_color,
        "Weight": f"{weight_gsm:.2f}",
        "Dimension": dimension,
        "TrayNo": tray,
        "ppd_settings": {
            "EFPCMID": str(catalog_id),
            "EFPCName": entry_name,
            "EFMediaType": ppd_type,
            "EFMediaWeight": weight_bucket,
            "EFMediaColor": "White",
            "EFPrintSize": print_size,
        },
    }


def _sample_catalog():
    return [
        _entry(
            catalog_id=123691,
            name="13x19_118gsm_Text_080#_Satin",
            ppd_type="CoatedMatteOffset",
            weight_gsm=118,
            weight_bucket="106_135",
            print_size="13x19",
            dimension="936.0 1368.0",
        ),
        _entry(
            catalog_id=1014,
            name="13x19_118gsm_Text_080#_Gloss",
            ppd_type="CoatedGlossOffset",
            weight_gsm=118,
            weight_bucket="106_135",
            print_size="13x19",
            dimension="936.0 1368.0",
        ),
        _entry(
            catalog_id=11,
            name="13x19_146gsm_Text_100#_Satin",
            ppd_type="CoatedMatteOffset",
            weight_gsm=146,
            weight_bucket="136_176",
            print_size="13x19",
            dimension="936.0 1368.0",
        ),
        _entry(
            catalog_id=82442,
            name="13x19_270gsm_Cover_100#_Satin_13x19",
            ppd_type="CoatedMatteOffset",
            weight_gsm=270,
            weight_bucket="257_300",
            print_size="13x19",
            dimension="936.0 1368.0",
        ),
        _entry(
            catalog_id=114569,
            name="13x19_352gsm_Cover_130#_Plain",
            ppd_type="Plain",
            weight_gsm=326,
            weight_bucket="301_350",
            print_size="13x19",
            dimension="936.0 1368.0",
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
            catalog_id=42013,
            name="12x18_118gsm_Text_080#_Satin",
            ppd_type="CoatedMatteOffset",
            weight_gsm=118,
            weight_bucket="106_135",
            print_size="TabloidExtra",
            dimension="864.0 1296.0",
        ),
        _entry(
            catalog_id=54630,
            name="8.5x11_118gsm_Text_080#_Gloss",
            ppd_type="CoatedGlossOffset",
            weight_gsm=118,
            weight_bucket="106_135",
            print_size="Letter",
            dimension="612.0 792.0",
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
        _entry(
            catalog_id=106293,
            name="Envelope_A9",
            ppd_type="Envelope",
            weight_gsm=99,
            weight_bucket="92_105",
            print_size="CustomPrintSize",
            dimension="576.000000 629.858276",
            media_type="Paper",
        ),
        _entry(
            catalog_id=113654,
            name="Envelope_#9",
            ppd_type="Envelope",
            weight_gsm=99,
            weight_bucket="92_105",
            print_size="CustomPrintSize",
            dimension="278.362213 638.362183",
        ),
        _entry(
            catalog_id=700,
            name="Envelope_A6",
            ppd_type="Envelope",
            weight_gsm=99,
            weight_bucket="92_105",
            print_size="CustomPrintSize",
            dimension="341.858276 468.000000",
        ),
        _entry(
            catalog_id=75180,
            name="Envelope_#10",
            ppd_type="Envelope",
            weight_gsm=99,
            weight_bucket="92_105",
            print_size="CustomPrintSize",
            dimension="296.503937 684.000000",
        ),
        _entry(
            catalog_id=72547,
            name="Envelope_A2",
            ppd_type="Envelope",
            weight_gsm=99,
            weight_bucket="92_105",
            print_size="CustomPrintSize",
            dimension="314.362213 413.858276",
        ),
    ]


def test_parse_catalog_entry_extracts_press_identity():
    raw = _entry(
        catalog_id=11,
        name="13x19_146gsm_Text_100#_Satin",
        ppd_type="CoatedMatteOffset",
        weight_gsm=146,
        weight_bucket="136_176",
        print_size="13x19",
        dimension="936.0 1368.0",
        tray="5",
    )
    parsed = parse_catalog_entry(raw)
    assert parsed.id == "11"
    assert parsed.pcmid == "11"
    assert parsed.name == "13x19_146gsm_Text_100#_Satin"
    assert parsed.media_type == "CoatedMatteOffset"
    assert parsed.media_weight == "136_176"
    assert parsed.media_color == "White"
    assert parsed.print_size == "13x19"
    assert parsed.weight_gsm == Decimal("146.00")
    assert parsed.dimension == "936.0 1368.0"
    assert parsed.width_pt == 936.0
    assert parsed.height_pt == 1368.0
    assert parsed.kind == "sheet"
    assert parsed.weight_lb == 100
    assert parsed.paper_class == "text"
    assert parsed.finish == "satin"
    assert parsed.color == "white"
    assert not hasattr(parsed, "tray")

    envelope = parse_catalog_entry(
        _entry(
            catalog_id=106293,
            name="Envelope_A9",
            ppd_type="Envelope",
            weight_gsm=99,
            weight_bucket="92_105",
            print_size="CustomPrintSize",
            dimension="576 630",
        )
    )
    assert envelope.kind == "envelope"
    assert envelope.envelope_token == "a9"


def test_shadow_matching_reports_matches_ambiguity_and_possible_candidates():
    catalog = _sample_catalog()
    report = build_match_report(list(PaperStock.objects.order_by("key")), catalog)
    summary = report["summary"]
    assert summary["paper_stocks"] == 17
    assert summary["catalog_entries"] == len(catalog)
    assert summary["matched_pairs"] == 6

    matched = {item["stock_key"]: item for item in report["matched"]}
    assert matched["13x19-80-blazer-text"]["catalog_id"] == "123691"
    assert matched["13x19-100-blazer-text"]["catalog_id"] == "11"
    assert matched["13x19-130-finch-cover"]["catalog_id"] == "114569"
    assert matched["12x18-80-blazer-text"]["catalog_id"] == "42013"
    assert matched["env-a9-24-wove"]["catalog_id"] == "106293"
    assert matched["env-9-24-wove"]["catalog_id"] == "113654"

    ambiguous = {item["stock_key"]: item for item in report["ambiguous"]}
    # Two local 13x19 100# satin covers share one catalog entry.
    assert ambiguous["13x19-100-blazer-cover"]["candidates"][0]["catalog_id"] == "82442"
    assert (
        ambiguous["13x19-100-platinum-silk-cover"]["candidates"][0]["catalog_id"]
        == "82442"
    )
    # Two A-6 envelope stocks share Envelope_A6.
    assert {c["catalog_id"] for c in ambiguous["env-a6-70-lynx"]["candidates"]} == {
        "700"
    }
    assert {c["catalog_id"] for c in ambiguous["env-a6-24-wove"]["candidates"]} == {
        "700"
    }
    # Two #10 local envelopes share Envelope_#10.
    assert ambiguous["env-10-60-lynx"]["candidates"][0]["catalog_id"] == "75180"
    assert ambiguous["env-10-window"]["candidates"][0]["catalog_id"] == "75180"
    # Orientation duplicates (Letter and LetterR) make 8.5x11 gloss ambiguous.
    gloss_candidates = {
        c["catalog_id"] for c in ambiguous["8.5x11-80-gloss"]["candidates"]
    }
    assert gloss_candidates == {"54630", "127440"}

    unmatched = {item["stock_key"]: item for item in report["unmatched_stocks"]}
    omnilux = unmatched["13x19-60-omnilux"]
    candidate_ids = {c["catalog_id"] for c in omnilux["possible_candidates"]}
    assert "1017" in candidate_ids
    assert any(
        "weight 60# vs 65#" in reason
        for candidate in omnilux["possible_candidates"]
        for reason in candidate["reasons"]
    )
    # Unused Boise/Eagle/Astrobrights rows were retired from the catalog.
    assert "8.5x11-20-boise" not in unmatched
    assert "8.5x11-20-eagle-canary" not in unmatched
    assert "8.5x11-astro-martian-green" not in unmatched
    assert "8.5x11-astro-solar-yellow" not in unmatched
    assert "8.5x11-65-omnilux-cover" not in unmatched

    unmatched_catalog = {
        item["catalog_id"]: item for item in report["unmatched_catalog"]
    }
    assert "72547" in unmatched_catalog
    assert "123691" not in unmatched_catalog
    assert unmatched_catalog["700"]["status"] == "ambiguous_candidate"


def test_sync_upserts_only_matched_identity_and_never_touches_pricing():
    target = PaperStock.objects.get(key="13x19-80-blazer-text")
    # Reset the target to its pre-sync unmapped state; a fresh database is
    # linked by the frozen live-catalog snapshot in the data migration.
    PaperStock.objects.filter(pk=target.pk).update(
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
    )
    target.refresh_from_db()
    pricing_before = {
        "name": target.name,
        "kind": target.kind,
        "price_per_m": target.price_per_m,
        "cmp_item": target.cmp_item,
        "carton": target.carton,
        "core": target.core,
        "notes": target.notes,
        "sheet_width": target.sheet_width,
        "sheet_height": target.sheet_height,
    }
    other = PaperStock.objects.get(key="13x19-60-omnilux")
    other.fiery_pcmid = "keep-existing"
    other.save(update_fields=["fiery_pcmid"])
    count_before = PaperStock.objects.count()

    catalog = [
        _entry(
            catalog_id=123691,
            name="13x19_118gsm_Text_080#_Satin",
            ppd_type="CoatedMatteOffset",
            weight_gsm=118,
            weight_bucket="106_135",
            print_size="13x19",
            dimension="936.0 1368.0",
        )
    ]

    dry = sync_paper_catalog(catalog=catalog, dry_run=True)
    assert dry["updated"] == ["13x19-80-blazer-text"]
    target.refresh_from_db()
    assert target.fiery_pcmid == ""
    assert target.fiery_synced_at is None
    assert target.active is False

    result = sync_paper_catalog(catalog=catalog)
    assert result["updated"] == ["13x19-80-blazer-text"]
    target.refresh_from_db()
    assert target.fiery_pcmid == "123691"
    assert target.fiery_catalog_name == "13x19_118gsm_Text_080#_Satin"
    assert target.fiery_media_type == "CoatedMatteOffset"
    assert target.fiery_media_weight == "106_135"
    assert target.fiery_weight_gsm == Decimal("118.00")
    assert target.fiery_media_color == "White"
    assert target.fiery_print_size == "13x19"
    assert target.fiery_dimension == "936.0 1368.0"
    assert target.fiery_ppd_settings["EFPCMID"] == "123691"
    assert target.fiery_synced_at is not None
    assert target.active is True
    assert target.needs_manual_mapping is False

    # Local pricing and identity fields are untouched by the sync.
    for field, before in pricing_before.items():
        assert getattr(target, field) == before
    assert PaperStock.objects.count() == count_before

    # Unmatched local rows are not cleared or modified by the sync.
    other.refresh_from_db()
    assert other.fiery_pcmid == "keep-existing"

    # Second sync is idempotent.
    second = sync_paper_catalog(catalog=catalog)
    assert second["updated"] == ["13x19-80-blazer-text"]
    target.refresh_from_db()
    assert target.price_per_m == pricing_before["price_per_m"]
    assert target.fiery_pcmid == "123691"


def test_sync_command_uses_fiery_client_list_paper_catalog_and_task_runs():
    catalog = _sample_catalog()
    PaperStock.objects.filter(key="13x19-80-blazer-text").update(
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
    )

    class FakeClient:
        def __init__(self):
            self.calls = 0

        def list_paper_catalog(self):
            self.calls += 1
            return catalog

    fake = FakeClient()
    out = StringIO()
    with patch("apps.routing.fiery_api.FieryClient.from_settings", return_value=fake):
        call_command(
            "sync_fiery_paper_catalog",
            "--dry-run",
            "--json",
            stdout=out,
        )
    assert fake.calls == 1
    payload = json.loads(out.getvalue())
    assert payload["dry_run"] is True
    assert payload["report"]["summary"]["catalog_entries"] == len(catalog)
    assert payload["updated"]
    # Dry run wrote nothing.
    assert PaperStock.objects.get(key="13x19-80-blazer-text").fiery_pcmid == ""

    class BrokenClient:
        def list_paper_catalog(self):
            raise RuntimeError("fiery offline")

    with (
        patch(
            "apps.routing.fiery_api.FieryClient.from_settings",
            return_value=BrokenClient(),
        ),
        pytest.raises(CommandError),
    ):
        call_command("sync_fiery_paper_catalog", stdout=StringIO())

    with patch(
        "apps.estimates.paper_catalog.fetch_paper_catalog", return_value=catalog
    ):
        task_result = sync_fiery_paper_catalog_task.run(dry_run=True)
    assert task_result["dry_run"] is True
    assert task_result["summary"]["catalog_entries"] == len(catalog)


def test_shadow_report_command_and_local_pricing_drift_check():
    catalog = _sample_catalog()
    with patch(
        "apps.estimates.paper_catalog.fetch_paper_catalog", return_value=catalog
    ):
        out = StringIO()
        call_command("paper_catalog_shadow_report", "--json", stdout=out)
    payload = json.loads(out.getvalue())
    assert payload["summary"]["matched_pairs"] == 6
    assert payload["local_pricing_check"]["field_mismatches"] == []
    assert payload["local_pricing_check"]["missing"] == []

    # Editing a DB price locally is caught by the shadow report.
    stock = PaperStock.objects.get(key="8.5x11-60-omnilux")
    stock.price_per_m = Decimal("99.99")
    stock.save(update_fields=["price_per_m"])
    report = paper_catalog_shadow_report(catalog=catalog)
    mismatched = report["local_pricing_check"]["field_mismatches"]
    assert any(
        item["key"] == "8.5x11-60-omnilux" and "price_per_m" in item["fields"]
        for item in mismatched
    )

    with patch(
        "apps.estimates.paper_catalog.fetch_paper_catalog", return_value=catalog
    ):
        text_out = StringIO()
        call_command("paper_catalog_shadow_report", stdout=text_out)
    text = text_out.getvalue()
    assert "Fiery paper catalog shadow report" in text
    assert "Matched:" in text
    assert "possible candidates" in text
    assert "13x19-80-blazer-text" in text
