"""
Mail-merge services for USPS Intelligent Mail postcards.

Workflow
--------
1. Parse the USPS CSV file to extract address/IMb records.
2. For each record, copy the artwork PDF page and overlay the address block.
3. Concatenate all pages into a single output PDF.

Address block position (per user spec)
---------------------------------------
- Bottom of address block: 2.5 inches from the bottom of the card (default).
- Left edge of address block: (card_width - 4.5 inches) from the left (default).
- Both values can be overridden at job creation time via ``addr_x_in`` /
  ``addr_y_in`` (in inches).

Two-page artwork PDFs
---------------------
When the artwork PDF contains exactly two pages (front and address side), the
caller specifies which page receives the address block via ``merge_page``
(1-based).  For each record the output contains **both** pages: the non-address
page is copied as-is and the address page gets the overlay.

Address block line order (bottom → top)
----------------------------------------
1. city-state-zip
2. primary street
3. sec-primary street     (omitted when blank)
4. urbanization           (omitted when blank)
5. company                (omitted when blank)
6. name                   (omitted when blank)
7. imbno                  (USPS Intelligent Mail Barcode number)
"""

from __future__ import annotations

import csv
import io
import logging
from pathlib import Path
from typing import IO

from django.conf import settings

from ._csv_headers import CSV_HEADERS  # noqa: F401
from .models import DEFAULT_CSV_FIELDS as _DEFAULT_FIELDS

logger = logging.getLogger(__name__)


def generate_mailmerge_thumbnail(job) -> bool:
    """Create or replace ``job.thumbnail`` from the artwork PDF. Returns True on success."""
    from django.core.files.base import ContentFile

    from apps.jobs.services import render_file_field_first_page_jpeg

    source = job.artwork_file
    if not source or not getattr(source, "name", None):
        return False
    try:
        if not source.storage.exists(source.name):
            return False
    except Exception as exc:
        logger.warning("Could not stat artwork for thumbnail (job %s): %s", job.pk, exc)
        return False

    jpeg = render_file_field_first_page_jpeg(source)
    if not jpeg:
        return False

    if job.thumbnail:
        try:
            job.thumbnail.delete(save=False)
        except Exception:
            pass
    job.thumbnail.save(f"{job.pk}.jpg", ContentFile(jpeg), save=True)
    return True


# PDF geometry constants
_PT_PER_IN: float = 72.0

# Address block anchor defaults (inches)
_ADDR_BOTTOM_IN_DEFAULT: float = 2.5  # bottom of address block from card bottom
_ADDR_FROM_RIGHT_IN_DEFAULT: float = 4.5  # address block left edge = card_width - this

# Text rendering
_FONT_NAME: bytes = b"/Helvetica"
_FONT_SIZE: float = 9.0
_LINE_HEIGHT: float = 13.0  # points between baselines

# USPS presort CSV column schema (single source of truth — re-exported for
# Django callers that do `from apps.mailmerge.services import CSV_HEADERS`).

# Default address field ordering (bottom → top)

# Barcode
_BARCODE_FIELD: str = "encodedimbno"
_TRAY_FIELD: str = "presorttrayid"
_BARCODE_FONT_SIZE: float = 14.0

# Default address template (top-to-bottom reading / printing order).
# Each line is a template line; {field} tokens are replaced with record values;
# plain text lines are printed verbatim; blank lines are skipped.
_DEFAULT_TEMPLATE: str = (
    "{presorttrayid}\n"
    "{name}\n"
    "{company}\n"
    "{urbanization}\n"
    "{sec-primary street}\n"
    "{primary street}\n"
    "{city-state-zip}\n"
    "{encodedimbno}"
)


def _template_to_slot_lines(
    template: str,
    record: dict[str, str],
    tray_separate: bool = False,
    template_ast=None,
) -> tuple[list[tuple[int, str]], str | None, str | None]:
    """Parse an address template string against *record*.

    Delegates to :func:`apps.impose.utils.parse_imposition_template` and
    :func:`apps.impose.utils.render_imposition_lines` for all template
    parsing.  Do not add inline parsing here.
    """
    from apps.impose.utils import parse_imposition_template, render_imposition_lines

    ast = (
        template_ast
        if template_ast is not None
        else parse_imposition_template(template)
    )

    # Extract special values (barcode / tray) that are rendered at their own
    # positions rather than as part of the text flow.
    barcode_val: str | None = None
    tray_val: str | None = None
    for line in ast:
        if line.kind == "field":
            if line.field == _BARCODE_FIELD:
                v = record.get(_BARCODE_FIELD, "").strip()
                if v:
                    barcode_val = v
            elif line.field == _TRAY_FIELD and tray_separate:
                v = record.get(_TRAY_FIELD, "").strip()
                if v:
                    tray_val = v

    # Build skip set: encodedimbno always skipped; presorttrayid skipped when
    # rendered at a dedicated tray position instead of inline.
    skip = frozenset({_BARCODE_FIELD} | ({_TRAY_FIELD} if tray_separate else set()))
    text_lines = render_imposition_lines(record, ast, skip_fields=skip)

    # Assign PDF slots: top template line → highest slot (top of block).
    n = len(text_lines)
    slot_lines = [(n - 1 - i, text) for i, text in enumerate(text_lines)]
    return slot_lines, barcode_val, tray_val


