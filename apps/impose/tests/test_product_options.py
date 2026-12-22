"""Stage 1 foundation tests: derived product options and the JobSpec resolver."""

from decimal import Decimal
from types import SimpleNamespace

import pytest

from apps.cutter.models import CutterProfile
from apps.estimates.models import PaperStock
from apps.impose.jobspec import JobSpecError, resolve_job_spec
from apps.impose.models import ImpositionTemplate, Product, Size
from apps.impose.options import (
    crease_label,
    cutter_cut_dims,
    cutter_sheet_dims,
    default_option,
    derive_option_groups,
    derive_options,
    mapped_printer_profile,
    resolve_product_job_spec,
    stock_sheet_dims,
)
from apps.impose.product_backfill import (
    backfill_cutter_profile_dimensions,
    backfill_paper_stock_dimensions,
)
from apps.routing.models import PrinterProfile

pytestmark = pytest.mark.django_db

NO_CREASE_SETTINGS = {
    "fold": {"folds": [0, 0, 0], "fold_type": "No fold"},
    "creases": [0] * 20,
}


def _size(width, height, name):
    size, _ = Size.objects.get_or_create(
        width=Decimal(str(width)),
        height=Decimal(str(height)),
        defaults={"name": name},
    )
    if size.name != name:
        size.name = name
        size.save(update_fields=["name"])
    return size


def _profile(name, cut_size, sheet_size, **fields):
    return CutterProfile.objects.create(
        name=name, cut_size=cut_size, sheet_size=sheet_size, **fields
    )


def _stock(key, name, sheet_size, **fields):
    return PaperStock.objects.create(
        key=key, name=name, sheet_size=sheet_size, **fields
    )


@pytest.fixture
def world(db):
    """A small Option A world: two cut sizes, three sheet sizes, six profiles.

    Migration-seeded stocks/profiles are deactivated first so pairing
    assertions only see this fixture's rows (each test is transactional).
    """
    PaperStock.objects.all().update(active=False)
    CutterProfile.objects.all().update(active=False)

    cut5x7 = _size(360, 504, "5 × 7 in")
    cut6x9 = _size(432, 648, "6 × 9 in")
    cut_half = _size(396, 612, "Half Page")
    sheet12 = _size(864, 1296, "12 × 18 in")
    sheet13 = _size(936, 1368, "13 × 19 in")
    sheet11x17 = _size(792, 1224, "11 × 17 in")
    sheet_letter = _size(612, 792, "Letter")

    stock12a = _stock("opt-12x18-a", "Opt 12x18 Stock A", sheet12)
    stock12b = _stock("opt-12x18-b", "Opt 12x18 Stock B", sheet12)
    stock13c = _stock("opt-13x19-c", "Opt 13x19 Stock C", sheet13)
    stock13d = _stock("opt-13x19-d", "Opt 13x19 Stock D", sheet13)
    stock11x17 = _stock("opt-11x17-t", "Opt 11x17 Stock T", sheet11x17)
    stock_letter = _stock("opt-letter", "Opt Letter Stock", sheet_letter)
    envelope = PaperStock.objects.create(
        key="opt-env", name="Opt Envelope", kind=PaperStock.Kind.ENVELOPE
    )

    cp12_flat = _profile(
        "Opt S12 5x7 Flat",
        cut5x7,
        sheet12,
        crease_lines=[{"enabled": False}],
        duplo_settings=NO_CREASE_SETTINGS,
    )
    cp13_flat = _profile(
        "Opt 5x7 on 13x19 Flat",
        cut5x7,
        sheet13,
        crease_lines=[{"enabled": False}],
        duplo_settings=NO_CREASE_SETTINGS,
    )
    cp13_creased = _profile(
        "Opt S13 5x7 Creased",
        cut5x7,
        sheet13,
        crease_lines=[
            {"source": "duplo_jm646", "position": 100.0},
            {"source": "duplo_jm646", "position": 300.0},
        ],
        duplo_settings=NO_CREASE_SETTINGS,
    )
    cp13_6x9 = _profile("Opt 6x9 on 11x17", cut6x9, sheet11x17)
    cp_letter = _profile("Opt LTR Half", cut_half, sheet_letter)
    cp12_inactive = _profile("Opt Inactive 5x7", cut5x7, sheet12, active=False)
    cp_nosheet = _profile("Opt No Sheet 5x7", cut5x7, None)

    product5x7 = Product.objects.create(
        name="5 × 7 in", final_width=Decimal("360.000"), final_height=Decimal("504.000")
    )
    product6x9 = Product.objects.create(
        name="6 × 9 in", final_width=Decimal("432.000"), final_height=Decimal("648.000")
    )

    pp13 = PrinterProfile.objects.create(
        name="Opt 13x19 Cover",
        paper_stock=stock13c,
        copies=2,
        duplex="duplex_long",
        color_mode="color",
        finishing="trim",
        fiery_options={"EFMediaType": "Plain", "EFPrintSize": "13x19"},
        printer_queue="fiery_hold",
        hold=True,
    )
    pp12 = PrinterProfile.objects.create(
        name="Opt 12x18 Cover",
        paper_stock=stock12a,
        duplex="duplex_long",
        fiery_options={"EFPrintSize": "TabloidExtra"},
        printer_queue="fiery_hold",
        hold=True,
    )
    pp_letter = PrinterProfile.objects.create(
        name="Opt Letter BW",
        paper_stock=stock_letter,
        color_mode="bw",
        fiery_options={"EFColorMode": "Grayscale"},
        printer_queue="fiery_hold",
        hold=True,
    )

    return SimpleNamespace(
        cut5x7=cut5x7,
        cut6x9=cut6x9,
        cut_half=cut_half,
        sheet12=sheet12,
        sheet13=sheet13,
        sheet11x17=sheet11x17,
        sheet_letter=sheet_letter,
        stock12a=stock12a,
        stock12b=stock12b,
        stock13c=stock13c,
        stock13d=stock13d,
        stock11x17=stock11x17,
        stock_letter=stock_letter,
        envelope=envelope,
        cp12_flat=cp12_flat,
        cp13_flat=cp13_flat,
        cp13_creased=cp13_creased,
        cp13_6x9=cp13_6x9,
        cp_letter=cp_letter,
        cp12_inactive=cp12_inactive,
        cp_nosheet=cp_nosheet,
        product5x7=product5x7,
        product6x9=product6x9,
        pp13=pp13,
        pp12=pp12,
        pp_letter=pp_letter,
    )


