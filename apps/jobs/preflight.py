"""
Preflight validation for print-ready PDFs.

All rules are non-blocking — each produces a status + corrective action
+ user-friendly Ember message.  Thresholds are loaded from Django settings
(which in turn read from .env with sane defaults).

Evaluation order (per spec):
  1. Colorspace  → Rule 8
  2. DPI         → Rule 9
  3. Safe zone   → Rule 10
  4. Size vs trim
       ├── Match ±TOLERANCE  → bleed check (Rules 1-4, 7)
       ├── Wrong size, AR ≤2% → scale to trim → bleed check (Rule 5)
       └── Wrong size, AR >2% → scale to fill (Rule 6)
  5. Return PreflightResult
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from io import BytesIO
from typing import Literal

from django.conf import settings

logger = logging.getLogger(__name__)


# ─────────────── Ember messages ─────────────────────────────────────────────

# user-facing messages for each rule
PREFLIGHT_MESSAGES: dict[str, str] = {
    "R1": (
        "I didn't see any bleed, so I stretched the edges for you! Give it a "
        "quick look to make sure I didn't clip anything important."
    ),
    "R1_CENTER": (
        "I didn't see any bleed. Your artwork was kept at its exact size and "
        "centred inside the cut area, so any gap past the cut line will print "
        "white."
    ),
    "R2": (
        "Sniff test passed! Your bleed and layout look perfect. This one is "
        "ready for the press!"
    ),
    "R3": (
        "I chewed those Canva crop marks right off for you. Your bleed is "
        "intact and the file is clean!"
    ),
    "R4": (
        "Woof—this size is new to me. I’m tilting my head at these dimensions. "
        "Can a human double-check this before I send it?"
    ),
    "R5": (
        "The size was off, but the shape was right! I scaled it to fit the "
        "target and I'm re-checking the bleed now."
    ),
    "R6": (
        "The proportions don't match! I stretched it to fit, but "
        "it might look squished. Please verify before we print!"
    ),
    "R7": (
        'Your bleed was a little thin, so I pulled it out to a full 0.125". '
        "Keep an eye on those edges just in case!"
    ),
    "R8": (
        "I smell RGB! This needs to be CMYK for the press. Colors might shift, "
        "so let’s have a human take a peek."
    ),
    "R9_MARGINAL": (
        "I'm squinting at these images. They're under 300 DPI—it'll print, "
        "but it might not be as crisp as you'd like."
    ),
    "R9_CRITICAL": (
        "Stop! These images are too blurry for me to see. At under 150 DPI, "
        "they'll look pixelated. I need higher-res art!"
    ),
    "R10": (
        "Watch your paws! Some text is sitting too close to the edge. Move "
        "anything important 0.125\" inside so it doesn't get clipped."
    ),
    "R5_ROTATED": (
        "Your file was sideways! I rotated it 90° to match the target "
        "orientation. Give it a quick look to make sure it's right-side up."
    ),
}

# optional photo for each rule; templates resolve via static tag
PREFLIGHT_IMAGES: dict[str, str] = {
    "R1": "ruler.webp",  # no bleed — edges stretched
    "R1_CENTER": "ruler.webp",  # no bleed — centred, kept at exact size
    "R2": "medal.webp",  # clean bleed — all good
    "R3": "wanted.webp",  # canva crop marks found and removed
    "R4": "ruler.webp",  # oversized, unrecognised dimensions
    "R5": "ruler.webp",  # wrong size, aspect ratio matches — scaled
    "R6": "caution_tape.webp",  # wrong size + aspect ratio mismatch — stretched
    "R7": "ruler.webp",  # bleedbox thinner than required
    "R8": "neon.webp",  # RGB colorspace detected
    "R9_MARGINAL": "newspaper.webp",  # images under 300 DPI
    "R9_CRITICAL": "newspaper.webp",  # images under 150 DPI
    "R10": "artist.webp",  # text near trim/safe zone
    "R5_ROTATED": "ruler.webp",  # wrong orientation — rotated 90° to match trim
}

# ─────────────── Result dataclass ───────────────────────────────────────────


@dataclass
class PreflightResult:
    page_count: int = 0
    status: Literal["ok", "warn", "error"] = "ok"
    rules_triggered: list[str] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=list)  # corresponding photo file names
    modified: bool = False
    original_size: tuple[float, float] = (0.0, 0.0)
    output_size: tuple[float, float] = (0.0, 0.0)
    notes: list[str] = field(default_factory=list)
    corrected_bytes: bytes | None = field(default=None, repr=False, compare=False)

    _STATUS_RANK: dict[str, int] = field(
        default_factory=lambda: {"ok": 0, "info": 0, "warn": 1, "error": 2},
        repr=False,
        compare=False,
    )

    def _elevate(self, new_status: str) -> None:
        rank = {"ok": 0, "info": 0, "warn": 1, "error": 2}
        if rank.get(new_status, 0) > rank.get(self.status, 0):
            self.status = new_status  # type: ignore[assignment]

    def add(
        self,
        rule_id: str,
        *,
        status: str = "warn",
        note: str = "",
    ) -> None:
        """Record a triggered rule using the canonical Ember message.

        If an image has been defined for *rule_id*, add it to the
        ``images`` list; this keeps the messages/images arrays in
        parallel so templates can zip them easily.
        """
        if rule_id not in self.rules_triggered:
            self.rules_triggered.append(rule_id)
            msg = PREFLIGHT_MESSAGES.get(rule_id, f"Rule {rule_id} triggered.")
            self.messages.append(msg)
            img = PREFLIGHT_IMAGES.get(rule_id)
            if img:
                self.images.append(img)
        if note:
            self.notes.append(note)
        self._elevate(status)


# ─────────────── Config helpers ─────────────────────────────────────────────


def _cfg_float(name: str, default: float) -> float:
    return float(getattr(settings, name, default))


def _cfg_int(name: str, default: int) -> int:
    return int(getattr(settings, name, default))


def _cfg_bool(name: str, default: bool) -> bool:
    return bool(getattr(settings, name, default))


# ─────────────── Helpers ────────────────────────────────────────────────────


def _rotate_pdf_pages(pdf_bytes: bytes, angle: int, reader=None) -> bytes | None:
    """Burn rotation into content streams and update page geometry.

    Unlike page.rotate() which only sets /Rotate metadata, this physically
    transforms the content stream so that the mediabox dimensions reflect the
    new orientation — required for imposition (which reads mediabox directly)
    and pdf.js preview.

    Clones pages into the writer before transforming so a shared ``reader``
    is never mutated in place.
    """
    try:
        from pypdf import PdfReader, PdfWriter, Transformation
        from pypdf.generic import RectangleObject

        src_reader = (
            reader
            if reader is not None
            else PdfReader(BytesIO(pdf_bytes), strict=False)
        )
        writer = PdfWriter()
        for page in src_reader.pages:
            if angle != 90:
                writer.add_page(page)
                continue

            w = float(page.mediabox.width)
            h = float(page.mediabox.height)

            # Clone into writer first and exclude stale pre-rotation box and
            # /Rotate overrides so detect_source_trim re-infers from the new
            # mediabox, viewers do not double-rotate, and src_reader stays intact.
            new_page = writer.add_page(
                page,
                excluded_keys=(
                    "/TrimBox",
                    "/BleedBox",
                    "/CropBox",
                    "/ArtBox",
                    "/Rotate",
                ),
            )
            # 90° CW content transform: (x,y) → (y, w−x)
            # CTM = (a,b,c,d,e,f) where x'=ax+cy+e, y'=bx+dy+f
            # → a=0, b=−1, c=1, d=0, e=0, f=w
            # New page dimensions: h wide × w tall
            new_page.add_transformation(Transformation(ctm=(0, -1, 1, 0, 0, w)))
            new_page.mediabox = RectangleObject([0, 0, h, w])

        buf = BytesIO()
        writer.write(buf)
        return buf.getvalue()
    except Exception as exc:
        logger.warning("PDF rotation failed: %s", exc)
        return None


def _in_expected_trim_range(
    file_w: float,
    file_h: float,
    trim_w_pt: float,
    trim_h_pt: float,
    size_tol_pt: float,
) -> bool:
    """Return True if dimensions match trim + uniform bleed (1:1, no scaling)."""
    excess_w = file_w - trim_w_pt
    excess_h = file_h - trim_h_pt
    not_too_small = excess_w >= -size_tol_pt and excess_h >= -size_tol_pt
    bleed_uniformity = abs(excess_w / 2.0 - excess_h / 2.0) <= size_tol_pt * 4
    return not_too_small and bleed_uniformity


def _proportional_trim_scale(
    file_w: float,
    file_h: float,
    trim_w_pt: float,
    trim_h_pt: float,
    size_tol_pt: float,
    ar_tol_pct: float,
    fit_mode: str = "cover",
) -> float:
    """Return the effective page scale factor when proportional trim scaling applies.

    Returns ``1.0`` when the page is already in the expected 1:1 trim+bleed
    range or when its aspect ratio does not match trim (even after a 90°
    orientation flip). When R5 (or R5_ROTATED on a proportionally scaled
    artboard) will scale the page to trim, returns the uniform scale factor so
    image DPI is evaluated at printed size instead of unscaled artboard size.
    """
    if file_w <= 0 or file_h <= 0 or trim_w_pt <= 0 or trim_h_pt <= 0:
        return 1.0

    if _in_expected_trim_range(file_w, file_h, trim_w_pt, trim_h_pt, size_tol_pt):
        return 1.0

    eff_w, eff_h = file_w, file_h
    if _ar_delta_pct(eff_w, eff_h, trim_w_pt, trim_h_pt) > ar_tol_pct:
        if (
            file_h != file_w
            and trim_h_pt != trim_w_pt
            and (file_h > file_w) != (trim_h_pt > trim_w_pt)
        ):
            eff_w, eff_h = file_h, file_w
            if _in_expected_trim_range(eff_w, eff_h, trim_w_pt, trim_h_pt, size_tol_pt):
                return 1.0
            if _ar_delta_pct(eff_w, eff_h, trim_w_pt, trim_h_pt) > ar_tol_pct:
                return 1.0
        else:
            return 1.0

    scale_x = trim_w_pt / eff_w
    scale_y = trim_h_pt / eff_h
    if fit_mode == "center":
        return min(scale_x, scale_y, 1.0)
    return max(scale_x, scale_y)


def _will_rotate_for_trim(
    file_w: float,
    file_h: float,
    trim_w_pt: float,
    trim_h_pt: float,
    size_tol_pt: float,
    ar_tol_pct: float,
) -> bool:
    """Return True if preflight will rotate the page 90° CW to match trim orientation."""
    if file_w <= 0 or file_h <= 0 or trim_w_pt <= 0 or trim_h_pt <= 0:
        return False
    if _in_expected_trim_range(file_w, file_h, trim_w_pt, trim_h_pt, size_tol_pt):
        return False
    if _ar_delta_pct(file_w, file_h, trim_w_pt, trim_h_pt) <= ar_tol_pct:
        return False
    return (
        file_h != file_w
        and trim_h_pt != trim_w_pt
        and (file_h > file_w) != (trim_h_pt > trim_w_pt)
    )


def _ar_delta_pct(w1: float, h1: float, w2: float, h2: float) -> float:
    """Return the aspect-ratio difference as a percentage."""
    if h1 == 0 or h2 == 0:
        return 100.0
    ar1 = w1 / h1
    ar2 = w2 / h2
    return abs(ar1 - ar2) / max(ar1, ar2) * 100.0


def _colorspace_is_rgb(cs) -> bool:
    """Return True if a PDF ColorSpace object represents RGB."""
    if cs is None:
        return False
    if hasattr(cs, "get_object"):
        cs = cs.get_object()
    if str(cs) in ("/DeviceRGB", "/sRGB"):
        return True
    if hasattr(cs, "__iter__") and not isinstance(cs, str | bytes):
        cs_parts = list(cs)
        if not cs_parts:
            return False
        head = str(cs_parts[0])
        if head in ("/DeviceRGB", "/sRGB"):
            return True
        if head == "/Indexed" and len(cs_parts) >= 2:
            return _colorspace_is_rgb(cs_parts[1])
    return False


def _detect_rgb_colorspace(page) -> bool:
    """Return True if any resource on the page (including Form XObjects) uses RGB."""

    def _scan_resources(resources, visited: set) -> bool:
        if resources is None:
            return False
        if hasattr(resources, "get_object"):
            resources = resources.get_object()
        if not hasattr(resources, "get"):
            return False

        cs_dict = resources.get("/ColorSpace")
        if hasattr(cs_dict, "get_object"):
            cs_dict = cs_dict.get_object()
        for _k, cs in (cs_dict or {}).items():
            if _colorspace_is_rgb(cs):
                return True

        xobj = resources.get("/XObject")
        if hasattr(xobj, "get_object"):
            xobj = xobj.get_object()
        for _k, xobj_ref in (xobj or {}).items():
            try:
                xobj_obj = (
                    xobj_ref.get_object()
                    if hasattr(xobj_ref, "get_object")
                    else xobj_ref
                )
                obj_key = (
                    ("indirect", xobj_ref.idnum, xobj_ref.generation)
                    if hasattr(xobj_ref, "idnum")
                    else ("id", id(xobj_obj))
                )
                if obj_key in visited:
                    continue
                visited.add(obj_key)
                subtype = str(xobj_obj.get("/Subtype", ""))
                if subtype == "/Image":
                    if _colorspace_is_rgb(xobj_obj.get("/ColorSpace")):
                        return True
                elif subtype == "/Form":
                    if _scan_resources(xobj_obj.get("/Resources"), visited):
                        return True
            except Exception:
                continue
        return False

    try:
        return _scan_resources(page.get("/Resources"), set())
    except Exception:
        return False


def _check_image_dpi(
    page,
    trim_w_pt: float,
    trim_h_pt: float,
    page_scale: float = 1.0,
) -> tuple[int | None, int | None]:
    """
    Return (min_dpi, critical_dpi_below_minimum) for raster images on the page.

    Recurses into ``/Subtype /Form`` XObjects with CTM composition and cycle
    protection. ``page_scale`` is the uniform scale factor applied when the page
    is proportionally scaled to trim (e.g. ``< 1.0`` when shrinking an oversized
    artboard down to trim).

    Returns (None, None) if no raster images are found (pure vector).
    """
    min_dpi_found: int | None = None
    critical_dpi: int | None = None
    if page_scale <= 0:
        page_scale = 1.0

    dpi_minimum = _cfg_int("DPI_MINIMUM", 150)

    try:
        import math

        from pypdf.generic import ContentStream

        def identity():
            return (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

        def mul_ctm(m1, m2):
            a1, b1, c1, d1, e1, f1 = m1
            a2, b2, c2, d2, e2, f2 = m2
            a = a1 * a2 + c1 * b2
            b = b1 * a2 + d1 * b2
            c = a1 * c2 + c1 * d2
            d = b1 * c2 + d1 * d2
            e = a1 * e2 + c1 * f2 + e1
            f = b1 * e2 + d1 * f2 + f1
            return (a, b, c, d, e, f)

        def vec_len(a, b):
            return abs(math.hypot(a, b))

        def record_image(pix_w: int, pix_h: int, ctm) -> None:
            nonlocal min_dpi_found, critical_dpi
            if pix_w <= 0 or pix_h <= 0:
                return
            a, b, c, d, _e, _f = ctm
            rendered_w_pts = vec_len(a, b)
            rendered_h_pts = vec_len(c, d)
            if rendered_w_pts <= 0 or rendered_h_pts <= 0:
                rendered_w_pts = trim_w_pt
                rendered_h_pts = trim_h_pt
            else:
                rendered_w_pts *= page_scale
                rendered_h_pts *= page_scale
            if rendered_w_pts <= 0 or rendered_h_pts <= 0:
                return
            dpi_x = int(pix_w * 72.0 / rendered_w_pts)
            dpi_y = int(pix_h * 72.0 / rendered_h_pts)
            dpi = min(dpi_x, dpi_y)
            if min_dpi_found is None or dpi < min_dpi_found:
                min_dpi_found = dpi
            if dpi < dpi_minimum:
                if critical_dpi is None or dpi < critical_dpi:
                    critical_dpi = dpi

        def resolve_dict(obj):
            if obj is None:
                return {}
            return obj.get_object() if hasattr(obj, "get_object") else obj

        pdf_doc = getattr(page, "pdf", None)

        def scan_ops(content_obj, resources_obj, initial_ctm, active_forms: frozenset):
            if content_obj is None:
                return
            resources = resolve_dict(resources_obj)
            xobjects = resolve_dict(resources.get("/XObject")) if resources else {}
            raw_content = (
                content_obj.get_data() if hasattr(content_obj, "get_data") else b""
            )
            if not xobjects and b"BI" not in raw_content:
                return

            ops = content_obj.operations
            ctm_stack = [initial_ctm]
            current_ctm = initial_ctm

            for params, op in ops:
                try:
                    if op == b"q":
                        ctm_stack.append(current_ctm)
                    elif op == b"Q":
                        if ctm_stack:
                            current_ctm = ctm_stack.pop()
                        else:
                            current_ctm = initial_ctm
                    elif op == b"cm":
                        try:
                            nums = [float(n) for n in params]
                            matrix = (
                                nums[0],
                                nums[1],
                                nums[2],
                                nums[3],
                                nums[4],
                                nums[5],
                            )
                            current_ctm = mul_ctm(current_ctm, matrix)
                        except Exception:
                            pass
                    elif op == b"Do":
                        if not params:
                            continue
                        try:
                            key = str(params[0])
                        except Exception:
                            continue
                        xobj_ref = xobjects.get(key) or xobjects.get(
                            key.replace("/", "")
                        )
                        if not xobj_ref:
                            continue
                        xobj_obj = (
                            xobj_ref.get_object()
                            if hasattr(xobj_ref, "get_object")
                            else xobj_ref
                        )
                        subtype = str(xobj_obj.get("/Subtype", ""))
                        if subtype == "/Image":
                            pix_w = int(xobj_obj.get("/Width", 0))
                            pix_h = int(xobj_obj.get("/Height", 0))
                            record_image(pix_w, pix_h, current_ctm)
                        elif subtype == "/Form":
                            form_key = (
                                ("indirect", xobj_ref.idnum, xobj_ref.generation)
                                if hasattr(xobj_ref, "idnum")
                                else ("id", id(xobj_obj))
                            )
                            if form_key in active_forms:
                                continue
                            form_matrix = identity()
                            raw_matrix = xobj_obj.get("/Matrix")
                            if raw_matrix is not None:
                                try:
                                    m_vals = [float(v) for v in raw_matrix]
                                    if len(m_vals) == 6:
                                        form_matrix = tuple(m_vals)
                                except Exception:
                                    pass
                            form_ctm = mul_ctm(current_ctm, form_matrix)
                            form_resources = xobj_obj.get("/Resources") or resources
                            try:
                                form_stream = ContentStream(xobj_obj, pdf_doc)
                            except Exception:
                                continue
                            scan_ops(
                                form_stream,
                                form_resources,
                                form_ctm,
                                active_forms | {form_key},
                            )
                    elif op == b"INLINE IMAGE":
                        try:
                            img_settings = params[0]["settings"]
                            pix_w = int(img_settings.get("W", 0))
                            pix_h = int(img_settings.get("H", 0))
                            record_image(pix_w, pix_h, current_ctm)
                        except Exception:
                            continue
                except Exception:
                    continue

        content = page.get_contents()
        if content is not None:
            scan_ops(content, page.get("/Resources"), identity(), frozenset())

        # If we found nothing via content parsing, fallback to recursive resource scan
        if min_dpi_found is None:

            def scan_resources_fallback(resources_obj, visited: set) -> None:
                nonlocal min_dpi_found, critical_dpi
                resources = resolve_dict(resources_obj)
                if not resources:
                    return
                xobj = resolve_dict(resources.get("/XObject"))
                if not xobj:
                    return
                for _k, xobj_ref in xobj.items():
                    try:
                        xobj_obj = (
                            xobj_ref.get_object()
                            if hasattr(xobj_ref, "get_object")
                            else xobj_ref
                        )
                        obj_key = (
                            ("indirect", xobj_ref.idnum, xobj_ref.generation)
                            if hasattr(xobj_ref, "idnum")
                            else ("id", id(xobj_obj))
                        )
                        if obj_key in visited:
                            continue
                        visited.add(obj_key)
                        subtype = str(xobj_obj.get("/Subtype", ""))
                        if subtype == "/Image":
                            pix_w = int(xobj_obj.get("/Width", 0))
                            pix_h = int(xobj_obj.get("/Height", 0))
                            if pix_w <= 0 or pix_h <= 0:
                                continue
                            rendered_w = trim_w_pt / 72.0
                            rendered_h = trim_h_pt / 72.0
                            if rendered_w <= 0 or rendered_h <= 0:
                                continue
                            dpi_x = int(pix_w / rendered_w)
                            dpi_y = int(pix_h / rendered_h)
                            dpi = min(dpi_x, dpi_y)
                            if min_dpi_found is None or dpi < min_dpi_found:
                                min_dpi_found = dpi
                            if dpi < dpi_minimum:
                                if critical_dpi is None or dpi < critical_dpi:
                                    critical_dpi = dpi
                        elif subtype == "/Form":
                            scan_resources_fallback(xobj_obj.get("/Resources"), visited)
                    except Exception:
                        continue

            scan_resources_fallback(page.get("/Resources"), set())
    except Exception:
        pass

    return min_dpi_found, critical_dpi


def _check_safe_zone(
    page,
    trim_w_pt: float,
    trim_h_pt: float,
    safe_zone_pt: float,
    *,
    page_scale: float = 1.0,
    rotated: bool = False,
) -> bool:
    """
    Best-effort: check if any text object has its origin within safe_zone_pt
    of the trim edge.  Composes ``cm × tm`` and accounts for R5/R5_ROTATED
    orientation and scaling.  Returns True if a violation is detected.
    """
    if page_scale <= 0:
        page_scale = 1.0

    try:
        mb = page.mediabox
        mb_left = float(mb.left)
        mb_bottom = float(mb.bottom)
        mb_w = float(mb.width)
        mb_h = float(mb.height)

        use_explicit_trimbox = False
        trim_left = 0.0
        trim_bottom = 0.0
        trim_right = trim_w_pt
        trim_top = trim_h_pt

        if not rotated:
            trimbox = page.get("/TrimBox")
            if trimbox:
                try:
                    tb = [float(v) for v in trimbox]
                    if len(tb) == 4 and tb[2] > tb[0] and tb[3] > tb[1]:
                        trim_left, trim_bottom, trim_right, trim_top = tb
                        use_explicit_trimbox = True
                except Exception:
                    pass

        eff_w = mb_h if rotated else mb_w
        eff_h = mb_w if rotated else mb_h
        offset_x = (trim_w_pt - eff_w * page_scale) / 2.0
        offset_y = (trim_h_pt - eff_h * page_scale) / 2.0

        # Single visitor-based extraction pass to check safe-zone violations.
        violations = [False]

        def visitor_text(text, cm, tm, fontDict, fontSize):
            if violations[0] or not text or not text.strip():
                return
            if tm is None:
                return
            try:
                tx = float(tm[4])
                ty = float(tm[5])
                if cm is not None:
                    x = float(cm[0]) * tx + float(cm[2]) * ty + float(cm[4])
                    y = float(cm[1]) * tx + float(cm[3]) * ty + float(cm[5])
                else:
                    x = tx
                    y = ty

                if use_explicit_trimbox:
                    scaled_w = (trim_right - trim_left) * page_scale
                    scaled_h = (trim_top - trim_bottom) * page_scale
                    px = (x - trim_left) * page_scale
                    py = (y - trim_bottom) * page_scale
                    if (
                        px < safe_zone_pt
                        or px > scaled_w - safe_zone_pt
                        or py < safe_zone_pt
                        or py > scaled_h - safe_zone_pt
                    ):
                        violations[0] = True
                else:
                    if rotated:
                        rx = y - mb_bottom
                        ry = mb_w - (x - mb_left)
                    else:
                        rx = x - mb_left
                        ry = y - mb_bottom
                    px = rx * page_scale + offset_x
                    py = ry * page_scale + offset_y
                    if (
                        px < safe_zone_pt
                        or px > trim_w_pt - safe_zone_pt
                        or py < safe_zone_pt
                        or py > trim_h_pt - safe_zone_pt
                    ):
                        violations[0] = True
            except Exception:
                pass

        try:
            page.extract_text(visitor_text=visitor_text)
        except Exception:
            pass

        return violations[0]
    except Exception:
        return False


# ─────────────── Main entry point ───────────────────────────────────────────


def run_preflight(
    pdf_bytes: bytes,
    trim_w_pt: float,
    trim_h_pt: float,
    fit_mode: str = "cover",
) -> PreflightResult:
    """
    Run all preflight rules against *pdf_bytes* and a target trim size.

    Parameters
    ----------
    pdf_bytes   Raw bytes of the (already validated/repaired) PDF.
    trim_w_pt   Finished trim width in points.
    trim_h_pt   Finished trim height in points.
    fit_mode    Job's artwork placement mode ("cover" or "center"); selects
                the user-facing message when the no-bleed rule (R1) fires.

    Returns
    -------
    PreflightResult
    """
    result = PreflightResult()

    if not pdf_bytes:
        result.notes.append("No PDF bytes provided — preflight skipped.")
        return result

    if trim_w_pt <= 0 or trim_h_pt <= 0:
        result.notes.append("No trim dimensions available — preflight skipped.")
        return result

    bleed_pt = _cfg_float("BLEED_PT", 9.0)
    canva_margin_pt = _cfg_float("CANVA_MARGIN_PT", 17.0)
    canva_wiggle_pt = _cfg_float("CANVA_WIGGLE_PT", 5.0)
    size_tol_pt = _cfg_float("SIZE_TOLERANCE_PT", 1.0)
    ar_tol_pct = _cfg_float("AR_TOLERANCE_PCT", 2.0)
    dpi_minimum = _cfg_int("DPI_MINIMUM", 150)
    dpi_warn = _cfg_int("DPI_WARN", 300)
    safe_zone_pt = _cfg_float("SAFE_ZONE_PT", 9.0)
    allow_rgb = _cfg_bool("ALLOW_RGB", False)

    try:
        from pypdf import PdfReader
    except ImportError:
        result.notes.append("pypdf not installed — preflight skipped.")
        return result

    try:
        reader = PdfReader(BytesIO(pdf_bytes), strict=False)
    except Exception as exc:
        result.notes.append(f"Could not open PDF for preflight: {exc}")
        return result

    if not reader.pages:
        result.notes.append("PDF has no pages — preflight skipped.")
        return result

    page = reader.pages[0]
    mb = page.mediabox
    file_w = float(mb.width)
    file_h = float(mb.height)

    result.page_count = len(reader.pages)
    result.original_size = (file_w, file_h)
    result.output_size = (file_w, file_h)

    # ── 1. Colorspace (Rule 8) ────────────────────────────────────────────
    if not allow_rgb:
        if _detect_rgb_colorspace(page):
            result.add("R8", status="warn", note="RGB colorspace detected on page 1.")

    # ── 2. DPI (Rule 9) ──────────────────────────────────────────────────
    dpi_scale = _proportional_trim_scale(
        file_w,
        file_h,
        trim_w_pt,
        trim_h_pt,
        size_tol_pt,
        ar_tol_pct,
        fit_mode=fit_mode,
    )
    min_dpi, critical_dpi = _check_image_dpi(
        page, trim_w_pt, trim_h_pt, page_scale=dpi_scale
    )
    if min_dpi is not None:
        if critical_dpi is not None:
            result.add(
                "R9_CRITICAL",
                status="warn",
                note=f"Image DPI as low as {critical_dpi} (below {dpi_minimum}).",
            )
        elif min_dpi < dpi_warn:
            result.add(
                "R9_MARGINAL",
                status="warn",
                note=f"Lowest image DPI: {min_dpi} (below {dpi_warn}).",
            )

    # ── 3. Safe zone (Rule 10) ────────────────────────────────────────────
    will_rotate = _will_rotate_for_trim(
        file_w, file_h, trim_w_pt, trim_h_pt, size_tol_pt, ar_tol_pct
    )
    if _check_safe_zone(
        page,
        trim_w_pt,
        trim_h_pt,
        safe_zone_pt,
        page_scale=dpi_scale,
        rotated=will_rotate,
    ):
        result.add(
            "R10",
            status="warn",
            note=f"Text detected within {safe_zone_pt}pt of trim edge.",
        )

    # ── 4. Size vs trim ──────────────────────────────────────────────────
    excess_w = file_w - trim_w_pt
    excess_h = file_h - trim_h_pt

    # "Product size match": file dimensions are consistent with trim + uniform bleed.
    # Criteria: neither dimension is smaller than trim (±tol), and any overage
    # is approximately equal on both axes (i.e. uniform bleed was added).
    in_expected_range = _in_expected_trim_range(
        file_w, file_h, trim_w_pt, trim_h_pt, size_tol_pt
    )
    ignore_declared_boxes = False

    if not in_expected_range:
        ar_delta = _ar_delta_pct(file_w, file_h, trim_w_pt, trim_h_pt)
        if ar_delta <= ar_tol_pct:
            # Rule 5: wrong size, AR matches → scale to trim, re-eval bleed
            result.add(
                "R5",
                status="warn",
                note=f"Scaled to trim ({trim_w_pt:.1f}×{trim_h_pt:.1f}pt). AR delta={ar_delta:.2f}%.",
            )
            result.modified = True
            ignore_declared_boxes = True
            # Pretend file is now at trim size for bleed evaluation
            file_w, file_h = trim_w_pt, trim_h_pt
            excess_w = excess_h = 0.0
        elif (
            file_h != file_w
            and trim_h_pt != trim_w_pt
            and (file_h > file_w) != (trim_h_pt > trim_w_pt)
        ):
            # Orientation flip: long/short axis of file doesn't match trim → rotate 90° CW
            rotated = _rotate_pdf_pages(pdf_bytes, 90, reader=reader)
            if rotated is not None:
                result.add(
                    "R5_ROTATED",
                    status="warn",
                    note=f"Rotated 90° CW to match trim orientation ({trim_w_pt:.1f}×{trim_h_pt:.1f}pt).",
                )
                result.modified = True
                result.corrected_bytes = rotated
                # Stale pre-rotation /BleedBox and /TrimBox were stripped from rotated PDF
                ignore_declared_boxes = True
                # After rotation the page is now file_h wide × file_w tall
                file_w, file_h = file_h, file_w
                excess_w = file_w - trim_w_pt
                excess_h = file_h - trim_h_pt

                # Re-run size / AR evaluation on the post-rotation dimensions
                if not _in_expected_trim_range(
                    file_w, file_h, trim_w_pt, trim_h_pt, size_tol_pt
                ):
                    rot_ar_delta = _ar_delta_pct(file_w, file_h, trim_w_pt, trim_h_pt)
                    if rot_ar_delta <= ar_tol_pct:
                        result.add(
                            "R5",
                            status="warn",
                            note=(
                                f"Scaled to trim ({trim_w_pt:.1f}×{trim_h_pt:.1f}pt). "
                                f"AR delta={rot_ar_delta:.2f}%."
                            ),
                        )
                        file_w, file_h = trim_w_pt, trim_h_pt
                        excess_w = excess_h = 0.0
                    else:
                        result.add(
                            "R6",
                            status="warn",
                            note=(
                                f"AR mismatch {rot_ar_delta:.2f}% > {ar_tol_pct}%. "
                                "Scaled to fill."
                            ),
                        )
                        result.output_size = (trim_w_pt, trim_h_pt)
                        return result
            else:
                # Rotation failed — fall through to R6
                result.add(
                    "R6",
                    status="warn",
                    note=f"AR mismatch {ar_delta:.2f}% > {ar_tol_pct}%. Scaled to fill.",
                )
                result.modified = True
                result.output_size = (trim_w_pt, trim_h_pt)
                return result
        else:
            # Rule 6: wrong size, AR mismatch
            result.add(
                "R6",
                status="warn",
                note=f"AR mismatch {ar_delta:.2f}% > {ar_tol_pct}%. Scaled to fill.",
            )
            result.modified = True
            result.output_size = (trim_w_pt, trim_h_pt)
            return result  # no further bleed checks

    # ── 5. Bleed checks (Rules 1-4, 7) when size is in expected range ───
    # Per-side overage: average of W and H per-side values
    overage_per_side = (excess_w + excess_h) / 4.0

    # Rule 7: BleedBox exists and declares thin bleed (0 < delta < BLEED_PT - 2pt).
    # Ignore stale pre-rotation / pre-scale boxes; when BleedBox == TrimBox
    # (min_bleed_declared <= 0), fall through to overage rules (R1/R2/etc.).
    r7_triggered = False
    bleed_box = None if ignore_declared_boxes else page.get("/BleedBox")
    trim_box = None if ignore_declared_boxes else page.get("/TrimBox")
    if bleed_box and trim_box:
        try:
            bb = [float(v) for v in bleed_box]
            tb = [float(v) for v in trim_box]
            # Delta on each side
            left_delta = tb[0] - bb[0]
            bottom_delta = tb[1] - bb[1]
            right_delta = bb[2] - tb[2]
            top_delta = bb[3] - tb[3]
            min_bleed_declared = min(left_delta, bottom_delta, right_delta, top_delta)
            if 0 < min_bleed_declared < bleed_pt - 2:
                result.add(
                    "R7",
                    status="warn",
                    note=f"BleedBox delta {min_bleed_declared:.1f}pt < required {bleed_pt}pt.",
                )
                result.modified = True
                r7_triggered = True
        except Exception:
            pass

    if not r7_triggered:
        # Evaluate overage rules
        if abs(overage_per_side) <= size_tol_pt:
            # Rule 1: Exact trim, no bleed — wording depends on the placement
            # mode chosen for the job (stretched to cover vs centred).
            result.add(
                "R1_CENTER" if fit_mode == "center" else "R1",
                status="warn",
                note=f"No bleed: overage={overage_per_side:.1f}pt. Scaling content up.",
            )
            result.modified = True
        elif size_tol_pt < overage_per_side < bleed_pt - 2:
            # Rule 7: Thin bleed (< required bleed - 2pt)
            result.add(
                "R7",
                status="warn",
                note=f"Thin bleed: overage={overage_per_side:.1f}pt < required {bleed_pt}pt.",
            )
            result.modified = True
        elif bleed_pt - 2 <= overage_per_side <= bleed_pt + 2:
            # Rule 2: Exact trim + clean bleed
            result.add(
                "R2",
                status="ok",
                note=f"Bleed overage={overage_per_side:.1f}pt. Accepted.",
            )
        elif (
            (canva_margin_pt - canva_wiggle_pt)
            <= overage_per_side
            <= (canva_margin_pt + canva_wiggle_pt)
        ):
            # Rule 3: Canva-style export
            result.add(
                "R3",
                status="ok",
                note=f"Canva-style overage={overage_per_side:.1f}pt. Cropped.",
            )
            result.modified = True
        elif overage_per_side > canva_margin_pt + canva_wiggle_pt:
            # Rule 4: Oversized, unrecognized
            result.add(
                "R4",
                status="warn",
                note=f"Oversized: overage={overage_per_side:.1f}pt > {canva_margin_pt + canva_wiggle_pt}pt.",
            )
        else:
            # Between rule 2 and rule 3 territory — treat as valid bleed
            result.add(
                "R2", status="ok", note=f"Bleed overage={overage_per_side:.1f}pt."
            )

    result.output_size = (file_w, file_h)
    return result
