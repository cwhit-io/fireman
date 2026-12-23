"""
Imposition services — wrap PyPDF to place input pages onto press sheets.
"""

from __future__ import annotations

import logging
import zlib
from dataclasses import dataclass
from typing import IO

from apps.cutter.duplo_geometry import profile_barcode_value

from .barcode import (
    BARCODE_BLOCK_HEIGHT_PT,
    BARCODE_BLOCK_WIDTH_PT,
    barcode_pdf_stream,
    encode_job_number,
    resolve_barcode_placement,
)
from .jobspec import resolve_geometry

logger = logging.getLogger(__name__)

# ── PDF geometry helpers ───────────────────────────────────────────────────

# Well-known print trim sizes in PDF points (1 pt = 1/72 in).
# These are the *finished* (cut) dimensions without bleed.
_STANDARD_TRIM_SIZES_PT: dict[str, tuple[float, float]] = {
    'Business Card (3.5×2")': (252.0, 144.0),
    '4×6"': (288.0, 432.0),
    '5×7"': (360.0, 504.0),
    '5×8"': (360.0, 576.0),
    'Half Letter (5.5×8.5")': (396.0, 612.0),
    '6×9"': (432.0, 648.0),
    '8×10"': (576.0, 720.0),
    'Letter (8.5×11")': (612.0, 792.0),
    'Tabloid (11×17")': (792.0, 1224.0),
    '12×18"': (864.0, 1296.0),
}

# Common bleed amounts in PDF points to probe when inferring trim from MediaBox.
_COMMON_BLEEDS_PT: tuple[float, ...] = (
    9.0,  # 0.125" (1/8") — industry standard
    4.5,  # 0.0625" (1/16")
    3 * 72 / 25.4,  # 3 mm ≈ 8.504 pt
    5 * 72 / 25.4,  # 5 mm ≈ 14.173 pt
    18.0,  # 0.25" (1/4")
)

# Tolerance for dimension matching (pts).
_DIM_TOL_PT: float = 3.0

# Boxes that differ by more than this are treated as distinct (trim vs media).
_BOX_TOL_PT: float = 1.0

# mm → PDF points conversion factor.
_MM_TO_PT: float = 72.0 / 25.4

# Artwork fit modes for placement inside an imposition cell.
FIT_STRETCH = "stretch"  # non-uniformly stretch artwork to fill slot bleed bounds
FIT_COVER = (
    "cover"  # uniformly scale artwork (preserve aspect ratio) to fill slot bleed
)
FIT_CENTER = "center"  # center artwork at 1:1 scale (no scaling), masked to slot
STANDARD_BLEED_PT: float = (
    9.0  # 0.125 in default bleed when profile bleed=0 with gutters/margins
)


def infer_trim_from_mediabox(
    media_w: float,
    media_h: float,
    media_left: float = 0.0,
    media_bottom: float = 0.0,
) -> tuple[float, float, float, float]:
    """Infer trim from MediaBox dimensions when no explicit TrimBox is present.

    Returns ``(trim_w, trim_h, trim_left, trim_bottom)`` in PDF points.

    Detection order:

    1. **Standard exact match** — dimensions equal a known trim size within
       ±3 pt; the page has no bleed content.
    2. **Inferred trim + bleed** — MediaBox = standard trim + a uniform bleed
       on all four sides (probes common bleed amounts: 0.0625", 0.125", …,
       0.25").  For example a 4.25 × 6.25" MediaBox is inferred as a 4 × 6"
       trim with a 0.125" bleed.
    3. **Fallback** — treat the full MediaBox as the trim (no bleed).
    """
    # 1. MediaBox exactly matches a known standard trim (no bleed) ─────────
    for sw, sh in _STANDARD_TRIM_SIZES_PT.values():
        if (abs(media_w - sw) < _DIM_TOL_PT and abs(media_h - sh) < _DIM_TOL_PT) or (
            abs(media_w - sh) < _DIM_TOL_PT and abs(media_h - sw) < _DIM_TOL_PT
        ):
            return (media_w, media_h, media_left, media_bottom)

    # 2. MediaBox = standard trim + uniform bleed (inferred) ───────────────
    best: tuple[float, float, float, float] | None = None
    best_err = float("inf")
    for sw, sh in _STANDARD_TRIM_SIZES_PT.values():
        for b in _COMMON_BLEEDS_PT:
            # Portrait orientation
            err = abs(media_w - (sw + 2 * b)) + abs(media_h - (sh + 2 * b))
            if err < best_err and err < _DIM_TOL_PT * 2:
                best_err = err
                best = (sw, sh, media_left + b, media_bottom + b)
            # Landscape orientation
            err = abs(media_w - (sh + 2 * b)) + abs(media_h - (sw + 2 * b))
            if err < best_err and err < _DIM_TOL_PT * 2:
                best_err = err
                best = (sh, sw, media_left + b, media_bottom + b)

    if best is not None:
        return best

    # 3. Fallback — full MediaBox is the trim ──────────────────────────────
    return (media_w, media_h, media_left, media_bottom)


_IDENTITY_MATRIX: tuple[float, float, float, float, float, float] = (
    1.0,
    0.0,
    0.0,
    1.0,
    0.0,
    0.0,
)


def _get_page_normalization(
    page,
) -> tuple[tuple[float, float, float, float, float, float], float, float, float, float]:
    """Return ``(matrix, eff_w, eff_h, eff_left, eff_bottom)`` normalizing ``/Rotate`` and ``/UserUnit``.

    ``matrix`` maps coordinates from raw page Form space into upright default
    PDF points (1/72 in). When the page has no rotation and default UserUnit
    (1.0), returns the identity matrix and preserves the raw MediaBox origin.
    """
    media = page.mediabox
    x0 = float(media.left)
    y0 = float(media.bottom)
    x1 = float(media.right)
    y1 = float(media.top)
    rw = x1 - x0
    rh = y1 - y0

    rot = int(getattr(page, "rotation", 0) or 0) % 360
    try:
        raw_uu = page.get("/UserUnit")
        u = float(raw_uu) if raw_uu is not None else 1.0
    except (TypeError, ValueError):
        u = 1.0
    if u <= 0:
        u = 1.0

    if rot == 0 and u == 1.0:
        return (_IDENTITY_MATRIX, rw, rh, x0, y0)
    if rot == 0:
        return ((u, 0.0, 0.0, u, -u * x0, -u * y0), rw * u, rh * u, 0.0, 0.0)
    if rot == 90:
        return ((0.0, -u, u, 0.0, -u * y0, u * x1), rh * u, rw * u, 0.0, 0.0)
    if rot == 180:
        return ((-u, 0.0, 0.0, -u, u * x1, u * y1), rw * u, rh * u, 0.0, 0.0)
    if rot == 270:
        return ((0.0, u, -u, 0.0, u * y1, -u * x0), rh * u, rw * u, 0.0, 0.0)
    # Non-standard rotation angle: fall back to unrotated scaling.
    if u == 1.0:
        return (_IDENTITY_MATRIX, rw, rh, x0, y0)
    return ((u, 0.0, 0.0, u, -u * x0, -u * y0), rw * u, rh * u, 0.0, 0.0)


