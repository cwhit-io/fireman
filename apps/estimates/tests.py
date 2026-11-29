from decimal import Decimal

import pytest
from django.urls import reverse

from apps.estimates.forms import MAX_LINES
from apps.estimates.models import Estimate
from apps.estimates.pricing import (
    BW_CLICK,
    COLOR_CLICK,
    STAPLE_EACH,
    STOCKS,
    STOCKS_BY_KEY,
    half_sheet_price,
    price_estimate,
    price_job,
)

pytestmark = pytest.mark.django_db

LETTER = {
    "job_type": "sheet",
    "quantity": 200,
    "stock_key": "8.5x11-60-omnilux",
    "sides": 2,
    "side1": "color",
    "side2": "color",
    "sheets_per_piece": 1,
    "pieces_per_sheet": 1,
    "spoilage_pct": "0",
    "staples_each": 0,
}


def _post(**overrides):
    data = {
        "title": "Letter flyers",
        "notes": "",
        "ministry": "",
        "gl_number": "",
        "account_name": "",
        "form-TOTAL_FORMS": "1",
        "form-INITIAL_FORMS": "0",
        "form-MIN_NUM_FORMS": "0",
        "form-MAX_NUM_FORMS": str(MAX_LINES),
        "form-0-label": "",
        "form-0-finished_size": "",
        "form-0-job_type": "sheet",
        "form-0-quantity": "200",
        "form-0-stock_key": "8.5x11-60-omnilux",
        "form-0-cut_stock_key": "13x19-60-omnilux",
        "form-0-custom_stock_name": "",
        "form-0-custom_price_per_m": "",
        "form-0-sides": "2",
        "form-0-side1": "color",
        "form-0-side2": "color",
        "form-0-sheets_per_piece": "1",
        "form-0-pieces_per_sheet": "1",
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
        "action": "calculate",
    }
    data.update(overrides)
    return data


class TestRates:
    def test_click_rates(self):
        assert COLOR_CLICK == Decimal("0.04342")
        assert BW_CLICK == Decimal("0.01156")
        assert STAPLE_EACH == Decimal("0.00833")

    def test_every_price_is_the_carton_price_per_thousand(self):
        for stock in STOCKS:
            if stock.price_per_m is None:
                assert stock.price_per_sheet is None
            else:
                assert stock.price_per_sheet == stock.price_per_m / Decimal(1000)

    def test_half_sheet_reference_prices(self):
        expected = {
            "13x19-60-omnilux": Decimal("0.02373"),
            "13x19-80-blazer-text": Decimal("0.03664"),
            "13x19-100-blazer-cover": Decimal("0.08456"),
            "13x19-100-blazer-text": Decimal("0.04536"),
            "13x19-100-platinum-silk-cover": Decimal("0.08850"),
            "13x19-130-finch-cover": Decimal("0.17945"),
        }
        for key, price in expected.items():
            assert half_sheet_price(STOCKS_BY_KEY[key]) == price


class TestSheetPricing:
    def test_letter_flyer_example(self):
        part = price_job(LETTER)
        assert part.one_line == (
            "400 color clicks × $17.37, plus 200 sheets × $3.60, "
            "$20.97 total ($0.105 each)."
        )
        assert part.total == Decimal("20.97")
        assert part.per_piece == Decimal("0.105")
        assert part.sections[0].color_clicks == 400
        assert part.sections[0].sheets == 200

    def test_mixed_sides(self):
        part = price_job({**LETTER, "side2": "bw"})
        assert part.sections[0].color_clicks == 200
        assert part.sections[0].bw_clicks == 200
        assert part.total == Decimal("14.59")
        assert part.per_piece == Decimal("0.073")
        assert "black & white" in part.one_line

    def test_large_sheet_is_still_one_click(self):
        part = price_job(
            {
                **LETTER,
                "quantity": 1,
                "stock_key": "11x17-60-omnilux",
                "sides": 1,
            }
        )
        assert part.sections[0].color_clicks == 1
        assert part.sections[0].paper_cost == Decimal("0.04")

    def test_gang_up_postcards(self):
        part = price_job(
            {
                **LETTER,
                "quantity": 100,
                "stock_key": "13x19-80-blazer-text",
                "pieces_per_sheet": 4,
                "finished_size": "4×6",
            }
        )
        assert part.sections[0].sheets == 25
        assert part.sections[0].color_clicks == 50
        assert part.total == Decimal("4.00")
        assert part.per_piece == Decimal("0.040")

    def test_spoilage_rounds_up(self):
        part = price_job({**LETTER, "spoilage_pct": "2.5"})
        assert part.sections[0].sheets == 205
        assert any("205" in note for note in part.notes)

    def test_unknown_paper_is_click_cost_only(self):
        part = price_job(
            {
                **LETTER,
                "stock_key": "custom",
                "custom_stock_name": "Mystery cover",
                "custom_price_per_m": "",
            }
        )
        assert part.paper_unknown
        assert part.total == Decimal("17.37")
        assert part.sections[0].paper_cost is None
        joined = " ".join(part.notes).lower()
        assert "paper price" in joined and "unknown" in joined
        assert "click cost only" in joined

    def test_blank_stock_uses_house_letter(self):
        part = price_job({**LETTER, "stock_key": ""})
        assert "8.5×11 60# White Omnilux" in part.heading
        assert any("No stock was named" in note for note in part.notes)

    def test_envelope_is_blank_stock_plus_clicks(self):
        part = price_job(
            {
                "job_type": "envelope",
                "quantity": 100,
                "stock_key": "env-a6-70-lynx",
                "sides": 1,
                "side1": "color",
            }
        )
        assert part.sections[0].color_clicks == 100
        assert part.sections[0].paper_cost == Decimal("7.44")
        assert part.total == Decimal("11.78")
        assert any("blank stock" in note for note in part.notes)

    def test_window_envelope_has_no_price(self):
        part = price_job(
            {
                "job_type": "envelope",
                "quantity": 10,
                "stock_key": "env-10-window",
                "sides": 1,
                "side1": "bw",
            }
        )
        assert part.paper_unknown
        assert part.total == Decimal("0.12")


