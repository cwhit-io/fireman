"""Option A admin structure: Daily/Technical grouping and retired screens."""

import pytest
from django.apps import apps as django_apps
from django.contrib import admin
from django.urls import reverse

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import Product, ProductCategory

pytestmark = pytest.mark.django_db


def _staff(client, django_user_model, username="optiona-admin"):
    staff = django_user_model.objects.create_superuser(
        username, f"{username}@example.com", "pw-test-123"
    )
    client.force_login(staff)
    return staff


def test_retired_models_are_unregistered():
    # ImpositionTemplate, Size, and PrinterProfile no longer exist as models
    # (dropped in lane G); the routing app registers nothing.
    routing_models = [m for m in admin.site._registry if m._meta.app_label == "routing"]
    assert routing_models == []
    for model in (Product, ProductCategory, PaperStock, CutterProfile):
        assert model in admin.site._registry


def test_retired_admin_urls_redirect_to_option_a_screens(client, django_user_model):
    _staff(client, django_user_model)
    product_list = reverse("admin:impose_product_changelist")
    product_add = reverse("admin:impose_product_add")
    stock_list = reverse("admin:estimates_paperstock_changelist")
    stock_add = reverse("admin:estimates_paperstock_add")
    cases = [
        ("/admin/impose/impositiontemplate/", product_list),
        ("/admin/impose/impositiontemplate/add/", product_add),
        ("/admin/impose/impositiontemplate/12/change/", product_list),
        ("/admin/impose/impositiontemplate/12/delete/", product_list),
        ("/admin/impose/impositiontemplate/12/history/", product_list),
        ("/admin/impose/size/", product_list),
        ("/admin/impose/size/add/", product_add),
        ("/admin/impose/size/12/change/", product_list),
        ("/admin/routing/printerprofile/", stock_list),
        ("/admin/routing/printerprofile/add/", stock_add),
        ("/admin/routing/printerprofile/12/change/", stock_list),
        ("/admin/routing/", stock_list),
    ]
    for url, expected in cases:
        response = client.get(url)
        assert response.status_code == 302, url
        assert response.url == expected, url
        # The landing screen itself renders (no dead ends, no 500s).
        assert client.get(response.url).status_code == 200, url


def test_retired_admin_urls_keep_their_query_string(client, django_user_model):
    _staff(client, django_user_model)
    response = client.get("/admin/impose/size/?q=postcard")
    assert response.status_code == 302
    assert response.url == reverse("admin:impose_product_changelist") + "?q=postcard"


def test_retired_url_names_still_reverse(client, django_user_model):
    """Old {% url %} references outside the admin must keep resolving."""
    _staff(client, django_user_model)
    assert reverse("admin:impose_impositiontemplate_changelist") == (
        "/admin/impose/impositiontemplate/"
    )
    assert reverse("admin:impose_impositiontemplate_add") == (
        "/admin/impose/impositiontemplate/add/"
    )
    assert reverse("admin:impose_impositiontemplate_change", args=[7]) == (
        "/admin/impose/impositiontemplate/7/change/"
    )
    assert reverse("admin:impose_size_changelist") == "/admin/impose/size/"
    assert reverse("admin:impose_size_add") == "/admin/impose/size/add/"
    assert reverse("admin:routing_printerprofile_changelist") == (
        "/admin/routing/printerprofile/"
    )
    assert reverse("admin:routing_printerprofile_add") == (
        "/admin/routing/printerprofile/add/"
    )
    assert reverse("admin:routing_printerprofile_change", args=[3]) == (
        "/admin/routing/printerprofile/3/change/"
    )
    # And each named URL redirects cleanly when opened.
    for url in (
        reverse("admin:impose_impositiontemplate_add"),
        reverse("admin:impose_size_changelist"),
        reverse("admin:routing_printerprofile_change", args=[3]),
    ):
        response = client.get(url)
        assert response.status_code == 302, url
        assert client.get(response.url).status_code == 200, url


def test_legacy_config_redirects_still_land_on_live_screens(client, django_user_model):
    """config/urls.py legacy redirects chain through the retired screens."""
    _staff(client, django_user_model)
    for legacy in (
        "/admin/impose/printsize/",
        "/admin/cutter/cutterprogram/",
        "/admin/routing/routingpreset/",
    ):
        response = client.get(legacy, follow=True)
        assert response.status_code == 200, legacy
        assert response.redirect_chain, legacy