def _get_effective_page_box(page) -> tuple[float, float, float, float]:
    """Return ``(eff_w, eff_h, eff_left, eff_bottom)`` in upright PDF points."""
    _, eff_w, eff_h, eff_left, eff_bottom = _get_page_normalization(page)
    return (eff_w, eff_h, eff_left, eff_bottom)


def _transform_rect(
    matrix: tuple[float, float, float, float, float, float],
    x0: float,
    y0: float,
    x1: float,
    y1: float,
) -> tuple[float, float, float, float]:
    """Transform an axis-aligned rectangle through an affine matrix."""
    a, b, c, d, e, f = matrix
    nx0 = a * x0 + c * y0 + e
    ny0 = b * x0 + d * y0 + f
    nx1 = a * x1 + c * y1 + e
    ny1 = b * x1 + d * y1 + f
    return (min(nx0, nx1), min(ny0, ny1), max(nx0, nx1), max(ny0, ny1))


def _inv_transform_rect(
    matrix: tuple[float, float, float, float, float, float],
    X0: float,
    Y0: float,
    X1: float,
    Y1: float,
) -> tuple[float, float, float, float]:
    """Map an axis-aligned rectangle back through ``matrix``'s inverse."""
    a, b, c, d, e, f = matrix
    det = a * d - b * c
    if det == 0:
        return (X0, Y0, X1, Y1)
    ix0 = (d * (X0 - e) - c * (Y0 - f)) / det
    iy0 = (-b * (X0 - e) + a * (Y0 - f)) / det
    ix1 = (d * (X1 - e) - c * (Y1 - f)) / det
    iy1 = (-b * (X1 - e) + a * (Y1 - f)) / det
    return (min(ix0, ix1), min(iy0, iy1), max(ix0, ix1), max(iy0, iy1))


def detect_source_trim(page) -> tuple[float, float, float, float]:
    """Detect the trim size and its position within a page's MediaBox.

    Returns ``(trim_w, trim_h, trim_left, trim_bottom)`` — all in upright PDF
    points (accounting for ``/Rotate`` and ``/UserUnit``).  *trim_left* and
    *trim_bottom* are in the same normalized coordinate space as
    :func:`_get_effective_page_box`.

    Detection order:

    1. **Explicit TrimBox** — most reliable; used when the PDF contains a
       ``/TrimBox`` entry that differs from the MediaBox.
    2. Otherwise :func:`infer_trim_from_mediabox` (standard size, inferred
       bleed, or full-MediaBox fallback).
    """
    matrix, media_w, media_h, media_left, media_bottom = _get_page_normalization(page)

    # 1. Explicit TrimBox ──────────────────────────────────────────────────
    if "/TrimBox" in page:
        tb = page.trimbox
        tb_l, tb_b, tb_r, tb_t = _transform_rect(
            matrix,
            float(tb.left),
            float(tb.bottom),
            float(tb.right),
            float(tb.top),
        )
        tb_w = tb_r - tb_l
        tb_h = tb_t - tb_b
        # Only use when it genuinely differs from the MediaBox.
        if abs(tb_w - media_w) > _BOX_TOL_PT or abs(tb_h - media_h) > _BOX_TOL_PT:
            return (tb_w, tb_h, tb_l, tb_b)

    return infer_trim_from_mediabox(media_w, media_h, media_left, media_bottom)


@dataclass(frozen=True)
class ArtworkPlacement:
    """Scale/translate that maps a source page onto one imposition cell.

    A point ``(x, y)`` in source-page space lands at
    ``(tx + sx * x, ty + sy * y)`` on the sheet.
    """

    scale: float
    tx: float
    ty: float
    clip_x: float
    clip_y: float
    clip_w: float
    clip_h: float
    src_has_bleed: bool
    scale_x: float | None = None
    scale_y: float | None = None

    @property
    def sx(self) -> float:
        return self.scale if self.scale_x is None else self.scale_x

    @property
    def sy(self) -> float:
        return self.scale if self.scale_y is None else self.scale_y

    def map_point(self, x: float, y: float) -> tuple[float, float]:
        return (self.tx + self.sx * x, self.ty + self.sy * y)


def _effective_slot_bleed(
    *,
    bleed: float,
    columns: int,
    rows: int,
    gutter_horizontal: float,
    gutter_vertical: float,
    margin_left: float,
    margin_right: float,
    margin_top: float,
    margin_bottom: float,
    default_bleed_pt: float = STANDARD_BLEED_PT,
) -> tuple[float, float]:
    """Return non-overlapping ``(bleed_x, bleed_y)`` expansion beyond cell trim.

    When the profile already specifies ``bleed > 0``, that bleed is honoured
    directly (it is already accounted for in ``cell_w`` / ``cell_h``).
    When ``bleed == 0`` (as on imported Duplo ``.Jm646`` profiles where gutters
    carry the bleed allowance), expand up to 0.125 in (9 pt) per side while
    never exceeding half the gutter between adjacent slots or the outer sheet
    margins, guaranteeing adjacent tiles on step-and-repeat never overlap.
    """
    if bleed > 0:
        return float(bleed), float(bleed)
    avail_x = min(max(0.0, float(margin_left)), max(0.0, float(margin_right)))
    if columns > 1:
        avail_x = min(avail_x, max(0.0, float(gutter_horizontal)) / 2.0)
    avail_y = min(max(0.0, float(margin_top)), max(0.0, float(margin_bottom)))
    if rows > 1:
        avail_y = min(avail_y, max(0.0, float(gutter_vertical)) / 2.0)
    return min(default_bleed_pt, avail_x), min(default_bleed_pt, avail_y)


