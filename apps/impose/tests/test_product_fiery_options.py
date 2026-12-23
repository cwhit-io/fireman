"""Tests for Product.fiery_options: admin dropdowns, JobSpec merge, and Fiery submit."""

from __future__ import annotations

from decimal import Decimal
from unittest import mock

import pytest
import requests
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.urls import reverse

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import Product
from apps.impose.options import resolve_product_job_spec
from apps.jobs.models import PrintJob
from apps.routing.fiery_api import FieryClient, map_job_spec_to_fiery_attributes
from apps.routing.fiery_options import PRODUCT_FIERY_OPTION_SECTIONS
from apps.routing.properties import PROPERTIES_CACHE_KEY
from apps.routing.services import _build_lpr_command, build_cups_preset_from_spec


def _make_letter_stock(**overrides) -> PaperStock:
    defaults = {
        "key": "letter-60-test",
        "name": "8.5×11 60# Plain Test",
        "kind": PaperStock.Kind.SHEET,
        "active": True,
        "sheet_width": Decimal("612.000"),
        "sheet_height": Decimal("792.000"),
        "duplex": PaperStock.Duplex.SIMPLEX,
        "color_mode": PaperStock.ColorMode.COLOR,
        "fiery_pcmid": "55386",
        "fiery_media_type": "Plain",
        "fiery_media_weight": "81_91",
        "fiery_print_size": "Letter",
        "fiery_options": {"EFPageDelivery": "SameOrderFaceUp"},
    }
    defaults.update(overrides)
    return PaperStock.objects.create(**defaults)