# Prefer PRINTER_ASSETS_DIR/fonts/..., then assets/printer/fonts/..., then legacy fonts/
_assets_base = Path(getattr(settings, "ASSETS_DIR", settings.BASE_DIR))
_printer_assets_base = Path(
    getattr(settings, "PRINTER_ASSETS_DIR", _assets_base / "printer")
)
_BARCODE_FONT_PATH: str | None = None
for _candidate in (
    _printer_assets_base / "fonts" / "trueType" / "USPSIMBStandard.ttf",
    _assets_base / "printer" / "fonts" / "trueType" / "USPSIMBStandard.ttf",
    Path(settings.BASE_DIR) / "fonts" / "usps" / "trueType" / "USPSIMBStandard.ttf",
):
    if _candidate.exists():
        _BARCODE_FONT_PATH = str(_candidate)
        break
# Module-level cache to avoid re-registering the same reportlab font in a process
_rl_registered_fonts: set[str] = set()


def parse_usps_csv(csv_file: IO[bytes]) -> list[dict[str, str]]:
    """Parse a USPS Intelligent Mail CSV file and return a list of row dicts.

    Expected columns (case-insensitive, stripped):
        no, name, contactid, company, urbanization, sec-primary street,
        primary street, city-state-zip, ase, oel, presorttrayid, presortdate,
        imbno, encodedimbno, primary city, primary state, primary zip
    """
    try:
        raw = csv_file.read()
    except Exception:
        raw = csv_file  # already bytes-like

    if isinstance(raw, bytes):
        text = raw.decode("utf-8", errors="replace")
    else:
        text = raw

    reader = csv.DictReader(io.StringIO(text))
    # Normalise header names: strip whitespace, lower-case
    records = []
    for row in reader:
        records.append(
            {
                k.strip().lower(): (v or "").strip()
                for k, v in row.items()
                if k is not None
            }
        )
    return records


def inspect_artwork_pdf(artwork_pdf: IO[bytes]) -> dict:
    """Return basic metadata about an artwork PDF without modifying it.

    Returns a dict with keys:
        page_count (int): number of pages
        pages (list[dict]): per-page width/height in points and inches
    """
    from pypdf import PdfReader

    try:
        if hasattr(artwork_pdf, "seek"):
            artwork_pdf.seek(0)
        reader = PdfReader(artwork_pdf)
    except Exception:
        return {"page_count": 0, "pages": []}

    pages = []
    for page in reader.pages:
        w = float(page.mediabox.width)
        h = float(page.mediabox.height)
        pages.append(
            {
                "width_pt": w,
                "height_pt": h,
                "width_in": round(w / _PT_PER_IN, 4),
                "height_in": round(h / _PT_PER_IN, 4),
            }
        )
    if hasattr(artwork_pdf, "seek"):
        try:
            artwork_pdf.seek(0)
        except Exception:
            pass
    return {"page_count": len(pages), "pages": pages}


def _escape_pdf_string(text: str) -> bytes:
    """Escape a string for use inside a PDF literal string ``(…)``."""
    out = []
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif ch == "(":
            out.append("\\(")
        elif ch == ")":
            out.append("\\)")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\n":
            out.append("\\n")
        else:
            # Encode to Latin-1; replace unrepresentable chars with '?'
            try:
                ch.encode("latin-1")
                out.append(ch)
            except (UnicodeEncodeError, ValueError):
                out.append("?")
    return "".join(out).encode("latin-1", errors="replace")


def _make_barcode_overlay(
    page_w: float,
    page_h: float,
    barcodes: list[tuple[str, float, float]],
    font_path: str | None = None,
    font_size: float | None = None,
):
    """Return a transparent pypdf page with USPS IMb barcodes rendered via reportlab.

    Parameters
    ----------
    page_w, page_h:
        Dimensions of the target page in points (must match the page being overlaid).
    barcodes:
        List of ``(text, x, y)`` tuples — one per barcode to draw.  ``x``/``y``
        are in PDF points (origin at bottom-left), matching the coordinate system
        used throughout the address block rendering.
    font_path:
        Path to the USPSIMBStandard TrueType font file.  Defaults to the bundled
        font at ``fonts/usps/trueType/USPSIMBStandard.ttf``.
    font_size:
        Point size for the barcode font.  Defaults to :data:`_BARCODE_FONT_SIZE`.
    """
    effective_barcodes = [(t, x, y) for t, x, y in barcodes if t.strip()]
    if not effective_barcodes:
        return None

    effective_font_path = font_path or _BARCODE_FONT_PATH
    if not effective_font_path:
        return None
    effective_font_size = font_size if font_size is not None else _BARCODE_FONT_SIZE
    font_alias = "USPSIMBStandard"

    try:
        from pypdf import PdfReader
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.pdfgen import canvas as rl_canvas

        if font_alias not in _rl_registered_fonts:
            pdfmetrics.registerFont(TTFont(font_alias, effective_font_path))
            _rl_registered_fonts.add(font_alias)

        buf = io.BytesIO()
        c = rl_canvas.Canvas(buf, pagesize=(page_w, page_h))
        c.setFont(font_alias, effective_font_size)
        for text, x, y in effective_barcodes:
            c.drawString(x, y, text)
        c.save()
        buf.seek(0)
        return PdfReader(buf).pages[0]
    except Exception:
        logger.exception("Barcode overlay generation failed")
        return None