def _options_by_cutter(product):
    by_cutter = {}
    for option in derive_options(product):
        by_cutter.setdefault(option.cutter_profile_name, []).append(option)
    return by_cutter


# ── Derived option pairing ─────────────────────────────────────────────────


def test_derive_option_groups_pairs_cut_size_then_sheet(world):
    groups = derive_option_groups(world.product5x7)
    by_name = {g.cutter_profile.name: g for g in groups}

    # 5×7 cut matches three active profiles; the inactive and sheet-less
    # profiles and the 6×9 / letter profiles are excluded.
    assert set(by_name) == {
        "Opt S12 5x7 Flat",
        "Opt 5x7 on 13x19 Flat",
        "Opt S13 5x7 Creased",
    }
    # Each group pairs only stocks whose sheet matches the cutter's sheet.
    assert {o.paper_stock_key for o in by_name["Opt S12 5x7 Flat"].options} == {
        "opt-12x18-a",
        "opt-12x18-b",
    }
    assert {o.paper_stock_key for o in by_name["Opt 5x7 on 13x19 Flat"].options} == {
        "opt-13x19-c",
        "opt-13x19-d",
    }
    assert {o.paper_stock_key for o in by_name["Opt S13 5x7 Creased"].options} == {
        "opt-13x19-c",
        "opt-13x19-d",
    }
    # Envelopes (no sheet dimensions) never pair.
    all_keys = {o.paper_stock_key for g in groups for o in g.options}
    assert "opt-env" not in all_keys
    assert len(derive_options(world.product5x7)) == 6


def test_derive_options_empty_when_nothing_matches(world):
    product = Product.objects.create(
        name="9 × 9 in", final_width=Decimal("648.000"), final_height=Decimal("648.000")
    )
    assert derive_options(product) == []
    assert derive_option_groups(product) == []