@pytest.mark.django_db
class TestProductFieryOptionsFlow:
    def test_sheet_only_product_forces_punch_and_staple_into_jobspec_and_fiery(
        self, tmp_path
    ):
        stock = _make_letter_stock()
        product = Product.objects.create(
            name="8.5 × 11 in 3-Hole Punched & Stapled",
            final_width=Decimal("612.000"),
            final_height=Decimal("792.000"),
            default_paper_stock=stock,
            fiery_options={
                "EFStapler": "1UpLeftS",
                "EFPunchEdge": "Left",
                "EFPunchHoleType": "3Even",
            },
        )

        spec = resolve_product_job_spec(product, None, stock, validate_fiery=False)
        assert spec.print.fiery_options["EFStapler"] == "1UpLeftS"
        assert spec.print.fiery_options["EFPunchEdge"] == "Left"
        assert spec.print.fiery_options["EFPunchHoleType"] == "3Even"
        # PaperStock options that Product didn't override are preserved.
        assert spec.print.fiery_options["EFPageDelivery"] == "SameOrderFaceUp"

        attrs, warnings = map_job_spec_to_fiery_attributes(spec)
        assert attrs["EFStapler"] == "1UpLeftS"
        assert attrs["EFPunchEdge"] == "Left"
        assert attrs["EFPunchHoleType"] == "3Even"
        assert attrs["pcmid"] == "55386"
        assert not any("EFStapler" in w or "EFPunch" in w for w in warnings)

        # Verify wire payload sent to Fiery REST API v5.
        pdf = tmp_path / "handout.pdf"
        pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
        captured = {}

        def fake_request(method, url, **kwargs):
            captured["data"] = kwargs["data"]
            resp = mock.MagicMock(spec=requests.Response)
            resp.status_code = 200
            resp.headers = {}
            resp.content = b"{}"
            resp.json.return_value = {
                "data": {
                    "item": {
                        "id": "A00244361.TEST.1",
                        "status": "spooling",
                        "queue": "hold",
                    }
                }
            }
            return resp

        session = mock.MagicMock(spec=requests.Session)
        session.cookies = requests.cookies.RequestsCookieJar()
        session.request.side_effect = fake_request
        client = FieryClient("10.10.96.103", session=session)
        client.submit_pdf_to_hold(pdf, title="Handout", attributes=attrs)

        assert captured["data"]["attributes[EFStapler]"] == "1UpLeftS"
        assert captured["data"]["attributes[EFPunchEdge]"] == "Left"
        assert captured["data"]["attributes[EFPunchHoleType]"] == "3Even"
        assert captured["data"]["pcmid"] == "55386"

        # Verify CUPS/LPR fallback also emits the forced options.
        cups_preset = build_cups_preset_from_spec(spec)
        cmd = _build_lpr_command(cups_preset, str(pdf), title="Handout")
        assert "EFStapler=1UpLeftS" in cmd
        assert "EFPunchEdge=Left" in cmd
        assert "EFPunchHoleType=3Even" in cmd

    def test_product_overrides_stock_duplex_color_and_fiery_option_on_cutter_product(
        self,
    ):
        stock = _make_letter_stock(
            key="13x19-satin-test",
            name="13×19 Satin Test",
            sheet_width=Decimal("936.000"),
            sheet_height=Decimal("1368.000"),
            duplex=PaperStock.Duplex.DUPLEX_LONG,
            color_mode=PaperStock.ColorMode.COLOR,
            fiery_pcmid="11",
            fiery_print_size="13x19",
            fiery_options={"EFPageDelivery": "SameOrderFaceUp"},
        )
        profile = CutterProfile.objects.create(
            name="Test 8.5x11 2up",
            cut_width=Decimal("612.000"),
            cut_height=Decimal("792.000"),
            sheet_width=Decimal("936.000"),
            sheet_height=Decimal("1368.000"),
            columns=1,
            rows=1,
        )
        product = Product.objects.create(
            name="8.5 × 11 in B&W Flip-Edge",
            final_width=Decimal("612.000"),
            final_height=Decimal("792.000"),
            default_cutter_profile=profile,
            default_paper_stock=stock,
            fiery_options={
                "EFDuplex": "TopBottom",
                "EFColorMode": "Grayscale",
                "EFPageDelivery": "SameOrderFaceDown",
                "EFFold": "HalfFold",
            },
        )

        spec = resolve_product_job_spec(product, profile, stock, validate_fiery=False)
        assert spec.print.duplex == "duplex_short"
        assert spec.print.color_mode == "bw"
        attrs, _ = map_job_spec_to_fiery_attributes(spec)
        assert attrs["EFDuplex"] == "TopBottom"
        assert attrs["EFColorMode"] == "Grayscale"
        assert attrs["EFPageDelivery"] == "SameOrderFaceDown"
        assert attrs["EFFold"] == "HalfFold"

    def test_resend_preserves_forced_short_edge_duplex_and_finishing(
        self, client, django_user_model, monkeypatch
    ):
        staff = django_user_model.objects.create_user(
            username="staff_finishing", password="pw", is_staff=True
        )
        stock = _make_letter_stock()
        product = Product.objects.create(
            name="8.5 × 11 in Calendar",
            final_width=Decimal("612.000"),
            final_height=Decimal("792.000"),
            default_paper_stock=stock,
            fiery_options={
                "EFDuplex": "TopBottom",
                "EFPunchEdge": "Top",
                "EFPunchHoleType": "3Even",
            },
        )
        spec = resolve_product_job_spec(product, None, stock, validate_fiery=False)
        job = PrintJob.objects.create(
            owner=staff,
            name="Calendar.pdf",
            product=product,
            paper_stock=stock,
            uses_product_option=True,
            is_double_sided=True,
            status=PrintJob.Status.SENT,
            job_spec=spec.to_dict(),
        )
        job.imposed_file.save("cal.pdf", ContentFile(b"%PDF-1.4\n%%EOF\n"))

        captured = {}

        def fake_send(*args, **kwargs):
            captured["duplex_override"] = kwargs.get("duplex_override")
            captured["job_spec"] = kwargs.get("job_spec")
            return {"fiery_job_id": "A00244361.CAL.1"}

        monkeypatch.setattr("apps.routing.services.send_to_fiery", fake_send)
        monkeypatch.setattr(
            "apps.routing.fiery_readback.fiery_api_configured", lambda: False
        )
        client.force_login(staff)
        resp = client.post(
            reverse("jobs:resend", kwargs={"pk": job.pk}),
            {"is_double_sided": "1"},
        )
        assert resp.status_code == 302
        assert captured["duplex_override"] == "duplex_short"
        assert captured["job_spec"].print.fiery_options["EFPunchEdge"] == "Top"
        assert captured["job_spec"].print.fiery_options["EFPunchHoleType"] == "3Even"


