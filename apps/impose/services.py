"""
Imposition services — wrap PyPDF to place input pages onto press sheets.
"""

from __future__ import annotations

import io
import logging
import os
import zlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import IO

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
FIT_COVER = "cover"  # stretch/oversize artwork to fill trim + bleed
FIT_CENTER = "center"  # fit artwork at trim size, centred, no bleed fill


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
    ``(tx + scale * x, ty + scale * y)`` on the sheet.
    """

    scale: float
    tx: float
    ty: float
    clip_x: float
    clip_y: float
    clip_w: float
    clip_h: float
    src_has_bleed: bool

    def map_point(self, x: float, y: float) -> tuple[float, float]:
        return (self.tx + self.scale * x, self.ty + self.scale * y)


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
    fit_mode: str = FIT_COVER,
) -> ArtworkPlacement:
    """Compute how a source page's trim maps onto an imposition cell.

    ``fit_mode="cover"`` (default): when the source already has bleed
    (trim inset from MediaBox), the source trim is scaled to the cell's trim —
    existing bleed fills the cell's bleed gutter.  When the source has no
    bleed, the trim is scaled to *cover* the full cell (trim + bleed) so the
    edges become the template bleed.

    ``fit_mode="center"``: the artwork is fitted inside the cell's trim area
    at a uniform scale, centred — it is shrunk if larger than the trim area
    but never enlarged beyond its own size, and nothing is stretched to
    generate bleed.  Any gap between the artwork and the cut line prints
    white.
    """
    src_has_bleed = (
        abs(src_trim_w - src_media_w) > _BOX_TOL_PT
        or abs(src_trim_h - src_media_h) > _BOX_TOL_PT
        or abs(src_trim_left - src_media_left) > _BOX_TOL_PT
        or abs(src_trim_bottom - src_media_bottom) > _BOX_TOL_PT
    )

    cell_trim_w = cell_w - 2 * bleed
    cell_trim_h = cell_h - 2 * bleed
    centered = fit_mode == FIT_CENTER
    use_trim_to_trim = (
        src_has_bleed and cell_trim_w > 0 and cell_trim_h > 0 and not centered
    )

    if centered:
        # Fit the whole source page inside the cell's trim area at a uniform
        # scale, centred, without enlarging it — gaps past the artwork edge
        # stay white (no bleed fill).
        scale_x = cell_trim_w / src_media_w if src_media_w else 1.0
        scale_y = cell_trim_h / src_media_h if src_media_h else 1.0
        scale = min(scale_x, scale_y, 1.0)
        center_x = (cell_trim_w - src_media_w * scale) / 2
        center_y = (cell_trim_h - src_media_h * scale) / 2
        # Centre the whole MediaBox, so the translate anchors on the media
        # origin rather than the trim origin.
        tx = cell_trim_left + center_x - scale * src_media_left
        ty = cell_trim_bottom + center_y - scale * src_media_bottom
        # The placed page sits entirely inside the cell trim, so the clip is
        # just the MediaBox — the artwork's own margins stay visible.
        clip_x = src_media_left
        clip_y = src_media_bottom
        clip_w = src_media_w
        clip_h = src_media_h
    else:
        if use_trim_to_trim:
            scale_x = cell_trim_w / src_trim_w if src_trim_w else 1.0
            scale_y = cell_trim_h / src_trim_h if src_trim_h else 1.0
            scale = min(scale_x, scale_y)
            center_x = (cell_trim_w - src_trim_w * scale) / 2
            center_y = (cell_trim_h - src_trim_h * scale) / 2
            target_trim_left = cell_trim_left + center_x
            target_trim_bottom = cell_trim_bottom + center_y
        else:
            scale_x = cell_w / src_trim_w if src_trim_w else 1.0
            scale_y = cell_h / src_trim_h if src_trim_h else 1.0
            scale = max(scale_x, scale_y) if src_trim_w and src_trim_h else 1.0
            center_x = (cell_w - src_trim_w * scale) / 2
            center_y = (cell_h - src_trim_h * scale) / 2
            # Cell origin is the bleed-cell bottom-left (trim origin minus bleed).
            target_trim_left = (cell_trim_left - bleed) + center_x
            target_trim_bottom = (cell_trim_bottom - bleed) + center_y
        tx = target_trim_left - scale * src_trim_left
        ty = target_trim_bottom - scale * src_trim_bottom
        src_allowed_bleed = bleed / scale if scale else 0.0
        clip_x = src_trim_left - src_allowed_bleed
        clip_y = src_trim_bottom - src_allowed_bleed
        clip_w = src_trim_w + 2 * src_allowed_bleed
        clip_h = src_trim_h + 2 * src_allowed_bleed

    return ArtworkPlacement(
        scale=scale,
        tx=tx,
        ty=ty,
        clip_x=clip_x,
        clip_y=clip_y,
        clip_w=clip_w,
        clip_h=clip_h,
        src_has_bleed=src_has_bleed,
    )


def _pts(inches: float) -> float:
    return inches * 72.0


# ── Barcode TIF helpers ────────────────────────────────────────────────────


def _resolve_barcode_tif(barcode_value: str) -> str | None:
    """Return the absolute path to the pre-generated barcode TIF for *barcode_value*.

    The ``barcodes/`` directory at the project root contains files named
    ``001.tif`` – ``250.tif``.  *barcode_value* is coerced to an integer,
    zero-padded to three digits, and used as the filename stem.

    Returns ``None`` if the value is not numeric or the file does not exist.
    """
    from django.conf import settings

    try:
        num = int(barcode_value)
    except (TypeError, ValueError):
        logger.warning(
            "barcode_value %r is not numeric; cannot resolve TIF", barcode_value
        )
        return None

    # Prefer new assets layout: assets/printer/barcodes/*.tif
    assets_base = Path(getattr(settings, "ASSETS_DIR", settings.BASE_DIR))
    tif_path = assets_base / "printer" / "barcodes" / f"{num:03d}.tif"
    # Fallback to legacy project-root `barcodes/` for backward compatibility
    if not tif_path.exists():
        legacy = Path(settings.BASE_DIR) / "barcodes" / f"{num:03d}.tif"
        if legacy.exists():
            tif_path = legacy
        else:
            logger.warning(
                "Barcode TIF not found: %s (checked assets/printer and legacy barcodes)",
                tif_path,
            )
            return None

    return str(tif_path)


@lru_cache(maxsize=64)
def _load_barcode_flate(tif_path: str, mtime_ns: int) -> tuple[int, int, bytes] | None:
    """Load *tif_path* as 8-bit grayscale and Flate-compress once per file mtime."""
    del mtime_ns  # part of cache key only
    try:
        from PIL import Image
    except ImportError:
        logger.error("Pillow is required for TIF barcode embedding.")
        return None

    try:
        with Image.open(tif_path) as img:
            gray = img.convert("L")  # 8-bit grayscale; handles 1-bit / RGBA / CMYK
            img_w, img_h = gray.size
            compressed = zlib.compress(gray.tobytes(), level=6)
        return img_w, img_h, compressed
    except Exception:
        logger.exception("Failed to open barcode TIF %r", tif_path)
        return None


def _build_barcode_image_xobject(writer, tif_path: str):
    """Add the barcode TIF as a single Flate-compressed Image XObject in *writer*.

    Returns an indirect object reference that can be shared across every sheet
    in the PDF instead of duplicating inline image hex per page.
    """
    from pypdf.generic import EncodedStreamObject, NameObject, NumberObject

    try:
        mtime_ns = os.stat(tif_path).st_mtime_ns
    except OSError:
        logger.warning("Could not stat barcode TIF %r", tif_path)
        return None

    loaded = _load_barcode_flate(tif_path, mtime_ns)
    if loaded is None:
        return None

    img_w, img_h, compressed = loaded
    xobj = EncodedStreamObject()
    xobj._data = compressed
    xobj[NameObject("/Type")] = NameObject("/XObject")
    xobj[NameObject("/Subtype")] = NameObject("/Image")
    xobj[NameObject("/Width")] = NumberObject(img_w)
    xobj[NameObject("/Height")] = NumberObject(img_h)
    xobj[NameObject("/ColorSpace")] = NameObject("/DeviceGray")
    xobj[NameObject("/BitsPerComponent")] = NumberObject(8)
    xobj[NameObject("/Filter")] = NameObject("/FlateDecode")
    return writer._add_object(xobj)


def _barcode_tif_pdf_stream(
    tif_path: str,
    x: float,
    y: float,
    width: float,
    height: float,
) -> bytes:
    """Return PDF content-stream bytes that place the barcode TIF at *(x, y)*.

    Legacy inline-image helper kept for backwards compatibility. Prefer
    :func:`_build_barcode_image_xobject` for multi-sheet imposition so the
    image is Flate-compressed and embedded once per PDF.
    """
    try:
        from PIL import Image
    except ImportError:
        logger.error("Pillow is required for TIF barcode embedding.")
        return b""

    try:
        with Image.open(tif_path) as img:
            gray = img.convert("L")  # 8-bit grayscale; handles 1-bit / CMYK TIFs
            img_w, img_h = gray.size
            raw_bytes = gray.tobytes()
    except Exception:
        logger.exception("Failed to open barcode TIF %r", tif_path)
        return b""

    # ASCIIHex-encode so the data is pure ASCII — no false EI matches possible.
    hex_data = raw_bytes.hex().upper().encode()

    return (
        b"q\n"
        + f"{width:.3f} 0 0 {height:.3f} {x:.3f} {y:.3f} cm\n".encode()
        + b"BI\n"
        + f"/W {img_w} /H {img_h} /CS /G /BPC 8 /F /AHx\n".encode()
        + b"ID\n"
        + hex_data
        + b">\nEI\nQ"
    )


def _cut_marks_pdf_stream(
    cells: list[tuple[float, float, float, float]],
    bleed: float,
    offset: float = 5.0,
    length: float = 18.0,
    line_width: float = 0.5,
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
            cmds.append(f"{hx1:.3f} {cy:.3f} m {hx2:.3f} {cy:.3f} l S".encode())
            # vertical arm
            vy1 = cy + dy * total
            vy2 = cy + dy * (total + length)
            cmds.append(f"{cx:.3f} {vy1:.3f} m {cx:.3f} {vy2:.3f} l S".encode())

    cmds.append(b"Q")
    return b"\n".join(cmds)


def _make_overlay_page(sheet_w: float, sheet_h: float, content_stream: bytes):
    """Create a transparent PDF overlay page carrying *content_stream*.

    The page has the same dimensions as the press sheet so it can be merged
    directly onto an output sheet with ``page.merge_page()``.
    """
    from pypdf import PageObject, PdfReader, PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject

    stream = DecodedStreamObject()
    stream.set_data(content_stream)

    page = PageObject.create_blank_page(width=sheet_w, height=sheet_h)
    page[NameObject("/Contents")] = stream

    writer = PdfWriter()
    writer.add_page(page)
    buf = io.BytesIO()
    writer.write(buf)
    buf.seek(0)
    return PdfReader(buf).pages[0]


def _clip_page_content_to_box(
    page,
    clip_x: float,
    clip_y: float,
    clip_w: float,
    clip_h: float,
):
    """Return a copy of *page* whose content is clipped to the given rectangle.

    The rectangle is expressed in the source page's own coordinate space (PDF
    points, Y axis up from the page bottom).  The clip is implemented by
    wrapping the existing content stream in a PDF graphics-state save/restore
    with a rectangular clipping path:

        q
        <clip_x> <clip_y> <clip_w> <clip_h> re W n
        … original content …
        Q

    This prevents any content outside the rectangle (e.g. oversized bleed)
    from being visible after the page is placed on the press sheet, regardless
    of the transformation matrix applied by ``merge_transformed_page``.
    """
    from copy import deepcopy

    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import DecodedStreamObject, NameObject

    # Work on a shallow copy so we don't mutate the original page object.
    writer = PdfWriter()
    writer.add_page(deepcopy(page))
    clipped = writer.pages[0]

    # Build the clip wrapper around the existing stream bytes.
    existing_stream: bytes
    contents = clipped.get("/Contents")
    if contents is None:
        existing_stream = b""
    elif hasattr(contents, "get_data"):
        existing_stream = contents.get_data()
    else:
        # Array of streams — concatenate them.
        existing_stream = b" ".join(obj.get_object().get_data() for obj in contents)

    clip_cmd = (
        f"{clip_x:.4f} {clip_y:.4f} {clip_w:.4f} {clip_h:.4f} re W n\n"
    ).encode()

    wrapped = b"q\n" + clip_cmd + existing_stream + b"\nQ"

    new_stream = DecodedStreamObject()
    new_stream.set_data(wrapped)
    clipped[NameObject("/Contents")] = new_stream

    # Round-trip through PdfReader so merge_transformed_page gets a proper
    # page object rather than a PdfWriter-internal one.
    buf = io.BytesIO()
    writer.write(buf)
    buf.seek(0)
    return PdfReader(buf).pages[0]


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
    s = placement.scale
    sheet_stream.append(
        f"q\n{s:.6f} 0 0 {s:.6f} {placement.tx:.4f} {placement.ty:.4f} cm\n"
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
    fit_mode: str = FIT_COVER,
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
    fit_mode: str = FIT_COVER,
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
    fit_mode: str = FIT_COVER,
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


def get_template_effective_margins(template) -> dict:
    """Return the effective margins and cell geometry for *template*.

    Reads the paired ``CutterProfile`` geometry (sheet, cut, bleed, margins,
    gutters, grid, barcode rect and duplo code).  Falls back to the legacy
    template scalar fields only when ``cutter_profile`` is null, logging a
    warning.  Used by :func:`impose_from_template` and callers that need to
    place content at the same cell positions as the imposed artwork.
    """
    geometry, warnings = resolve_geometry(template, validate_fit=False, warn=True)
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
        "crease_lines": geometry.crease_lines,
        "slit_lines": geometry.slit_lines,
        "perforation_lines": geometry.perforation_lines,
        "source": geometry.source,
        "warnings": warnings,
    }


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
    fit_mode: str = FIT_COVER,
) -> None:
    """Dispatch imposition to the right function based on *template* settings.

    Geometry, grid, barcode placement, duplo code, and line definitions come
    from the template's paired ``CutterProfile`` (legacy template fields are a
    warned fallback only when no cutter profile is paired).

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
    """
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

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

    # ── Attach overlays (shared barcode Image XObject + cut marks) ────────
    if layout["source"] == "cutter_profile":
        # New model is authoritative: barcode value/placement come from the
        # paired CutterProfile, never the legacy cutter_program.
        eff_barcode_value = layout["duplo_code"] or None
        eff_barcode_x = layout["barcode_x"]
        eff_barcode_y = layout["barcode_y"]
        eff_barcode_width = layout["barcode_width"]
        eff_barcode_height = layout["barcode_height"]
        print_barcode = layout["print_barcode"]
    else:
        eff_barcode_value = barcode_value
        eff_barcode_x = barcode_x if barcode_x is not None else layout["barcode_x"]
        eff_barcode_y = barcode_y if barcode_y is not None else layout["barcode_y"]
        eff_barcode_width = (
            barcode_width if barcode_width is not None else layout["barcode_width"]
        )
        eff_barcode_height = (
            barcode_height if barcode_height is not None else layout["barcode_height"]
        )
        print_barcode = layout["print_barcode"]

    has_barcode = (
        eff_barcode_value
        and eff_barcode_x is not None
        and eff_barcode_y is not None
        and print_barcode
    )

    overlay_stream_parts: list[bytes] = []
    bc_ref = None
    bc_name = NameObject("/Bc0")

    if has_barcode:
        tif_path = _resolve_barcode_tif(str(eff_barcode_value))
        if tif_path:
            bc_ref = _build_barcode_image_xobject(writer, tif_path)
            if bc_ref is not None:
                overlay_stream_parts.append(
                    f"q\n{eff_barcode_width:.3f} 0 0 {eff_barcode_height:.3f} "
                    f"{eff_barcode_x:.3f} {eff_barcode_y:.3f} cm\n/Bc0 Do\nQ".encode()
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
        overlay_stream_parts.append(_cut_marks_pdf_stream(cells, bleed))

    if overlay_stream_parts:
        overlay_bytes = b"\n" + b"\n".join(overlay_stream_parts)
        for page in writer.pages:
            if bc_ref is not None:
                res = page.get("/Resources")
                if res is None:
                    res = DictionaryObject()
                    page[NameObject("/Resources")] = res
                xobj_dict = res.get("/XObject")
                if xobj_dict is None:
                    xobj_dict = DictionaryObject()
                    res[NameObject("/XObject")] = xobj_dict
                xobj_dict[bc_name] = bc_ref
            contents = page.get("/Contents")
            existing = contents.get_data() if contents is not None else b""
            merged = DecodedStreamObject()
            merged.set_data(existing + overlay_bytes)
            page[NameObject("/Contents")] = merged

    writer.write(output_pdf)
