"""Tests for the Ember slots 68-113 template import and catalog curation."""

from __future__ import annotations

import io
import json
from decimal import Decimal
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from django.urls import reverse
from pypdf import PageObject, PdfReader, PdfWriter

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import Product, ProductCategory
from apps.impose.options import derive_options, resolve_product_job_spec
from apps.impose.services import impose_from_template, profile_imposition_target
from apps.impose.template_import import (
    DEFAULT_CSV,
    PROGRAM_INSERT_NAME,
    PROGRAM_INSERT_SHEET_KEY,
    TemplateImportError,
    import_batch,
    load_batch,
    verify_batch_against_database,
)
from apps.jobs.models import PrintJob

pytestmark = pytest.mark.django_db


def _stock_defaults(**overrides):
    values = {
        "kind": PaperStock.Kind.SHEET,
        "active": True,
        "fiery_catalog_name": "Test catalog",
        "fiery_media_type": "Plain",
        "fiery_media_weight": "81_91",
        "fiery_media_color": "White",
        "fiery_print_size": "Test",
        "fiery_dimension": "936.0 1368.0",
        "fiery_weight_gsm": Decimal("90.00"),
        "duplex": PaperStock.Duplex.DUPLEX_LONG,
        "color_mode": PaperStock.ColorMode.COLOR,
        "fiery_options": {"EFMediaType": "Plain", "EFPrintSize": "Test"},
        "printer_queue": "fiery_hold",
        "hold": True,
    }
    values.update(overrides)
    return values


@pytest.fixture
def catalog_env(db):
    """Clean catalog with 2 active 13x19 stocks + 1 active 11x17 stock."""
    CutterProfile.objects.all().delete()
    Product.objects.all().delete()
    ProductCategory.objects.all().delete()
    PaperStock.objects.update(active=False)
    stocks = [
        PaperStock.objects.create(
            key=f"test-13x19-{index}",
            name=f"Test 13x19 #{index}",
            sheet_width=Decimal("936.000"),
            sheet_height=Decimal("1368.000"),
            fiery_pcmid=f"test-pcm-{index}",
            **_stock_defaults(),
        )
        for index in range(2)
    ]
    pi_stock, _ = PaperStock.objects.update_or_create(
        key=PROGRAM_INSERT_SHEET_KEY,
        defaults={
            "name": "Test 11x17 stock",
            "sheet_width": Decimal("792.000"),
            "sheet_height": Decimal("1224.000"),
            "fiery_pcmid": "test-pcm-11x17",
            **_stock_defaults(
                fiery_print_size="Tabloid",
                fiery_dimension="792.0 1224.0",
                color_mode=PaperStock.ColorMode.BW,
                fiery_options={"EFMediaType": "Plain", "EFPrintSize": "Tabloid"},
            ),
        },
    )
    stocks.append(pi_stock)
    return SimpleNamespace(stocks=stocks, batch=load_batch())


def _blank_pdf(width=396, height=612):
    buf = io.BytesIO()
    writer = PdfWriter()
    writer.add_page(PageObject.create_blank_page(width=width, height=height))
    writer.write(buf)
    return buf.getvalue()


