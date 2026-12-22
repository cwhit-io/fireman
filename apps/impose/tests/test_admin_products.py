"""Product admin: final-size identity, derived options preview, duplicate."""

from decimal import Decimal

import pytest
from django.urls import reverse

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import Product, ProductCategory, Size

pytestmark = pytest.mark.django_db


def _staff(client, django_user_model, username="product-admin"):
    staff = django_user_model.objects.create_superuser(
        username, f"{username}@example.com", "pw-test-123"
    )
    client.force_login(staff)
    return staff


def _geometry():
    sheet = Size.objects.filter(
        width=Decimal("936.000"), height=Decimal("1368.000")
    ).first()
    if sheet is None:
        sheet = Size.objects.create(
            name="13 × 19 in", width=Decimal("936.000"), height=Decimal("1368.000")
        )
    cut = Size.objects.filter(
        width=Decimal("252.000"), height=Decimal("144.000")
    ).first()
    if cut is None:
        cut = Size.objects.create(
            name="3.5 × 2 in", width=Decimal("252.000"), height=Decimal("144.000")
        )
    return sheet, cut


def _product_with_options():
    """A 3.5×2 product with one cutter profile paired to sheet stocks."""
    sheet, cut = _geometry()
    profile = CutterProfile.objects.create(
        name="Admin Option Profile",
        duplo_code="003",
        sheet_size=sheet,
        cut_size=cut,
        columns=2,
        rows=2,
    )
    stock = PaperStock.objects.filter(sheet_size=sheet, active=True).first()
    category = ProductCategory.objects.create(name="Admin Category")
    product = Product.objects.create(
        name="Admin Business Card",
        final_width=Decimal("252.000"),
        final_height=Decimal("144.000"),
        category=category,
    )
    return product, profile, stock, category


def _product_post(**overrides):
    data = {
        "name": "Admin Created Product",
        "final_width": "3.5",
        "final_height": "2",
        "category": "",
        "canva_template_url": "",
        "is_published": "on",
        "is_active": "on",
        "notes": "created in admin",
        "default_cutter_profile": "",
        "default_paper_stock": "",
    }
    data.update(overrides)
    return data


def test_product_admin_pages_render(client, django_user_model):
    _staff(client, django_user_model)
    product, profile, stock, category = _product_with_options()

    response = client.get(reverse("admin:impose_product_changelist"))
    assert response.status_code == 200
    html = response.content.decode()
    assert "Admin Business Card" in html
    assert "3.5 × 2 in" in html

    response = client.get(reverse("admin:impose_product_add"))
    assert response.status_code == 200
    assert "Final width (in)" in response.content.decode()

    response = client.get(reverse("admin:impose_product_change", args=[product.pk]))
    assert response.status_code == 200
    html = response.content.decode()
    assert "Identity" in html
    assert "Derived options" in html
    assert "Defaults" in html


def test_product_admin_saves_inches_as_points(client, django_user_model):
    _staff(client, django_user_model)
    category = ProductCategory.objects.create(name="Inch Category")
    response = client.post(
        reverse("admin:impose_product_add"),
        _product_post(category=str(category.pk)),
    )
    assert response.status_code == 302
    product = Product.objects.get(name="Admin Created Product")
    assert product.final_width == Decimal("252.000")
    assert product.final_height == Decimal("144.000")
    assert product.category_id == category.pk
    assert product.is_published is True
    assert product.is_active is True

    # Change form shows inches and round-trips them.
    change_url = reverse("admin:impose_product_change", args=[product.pk])
    response = client.get(change_url)
    form = response.context["adminform"].form
    assert form.initial["final_width"] == "3.5"
    assert form.initial["final_height"] == "2"
    response = client.post(
        change_url,
        _product_post(
            name="Admin Created Product",
            final_width="4",
            final_height="6",
            category=str(category.pk),
        ),
    )
    assert response.status_code == 302
    product.refresh_from_db()
    assert product.final_width == Decimal("288.000")
    assert product.final_height == Decimal("432.000")


def test_product_admin_rejects_duplicate_final_size(client, django_user_model):
    _staff(client, django_user_model)
    product, _, _, category = _product_with_options()
    response = client.post(
        reverse("admin:impose_product_add"),
        _product_post(name="Copycat", final_width="3.5", final_height="2"),
    )
    assert response.status_code == 200
    assert not Product.objects.filter(name="Copycat").exists()