def _address_text_stream(
    record: dict[str, str],
    card_w: float,
    card_h: float,
    addr_x: float | None = None,
    addr_y: float | None = None,
    font_name: str | None = None,
    font_size: float | None = None,
    line_height: float | None = None,
    fields: list[str] | None = None,
    tray_x: float | None = None,
    tray_y: float | None = None,
    tray_font_size: float | None = None,
    address_template: str | None = None,
    template_ast=None,
    font_resource_name: bytes | None = None,
) -> bytes:
    """Return a PDF content-stream fragment that draws the address block.

    The stream uses only a built-in Type1 font (defaults to ``/F1`` or
    *font_resource_name*), which requires no font embedding.
    """
    effective_font_name = (
        font_resource_name
        if font_resource_name is not None
        else (f"/{font_name}".encode() if font_name else _FONT_NAME)
    )
    effective_font_size = font_size if font_size is not None else _FONT_SIZE
    effective_line_height = line_height if line_height is not None else _LINE_HEIGHT
    effective_fields = fields if fields else _DEFAULT_FIELDS

    tray_separate = tray_x is not None and tray_y is not None
    tray_val: str = ""

    # ── Build address lines ────────────────────────────────────────────────
    if address_template:
        text_slot_lines, _bval, _tray = _template_to_slot_lines(
            address_template,
            record,
            tray_separate=tray_separate,
            template_ast=template_ast,
        )
        if tray_separate:
            # Always pull tray directly from record when a separate position is
            # configured — mirrors client preview.js which draws presorttrayid
            # unconditionally from the record when hasSeparateTray=true,
            # regardless of whether the template contains {presorttrayid}.
            tray_val = _tray or record.get(_TRAY_FIELD, "").strip()
    else:
        # Legacy: iterate ordered fields list (bottom → top).
        # encodedimbno is always handled via a separate TrueType overlay.
        # presorttrayid is handled via its own absolute position when tray_x/tray_y
        # are set; otherwise it falls through to normal slot-based rendering.
        text_slot_lines = []
        slot = 0
        for f in effective_fields:
            val = record.get(f, "").strip()
            if not val:
                continue
            if f == _BARCODE_FIELD:
                continue
            if f == _TRAY_FIELD and tray_separate:
                tray_val = val
                continue
            text_slot_lines.append((slot, val))
            slot += 1

    if not text_slot_lines and not (tray_separate and tray_val):
        return b""

    # ── Compute anchor position ─────────────────────────────────────────
    if addr_x is None:
        addr_x = card_w - _ADDR_FROM_RIGHT_IN_DEFAULT * _PT_PER_IN
    if addr_y is None:
        addr_y = _ADDR_BOTTOM_IN_DEFAULT * _PT_PER_IN

    x = addr_x
    y_base = addr_y  # baseline of the lowest line

    # ── Build the PDF text content stream ───────────────────────────────
    parts: list[bytes] = [
        b"BT",
        effective_font_name + f" {effective_font_size:.1f} Tf".encode(),
    ]

    for slot_idx, line in text_slot_lines:
        y = y_base + slot_idx * effective_line_height
        escaped = _escape_pdf_string(line)
        parts.append(f"{x:.3f} {y:.3f} Td".encode())
        parts.append(b"(" + escaped + b") Tj")
        # Reset Td so the next iteration specifies an absolute position
        # by undoing the current translation before the next Td.
        parts.append(f"{-x:.3f} {-y:.3f} Td".encode())

    # ── Tray ID at independent absolute position ─────────────────────────
    if tray_separate and tray_val:
        eff_tray_fs = (
            tray_font_size if tray_font_size is not None else effective_font_size
        )
        if eff_tray_fs != effective_font_size:
            parts.append(effective_font_name + f" {eff_tray_fs:.1f} Tf".encode())
        escaped_tray = _escape_pdf_string(tray_val)
        parts.append(f"{tray_x:.3f} {tray_y:.3f} Td".encode())
        parts.append(b"(" + escaped_tray + b") Tj")
        parts.append(f"{-tray_x:.3f} {-tray_y:.3f} Td".encode())

    parts.append(b"ET")
    return b"\n".join(parts)


def _make_address_overlay_page(
    card_w: float,
    card_h: float,
    stream_bytes: bytes,
    font_name: str | None = None,
):
    """Create a transparent PDF page carrying the address text stream.

    The page declares the chosen built-in Type1 font as /F1 in its resource
    dictionary so the text stream can reference it without embedding any data.
    """
    from pypdf import PageObject, PdfWriter
    from pypdf.generic import (
        DecodedStreamObject,
        DictionaryObject,
        NameObject,
    )

    base_font = f"/{font_name}" if font_name else "/Helvetica"
    font_dict = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject(base_font),
        }
    )
    resources = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject(
                {
                    NameObject("/F1"): font_dict,
                }
            )
        }
    )

    page = PageObject.create_blank_page(width=card_w, height=card_h)
    page[NameObject("/Resources")] = resources

    stream_obj = DecodedStreamObject()
    stream_obj.set_data(stream_bytes)
    page[NameObject("/Contents")] = stream_obj

    writer = PdfWriter()
    writer.add_page(page)
    buf = io.BytesIO()
    writer.write(buf)
    buf.seek(0)

    from pypdf import PdfReader

    return PdfReader(buf).pages[0]


def compute_gangup_grid(
    card_w_pt: float,
    card_h_pt: float,
    sheet_w_pt: float = 864.0,  # 12"
    sheet_h_pt: float = 1296.0,  # 18"
) -> tuple[int, int]:
    """Return (columns, rows) that maximise per-sheet card count on the given sheet.

    Both orientations (upright and rotated 90°) are considered and the one
    that places more cards per sheet is chosen.
    """
    if card_w_pt <= 0 or card_h_pt <= 0:
        return 1, 1

    # Normal orientation
    cols_n = max(1, int(sheet_w_pt / card_w_pt))
    rows_n = max(1, int(sheet_h_pt / card_h_pt))

    # Rotated 90° orientation
    cols_r = max(1, int(sheet_w_pt / card_h_pt))
    rows_r = max(1, int(sheet_h_pt / card_w_pt))

    if cols_r * rows_r > cols_n * rows_n:
        return cols_r, rows_r
    return cols_n, rows_n


