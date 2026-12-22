"""Sidebar navigation: the Tools / Jobs / Settings groups (owner request).

Products keeps the top spot, the three named groups hold the screens the
owner listed, and everything not listed stays under Technical in its usual
order. Grouping is presentation only: model Meta, URLs, and permissions are
untouched, and the permission-filtered app list still decides what appears.
"""

import re

import pytest
from django.apps import apps as django_apps
from django.contrib.auth.models import Permission
from django.urls import reverse

pytestmark = pytest.mark.django_db

_NAV_START = '<nav aria-label="Admin navigation">'


def _staff(client, django_user_model, username="nav-admin"):
    staff = django_user_model.objects.create_superuser(
        username, f"{username}@example.com", "pw-test-123"
    )
    client.force_login(staff)
    return staff


def _nav(html):
    """The sidebar nav block only, so page copy cannot satisfy assertions."""
    start = html.index(_NAV_START)
    return html[start : html.index("</nav>", start)]


def _sections(nav):
    """Section headers in render order."""
    return re.findall(r'sb-section">([^<]+)<', nav)


def _link_class(nav, url):
    """The class attribute suffix of a direct sidebar link ('' or ' active')."""
    match = re.search(r'<a href="' + re.escape(url) + r'" class="sb-item([^"]*)"', nav)
    return match.group(1) if match else None


def test_sidebar_groups_tools_jobs_settings(client, django_user_model):
    _staff(client, django_user_model)
    nav = _nav(client.get(reverse("admin:index")).content.decode())
    assert _sections(nav) == ["Tools", "Jobs", "Settings", "Technical"]
    tools_at, jobs_at, settings_at, technical_at = (
        nav.index(f'sb-section">{title}<')
        for title in ("Tools", "Jobs", "Settings", "Technical")
    )

    # Products stays on top, above every group.
    assert nav.index('sb-label">Products<') < tools_at

    # Tools: Brand (with its three screens), Estimates, Short Links.
    assert tools_at < nav.index('sb-label">Brand<') < jobs_at
    assert tools_at < nav.index('sb-label">Estimates<') < jobs_at
    assert tools_at < nav.index('sb-label">Short Links<') < jobs_at
    assert nav.index('sb-label">Brand<') < nav.index('sb-label">Estimates<')
    assert nav.index('sb-label">Estimates<') < nav.index('sb-label">Short Links<')
    for subitem in ("Asset Categories", "Brand Assets", "Brand Colors"):
        assert f'class="sb-subitem ">{subitem}<' in nav

    # Jobs: Print, Mail Merge.
    assert jobs_at < nav.index('sb-label">Print<') < settings_at
    assert jobs_at < nav.index('sb-label">Mail Merge<') < settings_at
    assert nav.index('sb-label">Print<') < nav.index('sb-label">Mail Merge<')

    # Settings: Address Block Config, Categories, Paper Stocks, Cutter Profiles.
    settings_labels = (
        "Address Block Config",
        "Categories",
        "Paper Stocks",
        "Cutter Profiles",
    )
    positions = [nav.index(f'sb-label">{label}<') for label in settings_labels]
    assert all(settings_at < position < technical_at for position in positions)
    assert positions == sorted(positions)

    # Everything not listed stays under Technical, in its usual order.
    assert technical_at < nav.index('sb-label">Tracking<')
    assert technical_at < nav.index('sb-label">People<')
    assert technical_at < nav.index('sb-label">Groups<')
    assert nav.index('sb-label">Tracking<') < nav.index('sb-label">People<')
    assert nav.index('sb-label">People<') < nav.index('sb-label">Groups<')

    # The old Daily grouping and stale dividers are gone.
    assert "Daily" not in _sections(nav)
    for stale in ("Shop", "Setup", "Records", "Access"):
        assert f'sb-section">{stale}<' not in nav
    # Retired screens never come back.
    for retired in ("Templates", "Sizes", "Printer Profiles"):
        assert f'sb-label">{retired}<' not in nav


def test_sidebar_grouping_applies_on_changelist_pages(client, django_user_model):
    _staff(client, django_user_model)
    nav = _nav(client.get(reverse("admin:impose_product_changelist")).content.decode())
    assert _sections(nav) == ["Tools", "Jobs", "Settings", "Technical"]
    assert 'sb-label">Categories<' in nav
    assert 'sb-label">Short Links<' in nav


