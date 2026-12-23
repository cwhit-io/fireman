"""Tests for aspect-ratio product shape icons with fold/crease lines."""

import pytest

from apps.cutter.models import CutterProfile
from apps.impose.models import Product
from apps.impose.product_shape import product_shape_svg


def make_profile(**kwargs):
    defaults = {
        "name": "Test profile",
        "sheet_width": 936,
        "sheet_height": 1368,
        "cut_width": 612,
        "cut_height": 792,
        "columns": 1,
        "rows": 1,
    }
    defaults.update(kwargs)
    return CutterProfile.objects.create(**defaults)


def make_product(width, height, profile=None):
    return Product.objects.create(
        name="Test product",
        final_width=width,
        final_height=height,
        default_cutter_profile=profile,
    )


@pytest.mark.django_db
def test_plain_box_when_product_has_no_profile():
    product = make_product(612, 792)
    svg = product_shape_svg(product)
    assert svg.startswith("<svg")
    assert 'viewBox="0 0 612 792"' in svg
    assert "<rect" in svg
    assert "<line" not in svg


@pytest.mark.django_db
def test_half_fold_crease_drawn_vertical_at_piece_midpoint():
    # Sheet-centred 1-up grid: margin_top = (1368 - 792) / 2 = 288, so the
    # sheet-space crease at 684 pt lands at 396 pt = half of the 792 pt cut.
    # The folded shape is rotated so the crease renders vertical.
    profile = make_profile(crease_lines=[{"position": 684}])
    product = make_product(612, 792, profile)
    svg = product_shape_svg(product)
    assert 'viewBox="0 0 792 612"' in svg
    assert svg.count("<line") == 1
    assert 'x1="396"' in svg
    assert "stroke-dasharray" in svg


@pytest.mark.django_db
def test_tri_fold_draws_two_vertical_creases():
    profile = make_profile(
        crease_lines=[{"position": 553.608}, {"position": 819.216}]
    )
    product = make_product(612, 792, profile)
    svg = product_shape_svg(product)
    assert 'viewBox="0 0 792 612"' in svg
    assert svg.count("<line") == 2
    assert 'x1="265.608"' in svg
    assert 'x1="531.216"' in svg


@pytest.mark.django_db
def test_rotated_profile_crease_orientation():
    # Product stored landscape (792x612) against a portrait profile cut
    # (612x792): the cell mapping transposes the axes, and the icon rotation
    # then renders the crease horizontal in the rotated 612x792 frame.
    profile = make_profile()
    product = make_product(792, 612, profile)
    svg = product_shape_svg(product)
    assert 'viewBox="0 0 792 612"' in svg
    assert svg.count("<line") == 0  # no creases on this profile
    profile.crease_lines = [{"position": 684}]
    profile.save(update_fields=["crease_lines"])
    svg = product_shape_svg(product)
    assert 'viewBox="0 0 612 792"' in svg
    assert svg.count("<line") == 1
    assert 'y1="396"' in svg


@pytest.mark.django_db
def test_multi_up_grid_maps_sheet_crease_into_piece():
    # 2x2 grid of 396x612 cells on a 936x1368 sheet, zero margins/gutters:
    # margin_top = (1368 - 1224) / 2 = 72, so the crease at 369.072 lands at
    # 297.072 pt inside the first row's piece; the icon rotates vertical.
    profile = make_profile(
        cut_width=396,
        cut_height=612,
        columns=2,
        rows=2,
        crease_lines=[{"position": 369.072}, {"position": 999}],
    )
    product = make_product(396, 612, profile)
    svg = product_shape_svg(product)
    assert 'viewBox="0 0 612 396"' in svg
    assert svg.count("<line") == 1
    assert 'x1="297.072"' in svg
