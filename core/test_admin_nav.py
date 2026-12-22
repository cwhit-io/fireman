"""Sidebar navigation: the 5-group Catalog / Jobs / Tools / Setup / Admin menu.

The grouping is presentation only: model Meta, URLs, and permissions are
untouched, and the permission-filtered app list still decides what appears.
Every registered screen must appear exactly once, empty groups are hidden, and
anything unlisted falls under the clearly named Other group rather than being
silently dropped.
"""

import re

import pytest
from django.apps import apps as django_apps
from django.contrib import admin
from django.contrib.auth.models import Permission
from django.urls import reverse

pytestmark = pytest.mark.django_db

_NAV_START = '<nav aria-label="Admin navigation">'

_GROUPS = ("Catalog", "Jobs", "Tools", "Setup", "Admin")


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


def _crumb_texts(html):
    block = re.search(
        r'<div class="(?:text-sm |max-sm:hidden )?breadcrumbs[^"]*">(.*?)</div>',
        html,
        re.S,
    )
    assert block, "no breadcrumbs on page"
    return [
        re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", item)).strip()
        for item in re.findall(r"<li>(.*?)</li>", block.group(1), re.S)
    ]


def test_sidebar_groups_catalog_jobs_tools_setup_admin(client, django_user_model):
    _staff(client, django_user_model)
    nav = _nav(client.get(reverse("admin:index")).content.decode())
    assert _sections(nav) == list(_GROUPS)
    catalog_at, jobs_at, tools_at, setup_at, admin_at = (
        nav.index(f'sb-section">{title}<') for title in _GROUPS
    )

    # Catalog, in owner order: Products first, then Categories, Paper stocks.
    catalog_labels = ("Products", "Categories", "Paper stocks")
    catalog_positions = [nav.index(f'sb-label">{label}<') for label in catalog_labels]
    assert all(catalog_at < position < jobs_at for position in catalog_positions)
    assert catalog_positions == sorted(catalog_positions)

    # Jobs: Print jobs, Mail merge, Print log.
    jobs_labels = ("Print jobs", "Mail merge", "Print log")
    jobs_positions = [nav.index(f'sb-label">{label}<') for label in jobs_labels]
    assert all(jobs_at < position < tools_at for position in jobs_positions)
    assert jobs_positions == sorted(jobs_positions)

    # Tools: Estimates, Brand (all three app screens), Short links.
    tools_labels = ("Estimates", "Brand", "Short links")
    tools_positions = [nav.index(f'sb-label">{label}<') for label in tools_labels]
    assert all(tools_at < position < setup_at for position in tools_positions)
    assert tools_positions == sorted(tools_positions)
    for subitem in ("Asset Categories", "Brand Assets", "Brand Colors"):
        assert f'class="sb-subitem ">{subitem}<' in nav

    # Setup: Cutter profiles, Address block config.
    setup_labels = ("Cutter profiles", "Address block config")
    setup_positions = [nav.index(f'sb-label">{label}<') for label in setup_labels]
    assert all(setup_at < position < admin_at for position in setup_positions)
    assert setup_positions == sorted(setup_positions)

    # Admin: People, Cost rates, Ask Ember, Log entries (plus unlisted Groups).
    admin_labels = ("People", "Cost rates", "Ask Ember", "Log entries", "Groups")
    admin_positions = [nav.index(f'sb-label">{label}<') for label in admin_labels]
    assert all(position > admin_at for position in admin_positions)
    assert admin_positions == sorted(admin_positions)

    # Old groups, stale labels, and retired screens are gone.
    assert "Technical" not in _sections(nav)
    for stale in ("Daily", "Shop", "Settings", "Records", "Access"):
        assert f'sb-section">{stale}<' not in nav
    for stale_label in (
        "Print",
        "Mail Merge",
        "Short Links",
        "Paper Stocks",
        "Cutter Profiles",
        "Address Block Config",
        "Cost Rates",
    ):
        assert f'sb-label">{stale_label}<' not in nav, stale_label
    for retired in ("Templates", "Sizes", "Printer Profiles"):
        assert f'sb-label">{retired}<' not in nav


