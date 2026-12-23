"""Tests for the Ember slots 68-110 template import and catalog curation."""

from __future__ import annotations

import json
from decimal import Decimal
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from django.urls import reverse

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import Product, ProductCategory
from apps.impose.template_import import (
    DEFAULT_CSV,
    TemplateImportError,
    import_batch,
    load_batch,
    verify_batch_against_database,
)
from apps.jobs.models import PrintJob

pytestmark = pytest.mark.django_db


@pytest.fixture
def catalog_env(db):
    """Clean catalog with two active 13x19 stocks and the real batch loaded."""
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
            active=True,
            fiery_pcmid=f"test-pcm-{index}",
        )
        for index in range(2)
    ]
    return SimpleNamespace(stocks=stocks, batch=load_batch())


def test_load_batch_validates_all_43_templates():
    batch = load_batch()
    assert len(batch.templates) == 43
    assert batch.slots == tuple(range(68, 111))
    assert len({spec.name for spec in batch.templates}) == 43
    assert sum(spec.mode == "DIRECT" for spec in batch.templates) == 6
    assert [spec.slot for spec in batch.templates if spec.mode == "DIRECT"] == [
        74,
        75,
        76,
        77,
        78,
        90,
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

    # Sparse DIRECT record: geometry completed from JSON, original flags and
    # channel 5/6 slitters preserved from Am646.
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
    assert summary["templates"] == 43
    assert len(summary["profiles_created"]) == 43
    assert len(summary["products_created"]) == 35
    assert summary["active_profile_count"] == 43
    assert summary["active_product_count"] == 35
    assert summary["group_count"] == 35
    assert summary["category_conflicts"] == [
        {
            "slots": [85, 98],
            "categories": ["Greeting Card", "Postcard"],
            "chosen": "Postcard",
            "reason": "category priority tie-break",
        }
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

    reused_bc = Product.objects.create(
        name="Business Card",
        final_width=Decimal("252.000"),
        final_height=Decimal("144.000"),
        is_active=True,
        is_published=True,
        default_cutter_profile=old_profile,
        default_paper_stock=stocks[0],
    )
    # Slot 94 is 396 x 306.144 pt in the new Am646 (108.0 mm) while the old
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

    summary = import_batch(catalog_env.batch, apply=True)
    assert summary["applied"] is True
    assert len(summary["profiles_created"]) == 43
    assert summary["profiles_updated"] == []
    assert len(summary["products_created"]) == 33
    assert summary["products_near_reconciled"] == [
        {
            "profile_slots": [94],
            "product_id": near_product.pk,
            "product_name": "5.5 × 4.25 in",
            "old_dims": ["396.000", "306.000"],
            "new_dims": ["396.000", "306.144"],
        }
    ]
    assert summary["active_profile_count"] == 43
    assert summary["active_product_count"] == 35
    assert summary["barcode_all_ok"] is True
    assert "Flyer" in summary["categories_created"]
    assert "Rack Card" in summary["categories_created"]
    assert {conflict["chosen"] for conflict in summary["category_conflicts"]} == {
        "Postcard"
    }

    old_profile.refresh_from_db()
    old_product.refresh_from_db()
    reused_bc.refresh_from_db()
    near_product.refresh_from_db()
    near_duplicate.refresh_from_db()
    assert old_profile.active is False
    assert CutterProfile.objects.filter(pk=old_profile.pk).exists()
    assert old_product.is_active is False
    assert old_product.is_published is False
    assert Product.objects.filter(pk=old_product.pk).exists()
    assert reused_bc.is_active is True and reused_bc.is_published is True
    assert reused_bc.category is not None
    assert reused_bc.category.name == "Business Card"
    assert reused_bc.default_cutter_profile_id is None
    assert reused_bc.default_paper_stock_id is None
    assert near_product.is_active is True and near_product.is_published is True
    assert near_product.final_width == Decimal("396.000")
    assert near_product.final_height == Decimal("306.144")
    assert near_duplicate.is_active is False

    old_job.refresh_from_db()
    assert old_job.product_id == old_product.pk
    assert old_job.cutter_profile_id == old_profile.pk
    assert old_job.paper_stock_id == stocks[0].pk

    active_codes = set(
        CutterProfile.objects.filter(active=True).values_list("duplo_code", flat=True)
    )
    assert active_codes == {f"{slot:03d}" for slot in range(68, 111)}
    assert Product.objects.filter(is_active=True).count() == 35
    assert Product.objects.filter(is_active=True, is_published=True).count() == 35

    slot74 = CutterProfile.objects.get(duplo_code="074")
    assert slot74.active is True
    assert slot74.sheet_width == Decimal("936.000")
    assert slot74.duplo_settings["flags"] == {"c0": 0, "c1": 0}
    assert slot74.duplo_settings["slitters"] == [0, 0, 0, 0, 571, 2730, 0, 0]

    verify = verify_batch_against_database(catalog_env.batch)
    assert verify == {
        "active_profiles": 43,
        "active_products": 35,
        "published_products": 35,
        "zero_option_products": [],
        "barcode_all_ok": True,
    }

    # Idempotent re-run: updates the same rows, creates/duplicates nothing.
    again = import_batch(catalog_env.batch, apply=True)
    assert again["profiles_created"] == []
    assert len(again["profiles_updated"]) == 43
    assert again["products_created"] == []
    assert again["products_near_reconciled"] == []
    assert again["active_profile_count"] == 43
    assert again["active_product_count"] == 35
    assert Product.objects.filter(is_active=True).count() == 35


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
    assert summary["active_profile_count"] == 43
    assert summary["active_product_count"] == 35

    listing = client.get(reverse("impose:print_templates"))
    assert listing.status_code == 200
    body = listing.content.decode()
    assert body.count('class="tpl-row" data-row') == 35
    assert "Old Visible Product" not in body
    assert "Business Card" in body

    api = client.get("/api/impose/products", **api_auth_headers)
    assert api.status_code == 200
    products = api.json()
    assert len(products) == 35
    assert all(product["options"] for product in products)
    assert sum(len(product["options"]) for product in products) == 43 * 2
    product_ids = {product["id"] for product in products}
    assert old_product.pk not in product_ids
    assert (
        client.get(
            f"/api/impose/products/{old_product.pk}", **api_auth_headers
        ).status_code
        == 404
    )
    assert len(client.get("/api/impose/templates", **api_auth_headers).json()) == 35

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
    assert len(picker_products) == 35
    assert len(picker_options) == 43
    upload_ctx = JobUploadView._product_context()
    assert len(upload_ctx["product_items"]) == 35
    assert all(item["groups"] for item in upload_ctx["product_items"])