def build_artwork_gangup(
    artwork_pdf: IO[bytes],
    cols: int,
    rows: int,
    sheet_w_pt: float,
    sheet_h_pt: float,
    output_pdf: IO[bytes],
) -> None:
    """Produce an N-up gang-up press sheet from the artwork PDF using shared Form XObjects.

    Single-page artwork: tile the one design *cols × rows* times per sheet.
    Two-page artwork: produce two sheets — sheet 1 has *cols × rows* copies of
    page 1 (front) and sheet 2 has *cols × rows* copies of page 2 (address side).
    """
    from pypdf import PageObject, PdfReader, PdfWriter
    from pypdf.generic import NameObject

    from apps.impose.services import (
        _finalize_sheet,
        _get_effective_page_box,
        _page_to_form_xobject,
    )

    reader = PdfReader(artwork_pdf)
    if not reader.pages:
        return

    per_sheet = cols * rows
    cell_w = sheet_w_pt / cols
    cell_h = sheet_h_pt / rows
    writer = PdfWriter()

    for src_idx, src in enumerate(reader.pages):
        src_w, src_h, src_left, src_bottom = _get_effective_page_box(src)

        fx_ref = _page_to_form_xobject(writer, src, src_left, src_bottom, src_w, src_h)
        fx_name = NameObject(f"/Fm{src_idx}")

        scale_n = min(cell_w / src_w, cell_h / src_h) if src_w and src_h else 1.0
        scale_r = min(cell_w / src_h, cell_h / src_w) if src_w and src_h else 1.0
        rotated = scale_r > scale_n
        scale = scale_r if rotated else scale_n

        sheet = PageObject.create_blank_page(width=sheet_w_pt, height=sheet_h_pt)
        stream_parts: list[bytes] = []

        for idx in range(per_sheet):
            col = idx % cols
            row = idx // cols
            cell_left = col * cell_w
            cell_bottom = sheet_h_pt - (row + 1) * cell_h

            if rotated:
                placed_w = src_h * scale
                placed_h = src_w * scale
                tx = cell_left + (cell_w - placed_w) / 2 - scale * src_bottom
                ty = cell_bottom + (cell_h - placed_h) / 2 + scale * (src_left + src_w)
                stream_parts.append(
                    f"q\n0 {-scale:.6f} {scale:.6f} 0 {tx:.4f} {ty:.4f} cm\n{fx_name} Do\nQ".encode()
                )
            else:
                placed_w = src_w * scale
                placed_h = src_h * scale
                tx = cell_left + (cell_w - placed_w) / 2 - scale * src_left
                ty = cell_bottom + (cell_h - placed_h) / 2 - scale * src_bottom
                stream_parts.append(
                    f"q\n{scale:.6f} 0 0 {scale:.6f} {tx:.4f} {ty:.4f} cm\n{fx_name} Do\nQ".encode()
                )

        _finalize_sheet(sheet, {fx_name: fx_ref}, stream_parts)
        writer.add_page(sheet)

    writer.write(output_pdf)


def _impose_nup_simple(
    input_pdf: IO[bytes],
    output_pdf: IO[bytes],
    columns: int,
    rows: int,
    sheet_w: float,
    sheet_h: float,
) -> None:
    """Minimal N-up imposition: tile source pages onto press sheets.

    Pages are placed sequentially left-to-right, top-to-bottom.  Each source
    page is scaled to fit its cell uniformly (aspect-ratio preserved) and
    centred within the cell.  The grid is centred on the sheet.
    """
    from pypdf import PageObject, PdfReader, PdfWriter, Transformation

    reader = PdfReader(input_pdf)
    writer = PdfWriter()
    pages = list(reader.pages)
    if not pages:
        return

    per_sheet = columns * rows
    cell_w = sheet_w / columns
    cell_h = sheet_h / rows

    for sheet_start in range(0, len(pages), per_sheet):
        sheet = PageObject.create_blank_page(width=sheet_w, height=sheet_h)
        for idx in range(per_sheet):
            page_idx = sheet_start + idx
            if page_idx >= len(pages):
                break
            src = pages[page_idx]

            col = idx % columns
            row = idx // columns

            src_w = float(src.mediabox.width)
            src_h = float(src.mediabox.height)
            src_left = float(src.mediabox.left)
            src_bottom = float(src.mediabox.bottom)

            # Try both orientations and pick the one that fills the cell better.
            scale_n = min(cell_w / src_w, cell_h / src_h) if src_w and src_h else 1.0
            scale_r = min(cell_w / src_h, cell_h / src_w) if src_w and src_h else 1.0
            rotated = scale_r > scale_n
            scale = scale_r if rotated else scale_n

            # Bottom-left corner of the cell on the sheet.
            cell_left = col * cell_w
            cell_bottom = sheet_h - (row + 1) * cell_h

            if rotated:
                # 90° CW: effective dims become src_h × src_w after rotation
                placed_w = src_h * scale
                placed_h = src_w * scale
                center_x = (cell_w - placed_w) / 2
                center_y = (cell_h - placed_h) / 2
                target_left = cell_left + center_x
                target_bottom = cell_bottom + center_y
                tx = target_left - scale * src_bottom
                ty = target_bottom + scale * (src_left + src_w)
                transform = Transformation(ctm=(0, -scale, scale, 0, tx, ty))
            else:
                placed_w = src_w * scale
                placed_h = src_h * scale
                center_x = (cell_w - placed_w) / 2
                center_y = (cell_h - placed_h) / 2
                target_left = cell_left + center_x
                target_bottom = cell_bottom + center_y
                tx = target_left - scale * src_left
                ty = target_bottom - scale * src_bottom
                transform = Transformation().scale(scale).translate(tx, ty)

            sheet.merge_transformed_page(src, transform)

        writer.add_page(sheet)

    writer.write(output_pdf)