def test_product_derived_options_preview_lists_groups_and_stocks(
    client, django_user_model
):
    _staff(client, django_user_model)
    product, profile, stock, _ = _product_with_options()
    response = client.get(reverse("admin:impose_product_change", args=[product.pk]))
    assert response.status_code == 200
    html = response.content.decode()
    assert "ember-option-group" in html
    assert profile.name in html
    assert reverse("admin:cutter_cutterprofile_change", args=[profile.pk]) in html
    assert stock.name in html
    assert reverse("admin:estimates_paperstock_change", args=[stock.pk]) in html
    assert "no crease" in html
    assert "13 × 19 in sheet" in html
    # The changelist options column summarises the derived options.
    response = client.get(reverse("admin:impose_product_changelist"))
    assert "1 profile(s)" in response.content.decode()


def test_product_derived_options_preview_warns_when_zero(client, django_user_model):
    _staff(client, django_user_model)
    lonely = Product.objects.create(
        name="Lonely Product",
        final_width=Decimal("100.000"),
        final_height=Decimal("100.000"),
    )
    response = client.get(reverse("admin:impose_product_change", args=[lonely.pk]))
    assert response.status_code == 200
    html = response.content.decode()
    assert "ember-option-warning" in html
    assert "No derived options" in html

    response = client.get(reverse("admin:impose_product_changelist"))
    html = response.content.decode()
    assert "none" in html


def test_product_duplicate_action_and_view_prefill(client, django_user_model):
    _staff(client, django_user_model)
    product, profile, stock, category = _product_with_options()
    product.default_cutter_profile = profile
    product.default_paper_stock = stock
    product.save(update_fields=["default_cutter_profile", "default_paper_stock"])

    response = client.post(
        reverse("admin:impose_product_changelist"),
        {
            "action": "duplicate_product_selected",
            "_selected_action": [str(product.pk)],
        },
    )
    assert response.status_code == 302
    assert response.url.endswith(
        reverse("admin:impose_product_add") + f"?duplicate={product.pk}"
    )

    response = client.get(
        reverse("admin:impose_product_duplicate", args=[product.pk]), follow=True
    )
    assert response.status_code == 200
    assert response.redirect_chain[-1][0].endswith(f"?duplicate={product.pk}")
    form = response.context["adminform"].form
    assert form.initial["name"] == "Admin Business Card (copy)"
    assert form.initial["final_width"] == "3.5"
    assert form.initial["final_height"] == "2"
    assert form.initial["category"] == category.pk
    assert form.initial["default_cutter_profile"] == profile.pk
    assert form.initial["default_paper_stock"] == stock.pk
    assert "Starting from a copy of" in response.content.decode()


def test_product_publish_actions(client, django_user_model):
    _staff(client, django_user_model)
    product, _, _, _ = _product_with_options()
    changelist = reverse("admin:impose_product_changelist")
    response = client.post(
        changelist,
        {"action": "unpublish_selected", "_selected_action": [str(product.pk)]},
    )
    assert response.status_code == 302
    product.refresh_from_db()
    assert product.is_published is False
    response = client.post(
        changelist,
        {"action": "publish_selected", "_selected_action": [str(product.pk)]},
    )
    assert response.status_code == 302
    product.refresh_from_db()
    assert product.is_published is True


def test_product_category_admin_shows_product_counts(client, django_user_model):
    _staff(client, django_user_model)
    product, _, _, category = _product_with_options()
    response = client.get(reverse("admin:impose_productcategory_changelist"))
    assert response.status_code == 200
    html = response.content.decode()
    assert category.name in html
    row = html[html.index(category.name) : html.index(category.name) + 600]
    assert ">1<" in row

    change = client.get(
        reverse("admin:impose_productcategory_change", args=[category.pk])
    )
    assert change.status_code == 200


def test_product_thumbnail_view_404s_without_thumbnail(client, django_user_model):
    _staff(client, django_user_model)
    product, _, _, _ = _product_with_options()
    response = client.get(reverse("admin:impose_product_thumbnail", args=[product.pk]))
    assert response.status_code == 404
