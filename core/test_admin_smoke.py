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
from apps.impose.models import ImpositionTemplate, ProductCategory, Size
from apps.jobs.models import PrintJob
from apps.mailmerge.models import AddressBlockConfig
from apps.routing.models import PrinterProfile
from apps.tracking.models import PrintLog

pytestmark = pytest.mark.django_db


def _staff(client: Client):
    user = get_user_model().objects.create_superuser(
        "smoke-admin", "smoke-admin@example.com", "pw-test-123"
    )
    client.force_login(user)
    return user


def _sample():
    sheet, _ = Size.objects.get_or_create(
        width=Decimal("936.000"),
        height=Decimal("1368.000"),
        defaults={
            "name": "Admin 13 × 19 in",
            "size_type": Size.SizeType.SHEET,
            "is_published": True,
        },
    )
    cut, _ = Size.objects.get_or_create(
        width=Decimal("432.000"),
        height=Decimal("648.000"),
        defaults={
            "name": "Admin 6 × 9 in",
            "size_type": Size.SizeType.CUT,
            "is_published": True,
        },
    )
    category = ProductCategory.objects.create(name="Smoke Category")
    stock = PaperStock.objects.create(
        key="smoke-stock",
        name="Smoke 13×19 Stock",
        kind=PaperStock.Kind.SHEET,
        sheet_size=sheet,
        price_per_m=Decimal("42.00"),
    )
    cutter = CutterProfile.objects.create(
        name="Smoke Cutter",
        duplo_code="003",
        sheet_size=sheet,
        cut_size=cut,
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
    printer = PrinterProfile.objects.create(
        name="Smoke Printer", paper_stock=stock, copies=2
    )
    template = ImpositionTemplate.objects.create(
        name="Smoke Template",
        product_category=category,
        cutter_profile=cutter,
        printer_profile=printer,
        paper_stock=stock,
        is_published=True,
    )
    return {
        "sheet": sheet,
        "cut": cut,
        "category": category,
        "stock": stock,
        "cutter": cutter,
        "printer": printer,
        "template": template,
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
        imposition_template=sample["template"],
        printer_profile=sample["printer"],
        paper_stock=sample["stock"],
    )

    failures = []
    index = client.get(reverse("admin:index"))
    assert index.status_code == 200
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
    for app_label in sorted(visible_apps):
        check(reverse("admin:app_list", kwargs={"app_label": app_label}))

    # The hidden LogEntry app is still reachable from the log breadcrumb.
    admin_app = client.get(reverse("admin:app_list", kwargs={"app_label": "admin"}))
    assert admin_app.status_code == 200
    assert "Log entries" in admin_app.content.decode()
    logentry_page = client.get(reverse("admin:admin_logentry_changelist"))
    assert reverse("admin:app_list", kwargs={"app_label": "admin"}) in (
        logentry_page.content.decode()
    )

    check(reverse("admin:password_change"))
    assert not failures, "\n".join(failures)

    # The job change page includes the grouped fieldsets and preview widgets.
    job_page = client.get(reverse("admin:jobs_printjob_change", args=[job.pk]))
    assert job_page.status_code == 200
    job_html = job_page.content.decode()
    assert "Imposition pairing &amp; print options" in job_html
    assert "When Ember handed the job to CUPS/the printer." in job_html


def test_custom_admin_view_and_action_flows(client: Client, monkeypatch):
    _staff(client)
    sample = _sample()
    cutter = sample["cutter"]
    stock = sample["stock"]
    printer = sample["printer"]
    template = sample["template"]

    # Cutter Duplo preview, export, import, duplicate and add-from-template.
    preview_url = reverse("admin:cutter_cutterprofile_layout_preview")
    response = client.get(
        preview_url,
        {"sheet_size": str(sample["sheet"].pk), "cut_size": str(sample["cut"].pk)},
    )
    assert response.status_code == 200
    assert "svg" in response.json()
    assert "duplo" in response.json()

    export_url = reverse("admin:cutter_cutterprofile_export_jm646", args=[cutter.pk])
    response = client.get(export_url)
    assert response.status_code == 200
    assert len(response.content) == 696
    assert parse_duplo_file(response.content).task_number == 3

    add_from_template = reverse("admin:cutter_cutterprofile_add") + (
        f"?template={template.pk}"
    )
    response = client.get(add_from_template)
    assert response.status_code == 200
    assert "Prefilled from template" in response.content.decode()

    response = client.get(
        reverse("admin:cutter_cutterprofile_duplicate", args=[cutter.pk])
    )
    assert response.status_code == 302
    response = client.post(
        reverse("admin:cutter_cutterprofile_changelist"),
        {
            "action": "duplicate_profile_selected",
            "_selected_action": [str(cutter.pk)],
        },
    )
    assert response.status_code == 302
    assert "?duplicate=" in response.url

    import_url = reverse("admin:cutter_cutterprofile_import_jm646")
    response = client.get(import_url)
    assert response.status_code == 200
    assert "read-only parsing" in response.content.decode()
    upload = SimpleUploadedFile("blank.Jm646", b"not a duplo file")
    response = client.post(import_url, {"jm646_file": upload})
    assert response.status_code == 400

    # Template duplicate, preview, publish toggle, and category action.
    response = client.get(
        reverse("admin:impose_impositiontemplate_duplicate", args=[template.pk])
    )
    assert response.status_code == 302
    response = client.get(
        reverse("admin:impose_impositiontemplate_add") + f"?duplicate={template.pk}"
    )
    assert response.status_code == 200
    assert "Starting from a copy" in response.content.decode()

    response = client.get(
        reverse("admin:impose_impositiontemplate_layout_preview"),
        {"cutter_profile": str(cutter.pk)},
    )
    assert response.status_code == 200
    assert "svg" in response.json()

    response = client.post(
        reverse("admin:impose_impositiontemplate_changelist"),
        {
            "action": "unpublish_selected",
            "_selected_action": [str(template.pk)],
        },
    )
    assert response.status_code == 302
    template.refresh_from_db()
    assert template.is_published is False
    response = client.post(
        reverse("admin:impose_impositiontemplate_changelist"),
        {
            "action": "publish_selected",
            "_selected_action": [str(template.pk)],
        },
    )
    assert response.status_code == 302
    template.refresh_from_db()
    assert template.is_published is True

    category = sample["category"]
    response = client.post(
        reverse("admin:impose_impositiontemplate_changelist"),
        {
            "action": f"set_category_{category.pk}",
            "_selected_action": [str(template.pk)],
        },
    )
    assert response.status_code == 302

    # Paper stock and printer profile duplicate actions/views.
    for model_admin_url, action_name, obj in (
        (
            "admin:estimates_paperstock",
            "duplicate_paper_stock_selected",
            stock,
        ),
        (
            "admin:routing_printerprofile",
            "duplicate_printer_profile_selected",
            printer,
        ),
    ):
        response = client.get(reverse(f"{model_admin_url}_duplicate", args=[obj.pk]))
        assert response.status_code == 302
        response = client.get(
            reverse(f"{model_admin_url}_add") + f"?duplicate={obj.pk}"
        )
        assert response.status_code == 200
        response = client.post(
            reverse(f"{model_admin_url}_changelist"),
            {"action": action_name, "_selected_action": [str(obj.pk)]},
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
            "printer_profile": str(sample["printer"].pk),
        },
    )
    assert response.status_code == 302
    job.refresh_from_db()
    assert job.printer_profile_id == sample["printer"].pk
    assert job.status == PrintJob.Status.PENDING
    assert job.job_spec == {}
    assert calls == [str(job.pk)]


