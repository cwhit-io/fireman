"""Resolve needs_review PrinterProfiles deterministically from legacy presets.

- 13x19 Cover legacy options (13x19, Plain, 301_350) uniquely match
  13x19-130-finch-cover -> link it and clear needs_review.
- 13x19 Text legacy options (13x19, CoatedMatteOffset, 177_216) have no local
  13x19 80# cover stock row -> stay needs_review with an explanatory note.
- Print to PDF (Debug) targets the PDF debug queue and has no media options ->
  stays needs_review with its original note.

For templates whose paired PrinterProfile now has a stock matching their
CutterProfile sheet, backfill the template's default PaperStock (Stage 1 left
those null while the profile was ambiguous).  No pricing fields are touched.
"""

from django.db import migrations

from apps.routing.profile_resolution import resolve_profile_stock


def _append_note(existing: str, addition: str) -> str:
    existing = (existing or "").strip()
    if not existing:
        return addition
    if addition in existing:
        return existing
    return f"{existing}\n{addition}"


def _sheet_matches(profile, stock) -> bool:
    if profile is None or profile.sheet_size_id is None:
        return False
    if stock is None or stock.sheet_size_id is None:
        return False
    if profile.sheet_size_id == stock.sheet_size_id:
        return True
    ps = profile.sheet_size
    ss = stock.sheet_size
    return ps.width == ss.width and ps.height == ss.height


def forwards(apps, schema_editor):
    PrinterProfile = apps.get_model("routing", "PrinterProfile")
    PaperStock = apps.get_model("estimates", "PaperStock")
    ImpositionTemplate = apps.get_model("impose", "ImpositionTemplate")
    CutterProfile = apps.get_model("cutter", "CutterProfile")

    stocks = list(PaperStock.objects.select_related("sheet_size").order_by("id"))
    to_review = PrinterProfile.objects.filter(needs_review=True).order_by("id")
    resolved_keys = {}
    for profile in list(to_review):
        options = {}
        if profile.legacy_routing_preset_id is not None:
            preset = profile.legacy_routing_preset
            options = preset.fiery_options or {}
        result = resolve_profile_stock(options, stocks)
        note = (
            "Stage 2a resolution: "
            + result["reason"]
            + (
                " Resolved to "
                + result["stock"].key
                + "; needs_review cleared."
                if result["status"] == "matched"
                else " Left needs_review=True (no guessed link/pricing)."
            )
        )
        update_fields = ["notes"]
        profile.notes = _append_note(profile.notes, note)
        if result["status"] == "matched":
            stock = result["stock"]
            profile.paper_stock_id = stock.pk
            profile.needs_review = False
            update_fields.extend(["paper_stock", "needs_review"])
            resolved_keys[profile.pk] = stock.pk
        profile.save(update_fields=update_fields)

    # Backfill template default stock where the paired profile now resolves to
    # a stock whose sheet matches the template's cutter geometry.
    templates = ImpositionTemplate.objects.filter(
        paper_stock__isnull=True, printer_profile__isnull=False
    ).order_by("id")
    for template in templates:
        profile = template.printer_profile
        stock_id = profile.paper_stock_id or resolved_keys.get(profile.pk)
        if not stock_id:
            continue
        stock = PaperStock.objects.select_related("sheet_size").filter(pk=stock_id).first()
        cutter = (
            template.cutter_profile
            or CutterProfile.objects.filter(pk=template.cutter_profile_id).first()
        )
        if not _sheet_matches(cutter, stock):
            continue
        template.paper_stock_id = stock.pk
        template.save(update_fields=["paper_stock"])


def backwards(apps, schema_editor):
    # Leave resolved links/notes in place; resolution is data cleanup, not a
    # structural change.  Re-applying is idempotent.
    return None


class Migration(migrations.Migration):
    dependencies = [
        ("routing", "0006_printerprofile"),
        ("estimates", "0003_backfill_paper_stocks"),
        ("cutter", "0003_cutterprofile"),
        ("impose", "0019_template_pairing"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
