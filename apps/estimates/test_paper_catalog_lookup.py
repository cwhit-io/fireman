"""Fiery paper catalog lookup/admin linking, pcmid enforcement, and send refusal."""

import json
from dataclasses import replace
from decimal import Decimal
from io import StringIO

import pytest
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import override_settings
from django.urls import reverse

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.estimates.paper_catalog import (
    apply_catalog_entry,
    cache_paper_catalog,
    catalog_coverage,
    catalog_entry_collisions,
    parse_catalog_entry,
    search_catalog_entries,
    sync_paper_catalog,
)
from apps.impose.jobspec import JobSpecError, resolve_option_job_spec
from apps.impose.models import Product
from apps.impose.options import derive_options
from apps.routing.fiery_api import (
    FieryValidationError,
    map_job_spec_to_fiery_attributes,
)
from apps.routing.services import send_to_fiery_api

pytestmark = pytest.mark.django_db


def _login(client, django_user_model, username="catalog-admin"):
    staff = django_user_model.objects.create_superuser(
        username, f"{username}@example.com", "pw-test-123"
    )
    client.force_login(staff)
    return staff


def _stock_post(**overrides):
    data = {
        "key": "catalog-admin-stock",
        "name": "Catalog Admin Stock",
        "kind": "sheet",
        "active": "on",
        "core": "",
        "catalog_entry": "123691",
        "cmp_item": "CMP-1",
        "carton": "1000",
        "price_per_m": "50.00",
        "notes": "",
        "duplex": "auto",
        "color_mode": "auto",
        "finishing": "",
        "fiery_preset_id": "",
        "printer_queue": "fiery_hold",
        "hold": "on",
        "fiery_options": "{}",
        "extra_lpr_options": "",
    }
    data.update(overrides)
    return data


def _profile_for_sheet(name, width, height):
    return CutterProfile.objects.create(
        name=name,
        sheet_width=width,
        sheet_height=height,
        cut_width=Decimal("288"),
        cut_height=Decimal("432"),
        bleed=Decimal("0"),
        columns=2,
        rows=2,
    )


def test_model_validation_and_constraint_require_pcmid_for_active_stock():
    stock = PaperStock(
        key="unmapped-active",
        name="Unmapped active",
        kind=PaperStock.Kind.SHEET,
        active=True,
        sheet_width=Decimal("936"),
        sheet_height=Decimal("1368"),
    )
    with pytest.raises(ValidationError) as exc_info:
        stock.full_clean()
    assert "fiery_pcmid" in exc_info.value.message_dict

    inactive = PaperStock(
        key="unmapped-inactive",
        name="Unmapped inactive",
        kind=PaperStock.Kind.SHEET,
        active=False,
        sheet_width=Decimal("936"),
        sheet_height=Decimal("1368"),
    )
    inactive.full_clean()
    inactive.save()
    assert inactive.pk

    with pytest.raises(IntegrityError), transaction.atomic():
        PaperStock.objects.create(
            key="db-constraint-active-unmapped",
            name="DB constraint",
            kind=PaperStock.Kind.SHEET,
            active=True,
            sheet_width=Decimal("936"),
            sheet_height=Decimal("1368"),
        )

    mapped = PaperStock(
        key="mapped-active",
        name="Mapped active",
        kind=PaperStock.Kind.SHEET,
        active=True,
        fiery_pcmid="123691",
        sheet_width=Decimal("936"),
        sheet_height=Decimal("1368"),
    )
    mapped.full_clean()
    mapped.save()


def test_catalog_search_matches_pcmid_name_dimension_weight_type_and_color(
    fiery_catalog,
):
    def keys(**kwargs):
        return {
            entry.pcmid
            for entry in search_catalog_entries(catalog=fiery_catalog, **kwargs)
        }

    assert "123691" in keys(query="123691")
    assert "123691" in keys(query="13x19 satin 080")
    assert "1005" in keys(query="letter gloss")
    assert "123691" in keys(dimension="936")
    assert "1005" in keys(weight="270")
    assert "1005" in keys(media_type="CoatedGlossOffset")
    assert "82442" in keys(media_color="White")
    assert keys(pcmid="123691") == {"123691"}
    assert "123691" not in keys(query="does-not-exist")


