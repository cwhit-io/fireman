import json
from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command
from django.urls import reverse

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.models import ImpositionTemplate, ProductCategory, Size
from apps.impose.template_sync import (
    infer_product_category_name,
    unique_template_name,
)
from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("profile_name", "expected"),
    [
        ("S12_6x9_4up_NB_Thank_You_Cards", "Greeting Card"),
        ("BCSThankYou", "Greeting Card"),
        ("9in card-crese", "Greeting Card"),
        ("BookmarkLG", "Bookmark"),
        ("2.5 x 7.5 Bookmark", "Bookmark"),
        ("S13_6x2_12up_No_Bleed", "Bookmark"),
        ("Brochure Crease", "Brochure"),
        ("LTR_Tri_Fold_Crease", "Brochure"),
        ("Crease Half - Booklet Cover", "Brochure"),
        ("S13_3.5x4_12up_Fold_BCard", "Business Card"),
        ("S12_3.5x2.5_18up_Trading_Cards", "Business Card"),
        ("S13_4x6_9up_Bleed", "Postcard"),
        ("S12_5x7_4up_Bleed", "Postcard"),
        ("S12_5.5x8.5_4up_Bleed", "Postcard"),
        ("S13_8.25x12.25_Bleed_Sign", "Poster"),
        ("S13_12x18_Bleed", "Poster"),
        ("S12_3.5x3.5_12up_Bleed", "Square Card"),
        ("S12_5.5x5.5_6up_Bleed", "Square Card"),
    ],
)
def test_infer_product_category_name_clear_matches(profile_name, expected):
    assert infer_product_category_name(profile_name) == expected


@pytest.mark.parametrize(
    "profile_name",
    [
        "ss1",
        "The",
        "TestBiz",
        "TBL_5.5x8.5_4up",
        "S12_5x7.25_Table_Tent",
        "Qtr Bleed",
        "Ticket No PERF",
        "Name Plate",
        "S12_11x17_1up_Bleed",
    ],
)
def test_infer_product_category_name_ambiguous_is_none(profile_name):
    assert infer_product_category_name(profile_name) is None


def test_unique_template_name_handles_collisions_and_length():
    assert unique_template_name("New Profile", 10, {"Other"}) == "New Profile"
    collision = unique_template_name("Taken Name", 10, {"Taken Name"})
    assert collision == "Taken Name (profile 10)"
    long_name = "x" * 100
    candidate = unique_template_name(long_name, 42, {long_name})
    assert len(candidate) <= 100
    assert candidate.endswith("(profile 42)")


def _sizes(width, height, prefix):
    sheet, _ = Size.objects.get_or_create(
        width=Decimal(str(width)),
        height=Decimal(str(height)),
        defaults={"name": f"{prefix} Sheet"},
    )
    cut, _ = Size.objects.get_or_create(
        width=Decimal("300"),
        height=Decimal("200"),
        defaults={"name": f"{prefix} Cut"},
    )
    return sheet, cut


def _run_sync(*args):
    out = StringIO()
    call_command("sync_cutter_templates", *args, stdout=out)
    return out.getvalue()


def test_sync_command_creates_missing_templates_idempotently_and_pairs():
    for category in ("Bookmark", "Poster"):
        ProductCategory.objects.get_or_create(name=category)
    sheet, cut = _sizes(1000, 1200, "Sync Test")
    stock = PaperStock.objects.create(
        key="sync-test-sheet",
        name="Sync Test Stock",
        kind=PaperStock.Kind.SHEET,
        sheet_size=sheet,
        active=True,
    )
    printer = PrinterProfile.objects.create(
        name="Sync Test Printer",
        active=True,
        paper_stock=stock,
    )
    profile = CutterProfile.objects.create(
        name="Sync Test Bookmark",
        sheet_size=sheet,
        cut_size=cut,
        columns=2,
        rows=2,
    )
    blank_profile = CutterProfile.objects.create(
        name="Sync Blank Legacy",
        sheet_size=None,
        cut_size=None,
    )
    preexisting_count = ImpositionTemplate.objects.count()

    dry = json.loads(_run_sync("--dry-run", "--json"))
    assert dry["dry_run"] is True
    assert any(
        row["profile_id"] == profile.pk and row["template_id"] is None
        for row in dry["created_templates"]
    )
    assert ImpositionTemplate.objects.count() == preexisting_count

    first = json.loads(_run_sync("--json"))
    created = next(
        row for row in first["created_templates"] if row["profile_id"] == profile.pk
    )
    assert created["template_name"] == "Sync Test Bookmark"
    assert created["category"] == "Bookmark"
    assert created["paper_stock"] == stock.key
    assert created["printer_profile"] == printer.name
    template = ImpositionTemplate.objects.get(cutter_profile_id=profile.pk)
    assert template.name == "Sync Test Bookmark"
    assert template.product_category.name == "Bookmark"
    assert template.paper_stock_id == stock.pk
    assert template.printer_profile_id == printer.pk
    assert template.is_published is True
    assert template._pairing_validation_error() is None
    assert any(
        row["profile_id"] == blank_profile.pk and "sheet_size/cut_size" in row["reason"]
        for row in first["skipped_profiles"]
    )
    assert not ImpositionTemplate.objects.filter(
        cutter_profile_id=blank_profile.pk
    ).exists()

    second = json.loads(_run_sync("--json"))
    assert second["created"] == 0
    assert ImpositionTemplate.objects.filter(cutter_profile_id=profile.pk).count() == 1
    assert ImpositionTemplate.objects.filter(name="Sync Test Bookmark").count() == 1
    assert blank_profile.pk not in set(
        ImpositionTemplate.objects.exclude(cutter_profile_id=None).values_list(
            "cutter_profile_id", flat=True
        )
    )


