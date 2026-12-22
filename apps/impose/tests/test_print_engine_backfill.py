import importlib
from decimal import Decimal

import pytest
from django.apps import apps as django_apps

from apps.estimates.models import PaperStock
from apps.estimates.rate_sheet import load_rate_sheet
from apps.impose.models import Size

pytestmark = pytest.mark.django_db

paper_stock_backfill = importlib.import_module(
    "apps.estimates.migrations.0003_backfill_paper_stocks"
)


def test_migration_backfills_30_stocks_with_stable_keys_and_pricing():
    rows = {row.key: row for row in PaperStock.objects.all()}
    rate_sheet = load_rate_sheet()
    assert set(rows) == {item["key"] for item in rate_sheet}
    assert len(rows) == 30

    for item in rate_sheet:
        row = rows[item["key"]]
        assert row.name == item["name"]
        assert row.kind == item["kind"]
        assert row.cmp_item == item["cmp_item"]
        assert row.core is item["core"]
        assert row.carton == item["carton"]
        assert row.notes == item["note"]
        assert row.active is True
        assert row.price_per_m == item["price_per_m"]
        # No invented press identity during the pricing backfill.
        assert row.fiery_pcmid == ""
        assert row.fiery_catalog_name == ""
        if item["kind"] == "sheet":
            assert row.sheet_size_id is not None
            assert row.sheet_size.width > 0
            assert row.sheet_size.height > 0
        else:
            assert row.sheet_size_id is None

    assert not hasattr(PaperStock, "tray")
    assert rows["env-10-window"].price_per_m is None
    assert rows["13x19-60-omnilux"].sheet_size.width == Decimal("936.000")
    assert rows["13x19-60-omnilux"].sheet_size.height == Decimal("1368.000")


def test_paper_stock_backfill_is_idempotent_and_preserves_local_pricing():
    stock = PaperStock.objects.get(key="8.5x11-60-omnilux")
    stock.price_per_m = Decimal("19.99")
    stock.notes = "Locally edited price"
    stock.save(update_fields=["price_per_m", "notes"])

    result = paper_stock_backfill.forwards(django_apps, None)

    stock.refresh_from_db()
    assert PaperStock.objects.count() == 30
    assert result["created"] == 0
    assert stock.price_per_m == Decimal("19.99")
    assert stock.notes == "Locally edited price"


def test_printsize_presentation_metadata_moved_to_size_rows():
    # Migrations seed PrintSize rows, then 0020 copies their catalogue metadata
    # onto the unified Size rows before dropping PrintSize.
    card = Size.objects.get(name="3.5 × 2 in", width=Decimal("252.000"))
    assert card.is_published is True
    assert card.size_type == Size.SizeType.CUT

    # Canonical sheet size created by 0018 without a PrintSize stays unpublished.
    sheet_letter = Size.objects.get(width=Decimal("612.000"), height=Decimal("792.000"))
    assert sheet_letter.is_published is False
    assert sheet_letter.size_type == Size.SizeType.SHEET


def test_only_unified_size_model_remains():
    model_labels = {m._meta.label for m in django_apps.get_models()}
    assert "impose.Size" in model_labels
    assert "impose.PrintSize" not in model_labels
    assert "cutter.CutterProgram" not in model_labels
    assert "routing.RoutingPreset" not in model_labels
