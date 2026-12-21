import json

import pytest
from django.test import Client
from django.urls import reverse

pytestmark = pytest.mark.django_db


class TestIndexView:
    def test_index_returns_200(self, client: Client):
        response = client.get(reverse("core:index"))
        assert response.status_code == 200


class TestHelpPage:
    def test_barcode_reader_instructions(self, client: Client):
        response = client.get(reverse("core:links"))
        html = response.content.decode()
        assert response.status_code == 200
        assert 'id="barcode-reader"' in html
        assert "SETTING 2" in html
        assert "Read Barcode" in html
        assert "First sheet only" in html
        assert "Download these settings on DC-646?" in html
        assert "Settings2" in html
        assert "CODE-39" in html
        assert 'src="/static/help/dc646-setting2.jpg"' in html
        assert 'src="/static/help/dc646-download.jpg"' in html

    def test_fiery_paper_instructions(self, client: Client):
        response = client.get(reverse("core:links"))
        html = response.content.decode()
        assert response.status_code == 200
        assert 'id="fiery-paper"' in html
        assert "When Fiery says there is no paper" in html
        assert "8.5x11S, Plain, Auto select" in html
        assert "In Tray" in html
        assert "Not defined" in html
        assert "8.5x11_086gsm_Text_065#_Plain" in html
        assert 'src="/static/help/fiery-media.jpg"' in html
        assert 'src="/static/help/fiery-properties.jpg"' in html
        assert 'src="/static/help/fiery-catalog.jpg"' in html
        assert 'src="/static/help/fiery-ok.jpg"' in html
        assert 'id="fiery-tray"' in html
        assert "When you change the paper in a tray" in html
        assert "choose <strong>Assign</strong>" in html
        assert 'src="/static/help/fiery-tray.jpg"' in html
        assert 'data-help-full="/static/help/fiery-tray.jpg"' in html
        assert 'id="help-shot"' in html
        assert html.count("<details") == 4

    def test_job_modal_points_at_help_page(self, client: Client, django_user_model):
        from apps.jobs.models import PrintJob

        user = django_user_model.objects.create_user(username="help", password="pass")
        client.force_login(user)
        job = PrintJob.objects.create(name="help.pdf", owner=user)
        response = client.get(reverse("jobs:detail", args=[job.pk]))
        html = response.content.decode()
        assert response.status_code == 200
        assert "Both ways are on the Help page." in html
        assert f"{reverse('core:links')}#barcode-reader" in html
        assert "On the cutter" in html
        assert "to open the Select Menu" in html
        assert "CODE-39" in html


class TestHomepage:
    def test_homepage_highlights_tools(self, client: Client):
        response = client.get(reverse("homepage"))
        html = response.content.decode()
        assert response.status_code == 200
        assert "The print room, in one place." in html
        assert "<title>Ember — The print desk</title>" in html
        for label in (
            "Print jobs",
            "Templates",
            "Estimates",
            "Links",
            "Brand assets",
            "EmberExpress",
            "Calculator",
            "Help",
        ):
            assert label in html
        assert "tames Fiery" not in html
        assert "fiery fighter" not in html
        assert "Mail merge" not in html


class TestNinjaAPI:
    def test_hello_requires_bearer_token(self, client: Client):
        response = client.get("/api/hello")
        assert response.status_code == 401

    def test_hello_rejects_wrong_token(self, client: Client):
        response = client.get("/api/hello", HTTP_AUTHORIZATION="Bearer wrong-token")
        assert response.status_code == 401

    def test_hello_endpoint(self, client: Client, api_auth_headers):
        response = client.get("/api/hello", **api_auth_headers)
        assert response.status_code == 200
        assert response.json()["message"] == "Hello from Django Ninja!"

    def test_docs_require_bearer_token(self, client: Client):
        assert client.get("/api/docs").status_code == 401
        assert client.get("/api/openapi.json").status_code == 401

    def test_docs_with_token(self, client: Client, api_auth_headers):
        assert client.get("/api/docs", **api_auth_headers).status_code == 200
        assert client.get("/api/openapi.json", **api_auth_headers).status_code == 200