def compute_artwork_placement(
    *,
    src_trim_w: float,
    src_trim_h: float,
    src_trim_left: float,
    src_trim_bottom: float,
    src_media_w: float,
    src_media_h: float,
    src_media_left: float,
    src_media_bottom: float,
    cell_w: float,
    cell_h: float,
    cell_trim_left: float,
    cell_trim_bottom: float,
    bleed: float,
    fit_mode: str = FIT_STRETCH,
    bleed_x: float | None = None,
    bleed_y: float | None = None,
) -> ArtworkPlacement:
    """Compute how a source page maps onto an imposition slot with clipping.

    All three modes clip/mask the placed artwork to the slot's bleed bounds
    (``[slot_left, slot_left + slot_w] × [slot_bottom, slot_bottom + slot_h]``)
    so adjacent tiles on step-and-repeat can never overlap.

    * ``fit_mode="stretch"`` (default): non-uniformly scale X and Y so artwork
      fills the slot's bleed bounds completely.
    * ``fit_mode="cover"``: uniformly scale (preserve aspect ratio) to cover
      the slot's bleed bounds completely.
    * ``fit_mode="center"``: center the artwork in the slot at 1:1 scale
      (no scaling/stretching), masking any overflow outside the slot bounds.
    """
    src_has_bleed = (
        abs(src_trim_w - src_media_w) > _BOX_TOL_PT
        or abs(src_trim_h - src_media_h) > _BOX_TOL_PT
        or abs(src_trim_left - src_media_left) > _BOX_TOL_PT
        or abs(src_trim_bottom - src_media_bottom) > _BOX_TOL_PT
    )

    cell_trim_w = cell_w - 2 * bleed
    cell_trim_h = cell_h - 2 * bleed
    eff_bleed_x = float(bleed) if bleed_x is None else max(0.0, float(bleed_x))
    eff_bleed_y = float(bleed) if bleed_y is None else max(0.0, float(bleed_y))

    slot_left = cell_trim_left - eff_bleed_x
    slot_bottom = cell_trim_bottom - eff_bleed_y
    slot_w = cell_trim_w + 2 * eff_bleed_x
    slot_h = cell_trim_h + 2 * eff_bleed_y

    if fit_mode == FIT_CENTER:
        # 1:1 scale, centred in the slot, masked to slot bounds.
        sx = 1.0
        sy = 1.0
        tx = cell_trim_left + (cell_trim_w - src_media_w) / 2.0 - src_media_left
        ty = cell_trim_bottom + (cell_trim_h - src_media_h) / 2.0 - src_media_bottom
        clip_x0 = max(src_media_left, slot_left - tx)
        clip_y0 = max(src_media_bottom, slot_bottom - ty)
        clip_x1 = min(src_media_left + src_media_w, slot_left + slot_w - tx)
        clip_y1 = min(src_media_bottom + src_media_h, slot_bottom + slot_h - ty)
        clip_x = clip_x0
        clip_y = clip_y0
        clip_w = max(0.0, clip_x1 - clip_x0)
        clip_h = max(0.0, clip_y1 - clip_y0)
    elif fit_mode == FIT_COVER:
        # Uniform scale (preserve aspect ratio) to cover the slot's bleed bounds.
        use_trim = (
            src_has_bleed
            and cell_trim_w > 0
            and cell_trim_h > 0
            and src_trim_w > 0
            and src_trim_h > 0
        )
        if use_trim:
            scale_x = cell_trim_w / src_trim_w
            scale_y = cell_trim_h / src_trim_h
            s = max(scale_x, scale_y)
            target_trim_left = cell_trim_left + (cell_trim_w - src_trim_w * s) / 2.0
            target_trim_bottom = cell_trim_bottom + (cell_trim_h - src_trim_h * s) / 2.0
            tx = target_trim_left - s * src_trim_left
            ty = target_trim_bottom - s * src_trim_bottom
            covers_x = (
                tx + s * src_media_left <= slot_left + 0.5
                and tx + s * (src_media_left + src_media_w) >= slot_left + slot_w - 0.5
            )
            covers_y = (
                ty + s * src_media_bottom <= slot_bottom + 0.5
                and ty + s * (src_media_bottom + src_media_h)
                >= slot_bottom + slot_h - 0.5
            )
            if not (covers_x and covers_y):
                s_x = slot_w / src_media_w if src_media_w else 1.0
                s_y = slot_h / src_media_h if src_media_h else 1.0
                s = max(s_x, s_y) if src_media_w and src_media_h else 1.0
                tx = slot_left + (slot_w - src_media_w * s) / 2.0 - s * src_media_left
                ty = (
                    slot_bottom
                    + (slot_h - src_media_h * s) / 2.0
                    - s * src_media_bottom
                )
        else:
            s_x = slot_w / src_trim_w if src_trim_w else 1.0
            s_y = slot_h / src_trim_h if src_trim_h else 1.0
            s = max(s_x, s_y) if src_trim_w and src_trim_h else 1.0
            tx = slot_left + (slot_w - src_trim_w * s) / 2.0 - s * src_trim_left
            ty = slot_bottom + (slot_h - src_trim_h * s) / 2.0 - s * src_trim_bottom
        sx = s
        sy = s
        clip_x = (slot_left - tx) / sx if sx else src_media_left
        clip_y = (slot_bottom - ty) / sy if sy else src_media_bottom
        clip_w = slot_w / sx if sx else src_media_w
        clip_h = slot_h / sy if sy else src_media_h
    else:
        # FIT_STRETCH (default): non-uniformly scale X and Y to fill slot bleed.
        use_trim = (
            src_has_bleed
            and cell_trim_w > 0
            and cell_trim_h > 0
            and src_trim_w > 0
            and src_trim_h > 0
        )
        if use_trim:
            sx = cell_trim_w / src_trim_w
            sy = cell_trim_h / src_trim_h
            tx = cell_trim_left - sx * src_trim_left
            ty = cell_trim_bottom - sy * src_trim_bottom
            covers_x = (
                tx + sx * src_media_left <= slot_left + 0.5
                and tx + sx * (src_media_left + src_media_w) >= slot_left + slot_w - 0.5
            )
            covers_y = (
                ty + sy * src_media_bottom <= slot_bottom + 0.5
                and ty + sy * (src_media_bottom + src_media_h)
                >= slot_bottom + slot_h - 0.5
            )
            if not covers_x:
                sx = slot_w / src_media_w if src_media_w else 1.0
                tx = slot_left - sx * src_media_left
            if not covers_y:
                sy = slot_h / src_media_h if src_media_h else 1.0
                ty = slot_bottom - sy * src_media_bottom
        else:
            sx = slot_w / src_media_w if src_media_w else 1.0
            sy = slot_h / src_media_h if src_media_h else 1.0
            tx = slot_left - sx * src_media_left
            ty = slot_bottom - sy * src_media_bottom
        clip_x = (slot_left - tx) / sx if sx else src_media_left
        clip_y = (slot_bottom - ty) / sy if sy else src_media_bottom
        clip_w = slot_w / sx if sx else src_media_w
        clip_h = slot_h / sy if sy else src_media_h

    return ArtworkPlacement(
        scale=sx,
        tx=tx,
        ty=ty,
        clip_x=clip_x,
        clip_y=clip_y,
        clip_w=clip_w,
        clip_h=clip_h,
        src_has_bleed=src_has_bleed,
        scale_x=sx,
        scale_y=sy,
    )


def _pts(inches: float) -> float:
    return inches * 72.0


