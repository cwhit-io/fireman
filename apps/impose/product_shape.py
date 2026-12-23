"""Aspect-ratio shape icons for products, with fold/crease lines when applicable.

The catalog pages show one shape per product at its real cut proportions. When
the product's default CutterProfile derives Duplo crease lines, those folds are
drawn as dashed lines inside the shape; otherwise a plain aspect-ratio box is
returned. Crease positions are stored in sheet space (transverse, in points
from the lead/top edge) and are mapped into a single cut piece through the
profile's grid geometry, matching the impose engine's margin resolution.
"""

from django.utils.safestring import mark_safe

from apps.cutter.duplo_geometry import DuploGeometryError, derive_duplo_layout

from .models import shape_preview_box


def _cell_crease_lines(layout, product_w, product_h):
    """Return crease lines in product icon coordinates.

    Each line is ``("h", y)`` (horizontal) or ``("v", x)`` (vertical). Only the
    first grid cell that a crease crosses is used; cells of a consistent grid
    agree. Returns an empty list when no crease crosses a cut piece.
    """
    if not layout.crease_positions_pt:
        return []
    if not layout.cut_width_pt or not layout.cut_height_pt:
        return []
    bleed = float(layout.bleed_pt or 0.0)
    cut_h = float(layout.cut_height_pt)
    cell_h = cut_h + 2 * bleed
    # A profile cut stored rotated against the product transposes the axes and
    # turns each transverse crease vertical in product icon space.
    rotated = (float(layout.cut_width_pt), cut_h) != (product_w, product_h)
    for row in range(int(layout.rows)):
        y0 = float(layout.margin_top_pt) + row * (
            cell_h + float(layout.gutter_vertical_pt)
        )
        lines = []
        for position in layout.crease_positions_pt:
            local = float(position) - y0 - bleed
            if not 0 < local < cut_h:
                continue
            lines.append(("v" if rotated else "h", local))
        if lines:
            return lines
    return []


def _icon_box(pw, ph, *, longest, max_area, max_px):
    """Pixel box for the icon, keeping real proportions.

    With *max_area*, all icons on a page share one compressed scale: the
    longest side grows with the fourth root of the cut-area ratio against the
    page's largest product, so a business card stays visible while flyers and
    posters are visibly larger. Without it, fall back to normalizing the
    longest side to *longest* pixels.
    """
    if max_area:
        area_ratio = (pw * ph) / max_area
        longest_px = max(8.0, max_px * area_ratio**0.25)
        scale = longest_px / max(pw, ph)
        return max(1, round(pw * scale)), max(1, round(ph * scale))
    return shape_preview_box(pw, ph, longest=longest)


def product_shape_svg(product, *, longest=36, max_area=None, max_px=40):
    """Return a safe SVG shape icon for *product*.

    The shape keeps the product's real aspect ratio. Fold/crease lines come
    from the product's default cutter profile when it derives any; products
    without a profile or without creases get a plain aspect-ratio box.
    Folded/creased shapes are rotated 90° counterclockwise so their crease
    lines render vertical. When *max_area* is given, icons share a compressed
    scale against that area so relative sizes are comparable across the
    catalog.
    """
    try:
        pw = float(product.final_width)
        ph = float(product.final_height)
    except (TypeError, ValueError):
        return ""
    if pw <= 0 or ph <= 0:
        return ""

    lines = []
    profile = product.default_cutter_profile
    if profile is not None and getattr(profile, "crease_lines", None):
        # Only explicitly configured creases are drawn: an empty crease_lines
        # list derives default midpoints for the Duplo codec, which is not a
        # catalog fold intent. Disabled entries derive no lines.
        try:
            layout = derive_duplo_layout(profile)
        except DuploGeometryError:
            layout = None
        if layout is not None:
            lines = _cell_crease_lines(layout, pw, ph)

    if lines:
        # Rotate folded/creased shapes 90° counterclockwise so the crease
        # lines render vertical; positions keep their exact proportions.
        orig_pw = pw
        pw, ph = ph, pw
        lines = [
            ("v", pos) if kind == "h" else ("h", orig_pw - pos)
            for kind, pos in lines
        ]

    box_w, box_h = _icon_box(pw, ph, longest=longest, max_area=max_area, max_px=max_px)
    stroke = max(pw, ph) * 0.035
    inset = stroke / 2
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{box_w}" height="{box_h}"'
        f' viewBox="0 0 {pw:g} {ph:g}" aria-hidden="true">',
        f'<rect x="{inset:g}" y="{inset:g}" width="{pw - 2 * inset:g}"'
        f' height="{ph - 2 * inset:g}" rx="{stroke:g}"'
        f' fill="var(--color-primary)" fill-opacity="0.14"'
        f' stroke="var(--color-primary)" stroke-width="{stroke:g}"/>',
    ]
    for kind, pos in lines:
        if kind == "h":
            parts.append(
                f'<line x1="{inset:g}" y1="{pos:g}" x2="{pw - inset:g}" y2="{pos:g}"'
                f' stroke="var(--color-primary)" stroke-width="{stroke:g}"'
                f' stroke-dasharray="{stroke * 2.2:g} {stroke * 1.6:g}"'
                f' stroke-opacity="0.8"/>'
            )
        else:
            parts.append(
                f'<line x1="{pos:g}" y1="{inset:g}" x2="{pos:g}" y2="{ph - inset:g}"'
                f' stroke="var(--color-primary)" stroke-width="{stroke:g}"'
                f' stroke-dasharray="{stroke * 2.2:g} {stroke * 1.6:g}"'
                f' stroke-opacity="0.8"/>'
            )
    parts.append("</svg>")
    return mark_safe("".join(parts))
