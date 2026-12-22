"""Restore pre-import 0.125 in artwork bleed on matched Duplo profiles.

The Am646 ground-truth import reconstructed trim/cut geometry in points but
cannot encode artwork bleed, so it overwrote the pre-existing 9 pt (0.125 in)
bleed on the 15 Duplo templates with 0. The golden fixture captured before
Stage 2b (``tests/golden/template_layouts.json``) records those exact profiles
as bleed=9 pt. Restore that bleed without moving the decoded trim lines:
subtract the bleed from the outer margins and twice the bleed from internal
gutters, so every cell grows by 2 * bleed around the same trim rectangle.

Profiles that never had bleed (new imports and the two non-Duplo templates)
are left at 0.
"""

from decimal import Decimal

from django.db import migrations

BLEED_PT = Decimal("9.000")  # 0.125 in

# Template -> Duplo code evidence from tests/golden/template_layouts.json
# (captured from dev-1 before the Stage 2b/Stage 3 ground-truth import).
MATCHED_PROFILES = {
    "S13_3.5x2_24up_Business_Card": "003",
    "S13_3.5_2.5_18up_Trading_Cards": "058",
    "S12_3.5_2.5_18up_Trading_Cards": "058",
    "S13_3.5x8.5_6up_Bleed": "055",
    "S13_4x4_12up_Bleed": "039",
    "S13_5.5x8.5_4up_Bleed": "043",
    "S13_6x2.5_12up_Bleed": "052",
    "S13_12x18_Poster": "044",
    "S13_11.5x16.5_Sign": "045",
    "S13_4x6_8up_Bleed": "042",
    "S13_11x17_Bleed_Tri_Fold": "017",
    "S13_6x9_4up_Half_Crease_Bleed": "049",
    "S13_4.13x5.83_4up_Crease_A6": "053",
    "S13_5.5x8.5_Crease_A9_Wide": "056",
    "S13_11x8.5_2up_Bleed": "007",
    "Connect Card": "031",
}


def restore_matched_bleed(apps, schema_editor):
    ImpositionTemplate = apps.get_model("impose", "ImpositionTemplate")
    CutterProfile = apps.get_model("cutter", "CutterProfile")

    for template_name, duplo_code in MATCHED_PROFILES.items():
        template = (
            ImpositionTemplate.objects.filter(
                name=template_name, cutter_profile__duplo_code=duplo_code
            )
            .select_related("cutter_profile")
            .first()
        )
        if template is None or template.cutter_profile_id is None:
            continue
        profile = CutterProfile.objects.filter(pk=template.cutter_profile_id).first()
        if profile is None or profile.duplo_settings is None:
            continue
        # Only restore profiles that still carry the zero-bleed import state.
        if profile.bleed == BLEED_PT or profile.bleed != Decimal("0.000"):
            continue
        if not profile.duplo_settings:
            continue

        columns = int(profile.columns or 1)
        rows = int(profile.rows or 1)
        margin_left = profile.margin_left - BLEED_PT
        margin_right = profile.margin_right - BLEED_PT
        margin_top = profile.margin_top - BLEED_PT
        margin_bottom = profile.margin_bottom - BLEED_PT
        gutter_h = (
            profile.gutter_horizontal - 2 * BLEED_PT
            if columns > 1
            else Decimal("0.000")
        )
        gutter_v = (
            profile.gutter_vertical - 2 * BLEED_PT if rows > 1 else Decimal("0.000")
        )
        if (
            min(
                margin_left, margin_right, margin_top, margin_bottom, gutter_h, gutter_v
            )
            < 0
        ):
            continue

        profile.bleed = BLEED_PT
        profile.margin_left = margin_left
        profile.margin_right = margin_right
        profile.margin_top = margin_top
        profile.margin_bottom = margin_bottom
        profile.gutter_horizontal = gutter_h
        profile.gutter_vertical = gutter_v
        profile.save(
            update_fields=[
                "bleed",
                "margin_left",
                "margin_right",
                "margin_top",
                "margin_bottom",
                "gutter_horizontal",
                "gutter_vertical",
                "updated_at",
            ]
        )


class Migration(migrations.Migration):
    dependencies = [
        ("impose", "0022_unpublish_duplo_technical_sizes"),
        ("cutter", "0005_cutterprofile_duplo_settings"),
    ]

    operations = [
        migrations.RunPython(restore_matched_bleed, migrations.RunPython.noop),
    ]