def _clip_segment_outside_rect(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    exclude_rect: tuple[float, float, float, float] | None,
) -> list[str]:
    """Return move/line PDF commands for an axis-aligned segment, clipped."""
    if exclude_rect is None:
        return [f"{x1:.3f} {y1:.3f} m {x2:.3f} {y2:.3f} l S"]
    ex, ey, ew, eh = exclude_rect
    ex2, ey2 = ex + ew, ey + eh
    if abs(y1 - y2) < 1e-9:
        # Horizontal segment: subtract the excluded x interval when y is inside.
        if not (ey <= y1 <= ey2):
            return [f"{x1:.3f} {y1:.3f} m {x2:.3f} {y2:.3f} l S"]
        a, b = sorted((x1, x2))
        pieces: list[tuple[float, float]] = []
        if a < ex:
            pieces.append((a, min(b, ex)))
        if b > ex2:
            pieces.append((max(a, ex2), b))
        return [
            f"{p1:.3f} {y1:.3f} m {p2:.3f} {y1:.3f} l S"
            for p1, p2 in pieces
            if p2 - p1 > 1e-6
        ]
    if abs(x1 - x2) < 1e-9:
        # Vertical segment: subtract the excluded y interval when x is inside.
        if not (ex <= x1 <= ex2):
            return [f"{x1:.3f} {y1:.3f} m {x2:.3f} {y2:.3f} l S"]
        a, b = sorted((y1, y2))
        pieces = []
        if a < ey:
            pieces.append((a, min(b, ey)))
        if b > ey2:
            pieces.append((max(a, ey2), b))
        return [
            f"{x1:.3f} {p1:.3f} m {x1:.3f} {p2:.3f} l S"
            for p1, p2 in pieces
            if p2 - p1 > 1e-6
        ]
    return [f"{x1:.3f} {y1:.3f} m {x2:.3f} {y2:.3f} l S"]


def _cut_marks_pdf_stream(
    cells: list[tuple[float, float, float, float]],
    bleed: float,
    offset: float = 5.0,
    length: float = 18.0,
    line_width: float = 0.5,
    exclude_rect: tuple[float, float, float, float] | None = None,
) -> bytes:
    """Return PDF content-stream bytes for press cut marks at each cell corner.

    *cells* is a list of ``(trim_left, trim_bottom, trim_w, trim_h)`` tuples,
    all in PDF points.  *offset* is the gap between the bleed edge and the
    start of the mark; *length* is how far the mark extends beyond the offset.
    """
    cmds: list[bytes] = [
        b"q",
        f"{line_width:.3f} w".encode(),
        b"0 0 0 RG",
    ]

    for trim_left, trim_bottom, trim_w, trim_h in cells:
        trim_right = trim_left + trim_w
        trim_top = trim_bottom + trim_h

        for cx, cy, dx, dy in (
            (trim_left, trim_bottom, -1, -1),
            (trim_right, trim_bottom, +1, -1),
            (trim_left, trim_top, -1, +1),
            (trim_right, trim_top, +1, +1),
        ):
            total = bleed + offset
            # horizontal arm
            hx1 = cx + dx * total
            hx2 = cx + dx * (total + length)
            cmds.extend(
                cmd.encode()
                for cmd in _clip_segment_outside_rect(hx1, cy, hx2, cy, exclude_rect)
            )
            # vertical arm
            vy1 = cy + dy * total
            vy2 = cy + dy * (total + length)
            cmds.extend(
                cmd.encode()
                for cmd in _clip_segment_outside_rect(cx, vy1, cx, vy2, exclude_rect)
            )

    cmds.append(b"Q")
    return b"\n".join(cmds)


def _get_page_resources(page):
    """Return *page*'s effective ``/Resources`` dictionary (including inherited)."""
    from pypdf.generic import DictionaryObject

    res = page.get("/Resources")
    if res is not None:
        return res.get_object() if hasattr(res, "get_object") else res
    parent = page.get("/Parent")
    while parent is not None:
        parent_obj = parent.get_object() if hasattr(parent, "get_object") else parent
        res = parent_obj.get("/Resources")
        if res is not None:
            return res.get_object() if hasattr(res, "get_object") else res
        parent = parent_obj.get("/Parent")
    return DictionaryObject()


def _page_to_form_xobject(
    writer,
    src_page,
    clip_x: float,
    clip_y: float,
    clip_w: float,
    clip_h: float,
):
    """Register *src_page* as a clipped PDF Form XObject inside *writer*.

    Per the PDF specification, the Form XObject's ``/BBox`` natively clips all
    graphics drawn inside it, so no content-stream rewriting or intermediate
    ``PdfWriter``/``PdfReader`` round-trip is required.  Single-stream
    ``/Contents`` preserve their original compression filter bytes directly.
    """
    from pypdf.generic import (
        ArrayObject,
        DictionaryObject,
        EncodedStreamObject,
        FloatObject,
        NameObject,
        NumberObject,
    )

    fx = EncodedStreamObject()
    contents = src_page.get("/Contents")
    if contents is not None:
        contents_obj = (
            contents.get_object() if hasattr(contents, "get_object") else contents
        )
        if isinstance(contents_obj, ArrayObject):
            raw_joined = b"\n".join(
                (item.get_object() if hasattr(item, "get_object") else item).get_data()
                for item in contents_obj
            )
            fx._data = zlib.compress(raw_joined, level=6)
            fx[NameObject("/Filter")] = NameObject("/FlateDecode")
        elif hasattr(contents_obj, "_data") and "/Filter" in contents_obj:
            fx._data = contents_obj._data
            fx[NameObject("/Filter")] = contents_obj["/Filter"].clone(writer)
            if "/DecodeParms" in contents_obj:
                fx[NameObject("/DecodeParms")] = contents_obj["/DecodeParms"].clone(
                    writer
                )
        elif hasattr(contents_obj, "get_data"):
            fx._data = zlib.compress(contents_obj.get_data(), level=6)
            fx[NameObject("/Filter")] = NameObject("/FlateDecode")
        else:
            fx._data = b""
    else:
        fx._data = b""

    fx[NameObject("/Type")] = NameObject("/XObject")
    fx[NameObject("/Subtype")] = NameObject("/Form")
    fx[NameObject("/FormType")] = NumberObject(1)

    matrix, *_ = _get_page_normalization(src_page)
    if matrix != _IDENTITY_MATRIX:
        bx0, by0, bx1, by1 = _inv_transform_rect(
            matrix, clip_x, clip_y, clip_x + clip_w, clip_y + clip_h
        )
        fx[NameObject("/BBox")] = ArrayObject(
            [
                FloatObject(bx0),
                FloatObject(by0),
                FloatObject(bx1),
                FloatObject(by1),
            ]
        )
        fx[NameObject("/Matrix")] = ArrayObject([FloatObject(v) for v in matrix])
    else:
        fx[NameObject("/BBox")] = ArrayObject(
            [
                FloatObject(clip_x),
                FloatObject(clip_y),
                FloatObject(clip_x + clip_w),
                FloatObject(clip_y + clip_h),
            ]
        )

    resources = _get_page_resources(src_page)
    cloned_resources = (
        resources.clone(writer) if hasattr(resources, "clone") else DictionaryObject()
    )
    fx[NameObject("/Resources")] = cloned_resources
    return writer._add_object(fx)