def test_apply_catalog_entry_populates_press_fields_dims_and_raw_ppd():
    stock = PaperStock.objects.create(
        key="apply-catalog-entry",
        name="Local name",
        kind=PaperStock.Kind.SHEET,
        active=False,
        cmp_item="LOCAL-CMP",
        carton=500,
        price_per_m=Decimal("42.00"),
        core=True,
        notes="keep me",
        sheet_width=Decimal("936"),
        sheet_height=Decimal("1368"),
        duplex=PaperStock.Duplex.DUPLEX_LONG,
        color_mode=PaperStock.ColorMode.COLOR,
    )
    raw = {
        "id": 1005,
        "name": "8.5x11_270gsm_Cover_100#_Gloss",
        "Weight": "270.00",
        "Dimension": "792.0 612.0",  # reversed orientation
        "ppd_settings": {
            "EFPCMID": "1005",
            "EFPCName": "8.5x11_270gsm_Cover_100#_Gloss",
            "EFMediaType": "CoatedGlossOffset",
            "EFMediaWeight": "257_300",
            "EFMediaColor": "White",
            "EFPrintSize": "Letter",
        },
    }
    entry = parse_catalog_entry(raw)
    apply_catalog_entry(stock, entry, activate=True, save=True)
    stock.refresh_from_db()

    assert stock.active is True
    assert stock.fiery_pcmid == "1005"
    assert stock.fiery_catalog_name == "8.5x11_270gsm_Cover_100#_Gloss"
    assert stock.fiery_media_type == "CoatedGlossOffset"
    assert stock.fiery_media_weight == "257_300"
    assert stock.fiery_weight_gsm == Decimal("270.00")
    assert stock.fiery_media_color == "White"
    assert stock.fiery_print_size == "Letter"
    assert stock.fiery_dimension == "792.0 612.0"
    assert stock.fiery_ppd_settings["EFPCMID"] == "1005"
    assert stock.fiery_ppd_settings["EFMediaType"] == "CoatedGlossOffset"
    assert stock.fiery_synced_at is not None
    assert stock.needs_manual_mapping is False
    # Orientation-normalized catalog Dimension is authoritative.
    assert stock.sheet_width == Decimal("612.000")
    assert stock.sheet_height == Decimal("792.000")
    # Local identity, pricing, notes, and print preset are untouched.
    assert stock.name == "Local name"
    assert stock.cmp_item == "LOCAL-CMP"
    assert stock.carton == 500
    assert stock.price_per_m == Decimal("42.00")
    assert stock.core is True
    assert stock.notes == "keep me"
    assert stock.duplex == PaperStock.Duplex.DUPLEX_LONG
    assert stock.color_mode == PaperStock.ColorMode.COLOR


def test_admin_catalog_lookup_search_and_create_from_catalog(
    client, django_user_model, patched_fiery_catalog
):
    _login(client, django_user_model)
    changelist = client.get(reverse("admin:estimates_paperstock_changelist"))
    assert changelist.status_code == 200
    assert "Create from Fiery catalog" in changelist.content.decode()

    lookup_url = reverse("admin:estimates_paperstock_catalog_lookup")
    response = client.get(lookup_url, {"q": "270gsm"})
    assert response.status_code == 200
    html = response.content.decode()
    assert "13x19_270gsm_Cover_100#_Satin_13x19" in html
    assert "8.5x11_270gsm_Cover_100#_Gloss" in html
    assert "13x19_118gsm_Text_080#_Satin" not in html
    assert "?catalog=1005" in html

    search_url = reverse("admin:estimates_paperstock_catalog_search")
    payload = client.get(
        search_url, {"media_type": "CoatedGlossOffset", "media_color": "White"}
    ).json()
    assert payload["ok"] is True
    assert [entry["pcmid"] for entry in payload["entries"]] == ["1005"]
    payload = client.get(search_url, {"q": "123691"}).json()
    assert payload["count"] == 1
    assert payload["entries"][0]["pcmid"] == "123691"

    # "Create from Fiery catalog" prefill carries the catalog press fields and
    # sheet dimensions but leaves local pricing blank.
    response = client.get(
        reverse("admin:estimates_paperstock_add"), {"catalog": "123691"}
    )
    assert response.status_code == 200
    html = response.content.decode()
    assert "Creating a new PaperStock from Fiery catalog entry" in html
    form = response.context["adminform"].form
    assert form.initial["catalog_entry"] == "123691"
    assert form.initial["fiery_pcmid"] == "123691"
    assert form.initial["name"] == "13x19_118gsm_Text_080#_Satin"
    assert form.initial["sheet_width"] == "13"
    assert form.initial["sheet_height"] == "19"
    assert form.initial.get("price_per_m") in (None, "")

    response = client.post(
        reverse("admin:estimates_paperstock_add"),
        _stock_post(
            key="created-from-catalog",
            name="Created from catalog",
            catalog_entry="123691",
            price_per_m="73.27",
        ),
    )
    assert response.status_code == 302
    stock = PaperStock.objects.get(key="created-from-catalog")
    assert stock.fiery_pcmid == "123691"
    assert stock.fiery_media_type == "CoatedMatteOffset"
    assert stock.fiery_media_weight == "106_135"
    assert stock.fiery_weight_gsm == Decimal("118.00")
    assert stock.fiery_media_color == "White"
    assert stock.fiery_print_size == "13x19"
    assert stock.fiery_dimension == "936.0 1368.0"
    assert stock.fiery_ppd_settings["EFPCMID"] == "123691"
    assert stock.sheet_width == Decimal("936.000")
    assert stock.sheet_height == Decimal("1368.000")
    assert stock.price_per_m == Decimal("73.27")
    assert stock.active is True


