"""Deterministic PaperStock matching for needs_review PrinterProfiles.

Uses Fiery media options (e.g. from a PrinterProfile or historical preset) and the local PaperStock
rows (synced fiery_* catalog identity when present, otherwise local name +
sheet dimensions).  It never invents a stock or touches pricing.  Profiles
whose options match zero or multiple local stocks stay flagged for review.
"""

from __future__ import annotations

import re

_DEFAULT_VALUES = frozenset(
    {
        "",
        "def",
        "default",
        "efmediacolordef",
        "efmediatypedef",
        "efmediaweightdef",
        "efmediaholetypedef",
    }
)

_TEXT_WEIGHT_BUCKETS = {
    20: "62_74",
    24: "75_80",
    50: "62_74",
    60: "81_91",
    65: "81_91",
    70: "92_105",
    80: "106_135",
    100: "136_176",
}
_COVER_WEIGHT_BUCKETS = {
    55: "106_135",
    60: "136_176",
    65: "136_176",
    70: "136_176",
    80: "177_216",
    90: "217_256",
    100: "257_300",
    110: "301_350",
    120: "301_350",
    130: "301_350",
}

_SIZE_TO_PRINT_SIZE = {
    (612, 792): "Letter",
    (792, 1224): "Tabloid",
    (864, 1296): "TabloidExtra",
    (936, 1368): "13x19",
}

_MEDIA_SIZE_ALIASES = {
    "letter": "letter",
    "letterr": "letter",
    "8.5x11": "letter",
    "8.5x11s": "letter",
    "tabloid": "tabloid",
    "11x17": "tabloid",
    "tabloidextra": "tabloidextra",
    "12x18": "tabloidextra",
    "13x19": "13x19",
    "13x18": "13x18",
}

_MEDIA_TYPE_ALIASES = {
    "coated matte offset": "coatedmatteoffset",
    "coatedmatte": "coatedmatteoffset",
    "coatedmatteoffset": "coatedmatteoffset",
    "coated gloss offset": "coatedglossoffset",
    "coatedgloss": "coatedglossoffset",
    "coatedglossoffset": "coatedglossoffset",
    "plain": "plain",
    "envelope": "envelope",
    "highquality": "highquality",
    "high quality": "highquality",
}

_PRINT_SIZE_ALIASES = {
    "letterr": "letter",
    "letter": "letter",
    "tabloidextra": "tabloidextra",
    "tabloid": "tabloid",
    "13x19": "13x19",
    "12x18": "tabloidextra",
}

_COLOR_WORDS = (
    "white",
    "canary",
    "gray",
    "grey",
    "salmon",
    "lavender",
    "ivory",
    "gold",
    "pink",
    "blue",
    "green",
    "yellow",
    "red",
    "orange",
    "purple",
    "cream",
)


def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _is_default(value) -> bool:
    return _text(value).lower() in _DEFAULT_VALUES


def _normalize_print_size(value) -> str:
    key = _text(value).lower().replace(" ", "")
    return _PRINT_SIZE_ALIASES.get(key, key)


def _extract_weight_lb(text: str) -> int | None:
    match = re.search(r"(\d{2,3})\s*#", text or "")
    return int(match.group(1)) if match else None


def _paper_class(name: str) -> str | None:
    lower = (name or "").lower()
    if "cover" in lower:
        return "cover"
    if "text" in lower:
        return "text"
    return None


def _finish_media_type(name: str) -> str:
    lower = (name or "").lower()
    if "gloss" in lower:
        return "CoatedGlossOffset"
    if "satin" in lower or "silk" in lower:
        return "CoatedMatteOffset"
    return "Plain"


def _color_from_name(name: str) -> str:
    lower = (name or "").lower()
    for word in _COLOR_WORDS:
        if re.search(rf"\b{word}\b", lower):
            return "gray" if word == "grey" else word
    return "white"


def derive_local_media(stock) -> dict[str, str]:
    """Return media attributes for a PaperStock-like object."""
    media_type = _text(getattr(stock, "fiery_media_type", ""))
    media_weight = _text(getattr(stock, "fiery_media_weight", ""))
    media_color = _text(getattr(stock, "fiery_media_color", ""))
    print_size = _text(getattr(stock, "fiery_print_size", ""))
    width = getattr(stock, "sheet_width", None)
    height = getattr(stock, "sheet_height", None)
    if width is None or height is None:
        # Historical-migration fallback only (routing 0007 runs before the
        # estimates 0005 column backfill); inert on live models post-Size-drop.
        sheet_size = getattr(stock, "sheet_size", None)
        width = getattr(sheet_size, "width", None)
        height = getattr(sheet_size, "height", None)
    try:
        w, h = round(float(width)), round(float(height))
    except (TypeError, ValueError):
        w = h = 0
    name = _text(getattr(stock, "name", ""))

    if not print_size and w and h:
        print_size = _SIZE_TO_PRINT_SIZE.get((w, h)) or _SIZE_TO_PRINT_SIZE.get(
            (h, w), ""
        )
    if not media_type:
        media_type = _finish_media_type(name)
    if not media_weight:
        weight_lb = _extract_weight_lb(name)
        paper_class = _paper_class(name)
        if weight_lb is not None:
            if paper_class == "cover":
                media_weight = _COVER_WEIGHT_BUCKETS.get(weight_lb, "")
            elif paper_class == "text":
                media_weight = _TEXT_WEIGHT_BUCKETS.get(weight_lb, "")
    if not media_color:
        media_color = _color_from_name(name)

    return {
        "EFMediaType": media_type,
        "EFMediaWeight": media_weight,
        "EFMediaColor": media_color,
        "EFPrintSize": print_size,
    }