def test_load_batch_validates_all_46_templates_and_program_insert():
    batch = load_batch()
    assert len(batch.templates) == 46
    assert batch.slots == tuple(range(68, 114))
    assert len({spec.name for spec in batch.templates}) == 46
    assert sum(spec.mode == "DIRECT" for spec in batch.templates) == 6
    assert [spec.slot for spec in batch.templates if spec.mode == "DIRECT"] == [
        74,
        75,
        76,
        77,
        78,
        92,
    ]

    slot68 = next(spec for spec in batch.templates if spec.slot == 68)
    assert slot68.profile_values["duplo_code"] == "068"
    assert slot68.profile_values["sheet_width"] == Decimal("936.000")
    assert slot68.profile_values["sheet_height"] == Decimal("1368.000")
    assert slot68.profile_values["cut_width"] == Decimal("252.000")
    assert slot68.profile_values["cut_height"] == Decimal("144.000")
    assert slot68.profile_values["bleed"] == Decimal("0.000")
    assert slot68.profile_values["barcode_x"] is None
    assert slot68.profile_values["print_barcode"] is True

    slot74 = next(spec for spec in batch.templates if spec.slot == 74)
    values = slot74.profile_values
    assert values["cut_width"] == Decimal("612.000")
    assert values["cut_height"] == Decimal("792.000")
    assert values["margin_top"] == Decimal("288.000")
    assert values["margin_bottom"] == Decimal("288.000")
    assert values["margin_left"] == Decimal("162.000")
    assert values["margin_right"] == Decimal("162.000")
    assert values["duplo_settings"]["flags"] == {"c0": 0, "c1": 0}
    assert values["duplo_settings"]["slitters"] == [0, 0, 0, 0, 571, 2730, 0, 0]

    # New DIRECT slot 92 (GC_A7_1up) is completed from JSON as well.
    slot92 = next(spec for spec in batch.templates if spec.slot == 92)
    assert slot92.name == "GC_A7_1up"
    assert slot92.profile_values["cut_width"] == Decimal("504.000")
    assert slot92.profile_values["cut_height"] == Decimal("720.000")
    assert slot92.profile_values["duplo_settings"]["flags"] == {"c0": 0, "c1": 0}

    slot113 = next(spec for spec in batch.templates if spec.slot == 113)
    assert slot113.name == "SQ_6x6_4up"


def test_load_batch_rejects_csv_or_json_disagreement(tmp_path: Path):
    bad_csv = tmp_path / "bad.csv"
    text = DEFAULT_CSV.read_text(encoding="utf-8")
    bad_csv.write_text(
        text.replace("BC_3.5x2_24up", "BC_3.5x2_24up_TAMPERED", 1), encoding="utf-8"
    )
    with pytest.raises(TemplateImportError, match="name"):
        load_batch(csv_path=bad_csv)


def test_command_dry_run_is_read_only(catalog_env):
    out = StringIO()
    call_command("import_ember_templates", "--json", stdout=out)
    summary = json.loads(out.getvalue())
    assert summary["dry_run"] is True
    assert summary["applied"] is False
    assert summary["templates"] == 46
    assert len(summary["profiles_created"]) == 46
    assert summary["program_insert"]["action"] == "created"
    assert summary["program_insert"]["print_barcode"] is False
    assert summary["program_insert"]["stock_keys"] == [PROGRAM_INSERT_SHEET_KEY]
    assert len(summary["products_created"]) == 37
    assert len(summary["defaults_seeded"]) == 37
    assert summary["active_profile_count"] == 47
    assert summary["batch_profile_count"] == 46
    assert summary["active_product_count"] == 37
    assert summary["group_count"] == 37
    assert summary["category_conflicts"] == [
        {
            "slots": [70, 94],
            "categories": ["Business Card", "Postcard"],
            "chosen": "Business Card",
            "reason": "category priority tie-break",
        },
        {
            "slots": [87, 101],
            "categories": ["Greeting Card", "Postcard"],
            "chosen": "Postcard",
            "reason": "category priority tie-break",
        },
    ]
    # Dry-run rolled back every write.
    assert CutterProfile.objects.count() == 0
    assert Product.objects.count() == 0
    assert ProductCategory.objects.count() == 0