def test_admin_relink_preserves_local_pricing_and_warns_on_pcmid_collision(
    client, django_user_model, patched_fiery_catalog
):
    _login(client, django_user_model)
    client.post(
        reverse("admin:estimates_paperstock_add"),
        _stock_post(
            key="collision-a",
            name="Collision A",
            catalog_entry="123691",
            price_per_m="11.11",
        ),
    )
    client.post(
        reverse("admin:estimates_paperstock_add"),
        _stock_post(
            key="collision-b",
            name="Collision B",
            catalog_entry="11",
            price_per_m="22.22",
        ),
    )
    stock_b = PaperStock.objects.get(key="collision-b")
    assert stock_b.fiery_pcmid == "11"
    assert stock_b.price_per_m == Decimal("22.22")

    response = client.post(
        reverse("admin:estimates_paperstock_change", args=[stock_b.pk]),
        _stock_post(
            key=stock_b.key,
            name=stock_b.name,
            catalog_entry="123691",
            price_per_m="33.33",
        ),
        follow=True,
    )
    assert response.status_code == 200
    body = response.content.decode()
    assert "Collision warning" in body
    assert "Collision A" in body
    stock_b.refresh_from_db()
    assert stock_b.fiery_pcmid == "123691"
    assert stock_b.fiery_catalog_name == "13x19_118gsm_Text_080#_Satin"
    assert stock_b.fiery_ppd_settings["EFPCMID"] == "123691"
    assert stock_b.price_per_m == Decimal("33.33")
    stock_a = PaperStock.objects.get(key="collision-a")
    assert stock_a.price_per_m == Decimal("11.11")
    collision_keys = {
        s.key for s in catalog_entry_collisions("123691", exclude_pk=stock_b.pk)
    }
    assert {"collision-a", "13x19-80-blazer-text"} <= collision_keys

    # Change page shows the current mapping and collision warning.
    response = client.get(
        reverse("admin:estimates_paperstock_change", args=[stock_b.pk])
    )
    html = response.content.decode()
    assert "Current Fiery mapping" in html
    assert "123691" in html
    assert "Collision warning" in html


