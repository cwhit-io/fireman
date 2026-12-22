import re
from io import BytesIO

from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, render
from reportlab.lib.colors import HexColor, white
from reportlab.pdfgen import canvas as rl_canvas

from .models import Product, Size
from .serialization import (
    EXPORT_VERSION as _SERIALIZATION_EXPORT_VERSION,
)
from .serialization import template_to_dict

EXPORT_VERSION = _SERIALIZATION_EXPORT_VERSION

# Icon shown for a product category, matched by keyword against the category
# name (case-insensitive, first match wins). Anything unmatched gets "default".
_CATEGORY_ICON_KEYWORDS = (
    ("bookmark", "bookmark"),
    ("postcard", "postcard"),
    ("poster", "poster"),
    ("card", "card"),
    ("letter", "document"),
    ("flyer", "document"),
    ("brochure", "document"),
)


def _category_icon(name):
    lowered = (name or "").lower()
    for keyword, icon in _CATEGORY_ICON_KEYWORDS:
        if keyword in lowered:
            return icon
    return "default"


def print_templates(request):
    """Public page listing published products grouped by category."""
    products_qs = (
        Product.objects.filter(is_published=True, is_active=True)
        .select_related("category")
        .order_by("category__name", "name")
    )

    # Build a list of (category_name, [products]) groups.
    # Products with no category are collected under None → displayed last as "Other".
    groups: dict[str | None, list] = {}
    for product in products_qs:
        key = product.category.name if product.category_id else None
        groups.setdefault(key, []).append(product)

    # Sort: named categories first (alphabetical), uncategorised last
    named = sorted(
        ((k, v) for k, v in groups.items() if k is not None), key=lambda t: t[0]
    )
    if None in groups:
        named.append((None, groups[None]))

    # Attach an icon to each group
    sorted_groups = [(name, products, _category_icon(name)) for name, products in named]
    total_count = sum(len(products) for _, products, _ in sorted_groups)

    return render(
        request,
        "impose/print_templates.html",
        {"groups": sorted_groups, "total_count": total_count},
    )


_BLEED_PT = 9.0  # 0.125 in