class TestCutAndBooklet:
    def test_odd_9_5x13_rounds_the_parent_sheet_up(self):
        part = price_job(
            {
                "job_type": "cut_9_5x13",
                "quantity": 3,
                "stock_key": "13x19-60-omnilux",
                "sides": 1,
                "side1": "color",
            }
        )
        assert part.sections[0].sheets == 2
        assert part.sections[0].color_clicks == 2
        assert part.total == Decimal("0.18")
        assert any("extra" in note for note in part.notes)

    def test_even_9_5x13_uses_half_the_paper(self):
        part = price_job(
            {
                "job_type": "cut_9_5x13",
                "quantity": 2,
                "stock_key": "13x19-60-omnilux",
                "sides": 1,
                "side1": "color",
            }
        )
        assert part.sections[0].sheets == 1
        assert part.sections[0].paper_cost == Decimal("0.05")

    def test_booklet_pages_round_up_to_a_multiple_of_four(self):
        part = price_job(
            {
                "job_type": "booklet",
                "quantity": 1,
                "inside_pages": 10,
                "inside_stock_key": "13x19-60-omnilux",
                "inside_side1": "bw",
                "inside_side2": "bw",
                "cover_pages": 0,
                "staples_each": 2,
            }
        )
        assert any(
            "priced as 12 pages" in note
            for section in part.sections
            for note in section.notes
        )
        assert part.staple_count == 2
        assert not any("No staples included" in note for note in part.notes)

    def test_saddle_stitched_booklet(self):
        part = price_job(
            {
                "job_type": "booklet",
                "quantity": 100,
                "inside_pages": 16,
                "inside_stock_key": "13x19-60-omnilux",
                "inside_side1": "color",
                "inside_side2": "color",
                "cover_pages": 4,
                "cover_stock_key": "13x19-100-blazer-cover",
                "cover_side1": "color",
                "cover_side2": "color",
                "staples_each": 2,
            }
        )
        inside, cover = part.sections
        assert inside.sheets == 200
        assert inside.color_clicks == 400
        assert inside.paper_cost == Decimal("9.49")
        assert cover.sheets == 50
        assert cover.color_clicks == 100
        assert cover.paper_cost == Decimal("8.46")
        assert part.staple_count == 200
        assert part.staple_cost == Decimal("1.67")
        assert part.total == Decimal("41.33")
        assert part.per_piece == Decimal("0.413")
        assert part.one_line == (
            "Inside: 400 color clicks × $17.37, plus 200 sheets × $9.49. "
            "Cover: 100 color clicks × $4.34, plus 50 sheets × $8.46. "
            "200 staples × $1.67, $41.33 total ($0.413 each)."
        )

    def test_two_parts_add_up(self):
        quote = price_estimate(
            [
                LETTER,
                {
                    "job_type": "sheet",
                    "quantity": 1,
                    "stock_key": "8.5x11-60-omnilux",
                    "sides": 1,
                    "side1": "bw",
                },
            ]
        )
        assert quote.per_piece is None
        assert quote.total == Decimal("21.00")


