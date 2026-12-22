from decimal import Decimal

import pytest
from django.test import override_settings
from django.urls import reverse

from apps.estimates.forms import EstimateLineForm
from apps.estimates.models import Estimate, PaperStock
from apps.estimates.pricing import (
    Stock,
    _stock_blurb,
    active_stocks,
    parent_13x19_stocks,
    price_job,
    stock_choices,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("legacy_active_stocks")]

BASIC_SHEET = {
    "job_type": "sheet",
    "quantity": 1000,
    "stock_key": "8.5x11-60-omnilux",
    "sides": 1,
    "side1": "bw",
    "sheets_per_piece": 1,
    "pieces_per_sheet": 1,
    "spoilage_pct": "0",
    "staples_each": 0,
}


def test_pricing_reads_active_paper_stock_rows_not_legacy_tuple():
    stock = PaperStock.objects.get(key="8.5x11-60-omnilux")
    stock.price_per_m = Decimal("100.00")
    stock.save(update_fields=["price_per_m"])
    part = price_job(BASIC_SHEET)
    # 1000 sheets × $100/1000 = $100 paper + 1000 bw clicks × $0.01156 = $11.56
    assert part.sections[0].paper_cost == Decimal("100.00")
    assert part.total == Decimal("111.56")

    stock.price_per_m = Decimal("0.00")
    stock.save(update_fields=["price_per_m"])
    free = price_job(BASIC_SHEET)
    assert free.sections[0].paper_cost == Decimal("0.00")
    assert free.total == Decimal("11.56")


def test_inactive_paper_stock_is_omitted_from_choices_and_rejected_by_form():
    stock = PaperStock.objects.get(key="13x19-80-blazer-text")
    stock.active = False
    stock.save(update_fields=["active"])
    keys = {key for group in stock_choices() for key, _label in group[1]}
    assert stock.key not in keys
    assert "8.5x11-60-omnilux" in keys
    assert stock.key not in {s.key for s in active_stocks()}

    form = EstimateLineForm(data={"stock_key": stock.key, "quantity": 10})
    assert not form.is_valid()
    assert "stock_key" in form.errors


def test_price_per_m_none_and_unlisted_custom_paths_remain():
    unknown = PaperStock.objects.get(key="env-10-window")
    assert unknown.price_per_m is None
    part = price_job(
        {
            "job_type": "envelope",
            "quantity": 10,
            "stock_key": "env-10-window",
            "sides": 1,
            "side1": "bw",
        }
    )
    assert part.paper_unknown is True
    assert part.sections[0].paper_cost is None
    assert part.total == Decimal("0.12")

    custom = price_job(
        {
            **BASIC_SHEET,
            "stock_key": "custom",
            "custom_stock_name": "Mystery stock",
            "custom_price_per_m": "50",
        }
    )
    assert custom.sections[0].stock_label == "Mystery stock"
    assert custom.sections[0].paper_cost == Decimal("50.00")
    assert custom.total == Decimal("61.56")


def test_every_rate_sheet_key_resolves_to_paper_stock_with_matching_price():
    from apps.estimates.rate_sheet import load_rate_sheet

    rate_sheet = load_rate_sheet()
    rows = {row.key: row for row in active_stocks()}
    assert len(rate_sheet) == 17
    for item in rate_sheet:
        assert item["key"] in rows
        assert "core" not in item
        row = rows[item["key"]]
        assert row.price_per_m == item["price_per_m"]
        assert row.name == item["name"]
        assert row.kind == item["kind"]


def test_paperstock_and_pricing_stock_have_no_core_or_tray_fields():
    assert not hasattr(PaperStock, "core")
    assert not hasattr(PaperStock, "tray")
    field_names = {field.name for field in PaperStock._meta.get_fields()}
    assert "core" not in field_names
    assert "tray" not in field_names
    assert not hasattr(Stock, "core")
    assert not hasattr(Stock, "tray")
    stock = Stock(
        key="sample-stock",
        name="Sample Stock",
        size="8.5x11",
        kind="sheet",
        price_per_m=Decimal("10.00"),
        cmp_item="CMP-1",
        carton=1000,
    )
    assert "tray" not in _stock_blurb(stock).lower()


def test_stock_choices_group_sheets_envelopes_and_unlisted_in_stable_order():
    groups = stock_choices()
    labels = [label for label, _options in groups]
    assert labels == ["Sheets", "Envelopes", "Unlisted"]
    assert all("Core" not in label and "Other" not in label for label in labels)
    all_active = active_stocks()
    sheet_keys = [key for key, _label in groups[0][1]]
    envelope_keys = [key for key, _label in groups[1][1]]
    assert sheet_keys == [stock.key for stock in all_active if stock.kind == "sheet"]
    assert envelope_keys == [
        stock.key for stock in all_active if stock.kind == "envelope"
    ]
    assert groups[2] == (
        "Unlisted",
        [("custom", "Unlisted stock — enter a CMP price")],
    )