def test_sidebar_grouping_applies_on_changelist_pages(client, django_user_model):
    _staff(client, django_user_model)
    nav = _nav(client.get(reverse("admin:impose_product_changelist")).content.decode())
    assert _sections(nav) == list(_GROUPS)
    assert 'sb-label">Categories<' in nav
    assert 'sb-label">Short links<' in nav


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

    nav = _nav(
        client.get(
            reverse("admin:core_askemberconversation_changelist")
        ).content.decode()
    )
    assert _link_class(nav, "/admin/core/askemberconversation/") == " active"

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
    print_link = re.search(
        r'<a href="/admin/jobs/printjob/" class="sb-item[^"]*">(.*?)</a>', nav, re.S
    ).group(1)
    assert "M6 9V3h12v6" in print_link  # printer icon
    links_link = re.search(
        r'<a href="/admin/core/shortlink/" class="sb-item[^"]*">(.*?)</a>', nav, re.S
    ).group(1)
    assert "M13.19 8.688" in links_link  # link icon


def test_every_registered_screen_appears_exactly_once_in_the_sidebar(
    client, django_user_model
):
    _staff(client, django_user_model)
    nav = _nav(client.get(reverse("admin:index")).content.decode())
    for model in admin.site._registry:
        opts = model._meta
        url = reverse(f"admin:{opts.app_label}_{opts.model_name}_changelist")
        assert nav.count(f'href="{url}"') == 1, (opts.label, url)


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
    assert 'sb-label">Print jobs<' in nav
    for hidden in (
        "Mail merge",
        "Print log",
        "Products",
        "Paper stocks",
        "People",
        "Cost rates",
        "Ask Ember",
        "Log entries",
    ):
        assert f'sb-label">{hidden}<' not in nav

    # A different permission mix: Catalog first, then Jobs with one item.
    user.user_permissions.add(
        Permission.objects.get(
            codename="view_product", content_type__app_label="impose"
        ),
        Permission.objects.get(
            codename="view_paperstock", content_type__app_label="estimates"
        ),
    )
    nav = _nav(client.get(reverse("admin:index")).content.decode())
    assert _sections(nav) == ["Catalog", "Jobs"]
    assert nav.index('sb-label">Products<') < nav.index('sb-label">Paper stocks<')
    assert nav.index('sb-label">Paper stocks<') < nav.index('sb-label">Print jobs<')
    for hidden in ("Categories", "Cutter profiles", "Address block config", "People"):
        assert f'sb-label">{hidden}<' not in nav


def test_hidden_logentry_requires_permission_and_shows_for_its_viewers(
    client, django_user_model
):
    user = django_user_model.objects.create_user("log-viewer", password="pw-test-123")
    user.is_staff = True
    user.save()
    user.user_permissions.add(
        Permission.objects.get(
            codename="view_logentry", content_type__app_label="admin"
        )
    )
    client.force_login(user)

    nav = _nav(client.get(reverse("admin:index")).content.decode())
    assert _sections(nav) == ["Admin"]
    assert 'sb-label">Log entries<' in nav
    assert 'sb-label">People<' not in nav
    assert 'sb-label">Groups<' not in nav


def test_unlisted_screen_falls_back_to_other_instead_of_hiding(
    client, django_user_model, monkeypatch
):
    import core.admin_site as admin_site

    groups = tuple(
        (
            title,
            tuple(item for item in items if item != ("tracking", "CostRate")),
        )
        for title, items in admin_site._SIDEBAR_GROUPS
    )
    monkeypatch.setattr(admin_site, "_SIDEBAR_GROUPS", groups)
    _staff(client, django_user_model)

    nav = _nav(client.get(reverse("admin:index")).content.decode())
    assert _sections(nav)[-1] == "Other"
    assert 'sb-label">Cost rates<' in nav
    assert nav.index('sb-section">Other<') < nav.index('sb-label">Cost rates<')


