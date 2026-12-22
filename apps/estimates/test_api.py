import pytest
from django.test import override_settings
from django.urls import reverse

from apps.estimates.models import Estimate

pytestmark = pytest.mark.django_db

TOKEN = "test-printops-token"
AUTH = {"HTTP_AUTHORIZATION": f"Bearer {TOKEN}"}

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


@pytest.fixture(autouse=True)
def letter_option():
    """A Letter 1-up product option; sheet parts must name one."""
    from decimal import Decimal

    from apps.cutter.models import CutterProfile
    from apps.impose.models import Product, ProductCategory, Size

    category, _ = ProductCategory.objects.get_or_create(name="Letter")
    sheet, _ = Size.objects.get_or_create(
        width=Decimal("612"),
        height=Decimal("792"),
        defaults={"name": "Letter", "size_type": Size.SizeType.SHEET},
    )
    cut, _ = Size.objects.get_or_create(
        width=Decimal("306"),
        height=Decimal("396"),
        defaults={"name": "API Letter Half", "size_type": Size.SizeType.CUT},
    )
    profile = CutterProfile.objects.create(
        name="API Letter 1-up Cutter",
        sheet_size=sheet,
        cut_size=cut,
        bleed=0,
        columns=1,
        rows=1,
    )
    product = Product.objects.create(
        name="API Letter Half Product",
        final_width=Decimal("306"),
        final_height=Decimal("396"),
        category=category,
    )
    return product, profile


@pytest.fixture
def part(letter_option):
    product, profile = letter_option
    return {**LETTER, "product": str(product.pk), "option": str(profile.pk)}


def _body(part, **overrides):
    body = {
        "title": "Easter letter, 200",
        "ministry": "Youth",
        "gl_number": "1234-56",
        "account_name": "Youth Ministry",
        "notes": "Due Friday",
        "lines": [part],
    }
    body.update(overrides)
    return body


@override_settings(PRINTOPS_API_TOKEN=TOKEN)
def test_create_estimate_is_priced_and_saved(client, part):
    response = client.post(
        "/api/estimates/", _body(part), content_type="application/json", **AUTH
    )

    assert response.status_code == 201
    data = response.json()
    assert data["title"] == "Easter letter, 200"
    assert data["total"] is not None
    assert data["url"].endswith(reverse("estimates:edit", args=[data["id"]]))

    estimate = Estimate.objects.get(pk=data["id"])
    assert estimate.created_by is None
    assert estimate.ministry == "Youth"
    assert estimate.gl_number == "1234-56"
    assert estimate.account_name == "Youth Ministry"
    assert estimate.notes == "Due Friday"
    assert int(estimate.lines[0]["quantity"]) == 200
    assert estimate.lines[0]["product"] == part["product"]
    assert estimate.lines[0]["option"] == part["option"]


@override_settings(PRINTOPS_API_TOKEN=TOKEN)
def test_created_estimate_shows_in_the_estimates_list(client, django_user_model, part):
    client.post("/api/estimates/", _body(part), content_type="application/json", **AUTH)
    user = django_user_model.objects.create_user(
        username="staff", password="pw-test-123"
    )
    client.force_login(user)

    page = client.get(reverse("estimates:list")).content.decode()

    assert "Easter letter, 200" in page


@override_settings(PRINTOPS_API_TOKEN=TOKEN)
def test_estimate_requires_the_printops_token(client, part):
    response = client.post(
        "/api/estimates/", _body(part), content_type="application/json"
    )

    assert response.status_code == 401
    assert not Estimate.objects.exists()


@override_settings(PRINTOPS_API_TOKEN=TOKEN)
def test_estimate_without_title_is_rejected(client, part):
    response = client.post(
        "/api/estimates/",
        _body(part, title=""),
        content_type="application/json",
        **AUTH,
    )

    assert response.status_code == 400
    assert "title" in response.json()["detail"].lower()
    assert not Estimate.objects.exists()


@override_settings(PRINTOPS_API_TOKEN=TOKEN)
def test_estimate_with_bad_part_is_rejected(client, part):
    bad = {**part, "job_type": "not-a-real-job"}
    response = client.post(
        "/api/estimates/",
        _body(part, lines=[bad]),
        content_type="application/json",
        **AUTH,
    )

    assert response.status_code == 400
    assert not Estimate.objects.exists()


@override_settings(PRINTOPS_API_TOKEN=TOKEN)
def test_options_list_stocks_and_job_types(client):
    response = client.get("/api/estimates/options", **AUTH)

    assert response.status_code == 200
    data = response.json()
    keys = {s["key"] for s in data["stocks"]}
    assert "8.5x11-60-omnilux" in keys
    assert {j["value"] for j in data["job_types"]} >= {"sheet", "booklet"}
    assert {i["value"] for i in data["ink"]} == {"color", "bw"}
