import importlib
import json
import re
from decimal import Decimal

import pytest
from django.apps import apps as django_apps
from django.contrib import admin
from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.contrib.staticfiles import finders
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.cutter.duplo import parse_duplo_file
from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import Product, ProductCategory
from apps.jobs.models import PrintJob
from apps.mailmerge.models import AddressBlockConfig
from apps.tracking.models import PrintLog

pytestmark = pytest.mark.django_db


def _staff(client: Client):
    user = get_user_model().objects.create_superuser(
        "smoke-admin", "smoke-admin@example.com", "pw-test-123"
    )
    client.force_login(user)
    return user


def _sample():
    from types import SimpleNamespace

    # Dimension values in points (the Size table is retired).
    sheet = SimpleNamespace(width=Decimal("936.000"), height=Decimal("1368.000"))
    cut = SimpleNamespace(width=Decimal("432.000"), height=Decimal("648.000"))
    category = ProductCategory.objects.create(name="Smoke Category")
    stock = PaperStock.objects.create(
        key="smoke-stock",
        name="Smoke 13×19 Stock",
        kind=PaperStock.Kind.SHEET,
        fiery_pcmid="smoke-pcmid",
        sheet_width=sheet.width,
        sheet_height=sheet.height,
        price_per_m=Decimal("42.00"),
    )
    cutter = CutterProfile.objects.create(
        name="Smoke Cutter",
        duplo_code="003",
        sheet_width=sheet.width,
        sheet_height=sheet.height,
        cut_width=cut.width,
        cut_height=cut.height,
        bleed=Decimal("0"),
        margin_top=Decimal("27.000"),
        margin_right=Decimal("27.000"),
        margin_bottom=Decimal("27.000"),
        margin_left=Decimal("27.000"),
        gutter_horizontal=Decimal("18.000"),
        gutter_vertical=Decimal("18.000"),
        columns=2,
        rows=2,
        barcode_x=Decimal("14.184"),
        barcode_y=Decimal("14.184"),
        barcode_width=Decimal("57.600"),
        barcode_height=Decimal("18.000"),
        print_barcode=True,
    )
    product, _ = Product.objects.get_or_create(
        final_width=cut.width,
        final_height=cut.height,
        defaults={
            "name": "Smoke Product",
            "category": category,
            "default_cutter_profile": cutter,
            "default_paper_stock": stock,
        },
    )
    return {
        "sheet": sheet,
        "cut": cut,
        "category": category,
        "stock": stock,
        "cutter": cutter,
        "product": product,
    }


def _check_ok(client, url, failures):
    try:
        response = client.get(url, follow=True)
    except Exception as exc:  # noqa: BLE001 - report every failing admin route
        failures.append(f"{url} {type(exc).__name__}: {exc}")
        return None
    if response.status_code != 200:
        failures.append(f"{url} {response.status_code}")
        return response
    body = response.content.decode()
    for marker in ("TemplateSyntaxError", "NoReverseMatch", "Traceback"):
        if marker in body:
            failures.append(f"{url} contains {marker}")
    return response