@pytest.mark.django_db
class TestProductAdminFieryOptions:
    @pytest.fixture(autouse=True)
    def _clear_cache(self):
        cache.clear()
        yield
        cache.clear()

    @pytest.fixture
    def super_client(self, client, django_user_model):
        user = django_user_model.objects.create_superuser(
            username="admin_fiery_opts",
            email="admin@example.com",
            password="pw",
        )
        client.force_login(user)
        return client

    def test_add_form_renders_organized_fiery_sections_and_saves_selected_options(
        self, super_client
    ):
        add_url = reverse("admin:impose_product_add")
        get_resp = super_client.get(add_url)
        assert get_resp.status_code == 200
        html = get_resp.content.decode()
        assert "Fiery Print Options" in html
        assert 'name="fiery_opt__EFStapler"' in html
        assert 'name="fiery_opt__EFPunchEdge"' in html
        assert 'name="fiery_opt__EFPunchHoleType"' in html
        from django.utils.html import escape

        for section_title, _ in PRODUCT_FIERY_OPTION_SECTIONS:
            assert escape(section_title) in html

        post_resp = super_client.post(
            add_url,
            {
                "name": "8.5 × 11 in Corner Stapled",
                "final_width": "8.5",
                "final_height": "11",
                "is_published": "on",
                "is_active": "on",
                "fiery_opt__EFStapler": "1UpLeftS",
                "fiery_opt__EFPunchEdge": "Left",
                "fiery_opt__EFPunchHoleType": "3Even",
                "fiery_opt__EFFold": "",
            },
        )
        assert post_resp.status_code == 302
        product = Product.objects.get(name="8.5 × 11 in Corner Stapled")
        assert product.fiery_options == {
            "EFStapler": "1UpLeftS",
            "EFPunchEdge": "Left",
            "EFPunchHoleType": "3Even",
        }

        # Changelist shows readable summary of forced Fiery options.
        list_html = super_client.get(
            reverse("admin:impose_product_changelist")
        ).content.decode()
        assert "1 Staple — Left Skewed" in list_html

    def test_duplicate_product_prefills_fiery_options(self, super_client):
        source = Product.objects.create(
            name="8.5 × 11 in Punched",
            final_width=Decimal("612.000"),
            final_height=Decimal("792.000"),
            fiery_options={"EFPunchEdge": "Left", "EFPunchHoleType": "3Even"},
        )
        add_url = reverse("admin:impose_product_add") + f"?duplicate={source.pk}"
        resp = super_client.get(add_url)
        assert resp.status_code == 200
        html = resp.content.decode()
        assert 'value="3Even" selected' in html
        assert 'value="Left" selected' in html

    def test_admin_form_rejects_conflicting_fiery_v4_constraints(self, super_client):
        cache.set(
            PROPERTIES_CACHE_KEY,
            {
                "EFStapler": {
                    "values": ("False", "1UpLeftS"),
                    "constraints": {"1UpLeftS": {"EFFold": ["TriFold"]}},
                    "polymorphic": False,
                },
                "EFFold": {
                    "values": ("False", "TriFold"),
                    "constraints": {},
                    "polymorphic": False,
                },
            },
            300,
        )
        resp = super_client.post(
            reverse("admin:impose_product_add"),
            {
                "name": "Conflicting Product",
                "final_width": "8.5",
                "final_height": "11",
                "is_published": "on",
                "is_active": "on",
                "fiery_opt__EFStapler": "1UpLeftS",
                "fiery_opt__EFFold": "TriFold",
            },
        )
        assert resp.status_code == 200
        assert "Fiery option conflict" in resp.content.decode()
        assert not Product.objects.filter(name="Conflicting Product").exists()