def _build_cell_transforms(
    *,
    card_w: float,
    card_h: float,
    cols: int,
    rows: int,
    sheet_w: float,
    sheet_h: float,
    addr_x: float,
    addr_y: float,
    barcode_x: float | None,
    barcode_y: float | None,
    tray_x: float | None,
    tray_y: float | None,
    font_size: float | None,
    effective_barcode_font_size: float,
    margin_left: float,
    margin_right: float,
    margin_top: float,
    margin_bottom: float,
    bleed: float,
    gutter_horizontal: float = 0.0,
    gutter_vertical: float = 0.0,
) -> list[tuple[float, float, float, float, float, float, bool, float]]:
    """Precompute ``(addr_x, addr_y, bc_x, bc_y, tray_x, tray_y, rotated, scale)`` per cell."""
    from apps.impose.services import compute_artwork_placement, infer_trim_from_mediabox

    del font_size, effective_barcode_font_size  # kept for signature compatibility
    tray_independent = tray_x is not None and tray_y is not None
    cell_w = (
        sheet_w - margin_left - margin_right - max(0, cols - 1) * gutter_horizontal
    ) / cols
    cell_h = (
        sheet_h - margin_top - margin_bottom - max(0, rows - 1) * gutter_vertical
    ) / rows
    cell_trim_w = cell_w - 2 * bleed
    cell_trim_h = cell_h - 2 * bleed
    _bx = barcode_x if barcode_x is not None else addr_x
    _by = barcode_y if barcode_y is not None else addr_y

    if bleed > 0:
        src_trim_w, src_trim_h, src_trim_left, src_trim_bottom = (
            infer_trim_from_mediabox(card_w, card_h)
        )

    transforms: list[tuple[float, float, float, float, float, float, bool, float]] = []
    for idx in range(cols * rows):
        col = idx % cols
        row = idx // cols
        cell_trim_left = margin_left + col * (cell_w + gutter_horizontal) + bleed
        cell_trim_bottom = (
            sheet_h - margin_top - (row + 1) * cell_h - row * gutter_vertical + bleed
        )

        if bleed > 0:
            placement = compute_artwork_placement(
                src_trim_w=src_trim_w,
                src_trim_h=src_trim_h,
                src_trim_left=src_trim_left,
                src_trim_bottom=src_trim_bottom,
                src_media_w=card_w,
                src_media_h=card_h,
                src_media_left=0.0,
                src_media_bottom=0.0,
                cell_w=cell_w,
                cell_h=cell_h,
                cell_trim_left=cell_trim_left,
                cell_trim_bottom=cell_trim_bottom,
                bleed=bleed,
            )
            rotated = False
            scale = placement.scale
            sx, sy = placement.map_point(addr_x, addr_y)
            sbx, sby = placement.map_point(_bx, _by)
            if tray_independent:
                stx, sty = placement.map_point(tray_x, tray_y)
            else:
                stx = sty = 0.0
        else:
            _tw = cell_trim_w if cell_trim_w > 0 else cell_w
            _th = cell_trim_h if cell_trim_h > 0 else cell_h
            scale_n = min(_tw / card_w, _th / card_h) if card_w and card_h else 1.0
            scale_r = min(_tw / card_h, _th / card_w) if card_w and card_h else 1.0
            rotated = scale_r > scale_n
            scale = scale_r if rotated else scale_n

            if rotated:
                placed_h = card_w * scale
                center_y = (
                    (cell_trim_h - placed_h) / 2
                    if cell_trim_h > 0
                    else (cell_h - placed_h) / 2
                )
                target_bottom = cell_trim_bottom + center_y
                placed_w = card_h * scale
                center_x = (
                    (cell_trim_w - placed_w) / 2
                    if cell_trim_w > 0
                    else (cell_w - placed_w) / 2
                )
                target_left = cell_trim_left + center_x
                # 90° CW: card (x, y) -> sheet (target_left + y*scale, target_bottom + (card_w - x)*scale)
                sx = target_left + addr_y * scale
                sy = target_bottom + (card_w - addr_x) * scale
                sbx = target_left + _by * scale
                sby = target_bottom + (card_w - _bx) * scale
                stx = (target_left + tray_y * scale) if tray_independent else 0.0
                sty = (
                    (target_bottom + (card_w - tray_x) * scale)
                    if tray_independent
                    else 0.0
                )
            else:
                placed_w = card_w * scale
                placed_h = card_h * scale
                center_x = (
                    (cell_trim_w - placed_w) / 2
                    if cell_trim_w > 0
                    else (cell_w - placed_w) / 2
                )
                center_y = (
                    (cell_trim_h - placed_h) / 2
                    if cell_trim_h > 0
                    else (cell_h - placed_h) / 2
                )
                target_left = cell_trim_left + center_x
                target_bottom = cell_trim_bottom + center_y
                sx = target_left + addr_x * scale
                sy = target_bottom + addr_y * scale
                sbx = target_left + _bx * scale
                sby = target_bottom + _by * scale
                stx = (target_left + tray_x * scale) if tray_independent else 0.0
                sty = (target_bottom + tray_y * scale) if tray_independent else 0.0

        transforms.append((sx, sy, sbx, sby, stx, sty, rotated, scale))
    return transforms