def test_every_admin_page_and_app_index_renders(client: Client):
    """Every registered admin list, add form, change form, and app index loads."""
    _staff(client)
    sample = _sample()
    AddressBlockConfig.get_solo()
    PrintLog.objects.create(
        username="smoke-user",
        job_name="Smoke log",
        printed_at=timezone.now(),
        color_pages=2,
        bw_pages=1,
    )
    job = PrintJob.objects.create(
        name="Smoke Job",
        status=PrintJob.Status.ERROR,
        product=sample["product"],
        cutter_profile=sample["cutter"],
        paper_stock=sample["stock"],
    )

    failures = []
    index = client.get(reverse("admin:index"))
    assert index.status_code == 200
    index_html = index.content.decode()
    nav = index_html[
        index_html.index('<nav aria-label="Admin navigation">') : index_html.index(
            "</nav>", index_html.index('<nav aria-label="Admin navigation">')
        )
    ]
    assert re.findall(r'sb-section">([^<]+)<', nav) == [
        "Catalog",
        "Jobs",
        "Tools",
        "Setup",
        "Admin",
    ]
    for label in (
        "Products",
        "Categories",
        "Paper stocks",
        "Print jobs",
        "Mail merge",
        "Print log",
        "Estimates",
        "Brand",
        "Short links",
        "Cutter profiles",
        "Address block config",
        "People",
        "Cost rates",
        "Ask Ember",
        "Log entries",
    ):
        assert f'sb-label">{label}<' in nav, label
    request = index.wsgi_request
    seen = set()

    def check(url):
        if url in seen:
            return
        seen.add(url)
        return _check_ok(client, url, failures)

    for model, model_admin in admin.site._registry.items():
        opts = model._meta
        prefix = f"admin:{opts.app_label}_{opts.model_name}"
        check(reverse(f"{prefix}_changelist"))
        if model_admin.has_add_permission(request):
            check(reverse(f"{prefix}_add"))
        obj = model.objects.first()
        if obj is not None:
            check(reverse(f"{prefix}_change", args=[obj.pk]))

    visible_apps = {app["app_label"] for app in index.context["app_list"]}
    # Every sidebar entry carries a real app label with a working app index.
    assert visible_apps <= set(django_apps.app_configs), visible_apps
    assert visible_apps == {
        "admin",
        "auth",
        "brand_assets",
        "core",
        "cutter",
        "estimates",
        "impose",
        "jobs",
        "mailmerge",
        "tracking",
    }
    for app_label in sorted(visible_apps):
        check(reverse("admin:app_list", kwargs={"app_label": app_label}))

    # The hidden LogEntry app is still reachable from the log breadcrumb.
    admin_app = client.get(reverse("admin:app_list", kwargs={"app_label": "admin"}))
    assert admin_app.status_code == 200
    assert "Admin" in admin_app.content.decode()
    assert "Log entries" in admin_app.content.decode()
    logentry_page = client.get(reverse("admin:admin_logentry_changelist"))
    logentry_html = logentry_page.content.decode()
    assert reverse("admin:app_list", kwargs={"app_label": "admin"}) in logentry_html
    assert 'sb-label">Log entries<' in logentry_html

    check(reverse("admin:password_change"))
    assert not failures, "\n".join(failures)

    # The job change page includes the grouped fieldsets and preview widgets.
    job_page = client.get(reverse("admin:jobs_printjob_change", args=[job.pk]))
    assert job_page.status_code == 200
    job_html = job_page.content.decode()
    assert "Product option &amp; print options" in job_html
    assert "When Ember handed the job to CUPS/the printer." in job_html