def _compute_cell_margins(
    sheet_width: float,
    sheet_height: float,
    columns: int,
    rows: int,
    margin_top: float,
    margin_right: float,
    margin_bottom: float,
    margin_left: float,
    gutter_horizontal: float = 0.0,
    gutter_vertical: float = 0.0,
) -> tuple[float, float, float, float]:
    """Return ``(cell_w, cell_h, eff_margin_left, eff_margin_top)``."""
    grid_w = max(0, columns - 1) * gutter_horizontal
    grid_h = max(0, rows - 1) * gutter_vertical
    cell_w = (sheet_width - margin_left - margin_right - grid_w) / columns
    cell_h = (sheet_height - margin_top - margin_bottom - grid_h) / rows
    if (
        margin_top == 0
        and margin_right == 0
        and margin_bottom == 0
        and margin_left == 0
    ):
        total_w = columns * cell_w + grid_w
        total_h = rows * cell_h + grid_h
        margin_left = (sheet_width - total_w) / 2
        margin_top = (sheet_height - total_h) / 2
    return cell_w, cell_h, margin_left, margin_top


def _finalize_sheet(sheet, xobjects: dict, stream_parts: list[bytes]) -> None:
    """Attach accumulated XObject resources and content stream to *sheet*."""
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    if xobjects:
        sheet[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/XObject"): DictionaryObject(xobjects)}
        )
    if stream_parts:
        stream = DecodedStreamObject()
        stream.set_data(b"\n".join(stream_parts))
        sheet[NameObject("/Contents")] = stream


def _place_source_on_sheet(
    writer,
    src_page,
    src_idx: int,
    src_meta: dict,
    xobj_cache: dict,
    sheet_xobjs: dict,
    sheet_stream: list[bytes],
    *,
    col: int,
    row: int,
    sheet_height: float,
    cell_w: float,
    cell_h: float,
    margin_left: float,
    margin_top: float,
    bleed: float,
    fit_mode: str,
    gutter_horizontal: float = 0.0,
    gutter_vertical: float = 0.0,
    bleed_x: float | None = None,
    bleed_y: float | None = None,
) -> None:
    """Compute placement for *src_page* in cell *(col, row)* and emit draw ops."""
    from pypdf.generic import NameObject

    meta = src_meta.get(src_idx)
    if meta is None:
        src_trim_w, src_trim_h, src_trim_left, src_trim_bottom = detect_source_trim(
            src_page
        )
        media_w, media_h, media_left, media_bottom = _get_effective_page_box(src_page)
        meta = (
            src_trim_w,
            src_trim_h,
            src_trim_left,
            src_trim_bottom,
            media_w,
            media_h,
            media_left,
            media_bottom,
        )
        src_meta[src_idx] = meta

    (
        src_trim_w,
        src_trim_h,
        src_trim_left,
        src_trim_bottom,
        src_media_w,
        src_media_h,
        src_media_left,
        src_media_bottom,
    ) = meta

    cell_trim_left = margin_left + col * (cell_w + gutter_horizontal) + bleed
    cell_trim_bottom = (
        sheet_height - margin_top - (row + 1) * cell_h - row * gutter_vertical + bleed
    )
    eff_bleed_x = float(bleed) if bleed_x is None else max(0.0, float(bleed_x))
    eff_bleed_y = float(bleed) if bleed_y is None else max(0.0, float(bleed_y))
    cell_trim_w = cell_w - 2 * bleed
    cell_trim_h = cell_h - 2 * bleed
    slot_left = cell_trim_left - eff_bleed_x
    slot_bottom = cell_trim_bottom - eff_bleed_y
    slot_w = cell_trim_w + 2 * eff_bleed_x
    slot_h = cell_trim_h + 2 * eff_bleed_y

    placement = compute_artwork_placement(
        src_trim_w=src_trim_w,
        src_trim_h=src_trim_h,
        src_trim_left=src_trim_left,
        src_trim_bottom=src_trim_bottom,
        src_media_w=src_media_w,
        src_media_h=src_media_h,
        src_media_left=src_media_left,
        src_media_bottom=src_media_bottom,
        cell_w=cell_w,
        cell_h=cell_h,
        cell_trim_left=cell_trim_left,
        cell_trim_bottom=cell_trim_bottom,
        bleed=bleed,
        fit_mode=fit_mode,
        bleed_x=eff_bleed_x,
        bleed_y=eff_bleed_y,
    )

    cache_key = (
        src_idx,
        round(placement.clip_x, 4),
        round(placement.clip_y, 4),
        round(placement.clip_w, 4),
        round(placement.clip_h, 4),
    )
    entry = xobj_cache.get(cache_key)
    if entry is None:
        name = NameObject(f"/Fm{len(xobj_cache)}")
        ref = _page_to_form_xobject(
            writer,
            src_page,
            placement.clip_x,
            placement.clip_y,
            placement.clip_w,
            placement.clip_h,
        )
        entry = (name, ref)
        xobj_cache[cache_key] = entry
    else:
        name, ref = entry

    sheet_xobjs[name] = ref
    sx = placement.sx
    sy = placement.sy
    # Explicit sheet-space clip mask guarantees tiles can never overlap on
    # step-and-repeat regardless of source dimensions or placement mode.
    sheet_stream.append(
        f"q\n"
        f"{slot_left:.4f} {slot_bottom:.4f} {slot_w:.4f} {slot_h:.4f} re W n\n"
        f"{sx:.6f} 0 0 {sy:.6f} {placement.tx:.4f} {placement.ty:.4f} cm\n"
        f"{name} Do\nQ".encode()
    )