def _get_record_address_lines(
    record: dict[str, str],
    *,
    fields: list[str],
    tray_separate: bool,
    address_template: str | None,
    template_ast,
) -> tuple[list[tuple[int, str]], str]:
    """Return ``(slot_lines, tray_val)`` for one record using a pre-parsed AST."""
    tray_val = ""
    if address_template:
        slot_lines, _bval, _tray = _template_to_slot_lines(
            address_template,
            record,
            tray_separate=tray_separate,
            template_ast=template_ast,
        )
        if tray_separate:
            tray_val = _tray or record.get(_TRAY_FIELD, "").strip()
        return slot_lines, tray_val

    slot_lines = []
    slot = 0
    for f in fields:
        val = record.get(f, "").strip()
        if not val or f == _BARCODE_FIELD:
            continue
        if f == _TRAY_FIELD and tray_separate:
            tray_val = val
            continue
        slot_lines.append((slot, val))
        slot += 1
    return slot_lines, tray_val


def build_address_steprepeat(
    records: list[dict[str, str]],
    card_w: float,
    card_h: float,
    cols: int,
    rows: int,
    sheet_w: float,
    sheet_h: float,
    addr_x: float | None,
    addr_y: float | None,
    output_pdf: IO[bytes],
    font_name: str | None = None,
    font_size: float | None = None,
    line_height: float | None = None,
    fields: list[str] | None = None,
    barcode_font_size: float | None = None,
    barcode_x: float | None = None,
    barcode_y: float | None = None,
    tray_x: float | None = None,
    tray_y: float | None = None,
    tray_font_size: float | None = None,
    address_template: str | None = None,
    margin_left: float = 0.0,
    margin_right: float = 0.0,
    margin_top: float = 0.0,
    margin_bottom: float = 0.0,
    bleed: float = 0.0,
    gutter_horizontal: float = 0.0,
    gutter_vertical: float = 0.0,
) -> int:
    r"""Produce a step-and-repeat PDF containing only address blocks (no artwork).

    Rendered directly in a single ReportLab ``Canvas`` (no per-sheet ``pypdf``
    round-trips or repeated TrueType font subsetting).
    """
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas as rl_canvas

    from apps.impose.utils import parse_imposition_template

    effective_font_name = font_name or "Helvetica"
    effective_font_size = font_size if font_size is not None else _FONT_SIZE
    effective_line_height = line_height if line_height is not None else _LINE_HEIGHT
    effective_tray_font_size = (
        tray_font_size if tray_font_size is not None else effective_font_size
    )
    effective_fields = fields if fields else _DEFAULT_FIELDS
    effective_barcode_font_size = (
        barcode_font_size if barcode_font_size is not None else _BARCODE_FONT_SIZE
    )

    if addr_x is None:
        addr_x = card_w - _ADDR_FROM_RIGHT_IN_DEFAULT * _PT_PER_IN
    if addr_y is None:
        addr_y = _ADDR_BOTTOM_IN_DEFAULT * _PT_PER_IN

    tray_independent = tray_x is not None and tray_y is not None
    per_sheet = cols * rows
    template_ast = (
        parse_imposition_template(address_template) if address_template else None
    )
    cell_transforms = _build_cell_transforms(
        card_w=card_w,
        card_h=card_h,
        cols=cols,
        rows=rows,
        sheet_w=sheet_w,
        sheet_h=sheet_h,
        addr_x=addr_x,
        addr_y=addr_y,
        barcode_x=barcode_x,
        barcode_y=barcode_y,
        tray_x=tray_x,
        tray_y=tray_y,
        font_size=effective_font_size,
        effective_barcode_font_size=effective_barcode_font_size,
        margin_left=margin_left,
        margin_right=margin_right,
        margin_top=margin_top,
        margin_bottom=margin_bottom,
        bleed=bleed,
        gutter_horizontal=gutter_horizontal,
        gutter_vertical=gutter_vertical,
    )

    barcode_font_ready = False
    if _BARCODE_FONT_PATH:
        try:
            if "USPSIMBStandard" not in _rl_registered_fonts:
                pdfmetrics.registerFont(TTFont("USPSIMBStandard", _BARCODE_FONT_PATH))
                _rl_registered_fonts.add("USPSIMBStandard")
            barcode_font_ready = True
        except Exception:
            logger.exception("Barcode font registration failed")

    c = rl_canvas.Canvas(output_pdf, pagesize=(sheet_w, sheet_h))
    c.setPageCompression(1)

    for sheet_start in range(0, len(records), per_sheet):
        c.setFont(effective_font_name, effective_font_size)
        sheet_barcodes: list[tuple[str, float, float, bool, float]] = []

        for idx in range(per_sheet):
            rec_idx = sheet_start + idx
            if rec_idx >= len(records):
                break
            record = records[rec_idx]
            sx, sy, sbx, sby, stx, sty, rotated, scale = cell_transforms[idx]

            slot_lines, tray_val = _get_record_address_lines(
                record,
                fields=effective_fields,
                tray_separate=tray_independent,
                address_template=address_template,
                template_ast=template_ast,
            )

            if rotated:
                c.saveState()
                c.translate(sx, sy)
                c.rotate(-90)
                if scale != 1.0:
                    c.scale(scale, scale)
                for slot_idx, line in slot_lines:
                    c.drawString(0, slot_idx * effective_line_height, line)
                c.restoreState()
            elif scale != 1.0:
                c.saveState()
                c.translate(sx, sy)
                c.scale(scale, scale)
                for slot_idx, line in slot_lines:
                    c.drawString(0, slot_idx * effective_line_height, line)
                c.restoreState()
            else:
                for slot_idx, line in slot_lines:
                    c.drawString(sx, sy + slot_idx * effective_line_height, line)

            if tray_independent and tray_val:
                if rotated or scale != 1.0:
                    c.saveState()
                    c.translate(stx, sty)
                    if rotated:
                        c.rotate(-90)
                    if scale != 1.0:
                        c.scale(scale, scale)
                    if effective_tray_font_size != effective_font_size:
                        c.setFont(effective_font_name, effective_tray_font_size)
                    c.drawString(0, 0, tray_val)
                    c.restoreState()
                else:
                    if effective_tray_font_size != effective_font_size:
                        c.setFont(effective_font_name, effective_tray_font_size)
                    c.drawString(stx, sty, tray_val)
                    if effective_tray_font_size != effective_font_size:
                        c.setFont(effective_font_name, effective_font_size)

            if barcode_font_ready:
                btext = record.get(_BARCODE_FIELD, "").strip()
                if btext:
                    sheet_barcodes.append((btext, sbx, sby, rotated, scale))

        if sheet_barcodes:
            c.setFont("USPSIMBStandard", effective_barcode_font_size)
            for btext, sbx, sby, bc_rotated, bc_scale in sheet_barcodes:
                if bc_rotated or bc_scale != 1.0:
                    c.saveState()
                    c.translate(sbx, sby)
                    if bc_rotated:
                        c.rotate(-90)
                    if bc_scale != 1.0:
                        c.scale(bc_scale, bc_scale)
                    c.drawString(0, 0, btext)
                    c.restoreState()
                else:
                    c.drawString(sbx, sby, btext)

        c.showPage()

    c.save()
    return len(records)


