"""PaperStock pricing-backfill outcome tests (post-migration state).

The backfill migrations themselves are migration-frozen: they read retired
FKs through historical models, so they are verified by the fresh-database
migrate run and the dev-1 data-copy rehearsal rather than by calling their
forwards() against live models.
"""

from decimal import Decimal

import pytest

from apps.estimates.models import PaperStock
from apps.estimates.rate_sheet import load_rate_sheet

pytestmark = pytest.mark.django_db


MAPPED_KEYS = {
    "11x17-60-omnilux",
    "12x18-80-blazer-text",
    "12x18-80-blazer-cover",
    "13x19-100-blazer-text",
    "13x19-130-finch-cover",
    "13x19-60-omnilux",
    "13x19-80-blazer-text",
    "8.5x11-60-omnilux",
    "env-9-24-wove",
    "env-a9-24-wove",
}


def test_migration_backfills_stocks_with_stable_keys_and_pricing():
    rows = {row.key: row for row in PaperStock.objects.all()}
    rate_sheet = load_rate_sheet()
    assert set(rows) == {item["key"] for item in rate_sheet}
    assert len(rows) == 18

    for item in rate_sheet:
        row = rows[item["key"]]
        assert row.name == item["name"]
        assert row.kind == item["kind"]
        assert row.cmp_item == item["cmp_item"]
        assert row.core is item["core"]
        assert row.carton == item["carton"]
        assert row.notes == item["note"]
        assert row.price_per_m == item["price_per_m"]
        if row.key in MAPPED_KEYS:
            assert row.active is True
            assert row.fiery_pcmid
            assert row.fiery_catalog_name
            assert row.fiery_ppd_settings.get("EFPCMID") == row.fiery_pcmid
            assert row.needs_manual_mapping is False
            assert row.sheet_width is not None and row.sheet_width > 0
            assert row.sheet_height is not None and row.sheet_height > 0
        else:
            assert row.active is False
            assert row.fiery_pcmid == ""
            assert row.fiery_catalog_name == ""
            assert row.needs_manual_mapping is True
            if item["kind"] == "sheet":
                assert row.sheet_width is not None and row.sheet_width > 0
                assert row.sheet_height is not None and row.sheet_height > 0
            else:
                assert row.sheet_width is None
                assert row.sheet_height is None

    assert not hasattr(PaperStock, "tray")
    assert rows["env-10-window"].price_per_m is None
    assert rows["13x19-60-omnilux"].sheet_width == Decimal("936.000")
    assert rows["13x19-60-omnilux"].sheet_height == Decimal("1368.000")
    assert rows["13x19-60-omnilux"].fiery_pcmid == "1017"
    assert rows["13x19-80-blazer-text"].fiery_pcmid == "123691"
    assert rows["13x19-80-blazer-text"].sheet_width == Decimal("936.000")
    assert rows["13x19-80-blazer-text"].fiery_weight_gsm == Decimal("118.00")