class TestEstimatePages:
    def test_login_required(self, client):
        response = client.get(reverse("estimates:list"))
        assert response.status_code == 302
        assert "/accounts/login/" in response.url

    def test_nav_link(self, client, user):
        client.force_login(user)
        response = client.get(reverse("estimates:list"))
        assert response.status_code == 200
        assert b"Estimates" in response.content
        assert reverse("estimates:new").encode() in response.content

    def test_new_page_prices_without_a_click(self, client, user):
        client.force_login(user)
        response = client.get(reverse("estimates:new"))
        body = response.content.decode()
        assert response.status_code == 200
        quote = price_estimate(
            [
                {
                    "job_type": "sheet",
                    "quantity": 1,
                    "stock_key": "8.5x11-60-omnilux",
                    "sides": 1,
                    "side1": "color",
                    "sheets_per_piece": 1,
                    "pieces_per_sheet": 1,
                    "spoilage_pct": "0",
                    "staples_each": 0,
                }
            ]
        )
        assert quote.total_display in body
        assert "hx-trigger" in body
        assert "Not saved yet" in body
        assert ">Calculate<" not in body

    def test_calculate_letter_example(self, client, user):
        client.force_login(user)
        response = client.post(reverse("estimates:new"), _post())
        assert response.status_code == 200
        body = response.content.decode()
        assert "400 color clicks" in body
        assert "$17.37" in body
        assert "$3.60" in body
        assert "$20.97" in body
        assert "$0.105" in body
        assert Estimate.objects.count() == 0

    def test_htmx_recalculates_on_the_same_screen(self, client, user):
        client.force_login(user)
        response = client.post(
            reverse("estimates:new"),
            _post(**{"form-0-quantity": "100"}),
            HTTP_HX_REQUEST="true",
        )
        assert response.status_code == 200
        body = response.content.decode()
        assert body.strip().startswith('<div id="estimate-quote"')
        assert "$10.48" in body
        assert "id=\"estimate-form\"" not in body
        assert "Save estimate" not in body
        assert Estimate.objects.count() == 0

    def test_save_and_reopen(self, client, user):
        client.force_login(user)
        response = client.post(
            reverse("estimates:new"), _post(action="save", title="Easter letter")
        )
        estimate = Estimate.objects.get()
        assert response.status_code == 302
        assert response.url == estimate.get_absolute_url()
        assert estimate.total == Decimal("20.97")
        assert estimate.per_piece == Decimal("0.105")
        assert estimate.ministry == ""
        assert estimate.gl_number == ""
        assert estimate.account_name == ""
        assert estimate.created_by == user

        reopened = client.get(estimate.get_absolute_url())
        assert reopened.status_code == 200
        assert b"$20.97" in reopened.content
        assert b"Easter letter" in reopened.content

        listed = client.get(reverse("estimates:list"))
        assert b"Easter letter" in listed.content
        assert b"$20.97" in listed.content

    def test_update_changes_the_stored_price(self, client, user):
        client.force_login(user)
        client.post(reverse("estimates:new"), _post(action="save", title="Run"))
        estimate = Estimate.objects.get()
        response = client.post(
            estimate.get_absolute_url(),
            _post(
                action="save",
                title="Run",
                **{"form-0-quantity": "100", "form-INITIAL_FORMS": "1"},
            ),
        )
        assert response.status_code == 302
        estimate.refresh_from_db()
        assert estimate.lines[0]["quantity"] == 100
        assert estimate.total == Decimal("10.48")

    def test_new_form_does_not_require_a_ministry(self, client, user):
        client.force_login(user)
        response = client.get(reverse("estimates:new"))
        body = response.content.decode()
        assert response.status_code == 200
        assert "Charge this to a ministry" not in body
        assert 'name="ministry"' in body

    def test_ministry_box_does_not_block_save(self, client, user):
        client.force_login(user)
        response = client.post(
            reverse("estimates:new"),
            _post(action="save", title="Plain run", charge_ministry="on"),
        )
        assert response.status_code == 302
        estimate = Estimate.objects.get()
        assert estimate.title == "Plain run"
        assert estimate.ministry == ""
        assert estimate.gl_number == ""
        assert estimate.account_name == ""

    def test_partial_ministry_is_stored_without_guessing(self, client, user):
        client.force_login(user)
        response = client.post(
            reverse("estimates:new"),
            _post(
                action="save",
                title="Youth retreat",
                ministry="Youth",
                gl_number="",
                account_name="",
            ),
        )
        assert response.status_code == 302
        estimate = Estimate.objects.get()
        assert estimate.ministry == "Youth"
        assert estimate.gl_number == ""
        assert estimate.account_name == ""
        reopened = client.get(estimate.get_absolute_url())
        assert b"Youth" in reopened.content
        assert b"exact account name" not in reopened.content

    def test_ministry_is_stored_when_complete(self, client, user):
        client.force_login(user)
        client.post(
            reverse("estimates:new"),
            _post(
                action="save",
                title="Youth retreat",
                ministry="Youth",
                gl_number="10-4100",
                account_name="Youth Ministry Printing",
            ),
        )
        estimate = Estimate.objects.get()
        assert estimate.ministry == "Youth"
        assert estimate.gl_number == "10-4100"
        assert estimate.account_name == "Youth Ministry Printing"
        reopened = client.get(estimate.get_absolute_url())
        assert b"Youth Ministry Printing" in reopened.content
        assert b"10-4100" in reopened.content

    def test_delete(self, client, user):
        client.force_login(user)
        client.post(reverse("estimates:new"), _post(action="save", title="Gone"))
        estimate = Estimate.objects.get()
        response = client.post(reverse("estimates:delete", args=[estimate.pk]))
        assert response.status_code == 302
        assert Estimate.objects.count() == 0

    def test_search(self, client, user):
        client.force_login(user)
        client.post(
            reverse("estimates:new"),
            _post(action="save", title="Choir folders", ministry=""),
        )
        found = client.get(reverse("estimates:list"), {"q": "Choir"})
        assert b"Choir folders" in found.content
        missed = client.get(reverse("estimates:list"), {"q": "nope"})
        assert b"Choir folders" not in missed.content