def interleave_blank_pages(
    input_pdf: IO[bytes],
    output_pdf: IO[bytes],
    *,
    merge_page: int = 1,
) -> int:
    """Write a duplex-ready copy of *input_pdf* with a blank page paired per sheet.

    * ``merge_page == 1`` (address on front) → ``[page, blank, page, blank, …]``
    * ``merge_page != 1`` (address on back)  → ``[blank, page, blank, page, …]``

    Returns the number of source pages processed.
    """
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(input_pdf)
    writer = PdfWriter()
    for page in reader.pages:
        mb = page.mediabox
        w, h = float(mb.width), float(mb.height)
        if merge_page == 1:
            writer.add_page(page)
            writer.add_blank_page(width=w, height=h)
        else:
            writer.add_blank_page(width=w, height=h)
            writer.add_page(page)
    writer.write(output_pdf)
    return len(reader.pages)


def _apply_text_stream_to_page(
    page, stream_bytes: bytes, font_name: str | None = None
) -> None:
    """Attach a PDF text content stream to *page* in-place, declaring /F1 font."""
    from pypdf.generic import (
        DecodedStreamObject,
        DictionaryObject,
        NameObject,
    )

    base_font = f"/{font_name}" if font_name else "/Helvetica"
    font_dict = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject(base_font),
        }
    )
    resources = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject(
                {
                    NameObject("/F1"): font_dict,
                }
            )
        }
    )
    page[NameObject("/Resources")] = resources

    stream_obj = DecodedStreamObject()
    stream_obj.set_data(stream_bytes)
    page[NameObject("/Contents")] = stream_obj


