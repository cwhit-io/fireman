from decimal import Decimal

import pytest
from django.apps import apps as django_apps

from apps.cutter.models import CutterProfile
from apps.impose.models import ImpositionTemplate, Size

pytestmark = pytest.mark.django_db


def test_restore_bleed_migration_rebases_matched_duplo_profiles():
    import importlib

    migration = importlib.import_module(
        "apps.impose.migrations.0023_restore_duplo_bleed"
    )
    sheet, _ = Size.objects.get_or_create(
        width=Decimal("936.000"),
        height=Decimal("1368.000"),
        defaults={"name": "Bleed Restore Sheet"},
    )
    cut, _ = Size.objects.get_or_create(
        width=Decimal("270.000"),
        height=Decimal("630.000"),
        defaults={"name": "Bleed Restore Cut"},
    )
    profile = CutterProfile.objects.create(
        name="Restore Bleed Profile",
        duplo_code="031",
        sheet_size=sheet,
        cut_size=cut,
        bleed=Decimal("0.000"),
        margin_left=Decimal("44.784"),
        margin_right=Decimal("44.784"),
        margin_top=Decimal("45.072"),
        margin_bottom=Decimal("44.640"),
        gutter_horizontal=Decimal("18.000"),
        gutter_vertical=Decimal("18.000"),
        columns=3,
        rows=2,
        duplo_settings={"job_name": "CONNECT_CARD"},
    )
    template = ImpositionTemplate.objects.create(
        name="Connect Card", cutter_profile=profile
    )
    untouched = CutterProfile.objects.create(
        name="No Template Profile",
        duplo_code="031",
        bleed=Decimal("0.000"),
    )

    migration.restore_matched_bleed(django_apps, None)

    profile.refresh_from_db()
    assert profile.bleed == Decimal("9.000")
    assert profile.margin_left == Decimal("35.784")
    assert profile.margin_right == Decimal("35.784")
    assert profile.margin_top == Decimal("36.072")
    assert profile.margin_bottom == Decimal("35.640")
    assert profile.gutter_horizontal == Decimal("0.000")
    assert profile.gutter_vertical == Decimal("0.000")
    untouched.refresh_from_db()
    assert untouched.bleed == Decimal("0.000")
    template.refresh_from_db()
    assert template.cutter_profile_id == profile.pk

    # Running it again is a no-op.
    migration.restore_matched_bleed(django_apps, None)
    profile.refresh_from_db()
    assert profile.bleed == Decimal("9.000")
    assert profile.margin_left == Decimal("35.784")