def test_inactive_profiles_and_stocks_excluded_unless_requested(world):
    world.stock12b.active = False
    world.stock12b.save(update_fields=["active"])

    names = {g.cutter_profile.name for g in derive_option_groups(world.product5x7)}
    assert "Opt Inactive 5x7" not in names
    keys = {o.paper_stock_key for o in derive_options(world.product5x7)}
    assert "opt-12x18-b" not in keys

    names = {
        g.cutter_profile.name
        for g in derive_option_groups(world.product5x7, include_inactive=True)
    }
    assert "Opt Inactive 5x7" in names
    keys = {
        o.paper_stock_key
        for o in derive_options(world.product5x7, include_inactive=True)
    }
    assert "opt-12x18-b" in keys


def test_dimension_readers_prefer_columns_then_fall_back_to_fks(world):
    # Created via the ORM the Stage 1 columns are NULL: FK fallback applies.
    assert world.cp12_flat.cut_width is None
    assert cutter_cut_dims(world.cp12_flat) == (Decimal("360.000"), Decimal("504.000"))
    assert cutter_sheet_dims(world.cp12_flat) == (
        Decimal("864.000"),
        Decimal("1296.000"),
    )
    assert world.stock12a.sheet_width is None
    assert stock_sheet_dims(world.stock12a) == (Decimal("864.000"), Decimal("1296.000"))

    # After the backfill the columns carry the same values.
    backfill_cutter_profile_dimensions(CutterProfile)
    backfill_paper_stock_dimensions(PaperStock)
    world.cp12_flat.refresh_from_db()
    world.stock12a.refresh_from_db()
    assert world.cp12_flat.cut_width == Decimal("360.000")
    assert cutter_cut_dims(world.cp12_flat) == (Decimal("360.000"), Decimal("504.000"))
    assert stock_sheet_dims(world.stock12a) == (Decimal("864.000"), Decimal("1296.000"))
    # Pairing is unchanged whether dims come from columns or FKs.
    assert len(derive_options(world.product5x7)) == 6


# ── Labels ─────────────────────────────────────────────────────────────────


def test_option_labels_distinguish_sheet_crease_and_stock(world):
    by_cutter = _options_by_cutter(world.product5x7)
    labels = [o.label for options in by_cutter.values() for o in options]
    assert len(labels) == len(set(labels))

    flat12 = by_cutter["Opt S12 5x7 Flat"]
    assert all("Opt S12 5x7 Flat" in o.label for o in flat12)
    assert all("12 × 18 in" in o.label for o in flat12)
    assert all("no crease" in o.label for o in flat12)
    assert {o.paper_stock_name for o in flat12} == {
        "Opt 12x18 Stock A",
        "Opt 12x18 Stock B",
    }
    assert all(o.paper_stock_name in o.label for o in flat12)

    # 5×7 on 12×18 vs 13×19 is distinguished by the sheet size in the label.
    flat13 = by_cutter["Opt 5x7 on 13x19 Flat"][0]
    assert "13 × 19 in" in flat13.label
    assert flat13.label != flat12[0].label

    # Crease variants on the same sheet are distinguished by the crease label.
    creased = by_cutter["Opt S13 5x7 Creased"][0]
    assert "2 creases" in creased.label
    assert "13 × 19 in" in creased.label
    assert creased.label != flat13.label
    assert creased.crease_label == "2 creases"
    assert flat13.crease_label == "no crease"


def test_crease_label_variants():
    tri = CutterProfile(
        name="tri",
        crease_lines=[],
        duplo_settings={"fold": {"fold_type": "Tri fold"}, "creases": [100, 0, 200]},
    )
    assert crease_label(tri) == "Tri fold, 2 creases"

    single = CutterProfile(
        name="single", crease_lines=[{"enabled": True}], duplo_settings={}
    )
    assert crease_label(single) == "1 crease"

    flat = CutterProfile(
        name="flat",
        crease_lines=[{"enabled": False}],
        duplo_settings={"fold": {"fold_type": "No fold"}},
    )
    assert crease_label(flat) == "no crease"


# ── Default option helper ──────────────────────────────────────────────────


def test_default_option_returns_single_unambiguous_option(world):
    # 6×9 has exactly one profile on 11×17 with exactly one stock.
    option = default_option(world.product6x9)
    assert option is not None
    assert option.cutter_profile_name == "Opt 6x9 on 11x17"
    assert option.paper_stock_key == "opt-11x17-t"


def test_default_option_none_when_ambiguous(world):
    assert default_option(world.product5x7) is None