def _impose_pages_to_writer(
    reader,
    writer,
    *,
    columns: int,
    rows: int,
    sheet_width: float,
    sheet_height: float,
    bleed: float = 0.0,
    margin_top: float = 0.0,
    margin_right: float = 0.0,
    margin_bottom: float = 0.0,
    margin_left: float = 0.0,
    fit_mode: str = FIT_STRETCH,
    repeat_each_page: bool = False,
    first_page_only: bool = False,
    gutter_horizontal: float = 0.0,
    gutter_vertical: float = 0.0,
) -> None:
    """Core single-pass imposition builder using shared Form XObjects."""
    from pypdf import PageObject

    pages = list(reader.pages)
    if not pages:
        return
    if first_page_only:
        pages = [pages[0]]

    per_sheet = columns * rows
    cell_w, cell_h, eff_left, eff_top = _compute_cell_margins(
        sheet_width,
        sheet_height,
        columns,
        rows,
        margin_top,
        margin_right,
        margin_bottom,
        margin_left,
        gutter_horizontal,
        gutter_vertical,
    )
    eff_right = max(
        0.0,
        sheet_width
        - eff_left
        - columns * cell_w
        - max(0, columns - 1) * gutter_horizontal,
    )
    eff_bottom = max(
        0.0,
        sheet_height - eff_top - rows * cell_h - max(0, rows - 1) * gutter_vertical,
    )
    eff_bleed_x, eff_bleed_y = _effective_slot_bleed(
        bleed=bleed,
        columns=columns,
        rows=rows,
        gutter_horizontal=gutter_horizontal,
        gutter_vertical=gutter_vertical,
        margin_left=eff_left,
        margin_right=eff_right,
        margin_top=eff_top,
        margin_bottom=eff_bottom,
    )

    src_meta: dict = {}
    xobj_cache: dict = {}

    if repeat_each_page:
        for src_idx, src_page in enumerate(pages):
            sheet = PageObject.create_blank_page(width=sheet_width, height=sheet_height)
            sheet_xobjs: dict = {}
            sheet_stream: list[bytes] = []
            for idx in range(per_sheet):
                _place_source_on_sheet(
                    writer,
                    src_page,
                    src_idx,
                    src_meta,
                    xobj_cache,
                    sheet_xobjs,
                    sheet_stream,
                    col=idx % columns,
                    row=idx // columns,
                    sheet_height=sheet_height,
                    cell_w=cell_w,
                    cell_h=cell_h,
                    margin_left=eff_left,
                    margin_top=eff_top,
                    bleed=bleed,
                    fit_mode=fit_mode,
                    gutter_horizontal=gutter_horizontal,
                    gutter_vertical=gutter_vertical,
                    bleed_x=eff_bleed_x,
                    bleed_y=eff_bleed_y,
                )
            _finalize_sheet(sheet, sheet_xobjs, sheet_stream)
            writer.add_page(sheet)
    else:
        for sheet_start in range(0, len(pages), per_sheet):
            sheet = PageObject.create_blank_page(width=sheet_width, height=sheet_height)
            sheet_xobjs = {}
            sheet_stream = []
            for idx in range(per_sheet):
                page_idx = sheet_start + idx
                if page_idx >= len(pages):
                    break
                _place_source_on_sheet(
                    writer,
                    pages[page_idx],
                    page_idx,
                    src_meta,
                    xobj_cache,
                    sheet_xobjs,
                    sheet_stream,
                    col=idx % columns,
                    row=idx // columns,
                    sheet_height=sheet_height,
                    cell_w=cell_w,
                    cell_h=cell_h,
                    margin_left=eff_left,
                    margin_top=eff_top,
                    bleed=bleed,
                    fit_mode=fit_mode,
                    gutter_horizontal=gutter_horizontal,
                    gutter_vertical=gutter_vertical,
                    bleed_x=eff_bleed_x,
                    bleed_y=eff_bleed_y,
                )
            _finalize_sheet(sheet, sheet_xobjs, sheet_stream)
            writer.add_page(sheet)


def impose_nup(
    input_pdf: IO[bytes],
    output_pdf: IO[bytes],
    columns: int,
    rows: int,
    sheet_width: float,
    sheet_height: float,
    bleed: float = 0.0,
    margin_top: float = 0.0,
    margin_right: float = 0.0,
    margin_bottom: float = 0.0,
    margin_left: float = 0.0,
    fit_mode: str = FIT_STRETCH,
    gutter_horizontal: float = 0.0,
    gutter_vertical: float = 0.0,
) -> None:
    """
    Tile *columns × rows* source pages onto new press sheets and write to *output_pdf*.

    All dimensions are in PDF points (72 pts = 1 inch).

    The grid is automatically centered on the sheet when all four margins are
    zero (the default).  Explicit margins override centering.

    *fit_mode* controls artwork placement — ``FIT_COVER`` stretches artwork
    to fill the cell's trim + bleed; ``FIT_CENTER`` fits it inside the cell's
    trim area, centred at its own size.
    """
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(input_pdf)
    if not reader.pages:
        return
    writer = PdfWriter()
    _impose_pages_to_writer(
        reader,
        writer,
        columns=columns,
        rows=rows,
        sheet_width=sheet_width,
        sheet_height=sheet_height,
        bleed=bleed,
        margin_top=margin_top,
        margin_right=margin_right,
        margin_bottom=margin_bottom,
        margin_left=margin_left,
        fit_mode=fit_mode,
        repeat_each_page=False,
        gutter_horizontal=gutter_horizontal,
        gutter_vertical=gutter_vertical,
    )
    writer.write(output_pdf)


def impose_step_repeat(
    input_pdf: IO[bytes],
    output_pdf: IO[bytes],
    columns: int,
    rows: int,
    sheet_width: float,
    sheet_height: float,
    bleed: float = 0.0,
    margin_top: float = 0.0,
    margin_right: float = 0.0,
    margin_bottom: float = 0.0,
    margin_left: float = 0.0,
    fit_mode: str = FIT_COVER,
    first_page_only: bool = False,
    gutter_horizontal: float = 0.0,
    gutter_vertical: float = 0.0,
) -> None:
    """Repeat each source page *columns × rows* times on its own output sheet.

    Every page in *input_pdf* produces one full press sheet with that page
    tiled into every cell (or only page 1 when *first_page_only* is True).
    """
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(input_pdf)
    if not reader.pages:
        return
    writer = PdfWriter()
    _impose_pages_to_writer(
        reader,
        writer,
        columns=columns,
        rows=rows,
        sheet_width=sheet_width,
        sheet_height=sheet_height,
        bleed=bleed,
        margin_top=margin_top,
        margin_right=margin_right,
        margin_bottom=margin_bottom,
        margin_left=margin_left,
        fit_mode=fit_mode,
        repeat_each_page=True,
        first_page_only=first_page_only,
        gutter_horizontal=gutter_horizontal,
        gutter_vertical=gutter_vertical,
    )
    writer.write(output_pdf)


def impose_double_sided_nup(
    input_pdf: IO[bytes],
    output_pdf: IO[bytes],
    columns: int,
    rows: int,
    sheet_width: float,
    sheet_height: float,
    bleed: float = 0.0,
    margin_top: float = 0.0,
    margin_right: float = 0.0,
    margin_bottom: float = 0.0,
    margin_left: float = 0.0,
    fit_mode: str = FIT_STRETCH,
    gutter_horizontal: float = 0.0,
    gutter_vertical: float = 0.0,
) -> None:
    """Impose a double-sided job: each source page fills one output sheet.

    For a two-page front/back postcard with an 8-up template this produces:

    * Output sheet 1 — 8 copies of source page 1 (front)
    * Output sheet 2 — 8 copies of source page 2 (back)

    The output PDF can then be duplexed so that the front and back of every
    printed piece align correctly.
    """
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(input_pdf)
    if not reader.pages:
        return
    writer = PdfWriter()
    _impose_pages_to_writer(
        reader,
        writer,
        columns=columns,
        rows=rows,
        sheet_width=sheet_width,
        sheet_height=sheet_height,
        bleed=bleed,
        margin_top=margin_top,
        margin_right=margin_right,
        margin_bottom=margin_bottom,
        margin_left=margin_left,
        fit_mode=fit_mode,
        repeat_each_page=True,
        gutter_horizontal=gutter_horizontal,
        gutter_vertical=gutter_vertical,
    )
    writer.write(output_pdf)