def _template_pdf_response(name, cut_w, cut_h, orientation):
    """Build the bleed-guide PDF download for a finished cut size.

    ``cut_w``/``cut_h`` are the final dimensions in points; ``orientation``
    picks which edge is treated as the width. Shared by the product-keyed
    download (public templates page) and the legacy Size-keyed one (kept so
    existing bookmarks keep working).
    """
    if orientation not in ("portrait", "landscape"):
        raise Http404

    if orientation == "landscape":
        cut_w, cut_h = max(cut_w, cut_h), min(cut_w, cut_h)
    else:
        cut_w, cut_h = min(cut_w, cut_h), max(cut_w, cut_h)

    bleed = _BLEED_PT
    safe = _BLEED_PT  # 0.125 in safe zone inside cut line

    page_w = cut_w + 2 * bleed
    page_h = cut_h + 2 * bleed

    buf = BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=(page_w, page_h))

    # Bleed zone background
    c.setFillColor(HexColor("#FFCCCC"))
    c.rect(0, 0, page_w, page_h, fill=1, stroke=0)

    # Cut area (white)
    c.setFillColor(white)
    c.rect(bleed, bleed, cut_w, cut_h, fill=1, stroke=0)

    # Cut line — red dashed
    c.setStrokeColor(HexColor("#FF0000"))
    c.setLineWidth(0.5)
    c.setDash([3, 2])
    c.rect(bleed, bleed, cut_w, cut_h, fill=0, stroke=1)
    c.setDash()

    # Safe zone — blue dashed
    c.setStrokeColor(HexColor("#0055FF"))
    c.setLineWidth(0.4)
    c.setDash([2, 3])
    c.rect(
        bleed + safe, bleed + safe, cut_w - 2 * safe, cut_h - 2 * safe, fill=0, stroke=1
    )
    c.setDash()

    # Centre label
    c.setFillColor(HexColor("#999999"))
    c.setFont("Helvetica-Bold", 7)
    c.drawCentredString(page_w / 2, page_h / 2 + 4, name)
    c.setFont("Helvetica", 5.5)
    c.drawCentredString(
        page_w / 2,
        page_h / 2 - 4,
        '{w}" \u00d7 {h}"  +  0.125" bleed  \u2022  {o}'.format(
            w=f"{cut_w / 72:g}", h=f"{cut_h / 72:g}", o=orientation
        ),
    )

    # Legend — bottom-left, inside safe zone
    c.setFont("Helvetica", 4)
    c.setFillColor(HexColor("#FF0000"))
    c.drawString(bleed + safe + 2, bleed + safe + 3, "- Cut line")
    c.setFillColor(HexColor("#0055FF"))
    c.drawString(bleed + safe + 2, bleed + safe + 9, "- Safe zone")

    c.showPage()
    c.save()

    safe_name = re.sub(r"[^\w\-]", "_", name)
    response = HttpResponse(buf.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = (
        f'attachment; filename="{safe_name}_{orientation}_template.pdf"'
    )
    return response


def print_size_template_pdf(request, pk, orientation):
    """Legacy Size-keyed PDF download, kept so existing bookmarks keep working."""
    size = get_object_or_404(Size, pk=pk)
    return _template_pdf_response(
        size.name, float(size.width), float(size.height), orientation
    )


def print_product_template_pdf(request, pk, orientation):
    """PDF download for a published product, linked from the public page."""
    product = get_object_or_404(Product, pk=pk, is_published=True, is_active=True)
    return _template_pdf_response(
        product.name,
        float(product.final_width),
        float(product.final_height),
        orientation,
    )


# ── JSON export / import helpers (backwards-compatible wrappers) ─────────────


def _template_to_dict(tmpl) -> dict:
    """Serialise one template to a plain dict (dimensions in inches)."""
    return template_to_dict(tmpl)


def _build_preview_svg(data: dict) -> str:
    """
    Build a to-scale SVG preview of the imposition layout.

    *data* is a dict of form values (all in inches as strings).
    The grid is automatically centred on the sheet — no explicit margins.
    Returns an SVG string.
    """

    def _f(key, default=0.0):
        try:
            return float(data.get(key) or default)
        except (ValueError, TypeError):
            return float(default)

    sheet_w = _f("sheet_width")
    sheet_h = _f("sheet_height")
    bleed = _f("bleed")
    cols = max(1, int(_f("columns", 1)))
    rows = max(1, int(_f("rows", 1)))
    cut_w = _f("cut_width")
    cut_h = _f("cut_height")
    barcode_x = _f("barcode_x", -1)
    barcode_y = _f("barcode_y", -1)
    barcode_w_in = _f("barcode_width", 1.25)  # DC-646 default: 1.25"
    barcode_h_in = _f("barcode_height", 0.35)  # DC-646 default: 0.35"
    has_barcode = bool(data.get("barcode_x") and data.get("barcode_y"))
    margin_left = _f("margin_left")
    margin_right = _f("margin_right")
    margin_top = _f("margin_top")
    margin_bottom = _f("margin_bottom")

    if sheet_w <= 0 or sheet_h <= 0:
        return '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="60"><text x="10" y="30" fill="#999" font-size="14">Enter sheet dimensions to preview.</text></svg>'

    # Scale to fit in 560px wide canvas
    max_canvas_w = 560.0
    max_canvas_h = 420.0
    scale = min(max_canvas_w / sheet_w, max_canvas_h / sheet_h)
    svg_w = sheet_w * scale
    svg_h = sheet_h * scale

    def _opt_f(key):
        raw = data.get(key)
        if raw in (None, ""):
            return None
        try:
            return float(raw)
        except (TypeError, ValueError):
            return None

    # Optional grid placement resolved by the payload builder (mirrors the
    # impose engine's margin handling); falls back to legacy auto-centring.
    offset_x_override = _opt_f("grid_offset_x")
    offset_y_override = _opt_f("grid_offset_y")

    if cut_w > 0 and cut_h > 0:
        # Cell size = cut size + bleed on all sides
        cell_w = cut_w + 2 * bleed
        cell_h = cut_h + 2 * bleed
        grid_w = cols * cell_w
        grid_h = rows * cell_h
        if offset_x_override is not None and offset_y_override is not None:
            offset_x = offset_x_override
            offset_y = offset_y_override
        elif grid_w <= sheet_w and grid_h <= sheet_h:
            # Auto-centre the grid on the sheet
            offset_x = (sheet_w - grid_w) / 2
            offset_y = (sheet_h - grid_h) / 2
        else:
            # Match the impose engine: anchor overflows at the sheet origin
            offset_x = 0.0
            offset_y = 0.0
    else:
        cell_w = max(0.0, (sheet_w - margin_left - margin_right) / cols)
        cell_h = max(0.0, (sheet_h - margin_top - margin_bottom) / rows)
        offset_x = margin_left
        offset_y = margin_top

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{svg_w:.1f}" height="{svg_h:.1f}" viewBox="0 0 {svg_w:.1f} {svg_h:.1f}">',
        # Sheet background
        f'<rect width="{svg_w:.1f}" height="{svg_h:.1f}" fill="#f9fafb" stroke="#d1d5db" stroke-width="1.5"/>',
    ]

    # Derived cutter-line overlays (e.g. creases) at absolute sheet positions.
    # Conventions match the Duplo derivation: transverse lines are measured
    # from the lead (top) edge, longitudinal lines from the right edge.
    drawn_kinds: list[str] = []
    for overlay in data.get("lines") or []:
        try:
            position_in = float(overlay.get("position_in"))
        except (TypeError, ValueError):
            continue
        orientation = overlay.get("orientation")
        kind = str(overlay.get("kind") or "line")
        if orientation == "transverse":
            if not 0.0 <= position_in <= sheet_h:
                continue
            y = position_in * scale
            lines.append(
                f'<line x1="0" y1="{y:.2f}" x2="{svg_w:.2f}" y2="{y:.2f}" '
                'stroke="#d97706" stroke-width="1.2" stroke-dasharray="6,3"/>'
            )
        elif orientation == "longitudinal":
            x_in = sheet_w - position_in
            if not 0.0 <= x_in <= sheet_w:
                continue
            x = x_in * scale
            lines.append(
                f'<line x1="{x:.2f}" y1="0" x2="{x:.2f}" y2="{svg_h:.2f}" '
                'stroke="#d97706" stroke-width="1.2" stroke-dasharray="6,3"/>'
            )
        else:
            continue
        if kind not in drawn_kinds:
            drawn_kinds.append(kind)

    # Draw cells
    for r in range(rows):
        for c in range(cols):
            cx = offset_x + c * cell_w
            cy = offset_y + r * cell_h
            # Cell outer (including bleed)
            cell_x = cx * scale
            cell_y = cy * scale
            cell_sw = cell_w * scale
            cell_sh = cell_h * scale
            lines.append(
                f'<rect x="{cell_x:.2f}" y="{cell_y:.2f}" width="{cell_sw:.2f}" height="{cell_sh:.2f}" fill="none" stroke="#e5e7eb" stroke-width="0.6"/>'
            )
            # Trim area (inside bleed)
            trim_x = (cx + bleed) * scale
            trim_y = (cy + bleed) * scale
            trim_w = max(0, (cell_w - 2 * bleed) * scale)
            trim_h = max(0, (cell_h - 2 * bleed) * scale)
            lines.append(
                f'<rect x="{trim_x:.2f}" y="{trim_y:.2f}" width="{trim_w:.2f}" height="{trim_h:.2f}" fill="#dbeafe" fill-opacity="0.3" stroke="#3b82f6" stroke-width="1"/>'
            )
            # Cell label
            label_x = (cx + cell_w / 2) * scale
            label_y = (cy + cell_h / 2) * scale
            label = f"{c + 1},{r + 1}"
            lines.append(
                f'<text x="{label_x:.1f}" y="{label_y:.1f}" text-anchor="middle" dominant-baseline="middle" font-size="{max(6, min(11, cell_w * scale / 4)):.0f}" fill="#6b7280">{label}</text>'
            )

    # Draw barcode marker if position is set
    # DC-646 Code 39 specs: configurable width × height (default 1.25" × 0.35")
    # Detect barcode overlap with any cell's trim area.
    # barcode_y is from the bottom of the sheet (PDF convention); convert to
    # "from top" for consistent comparison with SVG/grid coordinates.
    barcode_overlaps_trim = False
    if has_barcode and barcode_x >= 0 and barcode_y >= 0:
        bc_left = barcode_x
        bc_right = barcode_x + barcode_w_in
        bc_top = sheet_h - barcode_y - barcode_h_in  # from top of sheet
        bc_bottom = sheet_h - barcode_y  # from top of sheet
        for r in range(rows):
            for c in range(cols):
                cx = offset_x + c * cell_w
                cy = offset_y + r * cell_h
                trim_left = cx + bleed
                trim_right = cx + cell_w - bleed
                trim_top = cy + bleed
                trim_bottom = cy + cell_h - bleed
                if (
                    bc_right > trim_left
                    and bc_left < trim_right
                    and bc_bottom > trim_top
                    and bc_top < trim_bottom
                ):
                    barcode_overlaps_trim = True
                    break
            if barcode_overlaps_trim:
                break

    if has_barcode and barcode_x >= 0 and barcode_y >= 0:
        bx = barcode_x * scale
        # SVG Y axis is top-down; barcode_y is from bottom of sheet
        by = (sheet_h - barcode_y - barcode_h_in) * scale
        bw = barcode_w_in * scale
        bh = barcode_h_in * scale
        fill_color = "#ef4444" if barcode_overlaps_trim else "#f97316"
        stroke_color = "#dc2626" if barcode_overlaps_trim else "#ea580c"
        lines.append(
            f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bh:.1f}" fill="{fill_color}" fill-opacity="0.8" stroke="{stroke_color}" stroke-width="1"/>'
        )
        # Vertical bars to suggest Code 39 pattern
        num_bars = 9
        if num_bars > 0 and bw > 0:
            bar_gap = bw / (num_bars * 2 - 1)
            for i in range(num_bars):
                bar_x = bx + i * bar_gap * 2
                bar_w = bar_gap if i % 3 else bar_gap * 1.5
                lines.append(
                    f'<rect x="{bar_x:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" fill="{stroke_color}" fill-opacity="0.5"/>'
                )
        lines.append(
            f'<text x="{bx + bw / 2:.1f}" y="{by - 3:.1f}" text-anchor="middle" font-size="8" fill="{stroke_color}">Code 39 (DC-646)</text>'
        )

    # Dimension labels
    lines.append(
        f'<text x="{svg_w / 2:.1f}" y="{svg_h - 4:.1f}" text-anchor="middle" font-size="9" fill="#6b7280">{sheet_w:g}" wide</text>'
    )
    lines.append(
        f'<text x="4" y="{svg_h / 2:.1f}" text-anchor="middle" font-size="9" fill="#6b7280" transform="rotate(-90 4 {svg_h / 2:.1f})">{sheet_h:g}" tall</text>'
    )

    if drawn_kinds:
        legend = "   ".join(f"– – {kind}" for kind in drawn_kinds)
        lines.append(
            f'<rect x="2" y="2" width="{max(64.0, len(legend) * 4.8):.0f}" height="13" '
            'fill="#fffbeb" fill-opacity="0.9" stroke="#fcd34d" stroke-width="0.5"/>'
        )
        lines.append(
            f'<text x="6" y="11.5" font-size="8" fill="#b45309">{legend}</text>'
        )

    lines.append("</svg>")
    svg = "\n".join(lines)

    if barcode_overlaps_trim:
        warning = (
            '<div style="margin-top:6px;padding:5px 8px;background:#fef2f2;border:1px solid #fca5a5;'
            'border-radius:4px;font-size:11px;color:#b91c1c;line-height:1.4;">'
            "&#9888; Barcode overlaps the trim area. Artwork may be obscured. "
            "You can still save — uncheck <em>Print barcode</em> if this is intentional."
            "</div>"
        )
        return f"<div>{svg}{warning}</div>"

    return svg