def test_admin_catalog_unavailable_returns_clear_error_and_no_500(
    client, django_user_model, monkeypatch
):
    _login(client, django_user_model)
    cache.clear()

    def fail_catalog(client=None):
        raise RuntimeError("fiery offline")

    monkeypatch.setattr(
        "apps.estimates.paper_catalog.fetch_paper_catalog", fail_catalog
    )
    add_url = reverse("admin:estimates_paperstock_add")
    response = client.get(add_url)
    assert response.status_code == 200
    assert "Fiery paper catalog unavailable" in response.content.decode()

    lookup_url = reverse("admin:estimates_paperstock_catalog_lookup")
    response = client.get(lookup_url)
    assert response.status_code == 200
    assert "Fiery paper catalog unavailable" in response.content.decode()

    search_url = reverse("admin:estimates_paperstock_catalog_search")
    response = client.get(search_url, {"q": "13x19"})
    assert response.status_code == 503
    assert response.json()["ok"] is False
    assert "unavailable" in response.json()["error"]

    # Local edits on an already-linked stock still save while press is offline.
    stock = PaperStock.objects.get(key="13x19-80-blazer-text")
    response = client.post(
        reverse("admin:estimates_paperstock_change", args=[stock.pk]),
        _stock_post(
            key=stock.key,
            name=stock.name,
            price_per_m="77.77",
            catalog_entry="",
        ),
    )
    assert response.status_code == 302
    stock.refresh_from_db()
    assert stock.price_per_m == Decimal("77.77")
    assert stock.fiery_pcmid == "123691"

    # A cached catalog is used as fallback when the live press is offline.
    cache_paper_catalog(
        [
            {
                "id": 123691,
                "name": "13x19_118gsm_Text_080#_Satin",
                "Weight": "118.00",
                "Dimension": "936.0 1368.0",
                "ppd_settings": {
                    "EFPCMID": "123691",
                    "EFMediaType": "CoatedMatteOffset",
                    "EFMediaWeight": "106_135",
                    "EFMediaColor": "White",
                    "EFPrintSize": "13x19",
                },
            }
        ]
    )
    response = client.get(add_url)
    assert response.status_code == 200
    body = response.content.decode()
    assert "Fiery paper catalog unavailable" not in body
    assert "13x19_118gsm_Text_080#_Satin" in body
    cache.clear()


def test_sync_links_refreshes_and_coverage_reports_unmapped(fiery_catalog):
    target = PaperStock.objects.get(key="13x19-80-blazer-text")
    PaperStock.objects.filter(pk=target.pk).update(
        fiery_pcmid="",
        fiery_catalog_name="",
        fiery_media_type="",
        fiery_media_weight="",
        fiery_weight_gsm=None,
        fiery_media_color="",
        fiery_print_size="",
        fiery_dimension="",
        fiery_ppd_settings={},
        fiery_synced_at=None,
        active=False,
        needs_manual_mapping=True,
    )
    target.refresh_from_db()
    unmatched = PaperStock.objects.get(key="13x19-100-platinum-silk-cover")
    unmatched.fiery_pcmid = ""
    unmatched.active = False
    unmatched.needs_manual_mapping = True
    unmatched.save(update_fields=["fiery_pcmid", "active", "needs_manual_mapping"])
    result = sync_paper_catalog(catalog=fiery_catalog)
    assert "13x19-80-blazer-text" in result["updated"]
    target.refresh_from_db()
    assert target.fiery_pcmid == "123691"
    assert target.fiery_ppd_settings["EFPCMID"] == "123691"
    assert target.active is True
    assert target.needs_manual_mapping is False
    # Unmatched local stocks stay inactive and marked for manual mapping.
    unmatched.refresh_from_db()
    assert unmatched.active is False
    assert unmatched.fiery_pcmid == ""
    assert unmatched.needs_manual_mapping is True

    # Existing linked stocks are refreshed from the current catalog payload.
    PaperStock.objects.filter(pk=target.pk).update(fiery_catalog_name="stale")
    refreshed_result = sync_paper_catalog(catalog=fiery_catalog)
    assert "13x19-80-blazer-text" in refreshed_result["updated"]
    target.refresh_from_db()
    assert target.fiery_catalog_name == "13x19_118gsm_Text_080#_Satin"

    # A manually linked stock whose identity heuristics do not match is still
    # refreshed by pcmid when the catalog changes.
    PaperStock.objects.filter(key="13x19-60-omnilux").update(
        fiery_pcmid="1005",
        fiery_catalog_name="stale-manual",
        active=True,
        needs_manual_mapping=False,
    )
    manual_result = sync_paper_catalog(catalog=fiery_catalog)
    assert "13x19-60-omnilux" in manual_result["refreshed"]
    manual = PaperStock.objects.get(key="13x19-60-omnilux")
    assert manual.fiery_catalog_name == "8.5x11_270gsm_Cover_100#_Gloss"
    assert manual.sheet_width == Decimal("612.000")
    assert manual.sheet_height == Decimal("792.000")

    coverage = catalog_coverage()
    assert coverage["total"] == 17
    assert coverage["active_unmapped_count"] == 0
    assert coverage["mapped_count"] == sum(
        1 for row in PaperStock.objects.all() if row.fiery_pcmid
    )
    out = StringIO()
    call_command("paper_catalog_coverage", "--json", stdout=out)
    payload = json.loads(out.getvalue())
    assert payload["active_unmapped_count"] == 0
    assert payload["unmapped_count"] == len(payload["unmapped"])