def test_sidebar_groups_daily_vs_technical(client, django_user_model):
    _staff(client, django_user_model)
    html = client.get(reverse("admin:index")).content.decode()
    daily_at = html.index('sb-section">Daily<')
    technical_at = html.index('sb-section">Technical<')
    assert daily_at < technical_at
    # Daily models appear under the Daily section, before Technical.
    for label in (
        'sb-label">Products<',
        'sb-label">Paper Stocks<',
        'sb-label">Categories<',
    ):
        assert label in html
        assert daily_at < html.index(label) < technical_at, label
    # Technical holds cutter profiles and the rest.
    assert html.index('sb-label">Cutter Profiles<') > technical_at
    # Retired screens are gone from the sidebar.
    assert 'sb-label">Templates<' not in html
    assert 'sb-label">Sizes<' not in html
    assert 'sb-label">Printer Profiles<' not in html
    # Stale per-app section dividers are replaced by the two groups.
    assert 'sb-section">Shop<' not in html
    assert 'sb-section">Setup<' not in html
    assert 'sb-section">Records<' not in html


def test_sidebar_grouping_applies_on_changelist_pages(client, django_user_model):
    _staff(client, django_user_model)
    html = client.get(reverse("admin:impose_product_changelist")).content.decode()
    assert 'sb-section">Daily<' in html
    assert 'sb-section">Technical<' in html
    assert 'sb-label">Categories<' in html


def test_index_shortcuts_point_at_option_a_screens(client, django_user_model):
    _staff(client, django_user_model)
    html = client.get(reverse("admin:index")).content.decode()
    assert reverse("admin:impose_product_changelist") in html
    assert reverse("admin:estimates_paperstock_changelist") in html
    assert reverse("admin:impose_productcategory_changelist") in html
    assert reverse("admin:cutter_cutterprofile_changelist") in html
    assert "Final cut sizes and their derived options" in html
    # Stale shortcut copy is gone.
    assert "Pairings: cutter geometry + printer settings" not in html
    assert "Templates pair a cutter profile" not in html


def test_impose_app_index_shows_products_and_categories(client, django_user_model):
    _staff(client, django_user_model)
    response = client.get(reverse("admin:app_list", kwargs={"app_label": "impose"}))
    assert response.status_code == 200
    html = response.content.decode()
    assert "Products" in html
    assert "Categories" in html
    assert reverse("admin:impose_product_changelist") in html
    assert reverse("admin:impose_productcategory_changelist") in html


def test_app_index_listing_skips_synthetic_group_labels(client, django_user_model):
    """Every real app label in the sidebar still resolves to an app index."""
    _staff(client, django_user_model)
    index = client.get(reverse("admin:index"))
    app_labels = {app["app_label"] for app in index.context["app_list"]}
    real_labels = app_labels & set(django_apps.app_configs)
    assert "daily" in app_labels - real_labels  # the synthetic Daily group
    for app_label in sorted(real_labels):
        response = client.get(
            reverse("admin:app_list", kwargs={"app_label": app_label})
        )
        assert response.status_code == 200, app_label


def test_categories_relabel_does_not_touch_model_meta():
    # The "Categories" label is admin-site presentation only: model Meta is
    # untouched so makemigrations stays clean.
    assert ProductCategory._meta.verbose_name == "Product Category"
    assert ProductCategory._meta.verbose_name_plural == "Product Categories"


def test_recent_history_skips_retired_models(client, django_user_model):
    from django.contrib.admin.models import LogEntry
    from django.contrib.contenttypes.models import ContentType

    staff = _staff(client, django_user_model)
    # A stale content type for the dropped PrinterProfile model.
    retired_type, _ = ContentType.objects.get_or_create(
        app_label="routing", model="printerprofile"
    )
    LogEntry.objects.create(
        user=staff,
        content_type=retired_type,
        object_id="1",
        object_repr="Old printer profile",
        action_flag=2,
        change_message="Changed",
    )
    html = client.get(reverse("admin:index")).content.decode()
    assert "Old printer profile" not in html
    assert 'href="None"' not in html