def merge_postcards(
    artwork_pdf: IO[bytes],
    records: list[dict[str, str]],
    output_pdf: IO[bytes],
    merge_page: int = 1,
    addr_x_in: float | None = None,
    addr_y_in: float | None = None,
    font_name: str | None = None,
    font_size: float | None = None,
    line_height: float | None = None,
    fields: list[str] | None = None,
    barcode_font_size: float | None = None,
    barcode_x_in: float | None = None,
    barcode_y_in: float | None = None,
    tray_x_in: float | None = None,
    tray_y_in: float | None = None,
    tray_font_size: float | None = None,
    address_template: str | None = None,
) -> int:
    """Produce a mail-merged PDF with one (or two) pages per address record.

    For single-page artwork, each output page is a copy of the artwork page
    with the USPS address block overlaid.

    For two-page artwork (front + address side), each output record produces
    two pages: the non-address page is copied verbatim and the address page
    receives the overlay.  The output order matches the artwork page order.

    Parameters
    ----------
    artwork_pdf:
        Readable binary stream of the postcard artwork PDF (1 or 2 pages).
    records:
        Parsed address records from :func:`parse_usps_csv`.
    output_pdf:
        Writable binary stream for the merged output.
    merge_page:
        1-based page number within the artwork that should receive the address
        block.  Ignored for single-page artwork (always page 1).
    addr_x_in:
        Right edge of address block measured from card's right edge (inches).
        ``None`` uses the default (4.5 in from card right).
    addr_y_in:
        Bottom baseline of the address block in inches from the card's bottom.
        ``None`` uses the default (2.5 in).

    Returns
    -------
    int
        Number of *records* processed (not total pages written).
    """
    from pypdf import PageObject, PdfReader, PdfWriter
    from pypdf.generic import (
        DecodedStreamObject,
        DictionaryObject,
        NameObject,
    )

    from apps.impose.services import _get_effective_page_box, _page_to_form_xobject
    from apps.impose.utils import parse_imposition_template

    if hasattr(artwork_pdf, "seek"):
        try:
            artwork_pdf.seek(0)
        except Exception:
            pass
    try:
        artwork_reader = PdfReader(artwork_pdf)
    except Exception as exc:
        raise ValueError("Artwork PDF is empty.") from exc
    if not artwork_reader.pages:
        raise ValueError("Artwork PDF contains no pages.")

    num_artwork_pages = len(artwork_reader.pages)

    # Clamp merge_page to valid range
    merge_page = max(1, min(merge_page, num_artwork_pages))
    merge_page_idx = merge_page - 1  # 0-based

    # Resolve Y positions (from-bottom → points, card_w not required)
    addr_y_pt = addr_y_in * _PT_PER_IN if addr_y_in is not None else None
    barcode_y_pt = barcode_y_in * _PT_PER_IN if barcode_y_in is not None else None
    tray_y_pt = tray_y_in * _PT_PER_IN if tray_y_in is not None else None

    # Dimensions of the address page (needed for X from-right conversion)
    card_w, card_h, _, _ = _get_effective_page_box(artwork_reader.pages[merge_page_idx])

    # Resolve X positions (from-right → PDF left-edge in points)
    addr_x_pt = (card_w - addr_x_in * _PT_PER_IN) if addr_x_in is not None else None
    barcode_x_pt = (
        (card_w - barcode_x_in * _PT_PER_IN) if barcode_x_in is not None else None
    )
    tray_x_pt = (card_w - tray_x_in * _PT_PER_IN) if tray_x_in is not None else None

    # Pre-compute effective address anchor (needed for barcode fallback)
    eff_addr_x = (
        addr_x_pt
        if addr_x_pt is not None
        else (card_w - _ADDR_FROM_RIGHT_IN_DEFAULT * _PT_PER_IN)
    )
    eff_addr_y = (
        addr_y_pt if addr_y_pt is not None else (_ADDR_BOTTOM_IN_DEFAULT * _PT_PER_IN)
    )

    writer = PdfWriter()
    template_ast = (
        parse_imposition_template(address_template) if address_template else None
    )

    # Embed each artwork page once as a Form XObject so embedded images/fonts
    # are shared across all recipients instead of duplicated per record.
    artwork_xobjs: list[tuple[NameObject, object, float, float, float, float]] = []
    for p_idx, src_page in enumerate(artwork_reader.pages):
        pw, ph, mb_left, mb_bottom = _get_effective_page_box(src_page)
        fx_ref = _page_to_form_xobject(writer, src_page, mb_left, mb_bottom, pw, ph)
        artwork_xobjs.append(
            (NameObject(f"/Art{p_idx}"), fx_ref, pw, ph, mb_left, mb_bottom)
        )

    # Shared collision-free Type1 font resource for address text.
    base_font = f"/{font_name}" if font_name else "/Helvetica"
    addr_font_key = NameObject("/EmberAddrF1")
    addr_font_ref = writer._add_object(
        DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject(base_font),
            }
        )
    )

    # Pre-generate all USPS IMb barcodes in one batched ReportLab document
    # (when the TrueType font is available) instead of once per record.
    barcode_pages = None
    if _BARCODE_FONT_PATH and records:
        barcode_items: list[str] = [
            rec.get(_BARCODE_FIELD, "").strip() for rec in records
        ]
        if any(barcode_items):
            try:
                from reportlab.pdfbase import pdfmetrics
                from reportlab.pdfbase.ttfonts import TTFont
                from reportlab.pdfgen import canvas as rl_canvas

                if "USPSIMBStandard" not in _rl_registered_fonts:
                    pdfmetrics.registerFont(
                        TTFont("USPSIMBStandard", _BARCODE_FONT_PATH)
                    )
                    _rl_registered_fonts.add("USPSIMBStandard")
                eff_bc_fs = (
                    barcode_font_size
                    if barcode_font_size is not None
                    else _BARCODE_FONT_SIZE
                )
                b_x = barcode_x_pt if barcode_x_pt is not None else eff_addr_x
                b_y = barcode_y_pt if barcode_y_pt is not None else eff_addr_y
                bc_buf = io.BytesIO()
                c = rl_canvas.Canvas(bc_buf, pagesize=(card_w, card_h))
                for btext in barcode_items:
                    if btext:
                        c.setFont("USPSIMBStandard", eff_bc_fs)
                        c.drawString(b_x, b_y, btext)
                    c.showPage()
                c.save()
                bc_buf.seek(0)
                barcode_pages = PdfReader(bc_buf).pages
            except Exception:
                logger.exception("Batched barcode overlay generation failed")
                barcode_pages = None

    pages_written = 0
    for rec_idx, record in enumerate(records):
        for page_idx in range(num_artwork_pages):
            art_name, art_ref, pw, ph, mb_left, mb_bottom = artwork_xobjs[page_idx]
            page = PageObject.create_blank_page(width=pw, height=ph)
            xobj_dict = DictionaryObject({art_name: art_ref})
            resources = DictionaryObject({NameObject("/XObject"): xobj_dict})
            if mb_left or mb_bottom:
                content_parts: list[bytes] = [
                    f"q\n1 0 0 1 {-mb_left:.4f} {-mb_bottom:.4f} cm\n{art_name} Do\nQ".encode()
                ]
            else:
                content_parts = [f"q\n{art_name} Do\nQ".encode()]

            if page_idx == merge_page_idx:
                stream = _address_text_stream(
                    record,
                    card_w,
                    card_h,
                    addr_x=addr_x_pt,
                    addr_y=addr_y_pt,
                    font_name=font_name,
                    font_size=font_size,
                    line_height=line_height,
                    fields=fields,
                    tray_x=tray_x_pt,
                    tray_y=tray_y_pt,
                    tray_font_size=tray_font_size,
                    address_template=address_template,
                    template_ast=template_ast,
                    font_resource_name=b"/EmberAddrF1",
                )
                if stream:
                    resources[NameObject("/Font")] = DictionaryObject(
                        {addr_font_key: addr_font_ref}
                    )
                    # Isolate graphics state so artwork fill/CTM cannot bleed in.
                    content_parts.append(b"q\n0 g\n" + stream + b"\nQ")

            page[NameObject("/Resources")] = resources
            content_stream = DecodedStreamObject()
            content_stream.set_data(b"\n".join(content_parts))
            page[NameObject("/Contents")] = content_stream

            if (
                page_idx == merge_page_idx
                and barcode_pages is not None
                and record.get(_BARCODE_FIELD, "").strip()
            ):
                page.merge_page(barcode_pages[rec_idx])

            writer.add_page(page)

        pages_written += 1

    writer.write(output_pdf)
    return pages_written