def test_catalog_sheet_dims_control_cutter_profile_pairing():
    stock = PaperStock.objects.create(
        key="pairing-stock",
        name="Pairing stock",
        kind=PaperStock.Kind.SHEET,
        active=False,
        sheet_width=Decimal("936"),
        sheet_height=Decimal("1368"),
    )
    product = Product.objects.create(
        name="Pairing product",
        final_width=Decimal("288"),
        final_height=Decimal("432"),
    )
    profile_13x19 = _profile_for_sheet("Pairing 13x19", Decimal("936"), Decimal("1368"))
    profile_letter = _profile_for_sheet(
        "Pairing Letter", Decimal("612"), Decimal("792")
    )
    entry = parse_catalog_entry(
        {
            "id": 1005,
            "name": "8.5x11_270gsm_Cover_100#_Gloss",
            "Weight": "270.00",
            "Dimension": "612.0 792.0",
            "ppd_settings": {"EFPCMID": "1005"},
        }
    )
    apply_catalog_entry(stock, entry, activate=True, save=True)
    stock.refresh_from_db()
    assert stock.sheet_width == Decimal("612.000")
    options = derive_options(product)
    assert any(
        option.cutter_profile_id == profile_letter.pk
        and option.paper_stock_key == "pairing-stock"
        for option in options
    )
    assert not any(
        option.cutter_profile_id == profile_13x19.pk
        and option.paper_stock_key == "pairing-stock"
        for option in options
    )


def test_jobspec_and_send_refuse_unmapped_stock_and_map_catalog_media():
    profile = _profile_for_sheet(
        "Send refusal Profile", Decimal("936"), Decimal("1368")
    )
    unmapped = PaperStock.objects.create(
        key="test-unmapped-send-stock",
        name="Unmapped send test",
        kind=PaperStock.Kind.SHEET,
        active=False,
        needs_manual_mapping=True,
        sheet_width=Decimal("936"),
        sheet_height=Decimal("1368"),
    )
    assert unmapped.fiery_pcmid == ""
    with pytest.raises(JobSpecError, match="pcmid"):
        resolve_option_job_spec(cutter_profile=profile, paper_stock=unmapped)

    mapped = PaperStock.objects.get(key="13x19-80-blazer-text")
    mapped.duplex = PaperStock.Duplex.DUPLEX_LONG
    mapped.color_mode = PaperStock.ColorMode.COLOR
    mapped.finishing = "trim"
    mapped.save()
    spec = resolve_option_job_spec(cutter_profile=profile, paper_stock=mapped)
    attrs, _warnings = map_job_spec_to_fiery_attributes(spec)
    assert attrs["pcmid"] == "123691"
    assert attrs["EFMediaType"] == "CoatedMatteOffset"
    assert attrs["EFMediaWeight"] == "106_135"
    assert attrs["EFMediaColor"] == "White"
    assert attrs["EFPrintSize"] == "13x19"
    assert attrs["EFDuplex"] == "TopTop"
    assert attrs["EFColorMode"] == "CMYK"

    # Fiery v4 validation still accepts the mapping for valid catalog values.
    properties = [
        {"id": "EFMediaType", "values": ["CoatedMatteOffset", "Plain"]},
        {"id": "EFMediaWeight", "values": ["106_135", "136_176"]},
        {"id": "EFMediaColor", "values": ["White"]},
        {"id": "EFPrintSize", "values": ["13x19"]},
    ]
    resolve_option_job_spec(
        cutter_profile=profile, paper_stock=mapped, fiery_properties=properties
    )

    bad_spec = replace(spec, media=replace(spec.media, pcmid=""))
    with pytest.raises(FieryValidationError, match="pcmid"):
        map_job_spec_to_fiery_attributes(bad_spec)
    with pytest.raises(FieryValidationError, match="pcmid"):
        send_to_fiery_api("missing.pdf", None, dry_run=True, job_spec=bad_spec)

    with override_settings():
        result = send_to_fiery_api("missing.pdf", None, dry_run=True, job_spec=spec)
    assert result["dry_run"] is True
    assert result["pcmid"] == "123691"