def test_retired_admin_routes_redirect_without_dead_ends(client: Client):
    _staff(client)
    cases = [
        ("/admin/impose/printsize/", reverse("admin:impose_size_changelist")),
        (
            "/admin/impose/printsize/add/?q=x",
            reverse("admin:impose_size_add") + "?q=x",
        ),
        (
            "/admin/impose/printsize/12/change/",
            reverse("admin:impose_size_changelist"),
        ),
        (
            "/admin/cutter/cutterprogram/",
            reverse("admin:cutter_cutterprofile_changelist"),
        ),
        (
            "/admin/cutter/cutterprogram/add/",
            reverse("admin:cutter_cutterprofile_add"),
        ),
        (
            "/admin/cutter/cutterprogram/12/delete/",
            reverse("admin:cutter_cutterprofile_changelist"),
        ),
        (
            "/admin/routing/routingpreset/",
            reverse("admin:routing_printerprofile_changelist"),
        ),
        (
            "/admin/routing/routingpreset/add/",
            reverse("admin:routing_printerprofile_add"),
        ),
        (
            "/admin/routing/routingpreset/12/change/",
            reverse("admin:routing_printerprofile_changelist"),
        ),
    ]
    for legacy_url, expected in cases:
        response = client.get(legacy_url)
        assert response.status_code == 302, legacy_url
        assert response.url == expected, legacy_url
        assert client.get(response.url).status_code == 200, legacy_url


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
        "js/cutter/admin_profile.js",
        "js/impose/admin_template.js",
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
    assert "js/cutter/admin_profile.js" in cutter_html
    assert "Duplo DC-646 layout" in cutter_html

    printer_page = client.get(
        reverse("admin:routing_printerprofile_change", args=[sample["printer"].pk])
    )
    assert "admin_fiery_options.css" in printer_page.content.decode()


def test_template_admin_inline_shows_real_jobs_only(client: Client):
    _staff(client)
    sample = _sample()
    template = sample["template"]
    url = reverse("admin:impose_impositiontemplate_change", args=[template.pk])

    empty_page = client.get(url)
    assert empty_page.status_code == 200
    empty_html = empty_page.content.decode()
    assert empty_html.count("Recent Jobs (last 10)") == 1
    assert "No print jobs have used this template yet." in empty_html
    assert not re.search(r"/admin/jobs/printjob/[^/\"]+/change/", empty_html)
    assert 'name="jobs-TOTAL_FORMS"' in empty_html

    job = PrintJob.objects.create(
        name="Template Job",
        status=PrintJob.Status.IMPOSED,
        imposition_template=template,
    )
    page = client.get(url)
    html = page.content.decode()
    assert html.count("Recent Jobs (last 10)") == 1
    assert f"/admin/jobs/printjob/{job.pk}/change/" in html
    assert "Template Job" in html
    assert "No print jobs have used this template yet." not in html
    assert 'name="jobs-0-id"' in html
    assert 'name="jobs-0-imposition_template"' in html

    response = client.post(
        url,
        {
            "name": "UI Template Renamed",
            "product_category": str(template.product_category_id),
            "is_published": "on",
            "notes": "updated",
            "cutter_profile": str(template.cutter_profile_id),
            "printer_profile": str(template.printer_profile_id),
            "paper_stock": str(template.paper_stock_id),
            "allow_mailmerge": "",
            "jobs-TOTAL_FORMS": "1",
            "jobs-INITIAL_FORMS": "1",
            "jobs-MIN_NUM_FORMS": "0",
            "jobs-MAX_NUM_FORMS": "0",
            "jobs-0-id": str(job.pk),
            "jobs-0-imposition_template": str(template.pk),
        },
    )
    assert response.status_code == 302
    template.refresh_from_db()
    assert template.name == "UI Template Renamed"
    job.refresh_from_db()
    assert job.imposition_template_id == template.pk