def test_custom_admin_view_and_action_flows(client: Client, monkeypatch):
    _staff(client)
    sample = _sample()
    cutter = sample["cutter"]
    stock = sample["stock"]

    # Cutter Duplo preview, export, and import (upload-only workflow).
    preview_url = reverse("admin:cutter_cutterprofile_layout_preview")
    response = client.get(
        preview_url,
        {
            "sheet_width": "13",
            "sheet_height": "19",
            "cut_width": "6",
            "cut_height": "9",
        },
    )
    assert response.status_code == 200
    assert "svg" in response.json()
    assert "duplo" in response.json()

    export_url = reverse("admin:cutter_cutterprofile_export_jm646", args=[cutter.pk])
    response = client.get(export_url)
    assert response.status_code == 200
    assert len(response.content) == 696
    assert parse_duplo_file(response.content).task_number == 3

    # The add view redirects to the upload flow.
    response = client.get(reverse("admin:cutter_cutterprofile_add"))
    assert response.status_code == 302
    assert response.url == reverse("admin:cutter_cutterprofile_import_jm646")

    import_url = reverse("admin:cutter_cutterprofile_import_jm646")
    response = client.get(import_url)
    assert response.status_code == 200
    assert "read-only parsing" in response.content.decode()
    upload = SimpleUploadedFile("blank.Jm646", b"not a duplo file")
    response = client.post(import_url, {"jm646_file": upload})
    assert response.status_code == 400

    # Paper stock duplicate action/view (print preset travels with it).
    response = client.get(
        reverse("admin:estimates_paperstock_duplicate", args=[stock.pk])
    )
    assert response.status_code == 302
    response = client.get(
        reverse("admin:estimates_paperstock_add") + f"?duplicate={stock.pk}"
    )
    assert response.status_code == 200
    response = client.post(
        reverse("admin:estimates_paperstock_changelist"),
        {
            "action": "duplicate_paper_stock_selected",
            "_selected_action": [str(stock.pk)],
        },
    )
    assert response.status_code == 302
    assert "?duplicate=" in response.url

    # Import/export JSON endpoints and static-side import panel.
    response = client.get(
        reverse("admin:impose_productcategory_changelist") + "?export_all_json=1"
    )
    assert response.status_code == 200
    assert json.loads(response.content)["product_categories"]
    response = client.get(reverse("admin:impose_productcategory_changelist"))
    html = response.content.decode()
    assert "js/admin_common.js" in html
    assert "data-import-form" in html
    assert "ember-import-panel" in html

    # Print log sync button and usage table.
    PrintLog.objects.create(
        username="smoke-user",
        job_name="Smoke log",
        printed_at=timezone.now(),
        color_pages=3,
        bw_pages=1,
    )
    response = client.get(reverse("admin:tracking_printlog_changelist"))
    assert response.status_code == 200
    html = response.content.decode()
    assert "Sync from Fiery" in html
    assert "Usage by user" in html
    assert "background:#fff" not in html


def test_jobs_reroute_action_name_and_apply(client: Client, monkeypatch):
    _staff(client)
    sample = _sample()
    job = PrintJob.objects.create(
        name="Reroute me",
        status=PrintJob.Status.ERROR,
        job_spec={"old": "spec"},
        product=sample["product"],
        cutter_profile=sample["cutter"],
        paper_stock=sample["stock"],
        uses_product_option=True,
    )
    calls = []
    monkeypatch.setattr(
        "apps.jobs.tasks.process_job_task.delay",
        lambda job_id: calls.append(job_id),
    )
    changelist = reverse("admin:jobs_printjob_changelist")
    response = client.post(
        changelist,
        {
            "action": "reprocess_and_reroute",
            "_selected_action": [str(job.pk)],
        },
    )
    assert response.status_code == 200
    html = response.content.decode()
    assert "Reprocess and reroute selected jobs" in html
    assert 'name="action" value="reprocess_and_reroute"' in html

    response = client.post(
        changelist,
        {
            "action": "reprocess_and_reroute",
            "_selected_action": [str(job.pk)],
            "apply": "1",
            "paper_stock": str(sample["stock"].pk),
        },
    )
    assert response.status_code == 302
    job.refresh_from_db()
    assert job.paper_stock_id == sample["stock"].pk
    assert job.status == PrintJob.Status.PENDING
    assert job.job_spec["print"]["source"] == "paper_stock"
    assert calls == [str(job.pk)]