def test_sidebar_active_states_and_open_groups(client, django_user_model):
    _staff(client, django_user_model)

    nav = _nav(client.get(reverse("admin:jobs_printjob_changelist")).content.decode())
    assert _link_class(nav, "/admin/jobs/printjob/") == " active"
    assert _link_class(nav, "/admin/mailmerge/mailmergejob/") == " "
    assert _link_class(nav, "/admin/impose/product/") == " "

    nav = _nav(
        client.get(reverse("admin:estimates_paperstock_changelist")).content.decode()
    )
    assert _link_class(nav, "/admin/estimates/paperstock/") == " active"
    assert _link_class(nav, "/admin/jobs/printjob/") == " "

    # The Brand collapsible opens on its own pages, and only there.
    nav = _nav(
        client.get(reverse("admin:brand_assets_brandasset_changelist")).content.decode()
    )
    assert nav.count("<details open>") == 1
    assert 'class="sb-subitem active">Brand Assets<' in nav

    nav = _nav(client.get(reverse("admin:index")).content.decode())
    assert "<details open>" not in nav


def test_sidebar_icons_render_on_direct_links(client, django_user_model):
    _staff(client, django_user_model)
    nav = _nav(client.get(reverse("admin:index")).content.decode())
    links = re.findall(r'<a href="[^"]*" class="sb-item[^"]*">(.*?)</a>', nav, re.S)
    assert links
    for body in links:
        assert "<svg" in body, body
    # The regrouped links carry their new icons.
    print_link = re.search(
        r'<a href="/admin/jobs/printjob/" class="sb-item[^"]*">(.*?)</a>', nav, re.S
    ).group(1)
    assert "M6 9V3h12v6" in print_link  # printer icon
    links_link = re.search(
        r'<a href="/admin/core/shortlink/" class="sb-item[^"]*">(.*?)</a>', nav, re.S
    ).group(1)
    assert "M13.19 8.688" in links_link  # link icon


def test_sidebar_respects_permissions_and_skips_empty_groups(client, django_user_model):
    user = django_user_model.objects.create_user("nav-staff", password="pw-test-123")
    user.is_staff = True
    user.save()
    user.user_permissions.add(
        Permission.objects.get(codename="view_printjob", content_type__app_label="jobs")
    )
    client.force_login(user)

    nav = _nav(client.get(reverse("admin:index")).content.decode())
    assert _sections(nav) == ["Jobs"]
    assert 'sb-label">Print<' in nav
    assert 'sb-label">Mail Merge<' not in nav
    assert 'sb-label">Products<' not in nav
    assert 'sb-label">Paper Stocks<' not in nav

    # A different permission mix: Products on top, Settings with one item.
    user.user_permissions.add(
        Permission.objects.get(
            codename="view_product", content_type__app_label="impose"
        ),
        Permission.objects.get(
            codename="view_paperstock", content_type__app_label="estimates"
        ),
    )
    nav = _nav(client.get(reverse("admin:index")).content.decode())
    assert _sections(nav) == ["Jobs", "Settings"]
    assert nav.index('sb-label">Products<') < nav.index('sb-section">Settings<')
    assert 'sb-label">Paper Stocks<' in nav
    for hidden in ("Categories", "Cutter Profiles", "Address Block Config"):
        assert f'sb-label">{hidden}<' not in nav


def test_app_indexes_use_the_same_labels(client, django_user_model):
    _staff(client, django_user_model)
    cases = {
        "jobs": ("<strong>Print</strong>",),
        "core": ("<strong>Users</strong>", "<strong>Short Links</strong>"),
        "mailmerge": (
            "<strong>Mail Merge</strong>",
            "<strong>Address Block Config</strong>",
        ),
        "estimates": ("<strong>Estimates</strong>", "<strong>Paper Stocks</strong>"),
        "impose": ("<strong>Products</strong>", "<strong>Categories</strong>"),
    }
    for app_label, markers in cases.items():
        response = client.get(
            reverse("admin:app_list", kwargs={"app_label": app_label})
        )
        assert response.status_code == 200, app_label
        body = response.content.decode()
        for marker in markers:
            assert marker in body, (app_label, marker)


def test_every_sidebar_app_label_resolves_to_an_app_index(client, django_user_model):
    """Sidebar entries carry real app labels; no synthetic group pages."""
    _staff(client, django_user_model)
    index = client.get(reverse("admin:index"))
    app_labels = {app["app_label"] for app in index.context["app_list"]}
    assert app_labels <= set(django_apps.app_configs), app_labels
    for app_label in sorted(app_labels):
        response = client.get(
            reverse("admin:app_list", kwargs={"app_label": app_label})
        )
        assert response.status_code == 200, app_label


def test_desk_copy_describes_the_new_groups(client, django_user_model):
    _staff(client, django_user_model)
    html = client.get(reverse("admin:index")).content.decode()
    # Single-line fragments: the copy wraps across template lines.
    assert "<strong>Jobs</strong> holds print jobs and" in html
    assert "holds brand assets, estimates, and" in html
    assert "<strong>Settings</strong> holds address block config," in html
    assert "Daily</strong>" not in html
    assert "Uploaded Duplo geometry (technical)" not in html