def test_sync_command_handles_name_collisions_ambiguous_paper_and_keeps_existing():
    sheet, cut = _sizes(1100, 1100, "Sync Ambiguous")
    PaperStock.objects.create(
        key="sync-ambiguous-text",
        name="Sync Ambiguous Text",
        kind=PaperStock.Kind.SHEET,
        sheet_size=sheet,
    )
    PaperStock.objects.create(
        key="sync-ambiguous-cover",
        name="Sync Ambiguous Cover",
        kind=PaperStock.Kind.SHEET,
        sheet_size=sheet,
    )
    collision_profile = CutterProfile.objects.create(
        name="Sync Collision Profile",
        sheet_size=sheet,
        cut_size=cut,
        columns=2,
        rows=2,
    )
    existing_template = ImpositionTemplate.objects.create(
        name="Sync Collision Profile", cutter_profile=None
    )
    existing_profile = CutterProfile.objects.create(
        name="Sync Existing Paired",
        sheet_size=sheet,
        cut_size=cut,
        columns=1,
        rows=1,
    )
    existing_pair = ImpositionTemplate.objects.create(
        name="Sync Existing Pair Template",
        cutter_profile=existing_profile,
    )

    result = json.loads(_run_sync("--json"))
    created = next(
        row
        for row in result["created_templates"]
        if row["profile_id"] == collision_profile.pk
    )
    assert created["template_name"] == (
        f"Sync Collision Profile (profile {collision_profile.pk})"
    )
    assert created["paper_stock"] is None
    assert created["printer_profile"] is None
    new_template = ImpositionTemplate.objects.get(cutter_profile=collision_profile)
    assert new_template.paper_stock_id is None
    assert new_template.printer_profile_id is None
    assert new_template.product_category_id is None
    existing_template.refresh_from_db()
    assert existing_template.cutter_profile_id is None
    existing_pair.refresh_from_db()
    assert existing_pair.cutter_profile_id == existing_profile.pk
    assert existing_pair.name == "Sync Existing Pair Template"
    assert (
        ImpositionTemplate.objects.filter(cutter_profile=existing_profile).count() == 1
    )


def test_sync_does_not_publish_sizes_or_clutter_public_templates_page(
    client, django_user_model
):
    sheet, cut = _sizes(1200, 800, "Sync Public")
    profile = CutterProfile.objects.create(
        name="Sync Public Poster",
        sheet_size=sheet,
        cut_size=cut,
        columns=2,
        rows=2,
    )
    published_before = set(
        Size.objects.filter(is_published=True).values_list("pk", flat=True)
    )
    result = json.loads(_run_sync("--json"))
    assert any(row["profile_id"] == profile.pk for row in result["created_templates"])
    template = ImpositionTemplate.objects.get(cutter_profile=profile)
    assert template.name == "Sync Public Poster"
    assert (
        set(Size.objects.filter(is_published=True).values_list("pk", flat=True))
        == published_before
    )

    user = django_user_model.objects.create_superuser(
        "sync-admin", "sync-admin@example.com", "pw-test-123"
    )
    client.force_login(user)
    upload = client.get(reverse("jobs:upload"))
    assert upload.status_code == 200
    # The upload page now picks Products + derived options (Option A), not raw
    # templates; a synced template alone does not clutter the picker.
    assert "product_items" in upload.context
    assert "templates" not in upload.context
    public = client.get(reverse("impose:print_templates"))
    assert public.status_code == 200
