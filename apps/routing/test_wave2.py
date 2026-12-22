from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from django.utils import timezone
from ninja.errors import HttpError

from apps.jobs.models import PrintJob
from apps.jobs.tasks import queue_thumbnail
from apps.tracking.admin import PrintLogAdmin

from . import api, discovery, fiery_api, reconcile
from .test_fiery_api import _mock_response, _sample_pdf


def test_pool_retry_and_rewind(monkeypatch, tmp_path):
    monkeypatch.setattr(fiery_api, "_pool_client", None)
    session = Mock()
    client = fiery_api.FieryClient("example.invalid", session=session)
    bodies = []

    def request(method, url, **kwargs):
        if url.endswith("/login"):
            return _mock_response(200, {})
        if method == "GET":
            return _mock_response(200, {"data": {"items": [{"id": "abc"}]}})
        bodies.append(kwargs["files"]["file"][1].read())
        if len(bodies) == 1:
            return _mock_response(401, {})
        return _mock_response(200, {"data": {"item": {"id": "abc"}}})

    session.request.side_effect = request
    with patch.object(
        fiery_api.FieryClient, "from_settings", return_value=client
    ) as factory:
        assert (
            fiery_api.get_pooled_fiery_client() is fiery_api.get_pooled_fiery_client()
        )
        factory.assert_called_once()
        assert (
            client.submit_pdf_to_hold(_sample_pdf(tmp_path), title="abc").job_id
            == "abc"
        )
        assert bodies[0] and bodies == [bodies[0]] * 2
        assert client.list_jobs() == [{"id": "abc"}]
        assert session.request.call_count == 5
        session.close.assert_not_called()


@pytest.mark.django_db
@pytest.mark.parametrize("count", [1, 16])
def test_exact_reconciliation(count):
    for i in range(count):
        PrintJob.objects.create(
            status="sent",
            sent_at=timezone.now(),
            fiery_job_id=str(i),
            printer_job_name="same",
        )
    with (
        patch.object(reconcile, "get_printer_jobs") as ipp,
        patch.object(fiery_api, "get_pooled_fiery_client") as pool,
    ):
        live_printed = {
            "id": "0",
            "status": "done printing",
            "state": "completed",
            "pqm queue": "printed",
        }
        pool.return_value.get_job.return_value = live_printed
        pool.return_value.list_jobs.return_value = [live_printed]
        result = reconcile.reconcile_sent_jobs()
        assert result["printed"] == 1 and result["unmatched"] == count - 1
        ipp.assert_not_called()
        if count == 1:
            pool.return_value.get_job.assert_called_once_with("0")
        else:
            pool.return_value.list_jobs.assert_called_once()
        PrintJob.objects.create(
            status="sent", sent_at=timezone.now(), printer_job_name="legacy"
        )
        ipp.return_value = []
        reconcile.reconcile_sent_jobs()
        ipp.assert_called_once()


@pytest.mark.django_db
def test_held_operations(settings, django_user_model):
    settings.FIERY_TRANSPORT = "api"
    user = django_user_model.objects.create(username="operator")
    req = SimpleNamespace(user=user)
    job = PrintJob.objects.create(status="sent", fiery_job_id="abc")
    with patch.object(api, "get_pooled_fiery_client") as pool:
        with pytest.raises(HttpError) as error:
            api.delete_job(req, job.pk)
        assert error.value.status_code == 403
        pool.assert_not_called()
        job.owner = user
        job.save()
        client = pool.return_value
        client.get_job.return_value = {
            "id": "abc",
            "status": "done printing",
            "state": "completed",
            "pqm queue": "printed",
        }
        data = api.AttributesIn(attributes={"copies": 2})
        with pytest.raises(HttpError):
            api.edit_attributes(req, job.pk, data)
        client.update_job_attributes.assert_not_called()
        # Old status vocabulary (hold/held) is not what live held jobs report.
        client.get_job.return_value = {"id": "abc", "status": "held"}
        with pytest.raises(HttpError):
            api.edit_attributes(req, job.pk, data)
        client.update_job_attributes.assert_not_called()
        client.get_job.return_value = {
            "id": "abc",
            "status": "done ripping",
            "state": "processed",
            "pqm queue": "hold",
        }
        api.edit_attributes(req, job.pk, data)
        client.update_job_attributes.assert_called_once_with("abc", {"copies": 2})
        client.get_job.return_value = {
            "id": "abc",
            "status": "done spooling",
            "state": "done spooling",
            "pqm queue": "hold",
        }
        api.delete_job(req, job.pk)
        client.delete_job.assert_called_once_with("abc")
        job.refresh_from_db()
        assert not job.fiery_job_id
        with pytest.raises(HttpError):
            api.delete_job(req, job.pk)