def test_default_option_prefers_explicit_product_defaults(world):
    world.product5x7.default_cutter_profile = world.cp12_flat
    world.product5x7.default_paper_stock = world.stock12a
    world.product5x7.save()
    option = default_option(world.product5x7)
    assert option is not None
    assert option.cutter_profile_id == world.cp12_flat.pk
    assert option.paper_stock_id == world.stock12a.pk


def test_default_option_ignores_invalid_explicit_defaults(world):
    # Sheet-mismatched pair is not a valid derived option.
    world.product5x7.default_cutter_profile = world.cp12_flat
    world.product5x7.default_paper_stock = world.stock13c
    world.product5x7.save()
    assert default_option(world.product5x7) is None


# ── PrinterProfile mapping helper ──────────────────────────────────────────


def test_mapped_printer_profile(world):
    assert mapped_printer_profile(world.stock13c) == world.pp13
    assert mapped_printer_profile(world.stock13d) is None
    assert mapped_printer_profile(None) is None


def test_mapped_printer_profile_ignores_debug_and_prefers_active(world):
    PrinterProfile.objects.create(
        name="Opt PDF Debug",
        paper_stock=world.stock13d,
        printer_queue="PDF",
        hold=False,
    )
    assert mapped_printer_profile(world.stock13d) is None

    inactive = PrinterProfile.objects.create(
        name="Opt Inactive PP", paper_stock=world.stock13d, active=False
    )
    # Only inactive + debug map to the stock: the inactive one is the mapping.
    assert mapped_printer_profile(world.stock13d) == inactive

    active = PrinterProfile.objects.create(
        name="Opt Active PP", paper_stock=world.stock13d, active=True
    )
    assert mapped_printer_profile(world.stock13d) == active


# ── Resolver parity with template resolution ───────────────────────────────


def _assert_same_spec(spec_a, spec_b):
    assert spec_a.geometry.to_dict() == spec_b.geometry.to_dict()
    assert spec_a.media.to_dict() == spec_b.media.to_dict()
    assert spec_a.print.to_dict() == spec_b.print.to_dict()
    assert list(spec_a.warnings) == list(spec_b.warnings)


def test_resolve_product_job_spec_matches_template_with_explicit_profile(world):
    template = ImpositionTemplate.objects.create(
        name="Opt T13",
        cutter_profile=world.cp13_flat,
        paper_stock=world.stock13c,
        printer_profile=world.pp13,
    )
    spec_template = resolve_job_spec(template, validate_fiery=False)
    spec_option = resolve_product_job_spec(
        world.product5x7,
        world.cp13_flat,
        world.stock13c,
        printer_profile=world.pp13,
        validate_fiery=False,
    )
    _assert_same_spec(spec_option, spec_template)
    assert spec_option.template_id is None
    assert spec_option.template_name == "5 × 7 in"
    # copies comes from the PrinterProfile on both paths.
    assert spec_option.print.copies == 2


def test_resolve_product_job_spec_default_uses_mapped_profile(world):
    template = ImpositionTemplate.objects.create(
        name="Opt T13",
        cutter_profile=world.cp13_flat,
        paper_stock=world.stock13c,
        printer_profile=world.pp13,
    )
    spec_template = resolve_job_spec(template, validate_fiery=False)
    # No explicit printer_profile: the stock-mapped profile is found.
    spec_option = resolve_product_job_spec(
        world.product5x7, world.cp13_flat, world.stock13c, validate_fiery=False
    )
    _assert_same_spec(spec_option, spec_template)
    assert spec_option.print.source == "printer_profile"
    assert spec_option.print.printer_profile_id == world.pp13.pk