def test_apply_imports_batch_reuses_products_and_hides_old(catalog_env):
    stocks = catalog_env.stocks
    old_category = ProductCategory.objects.create(name="Postcard")
    old_profile = CutterProfile.objects.create(
        name="Old Profile",
        duplo_code="001",
        active=True,
        sheet_width=Decimal("936.000"),
        sheet_height=Decimal("1368.000"),
        cut_width=Decimal("100.000"),
        cut_height=Decimal("100.000"),
        columns=1,
        rows=1,
    )
    old_product = Product.objects.create(
        name="Old Visible Product",
        final_width=Decimal("100.000"),
        final_height=Decimal("100.000"),
        category=old_category,
        is_active=True,
        is_published=True,
        default_cutter_profile=old_profile,
        default_paper_stock=stocks[0],
    )
    old_job = PrintJob.objects.create(
        name="Old job",
        file="jobs/originals/old.pdf",
        product=old_product,
        cutter_profile=old_profile,
        paper_stock=stocks[0],
        job_spec={"version": 1},
    )
    legacy_program_insert = CutterProfile.objects.create(
        name=PROGRAM_INSERT_NAME,
        duplo_code="",
        active=False,
        print_barcode=True,
        sheet_width=Decimal("792.000"),
        sheet_height=Decimal("1224.000"),
        cut_width=Decimal("396.000"),
        cut_height=Decimal("612.000"),
        columns=2,
        rows=2,
    )
    legacy_pi_job = PrintJob.objects.create(
        name="Legacy program insert job",
        file="jobs/originals/pi.pdf",
        product=old_product,
        cutter_profile=legacy_program_insert,
        paper_stock=stocks[2],
        job_spec={"version": 1},
    )

    reused_bc = Product.objects.create(
        name="Business Card",
        final_width=Decimal("252.000"),
        final_height=Decimal("144.000"),
        is_active=True,
        is_published=True,
        default_cutter_profile=old_profile,
        default_paper_stock=stocks[0],
    )
    # Slot 97 is 396 x 306.144 pt in the new Am646 (108.0 mm) while the old
    # Product is 396 x 306.0 pt (107.9 mm); within the 0.2 pt reconciliation.
    near_product = Product.objects.create(
        name="5.5 × 4.25 in",
        final_width=Decimal("396.000"),
        final_height=Decimal("306.000"),
        is_active=True,
        is_published=False,
    )
    near_duplicate = Product.objects.create(
        name="5.5 × 4.25 in (old flipped)",
        final_width=Decimal("306.000"),
        final_height=Decimal("396.000"),
        is_active=False,
        is_published=False,
    )
    # Old-only Products whose cut size now matches new slots 82/83 must stay
    # hidden; fresh Products are created for the new Flyer templates.
    old_poster = Product.objects.create(
        name="Poster w/ Bleed",
        final_width=Decimal("828.000"),
        final_height=Decimal("1242.144"),
        is_active=False,
        is_published=False,
    )
    old_sign = Product.objects.create(
        name="Sign Holder",
        final_width=Decimal("828.000"),
        final_height=Decimal("1188.000"),
        is_active=False,
        is_published=False,
    )

    summary = import_batch(catalog_env.batch, apply=True)
    assert summary["applied"] is True
    assert len(summary["profiles_created"]) == 46
    assert summary["profiles_updated"] == []
    assert summary["program_insert"]["action"] == "updated"
    assert summary["program_insert"]["profile_id"] == legacy_program_insert.pk
    assert len(summary["products_created"]) == 35
    assert summary["products_near_reconciled"] == [
        {
            "profile_slots": [97],
            "product_id": near_product.pk,
            "product_name": "5.5 × 4.25 in",
            "old_dims": ["396.000", "306.000"],
            "new_dims": ["396.000", "306.144"],
        }
    ]
    assert summary["active_profile_count"] == 47
    assert summary["active_product_count"] == 37
    assert summary["barcode_all_ok"] is True
    assert "Flyer" in summary["categories_created"]
    assert "Rack Card" in summary["categories_created"]
    assert [c["chosen"] for c in summary["category_conflicts"]] == [
        "Business Card",
        "Postcard",
    ]
    assert len(summary["defaults_seeded"]) == 37

    old_profile.refresh_from_db()
    old_product.refresh_from_db()
    reused_bc.refresh_from_db()
    near_product.refresh_from_db()
    near_duplicate.refresh_from_db()
    old_poster.refresh_from_db()
    old_sign.refresh_from_db()
    legacy_program_insert.refresh_from_db()
    legacy_pi_job.refresh_from_db()
    assert old_profile.active is False
    assert CutterProfile.objects.filter(pk=old_profile.pk).exists()
    assert old_product.is_active is False
    assert old_product.is_published is False
    assert Product.objects.filter(pk=old_product.pk).exists()
    assert reused_bc.is_active is True and reused_bc.is_published is True
    assert reused_bc.category is not None
    assert reused_bc.category.name == "Business Card"
    assert reused_bc.default_cutter_profile_id is not None
    assert reused_bc.default_paper_stock_id is not None
    assert near_product.is_active is True and near_product.is_published is True
    assert near_product.final_width == Decimal("396.000")
    assert near_product.final_height == Decimal("306.144")
    assert near_duplicate.is_active is False
    assert old_poster.is_active is False
    assert old_poster.is_published is False
    assert old_sign.is_active is False
    assert old_sign.is_published is False
    new_poster = Product.objects.get(
        name='11.5x17.25" poster', is_active=True, is_published=True
    )
    new_sign = Product.objects.get(
        name='11.5x16.5" sign', is_active=True, is_published=True
    )
    assert new_poster.category.name == "Flyer"
    assert new_sign.category.name == "Flyer"
    assert new_poster.pk != old_poster.pk
    assert new_sign.pk != old_sign.pk

    assert legacy_program_insert.active is True
    assert legacy_program_insert.print_barcode is False
    assert legacy_program_insert.duplo_code == ""
    assert legacy_program_insert.duplo_settings == {}
    legacy_pi_job.refresh_from_db()
    assert legacy_pi_job.cutter_profile_id == legacy_program_insert.pk

    old_job.refresh_from_db()
    assert old_job.product_id == old_product.pk
    assert old_job.cutter_profile_id == old_profile.pk
    assert old_job.paper_stock_id == stocks[0].pk

    active_codes = set(
        CutterProfile.objects.filter(active=True).values_list("duplo_code", flat=True)
    )
    assert active_codes == {""} | {f"{slot:03d}" for slot in range(68, 114)}
    assert Product.objects.filter(is_active=True).count() == 37
    assert Product.objects.filter(is_active=True, is_published=True).count() == 37

    slot92 = CutterProfile.objects.get(duplo_code="092")
    assert slot92.active is True
    assert slot92.sheet_width == Decimal("936.000")
    assert slot92.duplo_settings["flags"] == {"c0": 0, "c1": 0}

    # Program Insert shares the 5.5x8.5 Product (Postcard) as an 11x17 option.
    pi_product = Product.objects.get(pk=summary["program_insert"]["product_id"])
    assert pi_product.category.name == "Postcard"
    pi_options = [
        option
        for option in derive_options(pi_product)
        if option.cutter_profile_id == legacy_program_insert.pk
    ]
    assert len(pi_options) == 1
    assert pi_options[0].paper_stock_key == PROGRAM_INSERT_SHEET_KEY
    assert "8.5" in pi_product.name or pi_product.final_width == Decimal("396.000")

    # Every listed Product has a valid default option and every derived option
    # resolves to complete printer settings.
    for product in Product.objects.filter(is_active=True, is_published=True):
        assert product.category_id is not None
        assert product.default_cutter_profile_id is not None
        assert product.default_paper_stock_id is not None
        for option in derive_options(product):
            profile = CutterProfile.objects.get(pk=option.cutter_profile_id)
            stock = PaperStock.objects.get(pk=option.paper_stock_id)
            spec = resolve_product_job_spec(product, profile, stock)
            assert spec.media.pcmid
            assert spec.media.catalog_name
            assert spec.media.media_type
            assert spec.media.print_size
            assert spec.media.dimension
            assert spec.print.printer_queue
            assert spec.print.fiery_options
            assert spec.print.attributes.get("pcmid") == stock.fiery_pcmid

    pi_spec = resolve_product_job_spec(
        pi_product,
        legacy_program_insert,
        PaperStock.objects.get(key=PROGRAM_INSERT_SHEET_KEY),
    )
    assert pi_spec.geometry.print_barcode is False
    assert pi_spec.geometry.duplo_code == ""
    input_pdf = io.BytesIO(_blank_pdf())
    output_pdf = io.BytesIO()
    impose_from_template(
        profile_imposition_target(legacy_program_insert),
        input_pdf,
        output_pdf,
        barcode_value="099",
        cut_marks=True,
    )
    reader = PdfReader(io.BytesIO(output_pdf.getvalue()))
    contents = reader.pages[0].get_contents()
    stream = contents.get_data() if contents is not None else b""
    assert b"Code 39" not in stream
    assert b"0 g" not in stream

    verify = verify_batch_against_database(catalog_env.batch)
    assert verify == {
        "active_profiles": 47,
        "batch_active_profiles": 46,
        "program_insert_profile": legacy_program_insert.pk,
        "program_insert_product": pi_product.pk,
        "active_products": 37,
        "published_products": 37,
        "zero_option_products": [],
        "products_without_default": [],
        "barcode_all_ok": True,
        "program_insert_barcode_disabled": True,
    }

    # Idempotent re-run: updates the same rows, creates/duplicates nothing.
    again = import_batch(catalog_env.batch, apply=True)
    assert again["profiles_created"] == []
    assert len(again["profiles_updated"]) == 46
    assert again["program_insert"]["profile_id"] == legacy_program_insert.pk
    assert again["program_insert"]["action"] == "updated"
    assert again["products_created"] == []
    assert again["products_near_reconciled"] == []
    assert again["defaults_seeded"] == []
    assert again["active_profile_count"] == 47
    assert again["active_product_count"] == 37
    assert Product.objects.filter(is_active=True).count() == 37