def impose_business_card_21up(
    input_pdf: IO[bytes],
    output_pdf: IO[bytes],
) -> None:
    """
    Standard 21-up business card imposition on a 12.5 × 19 in sheet.
    Business cards are 3.5 × 2 in; 3 columns × 7 rows.
    """
    impose_nup(
        input_pdf,
        output_pdf,
        columns=3,
        rows=7,
        sheet_width=_pts(12.5),
        sheet_height=_pts(19.0),
        bleed=_pts(0.125),
        margin_top=_pts(0.25),
        margin_right=_pts(0.25),
        margin_bottom=_pts(0.25),
        margin_left=_pts(0.25),
    )


def profile_imposition_target(profile, *, name: str = ""):
    """Expose a CutterProfile through the template-shaped impose interface.

    ``impose_from_template`` / ``get_template_effective_margins`` read all
    geometry, grid, barcode, and line definitions from ``target.cutter_profile``
    (plus ``name``/``pk`` for messages), so a derived product option can drive
    the exact same imposition code path straight from its CutterProfile. This
    is the shared Option A option-impose helper used by the jobs and
    mail-merge lanes.
    """
    from types import SimpleNamespace

    return SimpleNamespace(
        cutter_profile=profile,
        name=name or str(getattr(profile, "name", "") or "") or "product option",
        pk=getattr(profile, "pk", None),
    )


def get_template_effective_margins(template) -> dict:
    """Return the effective margins and cell geometry for *template*.

    Reads the paired ``CutterProfile`` geometry (sheet, cut, bleed, margins,
    gutters, grid, barcode rect and duplo code).  Used by
    :func:`impose_from_template` and callers that need to place content at the
    same cell positions as the imposed artwork.
    """
    geometry, warnings = resolve_geometry(template, validate_fit=False, warn=True)
    profile = getattr(template, "cutter_profile", None)
    barcode_value = profile_barcode_value(profile)
    if barcode_value is None and str(geometry.duplo_code or "").strip():
        logger.warning(
            "Ignoring invalid Duplo task/barcode code %r on cutter profile %r.",
            geometry.duplo_code,
            getattr(profile, "name", None),
        )
    bleed = geometry.bleed
    sheet_w = geometry.sheet_width
    sheet_h = geometry.sheet_height
    cell_w = geometry.cell_width
    cell_h = geometry.cell_height

    # Preserve legacy overflow behaviour: when the cut grid overflows, keep the
    # cut-derived cell size and anchor the grid at origin with zero margins.
    if geometry.cut_width is not None and geometry.cut_height is not None:
        grid_w = (
            geometry.columns * cell_w
            + max(0, geometry.columns - 1) * geometry.gutter_horizontal
        )
        grid_h = (
            geometry.rows * cell_h
            + max(0, geometry.rows - 1) * geometry.gutter_vertical
        )
        if grid_w > sheet_w + 1e-6 or grid_h > sheet_h + 1e-6:
            margin_left = margin_right = margin_top = margin_bottom = 0.0
        else:
            margin_left = geometry.margin_left
            margin_right = geometry.margin_right
            margin_top = geometry.margin_top
            margin_bottom = geometry.margin_bottom
    else:
        margin_left = geometry.margin_left
        margin_right = geometry.margin_right
        margin_top = geometry.margin_top
        margin_bottom = geometry.margin_bottom

    return {
        "sheet_w": sheet_w,
        "sheet_h": sheet_h,
        "bleed": bleed,
        "cols": geometry.columns,
        "rows": geometry.rows,
        "margin_left": margin_left,
        "margin_right": margin_right,
        "margin_top": margin_top,
        "margin_bottom": margin_bottom,
        "gutter_horizontal": geometry.gutter_horizontal,
        "gutter_vertical": geometry.gutter_vertical,
        "cell_w": cell_w,
        "cell_h": cell_h,
        "cell_trim_w": cell_w - 2 * bleed,
        "cell_trim_h": cell_h - 2 * bleed,
        "barcode_x": geometry.barcode_x,
        "barcode_y": geometry.barcode_y,
        "barcode_width": geometry.barcode_width,
        "barcode_height": geometry.barcode_height,
        "print_barcode": geometry.print_barcode,
        "duplo_code": geometry.duplo_code,
        "barcode_value": barcode_value,
        "crease_lines": geometry.crease_lines,
        "slit_lines": geometry.slit_lines,
        "perforation_lines": geometry.perforation_lines,
        "source": geometry.source,
        "warnings": warnings,
    }


def _layout_artwork_rects(layout: dict) -> list[tuple[float, float, float, float]]:
    """Return bleed-inclusive cell artwork rects ``(x, y, w, h)`` in points."""
    sheet_h = layout["sheet_h"]
    gutter_h = layout["gutter_horizontal"]
    gutter_v = layout["gutter_vertical"]
    margin_left = layout["margin_left"]
    margin_right = layout["margin_right"]
    margin_top = layout["margin_top"]
    margin_bottom = layout["margin_bottom"]
    rows = int(layout["rows"])
    cols = int(layout["cols"])
    cell_w, cell_h, margin_left, margin_top = _compute_cell_margins(
        layout["sheet_w"],
        sheet_h,
        cols,
        rows,
        margin_top,
        margin_right,
        margin_bottom,
        margin_left,
        gutter_h,
        gutter_v,
    )
    rects: list[tuple[float, float, float, float]] = []
    for row in range(rows):
        for col in range(cols):
            rects.append(
                (
                    margin_left + col * (cell_w + gutter_h),
                    sheet_h - margin_top - (row + 1) * cell_h - row * gutter_v,
                    cell_w,
                    cell_h,
                )
            )
    return rects