class TestUserModel:
    def test_create_user(self, django_user_model):
        user = django_user_model.objects.create_user(
            username="alice", email="alice@example.com", password="pass"
        )
        assert user.pk is not None
        assert str(user) == "alice@example.com"

    def test_user_str_falls_back_to_username(self, django_user_model):
        user = django_user_model.objects.create_user(username="bob", password="pass")
        user.email = ""
        assert str(user) == "bob"


class TestPdfUtils:
    """Tests for core/pdf_utils.py."""

    def _make_minimal_pdf(self) -> bytes:
        return (
            b"%PDF-1.4\n"
            b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
            b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
            b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]>>endobj\n"
            b"xref\n0 4\n0000000000 65535 f\n0000000009 00000 n\n"
            b"0000000058 00000 n\n0000000115 00000 n\n"
            b"trailer<</Size 4/Root 1 0 R>>\nstartxref\n190\n%%EOF"
        )


class TestQrViews:
    """Tests for QR code generation views."""

    def test_qr_page_redirects_to_links(self, client: Client):
        response = client.get(reverse("qr_page"))
        assert response.status_code == 302
        assert response.url == reverse("short_links")

    def test_qr_page_with_data_still_redirects(self, client: Client):
        response = client.get(reverse("qr_page") + "?data=test")
        assert response.status_code == 302
        assert response.url == reverse("short_links")

    def test_namespaced_qr_page_redirects(self, client: Client):
        response = client.get(reverse("core:qr_page"))
        assert response.status_code == 302
        assert response.url == reverse("short_links")

    def test_qr_image_requires_data(self, client: Client):
        response = client.get(reverse("qr_image"))
        assert response.status_code == 400

    def test_qr_image_generates_png(self, client: Client):
        response = client.get(reverse("qr_image") + "?data=test")
        assert response.status_code == 200
        assert response["Content-Type"] == "image/png"
        # Check that we got some PNG data
        assert len(response.content) > 0
        assert response.content.startswith(b"\x89PNG")

    def test_qr_image_with_size(self, client: Client):
        response = client.get(reverse("qr_image") + "?data=test&size=200")
        assert response.status_code == 200
        assert response["Content-Type"] == "image/png"

    def test_qr_image_invalid_size_defaults(self, client: Client):
        response = client.get(reverse("qr_image") + "?data=test&size=invalid")
        assert response.status_code == 200
        assert response["Content-Type"] == "image/png"

    def test_qr_image_svg_format(self, client: Client):
        response = client.get(reverse("qr_image") + "?data=test&format=svg")
        assert response.status_code == 200
        assert response["Content-Type"] == "image/svg+xml"
        # Check that we got some SVG data
        assert len(response.content) > 0
        assert b"<svg" in response.content

    def test_qr_image_pdf_format(self, client: Client):
        response = client.get(reverse("qr_image") + "?data=test&format=pdf")
        assert response.status_code == 200
        assert response["Content-Type"] == "application/pdf"
        # Check that we got some PDF data
        assert len(response.content) > 0
        assert response.content.startswith(b"%PDF")

    def test_qr_image_invalid_format_defaults_to_png(self, client: Client):
        response = client.get(reverse("qr_image") + "?data=test&format=invalid")
        assert response.status_code == 200
        assert response["Content-Type"] == "image/png"

    def test_qr_image_with_custom_colors(self, client: Client):
        response = client.get(
            reverse("qr_image") + "?data=test&fg_color=%23FF0000&bg_color=%2300FF00"
        )
        assert response.status_code == 200
        assert response["Content-Type"] == "image/png"

    def test_qr_image_svg_supports_gradient_and_eye_color(self, client: Client):
        response = client.get(
            reverse("qr_image")
            + "?data=test&format=svg&fg_color=%23000000&eye_color=%23FF6600"
            + "&gradient_enabled=true&gradient_color=%230066FF&gradient_direction=diagonal"
        )
        assert response.status_code == 200
        assert response["Content-Type"] == "image/svg+xml"
        assert b'linearGradient id="qr-body-gradient"' in response.content
        assert b"#FF6600" in response.content
        assert b"#0066FF" in response.content

    def test_qr_image_with_style(self, client: Client):
        response = client.get(reverse("qr_image") + "?data=test&style=rounded")
        assert response.status_code == 200
        assert response["Content-Type"] == "image/png"

    def test_qr_image_with_separate_shape_selectors(self, client: Client):
        response = client.get(
            reverse("qr_image")
            + "?data=test&format=svg&body_shape=diamond&eye_frame_shape=circle&eye_ball_shape=rounded"
        )
        assert response.status_code == 200
        assert response["Content-Type"] == "image/svg+xml"
        assert b"<polygon" in response.content
        assert b"<circle" in response.content

    def test_qr_image_invalid_shape_selectors_fall_back(self, client: Client):
        response = client.get(
            reverse("qr_image")
            + "?data=test&body_shape=nope&eye_frame_shape=bad&eye_ball_shape=wrong"
        )
        assert response.status_code == 200
        assert response["Content-Type"] == "image/png"

    def test_api_preview_svg(self, client: Client):
        import json

        payload = {
            "data": "test",
            "size": 300,
            "quality": 10,
            "style": "square",
            "fg_color": "#000000",
            "bg_color": "#FFFFFF",
            "format": "svg",
            "logo_id": None,
            "logo_position": "center",
        }
        response = client.post(
            reverse("api_generate_preview"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        assert response.status_code == 200
        data = response.json()
        assert data["format"] == "svg"
        assert "<svg" in data["data"]

    def test_api_preview_png(self, client: Client):
        import json

        payload = {
            "data": "test",
            "size": 300,
            "quality": 10,
            "style": "square",
            "fg_color": "#000000",
            "bg_color": "#FFFFFF",
            "format": "png",
            "logo_id": None,
            "logo_position": "center",
        }
        response = client.post(
            reverse("api_generate_preview"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        assert response.status_code == 200
        data = response.json()
        assert data["format"] == "png"
        assert "data:image/png;base64," in data["data"]

    def test_api_preview_no_data(self, client: Client):
        import json

        payload = {
            "data": "",
            "size": 300,
            "quality": 10,
            "style": "square",
            "format": "png",
        }
        response = client.post(
            reverse("api_generate_preview"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        assert response.status_code == 400
        assert response.json()["error"] == "Missing data parameter"

    def test_api_preview_custom_colors(self, client: Client):
        import json

        payload = {
            "data": "test",
            "size": 300,
            "quality": 10,
            "style": "circle",
            "fg_color": "#FF0000",
            "bg_color": "#00FF00",
            "format": "svg",
            "logo_id": None,
            "logo_position": "center",
        }
        response = client.post(
            reverse("api_generate_preview"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        assert response.status_code == 200
        data = response.json()
        assert "#FF0000" in data["data"]
        assert "#00FF00" in data["data"]

    def test_api_preview_supports_gradient_and_eye_color(self, client: Client):
        import json

        payload = {
            "data": "test",
            "size": 640,
            "quality": 10,
            "style": "square",
            "fg_color": "#101010",
            "eye_color": "#FF5500",
            "bg_color": "#FFFFFF",
            "gradient_enabled": True,
            "gradient_color": "#0088FF",
            "gradient_direction": "horizontal",
            "format": "svg",
        }
        response = client.post(
            reverse("api_generate_preview"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        assert response.status_code == 200
        result = response.json()
        assert result["format"] == "svg"
        assert 'linearGradient id="qr-body-gradient"' in result["data"]
        assert "#FF5500" in result["data"]
        assert "#0088FF" in result["data"]

    def test_api_preview_with_separate_shape_selectors(self, client: Client):
        import json

        payload = {
            "data": "test",
            "size": 300,
            "quality": 10,
            "style": "square",
            "body_shape": "horizontal",
            "eye_frame_shape": "diamond",
            "eye_ball_shape": "circle",
            "format": "svg",
        }
        response = client.post(
            reverse("api_generate_preview"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        assert response.status_code == 200
        result = response.json()
        assert result["format"] == "svg"
        assert "<polygon" in result["data"]
        assert "<circle" in result["data"]

    def test_api_preview_pdf_format(self, client: Client):
        import json

        payload = {
            "data": "test",
            "size": 200,
            "quality": 5,
            "style": "square",
            "format": "pdf",
        }
        response = client.post(
            reverse("api_generate_preview"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        assert response.status_code == 200
        result = response.json()
        assert result["format"] == "pdf"
        assert result["data"].startswith("data:application/pdf;base64,")

    def test_api_preview_data_too_long(self, client: Client):
        import json

        payload = {
            "data": "x" * 2001,
            "size": 300,
            "quality": 10,
            "style": "square",
            "format": "png",
        }
        response = client.post(
            reverse("api_generate_preview"),
            data=json.dumps(payload),
            content_type="application/json",
        )
        assert response.status_code == 400
        assert "too long" in response.json()["error"]

    def test_qr_image_data_too_long(self, client: Client):
        response = client.get(reverse("qr_image") + "?data=" + "x" * 2001)
        assert response.status_code == 400

    def test_qr_image_malicious_color_rejected(self, client: Client):
        """Injection attempt in color param must be silently replaced with the default."""
        response = client.get(
            reverse("qr_image")
            + "?data=test&format=svg&fg_color=%22%3E%3Cscript%3Ealert(1)%3C%2Fscript%3E"
        )
        assert response.status_code == 200
        # Default color should appear, not the injected string
        assert b"<script>" not in response.content

    def test_upload_logo_rejects_svg(self, client: Client):
        import io

        from django.core.files.uploadedfile import SimpleUploadedFile

        svg_bytes = (
            b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
        )
        fake_svg = SimpleUploadedFile(
            "evil.svg", svg_bytes, content_type="image/svg+xml"
        )
        response = client.post(reverse("upload_logo"), {"logo": fake_svg})
        assert response.status_code == 400
        assert "not allowed" in response.json()["error"]
        """A well-formed PDF should be returned unchanged with no warnings."""

        from django.core.files.base import ContentFile
        from pypdf import PageObject, PdfWriter

        from apps.jobs.models import PrintJob
        from core.pdf_utils import validate_and_repair_pdf

        buf = io.BytesIO()
        w = PdfWriter()
        w.add_page(PageObject.create_blank_page(width=612, height=792))
        w.write(buf)

        job = PrintJob.objects.create(name="clean.pdf")
        job.file.save("clean.pdf", ContentFile(buf.getvalue()), save=True)
        repaired, warnings = validate_and_repair_pdf(job.file)
        assert repaired is not None
        assert warnings == []

    def test_validate_and_repair_garbage_bytes(self):
        """Unreadable bytes should return None with a non-empty warnings list."""
        from django.core.files.base import ContentFile

        from apps.jobs.models import PrintJob
        from core.pdf_utils import validate_and_repair_pdf

        job = PrintJob.objects.create(name="bad.pdf")
        job.file.save("bad.pdf", ContentFile(b"NOT_A_PDF"), save=True)
        repaired, warnings = validate_and_repair_pdf(job.file)
        assert repaired is None
        assert len(warnings) > 0

    def test_extract_pdf_metadata_sets_fields(self):
        """extract_pdf_metadata must populate page_count, page_width, page_height."""
        from django.core.files.base import ContentFile

        from apps.jobs.models import PrintJob
        from core.pdf_utils import extract_pdf_metadata

        job = PrintJob.objects.create(name="meta.pdf")
        job.file.save(
            "meta.pdf", ContentFile(TestPdfUtils()._make_minimal_pdf()), save=True
        )
        extract_pdf_metadata(job)
        job.refresh_from_db()
        assert job.page_count == 1
        assert float(job.page_width) == pytest.approx(612.0)
        assert float(job.page_height) == pytest.approx(792.0)

    def test_extract_pdf_metadata_error_path(self):
        """Corrupted file must set status=ERROR and populate error_message."""
        from django.core.files.base import ContentFile

        from apps.jobs.models import PrintJob
        from core.pdf_utils import extract_pdf_metadata

        job = PrintJob.objects.create(name="corrupt.pdf")
        job.file.save("corrupt.pdf", ContentFile(b"GARBAGE"), save=True)
        extract_pdf_metadata(job)
        job.refresh_from_db()
        assert job.status == PrintJob.Status.ERROR
        assert job.error_message != ""


class TestJobStatusConsumer:
    """Async tests for core/consumers.py JobStatusConsumer."""

    async def test_connect_and_receive_update(self):
        """Consumer must accept connections and relay job_status_update events."""
        import uuid

        from channels.layers import get_channel_layer
        from channels.testing import WebsocketCommunicator

        from config.asgi import application

        job_id = str(uuid.uuid4())
        communicator = WebsocketCommunicator(
            application,
            f"/ws/jobs/{job_id}/",
            headers=[(b"origin", b"http://localhost")],
        )
        connected, _ = await communicator.connect()
        assert connected

        channel_layer = get_channel_layer()
        group_name = f"job_status_{job_id}"
        await channel_layer.group_send(
            group_name,
            {
                "type": "job_status_update",
                "job_id": job_id,
                "status": "imposed",
                "progress": 100,
                "timestamp": "2024-01-01T00:00:00+00:00",
            },
        )

        response = await communicator.receive_from()
        data = json.loads(response)
        assert data["job_id"] == job_id
        assert data["status"] == "imposed"
        assert data["progress"] == 100

        await communicator.disconnect()

    async def test_disconnect_removes_from_group(self):
        """Disconnecting must not raise errors."""
        import uuid

        from channels.testing import WebsocketCommunicator

        from config.asgi import application

        job_id = str(uuid.uuid4())
        communicator = WebsocketCommunicator(
            application,
            f"/ws/jobs/{job_id}/",
            headers=[(b"origin", b"http://localhost")],
        )
        connected, _ = await communicator.connect()
        assert connected
        await communicator.disconnect()

    async def test_message_format_has_timestamp(self):
        """job_status_update messages without a timestamp get one auto-filled."""
        import uuid

        from channels.layers import get_channel_layer
        from channels.testing import WebsocketCommunicator

        from config.asgi import application

        job_id = str(uuid.uuid4())
        communicator = WebsocketCommunicator(
            application,
            f"/ws/jobs/{job_id}/",
            headers=[(b"origin", b"http://localhost")],
        )
        await communicator.connect()

        channel_layer = get_channel_layer()
        await channel_layer.group_send(
            f"job_status_{job_id}",
            {
                "type": "job_status_update",
                "job_id": job_id,
                "status": "processing",
                # no timestamp provided — consumer should fill it in
            },
        )

        response = await communicator.receive_from()
        data = json.loads(response)
        assert "timestamp" in data
        assert data["timestamp"]  # non-empty

        await communicator.disconnect()


class TestShortLinks:
    """Staff short links backed by Zipline. The HTTP client is mocked."""

    @pytest.fixture(autouse=True)
    def clear_cache(self):
        from django.core.cache import cache

        cache.clear()
        yield
        cache.clear()

    def test_anonymous_links_require_login(self, client: Client):
        response = client.get(reverse("short_links"))
        assert response.status_code == 302
        assert response.url.startswith("/accounts/login/")

    def test_page_refreshes_view_counts(
        self, client: Client, user, settings, monkeypatch
    ):
        settings.ZIPLINE_URL = "https://links.example"
        settings.ZIPLINE_TOKEN = "test-token"
        from core.models import ShortLink

        link = ShortLink.objects.create(
            zipline_id="zid-1",
            code="AbCd",
            destination="https://example.com/page",
            short_url="https://links.example/go/AbCd",
            note="Lobby poster",
            views=1,
            created_by=user,
        )
        monkeypatch.setattr(
            "core.zipline.list_short_links",
            lambda: [{"id": "zid-1", "views": 7}],
        )
        client.force_login(user)
        response = client.get(reverse("short_links"))
        assert response.status_code == 200
        body = response.content.decode()
        assert "https://links.example/go/AbCd" in body
        assert "Lobby poster" in body
        assert "7" in body
        link.refresh_from_db()
        assert link.views == 7

    def test_create_stores_link_and_shows_qr(
        self, client: Client, user, settings, monkeypatch
    ):
        settings.ZIPLINE_URL = "https://links.example"
        settings.ZIPLINE_TOKEN = "test-token"
        captured = {}

        def create(destination, vanity=""):
            captured["destination"] = destination
            captured["vanity"] = vanity
            return {
                "id": "zid-new",
                "code": "NewCode",
                "vanity": vanity,
                "url": "https://links.example/go/easter",
                "views": 0,
            }

        monkeypatch.setattr("core.zipline.create_short_link", create)
        monkeypatch.setattr(
            "core.zipline.list_short_links",
            lambda: [{"id": "zid-new", "views": 0}],
        )
        client.force_login(user)
        response = client.post(
            reverse("short_links"),
            {
                "destination": "https://example.com/easter",
                "vanity": "easter",
                "note": "Easter card",
            },
        )
        assert response.status_code == 302
        from core.models import ShortLink

        link = ShortLink.objects.get(zipline_id="zid-new")
        assert captured == {
            "destination": "https://example.com/easter",
            "vanity": "easter",
        }
        assert link.short_url == "https://links.example/go/easter"
        assert link.note == "Easter card"
        assert link.created_by == user
        follow = client.get(response.url)
        body = follow.content.decode()
        assert follow.status_code == 200
        assert "Link created." in body
        assert "https://links.example/go/easter" in body
        assert "qr/image/" in body

    def test_invalid_destination_is_rejected(
        self, client: Client, user, settings, monkeypatch
    ):
        settings.ZIPLINE_URL = "https://links.example"
        settings.ZIPLINE_TOKEN = "test-token"
        called = {"n": 0}

        def create(*args, **kwargs):
            called["n"] += 1
            return {}

        monkeypatch.setattr("core.zipline.create_short_link", create)
        client.force_login(user)
        response = client.post(
            reverse("short_links"),
            {"destination": "not a url", "vanity": "", "note": ""},
        )
        assert response.status_code == 200
        assert called["n"] == 0
        from core.models import ShortLink

        assert ShortLink.objects.count() == 0

    def test_bad_vanity_is_rejected(self, client: Client, user, settings, monkeypatch):
        settings.ZIPLINE_URL = "https://links.example"
        settings.ZIPLINE_TOKEN = "test-token"
        monkeypatch.setattr(
            "core.zipline.create_short_link",
            lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("called")),
        )
        client.force_login(user)
        response = client.post(
            reverse("short_links"),
            {
                "destination": "https://example.com/page",
                "vanity": "has space",
                "note": "",
            },
        )
        assert response.status_code == 200
        assert "letters, numbers" in response.content.decode()
        from core.models import ShortLink

        assert ShortLink.objects.count() == 0

    def test_zipline_error_is_shown(self, client: Client, user, settings, monkeypatch):
        settings.ZIPLINE_URL = "https://links.example"
        settings.ZIPLINE_TOKEN = "test-token"
        from core.zipline import ZiplineError

        def create(*args, **kwargs):
            raise ZiplineError("That short name is already in use.")

        monkeypatch.setattr("core.zipline.create_short_link", create)
        client.force_login(user)
        response = client.post(
            reverse("short_links"),
            {
                "destination": "https://example.com/page",
                "vanity": "taken",
                "note": "note",
            },
        )
        assert response.status_code == 200
        assert "already in use" in response.content.decode()
        from core.models import ShortLink

        assert ShortLink.objects.count() == 0

    def test_refresh_failure_keeps_last_count(
        self, client: Client, user, settings, monkeypatch
    ):
        settings.ZIPLINE_URL = "https://links.example"
        settings.ZIPLINE_TOKEN = "test-token"
        from core.models import ShortLink
        from core.zipline import ZiplineError

        link = ShortLink.objects.create(
            zipline_id="zid-keep",
            code="Keep",
            destination="https://example.com/keep",
            short_url="https://links.example/go/Keep",
            views=4,
            created_by=user,
        )

        def listing():
            raise ZiplineError("Could not reach Zipline.")

        monkeypatch.setattr("core.zipline.list_short_links", listing)
        client.force_login(user)
        response = client.get(reverse("short_links"))
        body = response.content.decode()
        assert "could not be refreshed" in body
        assert "4" in body
        link.refresh_from_db()
        assert link.views == 4

    def test_unconfigured_cannot_create(self, client: Client, user, settings):
        settings.ZIPLINE_URL = ""
        settings.ZIPLINE_TOKEN = ""
        client.force_login(user)
        response = client.post(
            reverse("short_links"),
            {"destination": "https://example.com/page", "vanity": "", "note": ""},
        )
        assert response.status_code == 200
        assert "not configured" in response.content.decode()
        from core.models import ShortLink

        assert ShortLink.objects.count() == 0

    def test_list_short_links_is_cached_and_refresh_bypasses_cache(
        self, client: Client, user, settings, monkeypatch
    ):
        settings.ZIPLINE_URL = "https://links.example"
        settings.ZIPLINE_TOKEN = "test-token"
        from core.models import ShortLink

        link = ShortLink.objects.create(
            zipline_id="zid-cache",
            code="Cache",
            destination="https://example.com/cache",
            short_url="https://links.example/go/Cache",
            views=1,
            created_by=user,
        )
        calls = {"n": 0}

        def fake_list():
            calls["n"] += 1
            return [{"id": "zid-cache", "views": 10 * calls["n"]}]

        monkeypatch.setattr("core.zipline.list_short_links", fake_list)
        client.force_login(user)

        # First GET populates the cache.
        assert client.get(reverse("short_links")).status_code == 200
        assert calls["n"] == 1
        link.refresh_from_db()
        assert link.views == 10

        # Second GET serves from cache without calling Zipline again.
        assert client.get(reverse("short_links")).status_code == 200
        assert calls["n"] == 1

        # ?refresh=1 bypasses the cache and refreshes counts.
        assert client.get(f"{reverse('short_links')}?refresh=1").status_code == 200
        assert calls["n"] == 2
        link.refresh_from_db()
        assert link.views == 20

    def test_creating_short_link_invalidates_cache(
        self, client: Client, user, settings, monkeypatch
    ):
        settings.ZIPLINE_URL = "https://links.example"
        settings.ZIPLINE_TOKEN = "test-token"
        from core.models import ShortLink

        ShortLink.objects.create(
            zipline_id="zid-old",
            code="Old",
            destination="https://example.com/old",
            short_url="https://links.example/go/Old",
            views=2,
            created_by=user,
        )
        calls = {"n": 0}

        def fake_list():
            calls["n"] += 1
            return [{"id": "zid-old", "views": 2 + calls["n"]}]

        def fake_create(destination, vanity=""):
            return {
                "id": "zid-fresh",
                "code": "Fresh",
                "vanity": vanity,
                "url": "https://links.example/go/Fresh",
                "views": 0,
            }

        monkeypatch.setattr("core.zipline.list_short_links", fake_list)
        monkeypatch.setattr("core.zipline.create_short_link", fake_create)
        client.force_login(user)

        # Warm the cache.
        assert client.get(reverse("short_links")).status_code == 200
        assert calls["n"] == 1

        # Creating a short link invalidates the cached list.
        resp = client.post(
            reverse("short_links"),
            {"destination": "https://example.com/fresh", "vanity": "", "note": ""},
        )
        assert resp.status_code == 302
        assert client.get(resp.url).status_code == 200
        assert calls["n"] == 2


class TestZiplineClient:
    def test_list_accepts_a_bare_list_and_sends_the_raw_token(
        self, settings, monkeypatch
    ):
        settings.ZIPLINE_URL = "https://links.example"
        settings.ZIPLINE_TOKEN = "test-token"
        seen = {}

        class FakeResponse:
            status_code = 200
            content = b'[{"id": "a", "views": 2}]'

            def json(self):
                return [{"id": "a", "views": 2}]

        class FakeSession:
            headers = {
                "Accept": "application/json",
                "User-Agent": "Chrome/128.0.0.0",
            }

            def request(self, method, url, json=None, headers=None, timeout=0):
                seen["method"] = method
                seen["url"] = url
                seen["auth"] = (headers or {}).get("Authorization")
                seen["ua"] = self.headers.get("User-Agent")
                return FakeResponse()

        fake_session = FakeSession()
        monkeypatch.setattr("core.zipline._get_session", lambda: fake_session)
        from core.zipline import list_short_links

        assert list_short_links() == [{"id": "a", "views": 2}]
        assert seen["method"] == "GET"
        assert seen["url"] == "https://links.example/api/user/urls"
        assert seen["auth"] == "test-token"
        assert "Chrome" in seen["ua"]

    def test_get_session_reuses_keep_alive_session_with_browser_ua(self):
        from core.zipline import _get_session

        s1 = _get_session()
        s2 = _get_session()
        assert s1 is s2
        assert "Chrome" in s1.headers["User-Agent"]

    def test_list_accepts_a_page_object(self, settings, monkeypatch):
        settings.ZIPLINE_URL = "https://links.example"
        settings.ZIPLINE_TOKEN = "test-token"

        class FakeResponse:
            status_code = 200
            content = b'{"page": [{"id": "b", "views": 1}]}'

            def json(self):
                return {"page": [{"id": "b", "views": 1}]}

        class FakeSession:
            def request(self, *args, **kwargs):
                return FakeResponse()

        monkeypatch.setattr("core.zipline._get_session", lambda: FakeSession())
        from core.zipline import list_short_links

        assert list_short_links() == [{"id": "b", "views": 1}]

    def test_http_error_uses_zipline_message(self, settings, monkeypatch):
        settings.ZIPLINE_URL = "https://links.example"
        settings.ZIPLINE_TOKEN = "test-token"

        class FakeErrorResponse:
            status_code = 400
            content = b'{"message": "Vanity taken"}'

            def json(self):
                return {"message": "Vanity taken"}

        class FakeSession:
            def request(self, *args, **kwargs):
                return FakeErrorResponse()

        monkeypatch.setattr("core.zipline._get_session", lambda: FakeSession())
        from core.zipline import ZiplineError, create_short_link

        with pytest.raises(ZiplineError, match="Vanity taken"):
            create_short_link("https://example.com/page", "taken")


def test_detail_response_reuses_job_for_ask_ember(rf, django_assert_num_queries):
    from types import SimpleNamespace
    from uuid import uuid4

    from django.template.response import TemplateResponse
    from django.urls import resolve

    from core.context_processors import (
        AskEmberJobMiddleware,
        _ask_ember_file_for_request,
    )

    job = SimpleNamespace(pk=uuid4(), name="Bulletin", owner_id=42)
    request = rf.get(reverse("jobs:detail", kwargs={"pk": job.pk}))
    request.user = SimpleNamespace(pk=42, is_staff=False)
    request.resolver_match = resolve(request.path)
    response = TemplateResponse(request, "jobs/job_detail.html", {"job": job})
    with django_assert_num_queries(0):
        AskEmberJobMiddleware(lambda req: response).process_template_response(
            request, response
        )
        assert _ask_ember_file_for_request(request, request.resolver_match) == job.name