def test_apply_command_public_listing_api_and_hidden_old_products(
    catalog_env, client, api_auth_headers
):
    old_category = ProductCategory.objects.create(name="Other")
    CutterProfile.objects.create(
        name="Old Profile",
        duplo_code="001",
        active=True,
        sheet_width=Decimal("936.000"),
        sheet_height=Decimal("1368.000"),
        cut_width=Decimal("100.000"),
        cut_height=Decimal("100.000"),
        columns=1,
        rows=1,
    )
    old_product = Product.objects.create(
        name="Old Visible Product",
        final_width=Decimal("100.000"),
        final_height=Decimal("100.000"),
        category=old_category,
        is_active=True,
        is_published=True,
    )
    out = StringIO()
    call_command("import_ember_templates", "--apply", "--json", stdout=out)
    summary = json.loads(out.getvalue())
    assert summary["applied"] is True
    assert summary["active_profile_count"] == 47
    assert summary["active_product_count"] == 37

    listing = client.get(reverse("impose:print_templates"))
    assert listing.status_code == 200
    body = listing.content.decode()
    assert body.count('class="tpl-row" data-row') == 37
    assert "Old Visible Product" not in body
    assert "Business Card" in body
    assert "Flyer<small>6</small>" in body
    assert "Rack Card<small>4</small>" in body
    assert "Postcard<small>9</small>" in body
    assert "Greeting Card<small>8</small>" in body
    assert "Square Card<small>5</small>" in body

    api = client.get("/api/impose/products", **api_auth_headers)
    assert api.status_code == 200
    products = api.json()
    assert len(products) == 37
    assert all(product["options"] for product in products)
    assert sum(len(product["options"]) for product in products) == 46 * 2 + 1
    product_ids = {product["id"] for product in products}
    assert old_product.pk not in product_ids
    assert (
        client.get(
            f"/api/impose/products/{old_product.pk}", **api_auth_headers
        ).status_code
        == 404
    )
    assert len(client.get("/api/impose/templates", **api_auth_headers).json()) == 37

    assert (
        client.get(
            reverse(
                "impose:product_template_pdf",
                kwargs={"pk": old_product.pk, "orientation": "portrait"},
            )
        ).status_code
        == 404
    )
    new_products = list(Product.objects.filter(is_active=True))
    assert (
        client.get(
            reverse(
                "impose:product_template_pdf",
                kwargs={"pk": new_products[0].pk, "orientation": "portrait"},
            )
        ).status_code
        == 200
    )

    from apps.estimates.views import _product_picker
    from apps.jobs.views import JobUploadView

    picker_products, picker_options = _product_picker()
    assert len(picker_products) == 37
    assert len(picker_options) == 47
    upload_ctx = JobUploadView._product_context()
    assert len(upload_ctx["product_items"]) == 37
    # One-step pick: each product resolves to a single layout.
    assert sum(len(item["layouts"]) for item in upload_ctx["product_items"]) == 37
