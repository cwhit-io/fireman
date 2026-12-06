import uuid

import pytest
from django.core.files.base import ContentFile
from django.test import override_settings

from apps.jobs.models import PrintJob

pytestmark = pytest.mark.django_db

TOKEN = "test-printops-token"
AUTH = {"HTTP_AUTHORIZATION": f"Bearer {TOKEN}"}


@pytest.fixture
def media(tmp_path):
    with override_settings(MEDIA_ROOT=str(tmp_path), PRINTOPS_API_TOKEN=TOKEN):
        yield tmp_path


def test_returns_absolute_path_to_original_file(client, media):
    job = PrintJob.objects.create(name="poster.pdf")
    job.file.save("poster.pdf", ContentFile(b"%PDF-1.4 test"), save=True)

    response = client.get(f"/api/jobs/{job.pk}/file", **AUTH)

    assert response.status_code == 200
    data = response.json()
    assert data["id"] == str(job.pk)
    assert data["name"] == "poster.pdf"
    assert data["original_file_path"] == job.file.path
    assert data["original_file_path"].startswith(str(media))
    with open(data["original_file_path"], "rb") as fh:
        assert fh.read() == b"%PDF-1.4 test"


def test_requires_the_printops_token(client, media):
    job = PrintJob.objects.create(name="poster.pdf")
    job.file.save("poster.pdf", ContentFile(b"%PDF-1.4"), save=True)

    response = client.get(f"/api/jobs/{job.pk}/file")

    assert response.status_code == 401


def test_unknown_job_is_404(client, media):
    response = client.get(f"/api/jobs/{uuid.uuid4()}/file", **AUTH)

    assert response.status_code == 404


def test_missing_file_on_disk_is_404(client, media):
    job = PrintJob.objects.create(name="gone.pdf")
    job.file.save("gone.pdf", ContentFile(b"%PDF-1.4"), save=True)
    job.file.storage.delete(job.file.name)

    response = client.get(f"/api/jobs/{job.pk}/file", **AUTH)

    assert response.status_code == 404