def test_retired_admin_routes_redirect_without_dead_ends(client: Client):
    _staff(client)
    # Legacy config/urls.py redirects chain through the retired Option A
    # screens and land on live pages.
    cases = [
        ("/admin/impose/printsize/", reverse("admin:impose_product_changelist")),
        (
            "/admin/impose/printsize/add/?q=x",
            reverse("admin:impose_product_add") + "?q=x",
        ),
        (
            "/admin/impose/printsize/12/change/",
            reverse("admin:impose_product_changelist"),
        ),
        (
            "/admin/cutter/cutterprogram/",
            reverse("admin:cutter_cutterprofile_changelist"),
        ),
        (
            "/admin/cutter/cutterprogram/add/",
            reverse("admin:cutter_cutterprofile_import_jm646"),
        ),
        (
            "/admin/cutter/cutterprogram/12/delete/",
            reverse("admin:cutter_cutterprofile_changelist"),
        ),
        (
            "/admin/routing/routingpreset/",
            reverse("admin:estimates_paperstock_changelist"),
        ),
        (
            "/admin/routing/routingpreset/add/",
            reverse("admin:estimates_paperstock_add"),
        ),
        (
            "/admin/routing/routingpreset/12/change/",
            reverse("admin:estimates_paperstock_changelist"),
        ),
    ]
    for legacy_url, expected in cases:
        response = client.get(legacy_url, follow=True)
        assert response.status_code == 200, legacy_url
        chain = [url for url, _ in response.redirect_chain]
        assert chain, legacy_url
        assert chain[-1] == expected, (legacy_url, chain)


def test_stale_retired_admin_metadata_is_removed_and_hidden(client: Client):
    user = _staff(client)
    content_type = ContentType.objects.create(
        app_label="routing", model="routingpreset"
    )
    Permission.objects.create(
        name="Can view Routing Preset",
        codename="view_routingpreset",
        content_type=content_type,
    )
    LogEntry.objects.create(
        user=user,
        content_type=content_type,
        object_id="1",
        object_repr="Old preset",
        action_flag=2,
        change_message="Changed",
    )

    # The dashboard never renders a dead link or retired model row.
    response = client.get(reverse("admin:index"))
    html = response.content.decode()
    assert 'href="None"' not in html
    assert "routingpreset" not in html

    migration = importlib.import_module(
        "core.migrations.0005_remove_retired_admin_contenttypes"
    )
    migration.remove_retired_admin_metadata(django_apps, None)
    assert not ContentType.objects.filter(
        app_label="routing", model="routingpreset"
    ).exists()
    assert not Permission.objects.filter(codename="view_routingpreset").exists()
    assert not LogEntry.objects.filter(content_type=content_type).exists()


def test_recent_changes_links_resolve_or_fall_back_to_the_changelist(client: Client):
    staff = _staff(client)
    target = get_user_model().objects.create_user(
        username="changed-user", password="pw-test-123"
    )
    user_type = ContentType.objects.get_for_model(get_user_model())
    LogEntry.objects.create(
        user=staff,
        content_type=user_type,
        object_id=str(target.pk),
        object_repr=target.username,
        action_flag=2,
        change_message="Changed",
    )
    html = client.get(reverse("admin:index")).content.decode()
    change_url = reverse("admin:core_user_change", args=[target.pk])
    assert change_url in html
    assert client.get(change_url).status_code == 200

    target.delete()
    html = client.get(reverse("admin:index")).content.decode()
    assert change_url not in html
    fallback = reverse("admin:core_user_changelist")
    assert f'href="{fallback}"' in html
    assert client.get(fallback).status_code == 200


def test_admin_static_assets_exist_and_are_referenced(client: Client):
    _staff(client)
    for path in (
        "css/admin.css",
        "css/themes.css",
        "js/admin_common.js",
        "js/mailmerge/preview.js",
        "js/impose/template.js",
        "js/theme.js",
        "routing/admin_fiery_options.css",
    ):
        assert finders.find(path), path

    index = client.get(reverse("admin:index"))
    html = index.content.decode()
    assert "/static/css/admin.css" in html
    assert "/static/css/themes.css" in html

    sample = _sample()
    cutter_page = client.get(
        reverse("admin:cutter_cutterprofile_change", args=[sample["cutter"].pk])
    )
    cutter_html = cutter_page.content.decode()
    # Read-only change form: server-rendered preview, no live-editing script.
    assert "js/cutter/admin_profile.js" not in cutter_html
    assert "Duplo DC-646 layout" in cutter_html
    assert "cutter-layout-preview" in cutter_html