def test_app_indexes_use_the_same_labels_and_sidebar_order(client, django_user_model):
    _staff(client, django_user_model)
    cases = {
        "impose": (
            ["Catalog"],
            ["Products", "Categories"],
        ),
        "estimates": (
            ["Catalog", "Tools"],
            ["Paper stocks", "Estimates"],
        ),
        "jobs": (["Jobs"], ["Print jobs"]),
        "mailmerge": (
            ["Jobs", "Setup"],
            ["Mail merge", "Address block config"],
        ),
        "tracking": (
            ["Jobs", "Admin"],
            ["Print log", "Cost rates"],
        ),
        "brand_assets": (
            ["Tools"],
            ["Asset Categories", "Brand Assets", "Brand Colors"],
        ),
        "cutter": (["Setup"], ["Cutter profiles"]),
        "core": (
            ["Tools", "Admin"],
            ["Short links", "People", "Ask Ember"],
        ),
        "admin": (["Admin"], ["Log entries"]),
        "auth": (["Admin"], ["Groups"]),
    }
    for app_label, (expected_groups, expected_labels) in cases.items():
        response = client.get(
            reverse("admin:app_list", kwargs={"app_label": app_label})
        )
        assert response.status_code == 200, app_label
        body = response.content.decode()
        assert re.findall(r'desk-group-title">([^<]+)<', body) == expected_groups
        assert re.findall(r"<strong>([^<]+)</strong>", body) == expected_labels


def test_breadcrumbs_mirror_groups_and_new_labels(client, django_user_model):
    _staff(client, django_user_model)
    cases = {
        "admin:impose_product_changelist": ("Catalog", "Products"),
        "admin:estimates_paperstock_changelist": ("Catalog", "Paper stocks"),
        "admin:jobs_printjob_changelist": ("Jobs", "Print jobs"),
        "admin:mailmerge_mailmergejob_changelist": ("Jobs", "Mail merge"),
        "admin:tracking_printlog_changelist": ("Jobs", "Print log"),
        "admin:estimates_estimate_changelist": ("Tools", "Estimates"),
        "admin:core_shortlink_changelist": ("Tools", "Short links"),
        "admin:cutter_cutterprofile_changelist": ("Setup", "Cutter profiles"),
        "admin:core_user_changelist": ("Admin", "People"),
        "admin:tracking_costrate_changelist": ("Admin", "Cost rates"),
        "admin:core_askemberconversation_changelist": ("Admin", "Ask Ember"),
        "admin:admin_logentry_changelist": ("Admin", "Log entries"),
    }
    for url_name, (group, label) in cases.items():
        html = client.get(reverse(url_name)).content.decode()
        assert _crumb_texts(html) == ["Dashboard", group, label], url_name
        assert "Templates" not in html, url_name

    # Singleton Address block config opens on its change form.
    from apps.mailmerge.models import AddressBlockConfig

    config = AddressBlockConfig.get_solo()
    html = client.get(
        reverse("admin:mailmerge_addressblockconfig_change", args=[config.pk])
    ).content.decode()
    assert _crumb_texts(html)[:3] == ["Dashboard", "Setup", "Address block config"]

    # App index breadcrumbs use the relabelled app names too.
    for app_label, name in (
        ("impose", "Products"),
        ("jobs", "Print jobs"),
        ("brand_assets", "Brand"),
        ("core", "People"),
        ("admin", "Admin"),
    ):
        html = client.get(
            reverse("admin:app_list", kwargs={"app_label": app_label})
        ).content.decode()
        assert _crumb_texts(html) == ["Dashboard", name], app_label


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
    text = re.sub(r"\s+", " ", html)
    for fragment in (
        "<strong>Catalog</strong> holds products",
        "<strong>Jobs</strong> holds print jobs, mail merge, and the print log",
        "<strong>Tools</strong> holds estimates, brand assets, and short links",
        "<strong>Setup</strong> holds cutter profiles and address block config",
        "<strong>Admin</strong> holds people, cost rates, Ask Ember, and log entries",
    ):
        assert fragment in text, fragment
    assert "Technical</strong>" not in text
    assert "Settings</strong>" not in text
    assert "Daily</strong>" not in text
    assert "Uploaded Duplo geometry (technical)" not in html