def _required_media_options(fiery_options: dict | None) -> dict[str, str]:
    options = fiery_options if isinstance(fiery_options, dict) else {}
    required: dict[str, str] = {}
    type_value = _text(options.get("EFMediaType"))
    weight_value = _text(options.get("EFMediaWeight"))
    color_value = _text(options.get("EFMediaColor"))
    size_value = _text(options.get("EFPrintSize"))
    if not _is_default(type_value):
        required["EFMediaType"] = type_value
    if not _is_default(weight_value):
        required["EFMediaWeight"] = weight_value
    if not _is_default(color_value):
        required["EFMediaColor"] = color_value
    if not _is_default(size_value):
        required["EFPrintSize"] = size_value
    return required


def resolve_profile_stock(fiery_options: dict | None, stocks) -> dict:
    """Match legacy preset media options against local PaperStock-like rows.

    Returns ``{"status": "matched"|"ambiguous"|"unmatched", "stock": row|None,
    "candidate_keys": [...], "reason": str}``.
    """
    required = _required_media_options(fiery_options)
    if not required:
        return {
            "status": "unmatched",
            "stock": None,
            "candidate_keys": [],
            "reason": (
                "No legacy media options (EFMediaType/EFMediaWeight/"
                "EFMediaColor/EFPrintSize) to match a PaperStock."
            ),
        }
    matches = []
    for stock in stocks:
        if _text(getattr(stock, "kind", "")) == "envelope":
            continue
        derived = derive_local_media(stock)
        ok = True
        for key, wanted in required.items():
            have = derived.get(key, "")
            if key == "EFPrintSize":
                if not have or _normalize_print_size(have) != _normalize_print_size(
                    wanted
                ):
                    ok = False
                    break
            elif key == "EFMediaColor":
                if not have or have.lower() != wanted.lower():
                    ok = False
                    break
            elif not have or have != wanted:
                ok = False
                break
        if ok:
            matches.append(stock)

    if len(matches) == 1:
        stock = matches[0]
        return {
            "status": "matched",
            "stock": stock,
            "candidate_keys": [_text(getattr(stock, "key", ""))],
            "reason": (
                "Legacy media options "
                + ", ".join(f"{k}={v}" for k, v in required.items())
                + " uniquely match PaperStock "
                + _text(getattr(stock, "key", ""))
                + "."
            ),
        }
    if len(matches) > 1:
        return {
            "status": "ambiguous",
            "stock": None,
            "candidate_keys": [_text(getattr(s, "key", "")) for s in matches],
            "reason": (
                "Legacy media options "
                + ", ".join(f"{k}={v}" for k, v in required.items())
                + " match multiple PaperStocks: "
                + ", ".join(_text(getattr(s, "key", "")) for s in matches)
                + "."
            ),
        }
    return {
        "status": "unmatched",
        "stock": None,
        "candidate_keys": [],
        "reason": (
            "No local PaperStock matches legacy media options "
            + ", ".join(f"{k}={v}" for k, v in required.items())
            + "."
        ),
    }


def _normalize_media_size(value) -> str:
    key = _text(value).lower().replace(" ", "")
    return _MEDIA_SIZE_ALIASES.get(key, key)


def _normalize_media_type(value) -> str:
    key = _text(value).lower()
    return _MEDIA_TYPE_ALIASES.get(key, key.replace(" ", ""))


def match_stock_from_media(media_type, media_size, stocks):
    """Conservatively match one Fiery job-log media pair to a PaperStock."""
    wanted_size = _normalize_media_size(media_size)
    wanted_type = _normalize_media_type(media_type)
    if not wanted_size and not wanted_type:
        return None
    matches = []
    for stock in stocks:
        if _text(getattr(stock, "kind", "")) == "envelope":
            continue
        derived = derive_local_media(stock)
        size_token = _normalize_print_size(derived.get("EFPrintSize"))
        if wanted_size and size_token != wanted_size:
            continue
        if (
            wanted_type
            and _normalize_media_type(derived.get("EFMediaType")) != wanted_type
        ):
            continue
        matches.append(stock)
    return matches[0] if len(matches) == 1 else None