def impose_from_template(
    template,
    input_pdf: IO[bytes],
    output_pdf: IO[bytes],
    pages_are_unique: bool = True,
    is_double_sided: bool = False,
    barcode_value: str | None = None,
    barcode_x: float | None = None,
    barcode_y: float | None = None,
    barcode_width: float | None = None,
    barcode_height: float | None = None,
    cut_marks: bool = False,
    fit_mode: str = FIT_STRETCH,
) -> None:
    """Dispatch imposition to the right function based on *template* settings.

    Geometry, grid, barcode placement, duplo code, and line definitions come
    from the template's paired ``CutterProfile``.

    Modes
    -----
    * ``pages_are_unique=False``:
      step-and-repeat — for single-sided jobs only the **first** source page is
      used (truncating accidental multi-page uploads to 1 sheet); for
      double-sided jobs every source page becomes its own gang-up sheet so front
      and back print together.
    * ``is_double_sided=True`` and ``pages_are_unique=True``:
      double-sided n-up — each source page fills one complete output sheet
      (e.g. page 1 × 8-up → sheet 1, page 2 × 8-up → sheet 2) so the job
      can be duplexed correctly.
    * Otherwise: standard sequential n-up — pages are gang-imposed across
      sheets using the template's grid dimensions.

    *fit_mode* controls artwork placement inside each cell: ``FIT_COVER``
    stretches artwork to fill trim + bleed (default), ``FIT_CENTER`` fits it
    inside the trim area, centred at its own size.

    *cut_marks*, when ``True``, draws hairline crop marks at every cell corner
    on every output sheet to guide the cutter operator.

    The barcode is always the fixed Ember Code 39 symbol (6 mm bars, 0.35 mm
    narrow / 0.875 mm wide elements, 3 mm quiet zones each side). Legacy
    ``barcode_width`` / ``barcode_height`` arguments are accepted for caller
    compatibility and ignored. ``barcode_x`` / ``barcode_y`` are optional
    stored overrides (lower-left of the full block including the quiet zones)
    and are used only when the bars land inside the Duplo DC-646 zone (3–20 mm
    from the lead/top edge and 25–60 mm from the right edge) with the whole
    block on-sheet and clear of artwork/cell trim. Otherwise the block is
    auto-placed at bars' right edge 25 mm from the right and bars' top edge
    5 mm from the lead. If the layout has insufficient clear lead waste for
    any compliant placement, the barcode is refused (not stamped) and a clear
    warning is logged instead of printing over artwork. ``print_barcode`` and
    valid job-number (1–250) gating remain.
    """
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject

    layout = get_template_effective_margins(template)
    sheet_w = layout["sheet_w"]
    sheet_h = layout["sheet_h"]
    bleed = layout["bleed"]
    eff_margin_left = layout["margin_left"]
    eff_margin_right = layout["margin_right"]
    eff_margin_top = layout["margin_top"]
    eff_margin_bottom = layout["margin_bottom"]
    cols = layout["cols"]
    rows = layout["rows"]
    gutter_h = layout["gutter_horizontal"]
    gutter_v = layout["gutter_vertical"]

    reader = PdfReader(input_pdf)
    if not reader.pages:
        raise ValueError("Input PDF contains no pages.")

    writer = PdfWriter()
    common = {
        "columns": cols,
        "rows": rows,
        "sheet_width": sheet_w,
        "sheet_height": sheet_h,
        "bleed": bleed,
        "margin_top": eff_margin_top,
        "margin_right": eff_margin_right,
        "margin_bottom": eff_margin_bottom,
        "margin_left": eff_margin_left,
        "fit_mode": fit_mode,
        "gutter_horizontal": gutter_h,
        "gutter_vertical": gutter_v,
    }

    if not pages_are_unique:
        _impose_pages_to_writer(
            reader,
            writer,
            repeat_each_page=True,
            first_page_only=not (is_double_sided and len(reader.pages) > 1),
            **common,
        )
    elif is_double_sided:
        _impose_pages_to_writer(
            reader,
            writer,
            repeat_each_page=True,
            **common,
        )
    else:
        _impose_pages_to_writer(
            reader,
            writer,
            repeat_each_page=False,
            **common,
        )

    # ── Attach overlays (vector Code 39 barcode + cut marks) ──────────────
    # Profile/JobSpec stored barcode_x/barcode_y are optional overrides;
    # explicit arguments override them when provided. Placement is resolved
    # against the Duplo lead/right zone and cell artwork. profile_barcode_value()
    # is shared with the Duplo .Jm646 codec: only a valid task number (1–250)
    # is ever stamped. Invalid values and non-compliant layouts are skipped
    # without stamping rather than printing a bad barcode over artwork.
    eff_barcode_value = (
        barcode_value if barcode_value is not None else layout.get("barcode_value")
    )
    eff_barcode_x = barcode_x if barcode_x is not None else layout["barcode_x"]
    eff_barcode_y = barcode_y if barcode_y is not None else layout["barcode_y"]
    print_barcode = layout["print_barcode"]

    overlay_stream_parts: list[bytes] = []
    barcode_block_rect: tuple[float, float, float, float] | None = None

    if print_barcode and str(eff_barcode_value or "").strip():
        encoded = encode_job_number(eff_barcode_value)
        if encoded is None:
            logger.warning(
                "Skipping barcode stamp: invalid job number %r.",
                eff_barcode_value,
            )
        else:
            placement = resolve_barcode_placement(
                sheet_w,
                sheet_h,
                artwork_rects=_layout_artwork_rects(layout),
                stored_x=eff_barcode_x,
                stored_y=eff_barcode_y,
            )
            for warning in placement.warnings:
                logger.warning("Barcode placement: %s", warning)
            if placement.available:
                barcode_stream = barcode_pdf_stream(
                    str(eff_barcode_value),
                    float(placement.block_x),
                    float(placement.block_y),
                )
                if barcode_stream:
                    overlay_stream_parts.append(barcode_stream)
                    barcode_block_rect = (
                        float(placement.block_x),
                        float(placement.block_y),
                        BARCODE_BLOCK_WIDTH_PT,
                        BARCODE_BLOCK_HEIGHT_PT,
                    )
            else:
                logger.warning(
                    "Skipping barcode stamp: %s", " ".join(placement.reasons)
                )

    if cut_marks:
        cell_w = layout["cell_w"]
        cell_h = layout["cell_h"]
        cells = []
        for r in range(rows):
            for c in range(cols):
                tl = eff_margin_left + c * (cell_w + gutter_h) + bleed
                tb = sheet_h - eff_margin_top - (r + 1) * cell_h - r * gutter_v + bleed
                tw = cell_w - 2 * bleed
                th = cell_h - 2 * bleed
                cells.append((tl, tb, tw, th))
        overlay_stream_parts.append(
            _cut_marks_pdf_stream(cells, bleed, exclude_rect=barcode_block_rect)
        )

    if overlay_stream_parts:
        overlay_bytes = b"\n" + b"\n".join(overlay_stream_parts)
        for page in writer.pages:
            contents = page.get("/Contents")
            existing = contents.get_data() if contents is not None else b""
            merged = DecodedStreamObject()
            merged.set_data(existing + overlay_bytes)
            page[NameObject("/Contents")] = merged

    writer.write(output_pdf)