@pytest.mark.parametrize(
    "name,method,ttl",
    [
        ("paper_catalog", "list_paper_catalog", 600),
        ("presets", "list_presets", 600),
        ("status", "status", 30),
        ("consumables", "list_consumables", 30),
    ],
)
def test_discovery(settings, name, method, ttl):
    fetch = getattr(discovery, "get_" + name)
    key = "fiery:discovery:" + method
    discovery.cache.delete(key)
    with (
        patch.object(discovery, "get_pooled_fiery_client") as pool,
        patch.object(discovery.cache, "set", wraps=discovery.cache.set) as save,
    ):
        settings.FIERY_TRANSPORT = "cups"
        assert not fetch()["ok"]
        pool.assert_not_called()
        settings.FIERY_TRANSPORT = "api"
        call = getattr(pool.return_value, method)
        call.side_effect = [fiery_api.FieryApiError("offline"), [1]]
        assert not fetch()["ok"]
        assert fetch() == fetch() == {"ok": True, "items": [1]}
        save.assert_called_once_with(key, {"ok": True, "items": [1]}, ttl)
        discovery.cache.delete(key)


def test_thumbnail_lock(settings):
    settings.CELERY_TASK_ALWAYS_EAGER = False
    with patch("apps.jobs.tasks.generate_job_thumbnail_task.apply_async") as submit:
        for kind in ("jobs", "mailmerge"):
            queue_thumbnail(kind, "sample")
            queue_thumbnail(kind, "sample")
        assert submit.call_count == 2


@pytest.mark.parametrize("offline", [True, False])
def test_sync_admin(offline):
    admin = Mock()
    with patch("apps.tracking.admin.sync_fiery_logs_task.delay") as delay:
        if offline:
            delay.side_effect = ConnectionError
        assert PrintLogAdmin.sync_view(admin, Mock()).status_code == 302
        delay.assert_called_once()
        assert (
            "unavailable" if offline else "queued"
        ) in admin.message_user.call_args.args[1]


@pytest.mark.django_db
def test_resend_replaces_old_ids(client, django_user_model):
    from decimal import Decimal

    from django.core.files.base import ContentFile
    from django.urls import reverse

    from apps.cutter.models import CutterProfile
    from apps.estimates.models import PaperStock
    from apps.impose.models import Product
    from apps.routing.models import PrinterProfile

    user = django_user_model.objects.create(username="owner")
    client.force_login(user)
    stock = PaperStock.objects.get(key="13x19-60-omnilux")
    cutter = CutterProfile.objects.create(
        name="Resend Cutter",
        sheet_width=stock.sheet_width,
        sheet_height=stock.sheet_height,
        cut_width=stock.sheet_width,
        cut_height=stock.sheet_height,
        columns=1,
        rows=1,
        bleed=Decimal("0"),
    )
    profile = PrinterProfile.objects.create(name="Resend Profile", paper_stock=stock)
    product, _ = Product.objects.get_or_create(
        final_width=stock.sheet_width,
        final_height=stock.sheet_height,
        defaults={"name": "Resend Product"},
    )
    job = PrintJob.objects.create(
        owner=user,
        product=product,
        cutter_profile=cutter,
        paper_stock=stock,
        printer_profile=profile,
        uses_product_option=True,
        fiery_job_id="old",
        printer_job_id=123,
        status="sent",
    )
    job.imposed_file.save("sample.pdf", ContentFile(b"sample"))

    def submit(*args, **kwargs):
        job.refresh_from_db()
        assert not job.fiery_job_id and job.printer_job_id is None
        return {"fiery_job_id": "new"}

    with patch("apps.routing.services.send_to_fiery", side_effect=submit):
        client.post(reverse("jobs:resend", kwargs={"pk": job.pk}))
    job.refresh_from_db()
    assert job.status == "sent" and job.fiery_job_id == "new"


@pytest.mark.django_db
def test_held_job_endpoints_accept_printops_bearer(settings, client, api_auth_headers):
    settings.FIERY_TRANSPORT = "api"
    job = PrintJob.objects.create(
        status="sent", fiery_job_id="abc", printer_job_name="held.pdf"
    )
    held = {
        "id": "abc",
        "status": "done spooling",
        "state": "done spooling",
        "pqm queue": "hold",
    }
    with patch.object(api, "get_pooled_fiery_client") as pool:
        pool.return_value.get_job.return_value = held

        patch_resp = client.patch(
            f"/api/routing/{job.pk}/fiery-attributes",
            data='{"attributes": {"copies": 2}}',
            content_type="application/json",
            **api_auth_headers,
        )
        assert patch_resp.status_code == 200
        pool.return_value.update_job_attributes.assert_called_once_with(
            "abc", {"copies": 2}
        )

        delete_resp = client.delete(
            f"/api/routing/{job.pk}/fiery-job", **api_auth_headers
        )
        assert delete_resp.status_code == 200
        pool.return_value.delete_job.assert_called_once_with("abc")

    job.refresh_from_db()
    assert job.fiery_job_id == ""
    assert job.status == PrintJob.Status.ERROR
    assert job.printer_state == "canceled"


def test_openapi_operation_ids_are_unique(client, api_auth_headers):
    response = client.get("/api/openapi.json", **api_auth_headers)
    assert response.status_code == 200
    schema = response.json()
    operation_ids = []
    for methods in schema["paths"].values():
        for operation in methods.values():
            if isinstance(operation, dict) and "operationId" in operation:
                operation_ids.append(operation["operationId"])
    assert len(operation_ids) == len(set(operation_ids))
    attrs_path = schema["paths"]["/api/routing/{job_id}/fiery-attributes"]
    assert attrs_path["patch"]["operationId"] != attrs_path["put"]["operationId"]