def test_resolve_product_job_spec_falls_back_to_stock_preset(world):
    stock = world.stock13d
    stock.duplex = "simplex"
    stock.color_mode = "bw"
    stock.finishing = "pad"
    stock.fiery_options = {"EFMediaType": "CoatedMatteOffset"}
    stock.extra_lpr_options = "Foo=Bar"
    stock.fiery_preset_id = "preset-9"
    stock.save()

    spec = resolve_product_job_spec(
        world.product5x7, world.cp13_flat, stock, validate_fiery=False
    )
    assert spec.print.source == "paper_stock"
    assert spec.print.duplex == "simplex"
    assert spec.print.color_mode == "bw"
    assert spec.print.finishing == "pad"
    assert spec.print.fiery_options == {"EFMediaType": "CoatedMatteOffset"}
    assert spec.print.extra_lpr_options == "Foo=Bar"
    assert spec.print.fiery_preset_id == "preset-9"
    assert spec.print.printer_queue == "fiery_hold"
    assert spec.print.hold is True
    # The folded fields map through the existing Fiery attribute mapping.
    assert spec.print.attributes["EFScaleToFit"] == "OFF"
    assert spec.print.attributes["EFDuplex"] == "False"
    assert spec.print.attributes["num copies"] == "1"
    assert spec.media.paper_stock_key == "opt-13x19-d"
    assert spec.geometry.sheet_width == 936.0
    assert spec.geometry.sheet_height == 1368.0


def test_resolve_product_job_spec_rejects_cutter_with_wrong_cut_size(world):
    with pytest.raises(JobSpecError, match="does not match product final size"):
        resolve_product_job_spec(
            world.product5x7, world.cp13_6x9, world.stock13c, validate_fiery=False
        )


def test_resolve_product_job_spec_rejects_sheet_mismatch(world):
    with pytest.raises(JobSpecError, match="does not match cutter profile sheet"):
        resolve_product_job_spec(
            world.product5x7, world.cp12_flat, world.stock13c, validate_fiery=False
        )


def test_job_spec_parity_across_template_archetypes(world):
    """Every current template archetype resolves identically via the option path."""
    stock13d = world.stock13d
    stock13d.duplex = "duplex_short"
    stock13d.fiery_options = {"EFPrintSize": "13x19"}
    stock13d.save()

    templates = [
        # 12×18 cover: profile mapped to the template's stock.
        ImpositionTemplate.objects.create(
            name="Opt T12",
            cutter_profile=world.cp12_flat,
            paper_stock=world.stock12a,
            printer_profile=world.pp12,
        ),
        # 13×19 cover.
        ImpositionTemplate.objects.create(
            name="Opt T13",
            cutter_profile=world.cp13_flat,
            paper_stock=world.stock13c,
            printer_profile=world.pp13,
        ),
        # Letter, black & white.
        ImpositionTemplate.objects.create(
            name="Opt TLetter",
            cutter_profile=world.cp_letter,
            paper_stock=world.stock_letter,
            printer_profile=world.pp_letter,
        ),
        # Creased 5×7 on 13×19 with no PrinterProfile paired.
        ImpositionTemplate.objects.create(
            name="Opt TNoPP",
            cutter_profile=world.cp13_creased,
            paper_stock=stock13d,
        ),
    ]

    for template in templates:
        cut_size = template.cutter_profile.cut_size
        product, _ = Product.objects.get_or_create(
            final_width=cut_size.width,
            final_height=cut_size.height,
            defaults={"name": f"Product for {template.name}"},
        )
        spec_template = resolve_job_spec(template, validate_fiery=False)

        # Explicit profile: full parity including print settings.
        spec_option = resolve_product_job_spec(
            product,
            template.cutter_profile,
            template.paper_stock,
            printer_profile=template.printer_profile,
            validate_fiery=False,
        )
        assert spec_option.geometry.to_dict() == spec_template.geometry.to_dict()
        assert spec_option.media.to_dict() == spec_template.media.to_dict()
        if template.printer_profile_id:
            assert spec_option.print.to_dict() == spec_template.print.to_dict()
            assert list(spec_option.warnings) == list(spec_template.warnings)

        # Default resolution: geometry/media always parity; print follows the
        # stock-mapped profile when one exists, else the stock's folded preset.
        spec_default = resolve_product_job_spec(
            product,
            template.cutter_profile,
            template.paper_stock,
            validate_fiery=False,
        )
        assert spec_default.geometry.to_dict() == spec_template.geometry.to_dict()
        assert spec_default.media.to_dict() == spec_template.media.to_dict()
        if template.printer_profile_id and (
            mapped_printer_profile(template.paper_stock) is not None
        ):
            assert spec_default.print.to_dict() == spec_template.print.to_dict()
        elif template.printer_profile_id is None:
            assert spec_default.print.source == "paper_stock"
            assert spec_default.print.duplex == "duplex_short"
