import pytest
from django.core.cache import cache

TEST_PRINTOPS_API_TOKEN = "test-printops-token"


@pytest.fixture(autouse=True)
def isolated_media_root(settings, tmp_path):
    """Keep tests off the real media disk so job files are never deleted."""
    settings.MEDIA_ROOT = str(tmp_path)


@pytest.fixture(autouse=True)
def printops_api_token(settings):
    """Deterministic bearer token for Ninja /api tests (not the live secret)."""
    settings.PRINTOPS_API_TOKEN = TEST_PRINTOPS_API_TOKEN


@pytest.fixture
def api_auth_headers():
    return {"HTTP_AUTHORIZATION": f"Bearer {TEST_PRINTOPS_API_TOKEN}"}


def catalog_entry(
    *,
    catalog_id,
    name,
    ppd_type="CoatedMatteOffset",
    weight_gsm=118,
    weight_bucket="106_135",
    print_size="13x19",
    dimension="936.0 1368.0",
    media_color="White",
    media_type="Paper",
):
    return {
        "id": int(catalog_id),
        "name": name,
        "UniqueName": f"{name}_",
        "MediaType": media_type,
        "MediaColorName": media_color,
        "Weight": f"{weight_gsm:.2f}",
        "Dimension": dimension,
        "TrayNo": "",
        "ppd_settings": {
            "EFPCMID": str(catalog_id),
            "EFPCName": name,
            "EFMediaType": ppd_type,
            "EFMediaWeight": weight_bucket,
            "EFMediaColor": media_color,
            "EFPrintSize": print_size,
        },
    }


@pytest.fixture
def fiery_catalog():
    return [
        catalog_entry(
            catalog_id=123691,
            name="13x19_118gsm_Text_080#_Satin",
            ppd_type="CoatedMatteOffset",
            weight_gsm=118,
            weight_bucket="106_135",
            print_size="13x19",
            dimension="936.0 1368.0",
        ),
        catalog_entry(
            catalog_id=11,
            name="13x19_146gsm_Text_100#_Satin",
            ppd_type="CoatedMatteOffset",
            weight_gsm=146,
            weight_bucket="136_176",
            print_size="13x19",
            dimension="936.0 1368.0",
        ),
        catalog_entry(
            catalog_id=82442,
            name="13x19_270gsm_Cover_100#_Satin_13x19",
            ppd_type="CoatedMatteOffset",
            weight_gsm=270,
            weight_bucket="257_300",
            print_size="13x19",
            dimension="936.0 1368.0",
        ),
        catalog_entry(
            catalog_id=1005,
            name="8.5x11_270gsm_Cover_100#_Gloss",
            ppd_type="CoatedGlossOffset",
            weight_gsm=270,
            weight_bucket="257_300",
            print_size="Letter",
            dimension="612.0 792.0",
        ),
    ]


@pytest.fixture
def patched_fiery_catalog(monkeypatch, fiery_catalog):
    cache.clear()
    monkeypatch.setattr(
        "apps.estimates.paper_catalog.fetch_paper_catalog",
        lambda client=None: fiery_catalog,
    )
    return fiery_catalog


@pytest.fixture
def legacy_active_stocks(db, django_db_setup, django_db_blocker):
    """Temporarily make seeded legacy stocks active for old tests.

    The real model constraint/migration keeps unmapped stocks inactive. Tests
    that exercise older flows which assumed all 30 seeded stocks were active
    opt in to this fixture with synthetic test-only pcmids.
    """
    from django.db.models import Value
    from django.db.models.functions import Concat

    from apps.estimates.models import PaperStock

    with django_db_blocker.unblock():
        PaperStock.objects.filter(fiery_pcmid="").update(
            fiery_pcmid=Concat(Value("test-"), "key"),
            needs_manual_mapping=False,
        )
        PaperStock.objects.update(active=True)


@pytest.fixture
def user(db, django_user_model):
    return django_user_model.objects.create_user(
        username="testuser",
        email="test@example.com",
        password="testpass123",
    )