def test_parent_13x19_picker_uses_single_clean_group():
    parents = parent_13x19_stocks()
    groups = stock_choices(parents)
    assert [label for label, _options in groups] == ["13×19", "Unlisted"]
    assert [key for key, _label in groups[0][1]] == [stock.key for stock in parents]


def test_hardcoded_stocks_and_static_size_maps_are_gone():
    from apps.estimates import pricing

    for name in (
        "STOCKS",
        "STOCKS_BY_KEY",
        "_STOCK_SIZE_BY_POINTS",
        "_STOCK_SIZE_NAMES",
        "_sheet",
        "_eagle",
    ):
        assert not hasattr(pricing, name), name


def test_form_choices_carry_paper_stock_metadata(client, user):
    client.force_login(user)
    body = client.get(reverse("estimates:new")).content.decode()
    assert 'data-kind="sheet"' in body
    assert 'data-size="13x19"' in body
    assert "8.5×11 60# White Omnilux" in body
    assert "Core sheets" not in body
    assert "Other sheets" not in body
    assert "Core envelopes" not in body
    assert "Core 13×19" not in body
    assert "Sheets" in body
    assert "Envelopes" in body
    assert "Unlisted stock — enter a CMP price" in body


def test_web_save_links_estimate_to_primary_paper_stock(client, user):
    client.force_login(user)
    data = {
        "title": "Envelope estimate",
        "form-TOTAL_FORMS": "1",
        "form-INITIAL_FORMS": "0",
        "form-MIN_NUM_FORMS": "0",
        "form-MAX_NUM_FORMS": "1",
        "form-0-label": "",
        "form-0-finished_size": "",
        "form-0-job_type": "envelope",
        "form-0-category": "envelope",
        "form-0-quantity": "100",
        "form-0-stock_key": "env-a9-24-wove",
        "form-0-cut_stock_key": "13x19-60-omnilux",
        "form-0-custom_stock_name": "",
        "form-0-custom_price_per_m": "",
        "form-0-sides": "1",
        "form-0-side1": "color",
        "form-0-side2": "color",
        "form-0-sheets_per_piece": "1",
        "form-0-pieces_per_sheet": "1",
        "form-0-template": "",
        "form-0-spoilage_pct": "0",
        "form-0-staples_each": "0",
        "form-0-inside_pages": "8",
        "form-0-inside_stock_key": "13x19-60-omnilux",
        "form-0-inside_side1": "color",
        "form-0-inside_side2": "color",
        "form-0-cover_pages": "4",
        "form-0-cover_stock_key": "13x19-100-blazer-cover",
        "form-0-cover_side1": "color",
        "form-0-cover_side2": "color",
        "form-0-cover_custom_name": "",
        "form-0-cover_custom_price_per_m": "",
        "action": "save",
    }
    response = client.post(reverse("estimates:new"), data)
    assert response.status_code == 302, (
        response.context.get("banner_error")
        if response.context
        else response.content[:500]
    )
    estimate = Estimate.objects.get()
    assert estimate.paper_stock.key == "env-a9-24-wove"
    assert estimate.lines[0]["stock_key"] == "env-a9-24-wove"


@override_settings(PRINTOPS_API_TOKEN="test-printops-token")
def test_api_estimate_links_primary_paper_stock(client, api_auth_headers):
    body = {
        "title": "API envelope",
        "lines": [
            {
                "job_type": "envelope",
                "quantity": 50,
                "stock_key": "env-a6-70-lynx",
                "sides": 1,
                "side1": "bw",
            }
        ],
    }
    response = client.post(
        "/api/estimates/", body, content_type="application/json", **api_auth_headers
    )
    assert response.status_code == 201
    estimate = Estimate.objects.get(pk=response.json()["id"])
    assert estimate.paper_stock.key == "env-a6-70-lynx"


@override_settings(PRINTOPS_API_TOKEN="test-printops-token")
def test_api_options_uses_active_paper_stocks(client, api_auth_headers):
    PaperStock.objects.filter(key="13x19-80-blazer-text").update(active=False)
    response = client.get("/api/estimates/options", **api_auth_headers)
    assert response.status_code == 200
    keys = {stock["key"] for stock in response.json()["stocks"]}
    assert "8.5x11-60-omnilux" in keys
    assert "13x19-80-blazer-text" not in keys
    assert all("core" not in stock for stock in response.json()["stocks"])
