import pytest
from django.urls import reverse

from apps.cutter.models import CutterProfile
from apps.impose.barcode import BARCODE_BLOCK_HEIGHT_PT, BARCODE_BLOCK_WIDTH_PT

pytestmark = pytest.mark.django_db


class TestCutterProfileModel:
    def test_str(self):
        p = CutterProfile.objects.create(name="BC Standard", duplo_code="BC001")
        assert str(p) == "BC Standard [BC001]"

    def test_default_active(self):
        p = CutterProfile.objects.create(name="Default", duplo_code="001")
        assert p.active is True

    def test_barcode_dimensions_default(self):
        p = CutterProfile.objects.create(name="Barcode Dims", duplo_code="001")
        assert float(p.barcode_width) == pytest.approx(
            BARCODE_BLOCK_WIDTH_PT, abs=0.001
        )
        assert float(p.barcode_height) == pytest.approx(
            BARCODE_BLOCK_HEIGHT_PT, abs=0.001
        )

    def test_barcode_position_optional(self):
        p = CutterProfile.objects.create(name="Barcode Pos", duplo_code="001")
        assert p.barcode_x is None
        assert p.barcode_y is None

    def test_ordering_by_name(self):
        CutterProfile.objects.create(name="Zzz", duplo_code="099")
        CutterProfile.objects.create(name="Aaa", duplo_code="002")
        names = list(CutterProfile.objects.values_list("name", flat=True))
        assert names == sorted(names)


class TestRetiredCutterRoutes:
    def test_list_redirects_to_home(self, client):
        response = client.get(reverse("cutter:list"))
        assert response.status_code == 302
        assert response["Location"] == "/"

    def test_create_redirects_to_home(self, client):
        response = client.get(reverse("cutter:create"))
        assert response.status_code == 302
        assert response["Location"] == "/"

    def test_edit_redirects_to_home(self, client):
        profile = CutterProfile.objects.create(name="Existing", duplo_code="010")
        response = client.get(reverse("cutter:edit", kwargs={"pk": profile.pk}))
        assert response.status_code == 302
        assert response["Location"] == "/"

    def test_delete_redirects_to_home(self, client):
        profile = CutterProfile.objects.create(name="Existing", duplo_code="010")
        response = client.get(reverse("cutter:delete", kwargs={"pk": profile.pk}))
        assert response.status_code == 302
        assert response["Location"] == "/"

    def test_barcode_view_for_profile(self, client):
        profile = CutterProfile.objects.create(name="No Tif", duplo_code="99999")
        response = client.get(reverse("cutter:barcode", kwargs={"pk": profile.pk}))
        assert response.status_code == 404


@pytest.mark.django_db
class TestCutterProfileApi:
    def test_list_and_create_profiles(self, client, api_auth_headers):
        CutterProfile.objects.create(name="Active Profile", duplo_code="003")
        response = client.get("/api/cutter/profiles", **api_auth_headers)
        assert response.status_code == 200
        names = [row["name"] for row in response.json()]
        assert "Active Profile" in names

        response = client.post(
            "/api/cutter/profiles",
            {"name": "API Profile", "duplo_code": "077", "notes": "via API"},
            content_type="application/json",
            **api_auth_headers,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["name"] == "API Profile"
        assert body["duplo_code"] == "077"
        assert CutterProfile.objects.filter(name="API Profile").exists()
