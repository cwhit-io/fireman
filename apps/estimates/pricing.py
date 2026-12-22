"""In-house Konica Minolta prices.

Rates and CMP carton prices are the approver's figures from 2026-11-04.
Blackhawk buys full cartons, so every stock uses its carton price per 1,000.
A price is never guessed: a stock with no CMP price contributes clicks only.

One click is one printed side of one sheet. 11×17, 12×18, and 13×19 are
still one click. A 9.5×13 piece is printed 2-up on a 13×19 sheet, so N pieces
use N/2 parent sheets (rounded up) and the same number of clicks per side.
The 9.5×13 paper price is half the current 13×19 price; the quote charges
whole parent sheets so an odd count cannot underpay a press sheet.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal

RATE_DATE = "2026-11-04"
RATE_DATE_DISPLAY = "November 4, 2026"
COLOR_CLICK = Decimal("0.04342")
BW_CLICK = Decimal("0.01156")
STAPLE_EACH = Decimal("0.00833")
STAPLE_SKU = "Konica Minolta SK-601H (A85VWY1)"
LARGE_JOB_QUANTITY = 500

DEFAULT_SHEET_STOCK = "8.5x11-60-omnilux"
DEFAULT_13X19_STOCK = "13x19-60-omnilux"
DEFAULT_COVER_STOCK = "13x19-100-blazer-cover"

CENT = Decimal("0.01")
MILL = Decimal("0.001")
SHEET_PLACES = Decimal("0.00000")
HALF_PLACES = Decimal("0.00001")


class PricingError(ValueError):
    """The specs cannot be priced."""


@dataclass(frozen=True)
class Stock:
    key: str
    name: str
    size: str
    kind: str
    price_per_m: Decimal | None
    cmp_item: str = ""
    core: bool = False
    tray: str = ""
    carton: int | None = None
    note: str = ""

    @property
    def price_per_sheet(self) -> Decimal | None:
        if self.price_per_m is None:
            return None
        return self.price_per_m / Decimal(1000)

    @property
    def is_cover(self) -> bool:
        return "cover" in self.name.lower()


def _sheet(
    key: str,
    name: str,
    size: str,
    price_per_m: str | None,
    cmp_item: str = "",
    *,
    core: bool = False,
    tray: str = "",
    carton: int | None = None,
    note: str = "",
    kind: str = "sheet",
) -> Stock:
    price = None if price_per_m is None else Decimal(price_per_m)
    return Stock(
        key=key,
        name=name,
        size=size,
        kind=kind,
        price_per_m=price,
        cmp_item=cmp_item,
        core=core,
        tray=tray,
        carton=carton,
        note=note,
    )


def _eagle(color: str) -> Stock:
    slug = color.lower().replace(" ", "-")
    return _sheet(
        f"8.5x11-20-eagle-{slug}",
        f"8.5×11 20# Eagle Premium {color}",
        "8.5x11",
        "14.61",
        note="Eagle Premium colors share this carton price.",
    )


_EAGLE_COLORS = (
    "Canary",
    "Gray",
    "Salmon",
    "Lavender",
    "Ivory",
    "Gold",
    "Pink",
    "Blue",
    "Green",
)


STOCKS: tuple[Stock, ...] = (
    _sheet(
        "8.5x11-60-omnilux",
        "8.5×11 60# White Omnilux Opaque Offset",
        "8.5x11",
        "17.98",
        "1P232905",
        core=True,
        tray="2",
        carton=5000,
    ),
    _sheet(
        "11x17-60-omnilux",
        "11×17 60# White Omnilux Opaque Offset",
        "11x17",
        "35.93",
        "1P232906",
        core=True,
        tray="3",
        carton=2500,
    ),
    _sheet(
        "8.5x11-80-gloss",
        "8.5×11 80# Premium Digital Gloss Text",
        "8.5x11",
        "28.78",
        "0C391725",
        core=True,
        tray="1",
        carton=5000,
        note="Sterling.",
    ),
    _sheet(
        "13x19-80-blazer-text",
        "13×19 80# Blazer Digital Satin Text",
        "13x19",
        "73.27",
        "0C279623",
        core=True,
        tray="5",
        carton=1000,
    ),
    _sheet(
        "13x19-60-omnilux",
        "13×19 60# White Omnilux Opaque Offset",
        "13x19",
        "47.46",
        "1P232908",
        core=True,
        tray="5",
        carton=2000,
        note="Pixelle, 96 bright, 90 GSM.",
    ),
    _sheet(
        "13x19-100-blazer-cover",
        "13×19 100# Blazer Digital Satin Cover",
        "13x19",
        "169.12",
        "0C279496",
        core=True,
        tray="4",
        carton=500,
    ),
    _sheet(
        "env-a9-24-wove",
        "A-9 24# White Wove envelope",
        "envelope",
        "84.65",
        "6LEWW875M",
        core=True,
        tray="5",
        carton=2000,
        kind="envelope",
    ),
    _sheet(
        "env-9-24-wove",
        "#9 24# White Wove envelope",
        "envelope",
        "59.62",
        "6LEWW475",
        core=True,
        tray="5",
        carton=1000,
        kind="envelope",
    ),
    _sheet(
        "env-a6-70-lynx",
        "A-6 70# White Lynx envelope",
        "envelope",
        "74.42",
        "6LWELS650",
        core=True,
        tray="5",
        carton=1000,
        kind="envelope",
    ),
    _sheet(
        "env-a6-24-wove",
        "A-6 24# White Wove envelope",
        "envelope",
        "59.45",
        "6LEWW650M",
        kind="envelope",
        note="Substitute for the 70# Lynx.",
    ),
    _sheet(
        "env-10-60-lynx",
        "#10 60# White Lynx envelope",
        "envelope",
        "64.31",
        "6LWELS325",
        kind="envelope",
    ),
    _sheet(
        "env-10-window",
        "#10 window envelope",
        "envelope",
        None,
        kind="envelope",
        note="No #10 window envelope in CMP sales history for 2022–2026.",
    ),
    _sheet(
        "12x18-80-blazer-text",
        "12×18 80# Blazer Digital Satin Text",
        "12x18",
        "62.80",
        "0C279622",
    ),
    _sheet(
        "13x19-100-blazer-text",
        "13×19 100# Blazer Digital Satin Text",
        "13x19",
        "90.72",
        "0C279627",
    ),
    _sheet(
        "8.5x11-20-boise",
        "8.5×11 20# Boise copy paper",
        "8.5x11",
        "15.17",
        "3BECP-11",
    ),
    _sheet(
        "12x18-80-blazer-cover",
        "12×18 80# Blazer Digital Satin Cover",
        "12x18",
        "117.50",
        "0C279631",
        carton=500,
        note="Was tray 3.",
    ),
    _sheet(
        "8.5x11-65-omnilux-cover",
        "8.5×11 65# White Omnilux Cover",
        "8.5x11",
        "37.01",
        "1P232919",
    ),
    *tuple(_eagle(color) for color in _EAGLE_COLORS),
    _sheet(
        "8.5x11-astro-martian-green",
        "8.5×11 60# Astrobrights Martian Green",
        "8.5x11",
        "32.05",
    ),
    _sheet(
        "8.5x11-astro-solar-yellow",
        "8.5×11 65# Astrobrights Solar Yellow Cover",
        "8.5x11",
        "63.44",
    ),
    _sheet(
        "13x19-100-platinum-silk-cover",
        "13×19 100# Platinum Digital Silk Cover",
        "13x19",
        "176.99",
        "0L166314",
    ),
    _sheet(
        "13x19-130-finch-cover",
        "13×19 130# Finch Fine iD Cover",
        "13x19",
        "358.90",
        "3F30331312",
    ),
)

STOCKS_BY_KEY: dict[str, Stock] = {stock.key: stock for stock in STOCKS}
if len(STOCKS_BY_KEY) != len(STOCKS):
    raise RuntimeError("Duplicate print-stock keys")


def stock_size_token(width_pt, height_pt) -> str:
    """Return the legacy stock-size token (8.5x11, 13x19, …) for dimensions."""
    if width_pt is None or height_pt is None:
        return ""
    w, h = round(float(width_pt)), round(float(height_pt))
    mapping = {
        (612, 792): "8.5x11",
        (792, 1224): "11x17",
        (864, 1296): "12x18",
        (936, 1368): "13x19",
    }
    return mapping.get((w, h)) or mapping.get((h, w), "")


def stock_from_paper_stock(row) -> Stock:
    """Adapt a PaperStock model row to the immutable pricing Stock record."""
    if getattr(row, "kind", "") == "envelope":
        size = "envelope"
    else:
        size = stock_size_token(
            getattr(row, "sheet_width_pt", None),
            getattr(row, "sheet_height_pt", None),
        )
    return Stock(
        key=row.key,
        name=row.name,
        size=size,
        kind=row.kind,
        price_per_m=row.price_per_m,
        cmp_item=row.cmp_item or "",
        core=bool(row.core),
        tray="",
        carton=row.carton,
        note=row.notes or "",
    )


def active_paper_stocks() -> list:
    """Return active PaperStock rows in stable legacy order."""
    from .models import PaperStock

    return list(
        PaperStock.objects.filter(active=True)
        .select_related("sheet_size")
        .order_by("id")
    )


def active_stocks() -> list[Stock]:
    """Return active PaperStock rows adapted for pricing/forms."""
    return [stock_from_paper_stock(row) for row in active_paper_stocks()]


def _stock_by_key(key: str) -> Stock | None:
    """Resolve any PaperStock key (including historical inactive rows)."""
    from .models import PaperStock

    row = PaperStock.objects.select_related("sheet_size").filter(key=key).first()
    if row is None:
        return None
    return stock_from_paper_stock(row)


def paper_stock_row_for_key(key: str):
    """Return the PaperStock model row for a saved line key, or None."""
    from .models import PaperStock

    key = (key or "").strip()
    if not key or key == "custom":
        return None
    return PaperStock.objects.filter(key=key).first()


def resolve_estimate_paper_stock(specs):
    """Return the primary PaperStock row referenced by estimate *specs*."""
    for spec in specs or []:
        if not isinstance(spec, dict):
            continue
        for field_key in ("stock_key", "inside_stock_key", "cover_stock_key"):
            row = paper_stock_row_for_key(str(spec.get(field_key) or ""))
            if row is not None:
                return row
    return None


RATE_INFO = {
    "as_of": RATE_DATE_DISPLAY,
    "iso_date": RATE_DATE,
    "color": f"${COLOR_CLICK}",
    "bw": f"${BW_CLICK}",
    "staple": f"${STAPLE_EACH}",
    "staple_sku": STAPLE_SKU,
}


def money(amount: Decimal) -> Decimal:
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


def mills(amount: Decimal) -> Decimal:
    return amount.quantize(MILL, rounding=ROUND_HALF_UP)


def fmt_cents(amount: Decimal) -> str:
    return f"${money(amount)}"


def fmt_mills(amount: Decimal) -> str:
    return f"${mills(amount)}"


def fmt_sheet_price(amount: Decimal) -> str:
    return f"${amount.quantize(SHEET_PLACES)}"


def half_sheet_price(stock: Stock) -> Decimal | None:
    """9.5×13 reference price: half the current 13×19 sheet, rounded to 5 places."""
    if stock.price_per_sheet is None:
        return None
    return (stock.price_per_sheet / 2).quantize(HALF_PLACES, rounding=ROUND_HALF_UP)


def _fmt_pct(pct: Decimal) -> str:
    return format(pct.normalize(), "f")


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _dec(value, default: str = "0") -> Decimal:
    if value is None or value == "":
        return Decimal(default)
    return Decimal(str(value))


def _optional_price(value) -> Decimal | None:
    if value is None or value == "":
        return None
    price = Decimal(str(value))
    if price < 0:
        raise PricingError("A paper price cannot be negative.")
    return price


def _ceil_div(numerator: int, denominator: int) -> int:
    if denominator < 1:
        raise PricingError("Pieces per sheet must be at least 1.")
    if numerator < 0:
        raise PricingError("Quantity cannot be negative.")
    return (numerator + denominator - 1) // denominator


def _apply_spoilage(sheets: int, pct: Decimal) -> tuple[int, str | None]:
    if pct <= 0:
        return sheets, None
    if pct > 50:
        raise PricingError("Spoilage cannot be more than 50%.")
    grown = Decimal(sheets) * (Decimal(1) + pct / Decimal(100))
    spoiled = int(grown.to_integral_value(rounding=ROUND_CEILING))
    note = (
        f"Added {_fmt_pct(pct)}% spoilage: {sheets} "
        f"{'sheet' if sheets == 1 else 'sheets'} rounded up to {spoiled}."
    )
    return spoiled, note


def _stock_blurb(stock: Stock) -> str:
    bits = []
    if stock.core and stock.tray:
        bits.append(f"tray {stock.tray}")
    if stock.carton:
        bits.append(f"carton of {stock.carton}")
    if stock.cmp_item:
        bits.append(f"CMP {stock.cmp_item}")
    if stock.price_per_m is not None:
        bits.append(f"${stock.price_per_m} per 1,000")
    else:
        bits.append("CMP price unknown")
    text = ", ".join(bits)
    if stock.note:
        text = f"{text}. {stock.note}"
    return text


@dataclass
class SectionQuote:
    name: str
    stock_label: str
    sheets: int
    color_clicks: int
    bw_clicks: int
    color_cost: Decimal
    bw_cost: Decimal
    paper_cost: Decimal | None
    paper_rate_display: str
    paper_unknown: bool
    notes: list[str] = field(default_factory=list)

    @property
    def color_cost_display(self) -> str:
        return fmt_cents(self.color_cost)

    @property
    def bw_cost_display(self) -> str:
        return fmt_cents(self.bw_cost)

    @property
    def paper_cost_display(self) -> str:
        if self.paper_cost is None:
            return "Unknown"
        return fmt_cents(self.paper_cost)

    @property
    def click_cost(self) -> Decimal:
        return self.color_cost + self.bw_cost


@dataclass
class PartQuote:
    heading: str
    one_line: str
    quantity: int
    sections: list[SectionQuote]
    staple_count: int
    staple_cost: Decimal
    total: Decimal
    per_piece: Decimal
    paper_unknown: bool
    notes: list[str] = field(default_factory=list)

    @property
    def total_display(self) -> str:
        return fmt_cents(self.total)

    @property
    def per_piece_display(self) -> str:
        return fmt_mills(self.per_piece)

    @property
    def staple_cost_display(self) -> str:
        return fmt_cents(self.staple_cost)

    @property
    def click_cost(self) -> Decimal:
        return sum((section.click_cost for section in self.sections), Decimal("0"))

    @property
    def paper_cost(self) -> Decimal | None:
        if self.paper_unknown:
            return None
        return sum(
            (section.paper_cost or Decimal("0") for section in self.sections),
            Decimal("0"),
        )


@dataclass
class EstimateQuote:
    parts: list[PartQuote]
    total: Decimal
    per_piece: Decimal | None
    paper_unknown: bool
    one_line: str

    @property
    def total_display(self) -> str:
        return fmt_cents(self.total)

    @property
    def per_piece_display(self) -> str | None:
        if self.per_piece is None:
            return None
        return fmt_mills(self.per_piece)

    def as_dict(self) -> dict:
        return {
            "one_line": self.one_line,
            "total": self.total_display,
            "per_piece": self.per_piece_display,
            "paper_unknown": self.paper_unknown,
            "parts": [
                {
                    "heading": part.heading,
                    "one_line": part.one_line,
                    "notes": part.notes,
                    "total": part.total_display,
                }
                for part in self.parts
            ],
        }


def stock_choices(stocks: list[Stock] | None = None) -> list[tuple[str, list]]:
    """Optgroups for a stock <select>, plus an unlisted-stock option."""
    chosen = list(active_stocks() if stocks is None else stocks)
    groups: list[tuple[str, list]] = []
    order = (
        ("Core sheets", lambda stock: stock.core and stock.kind == "sheet"),
        ("Other sheets", lambda stock: not stock.core and stock.kind == "sheet"),
        ("Core envelopes", lambda stock: stock.core and stock.kind == "envelope"),
        (
            "Other envelopes",
            lambda stock: not stock.core and stock.kind == "envelope",
        ),
    )
    # Callers who already filtered (13×19 only) still get useful group names.
    if chosen and all(stock.size == "13x19" for stock in chosen):
        order = (
            ("Core 13×19", lambda stock: stock.core),
            ("Other 13×19", lambda stock: not stock.core),
        )
    for label, predicate in order:
        options = [
            (stock.key, _choice_label(stock)) for stock in chosen if predicate(stock)
        ]
        if options:
            groups.append((label, options))
    groups.append(("Unlisted", [("custom", "Unlisted stock — enter a CMP price")]))
    return groups


def parent_13x19_stocks() -> list[Stock]:
    return [stock for stock in active_stocks() if stock.size == "13x19"]


def _choice_label(stock: Stock) -> str:
    if stock.price_per_sheet is None:
        price = "CMP price unknown"
    else:
        price = f"{fmt_sheet_price(stock.price_per_sheet)}/sheet"
    item = f" · {stock.cmp_item}" if stock.cmp_item else ""
    return f"{stock.name} — {price}{item}"


def _resolve_stock(
    key: str,
    *,
    custom_name: str,
    custom_price,
    kind: str,
    size: str,
    default_key: str | None = None,
) -> tuple[Stock, bool]:
    """Return the stock and whether the house default was filled in."""
    key = (key or "").strip()
    custom_name = (custom_name or "").strip()
    if key == "custom" or (not key and custom_name):
        return (
            Stock(
                key="custom",
                name=custom_name or "Unlisted stock",
                size=size,
                kind=kind,
                price_per_m=_optional_price(custom_price),
                note="Unlisted stock. Price is the carton price per 1,000.",
            ),
            False,
        )
    if not key and default_key:
        stock = _stock_by_key(default_key)
        if stock is None:
            raise PricingError("The default stock is missing from the price list.")
        return stock, True
    stock = _stock_by_key(key)
    if stock is None:
        raise PricingError("Pick a stock, or choose Unlisted stock.")
    return stock, False


def _press_section(
    *,
    name: str,
    stock: Stock,
    sheets: int,
    side_inks: list[str],
) -> SectionQuote:
    color_clicks = 0
    bw_clicks = 0
    for ink in side_inks:
        if ink == "bw":
            bw_clicks += sheets
        elif ink == "color":
            color_clicks += sheets
        else:
            raise PricingError("Each side is either color or black & white.")
    price = stock.price_per_sheet
    paper_cost = None if price is None else money(Decimal(sheets) * price)
    return SectionQuote(
        name=name,
        stock_label=stock.name,
        sheets=sheets,
        color_clicks=color_clicks,
        bw_clicks=bw_clicks,
        color_cost=money(Decimal(color_clicks) * COLOR_CLICK),
        bw_cost=money(Decimal(bw_clicks) * BW_CLICK),
        paper_cost=paper_cost,
        paper_rate_display=("Unknown" if price is None else fmt_sheet_price(price)),
        paper_unknown=price is None,
        notes=[_stock_blurb(stock)],
    )


def _section_bit(section: SectionQuote, *, named: bool) -> str:
    bits = []
    if section.color_clicks:
        bits.append(
            f"{section.color_clicks} color clicks × {section.color_cost_display}"
        )
    if section.bw_clicks:
        bits.append(
            f"{section.bw_clicks} black & white clicks × {section.bw_cost_display}"
        )
    if not bits:
        bits.append("0 clicks × $0.00")
    if section.paper_unknown:
        bits.append(f"{section.sheets} sheets, paper price unknown")
    else:
        bits.append(f"{section.sheets} sheets × {section.paper_cost_display}")
    text = ", plus ".join(bits)
    if named and section.name:
        return f"{section.name}: {text}"
    return text


def _heading(spec: dict, quantity: int, stock_names: list[str]) -> str:
    label = str(spec.get("label") or "").strip()
    finished = str(spec.get("finished_size") or "").strip()
    subject = f"{quantity} × {finished}" if finished else str(quantity)
    names = " + ".join(name for name in stock_names if name)
    body = f"{subject} on {names}" if names else subject
    if label:
        return f"{label} — {body}"
    return body


def _one_line(sections: list[SectionQuote], part: PartQuote) -> str:
    named = len(sections) > 1
    bits = [_section_bit(section, named=named) for section in sections]
    if len(bits) == 1 and part.staple_count == 0:
        return f"{bits[0]}, {part.total_display} total ({part.per_piece_display} each)."
    if len(bits) == 1:
        return (
            f"{bits[0]}, plus {part.staple_count} staples × "
            f"{part.staple_cost_display}, {part.total_display} total "
            f"({part.per_piece_display} each)."
        )
    sentences = bits[:]
    if part.staple_count:
        sentences.append(f"{part.staple_count} staples × {part.staple_cost_display}")
    body = ". ".join(sentences)
    return f"{body}, {part.total_display} total ({part.per_piece_display} each)."


def _finish_part(
    spec: dict,
    *,
    quantity: int,
    sections: list[SectionQuote],
    stock_names: list[str],
    notes: list[str],
    staples_each: int,
) -> PartQuote:
    staple_count = quantity * staples_each
    staple_cost = money(Decimal(staple_count) * STAPLE_EACH)
    paper_unknown = any(section.paper_unknown for section in sections)
    total = staple_cost
    for section in sections:
        total += section.click_cost
        if section.paper_cost is not None:
            total += section.paper_cost
    per_piece = mills(total / Decimal(quantity))
    part = PartQuote(
        heading="",
        one_line="",
        quantity=quantity,
        sections=sections,
        staple_count=staple_count,
        staple_cost=staple_cost,
        total=total,
        per_piece=per_piece,
        paper_unknown=paper_unknown,
        notes=notes,
    )
    part.heading = _heading(spec, quantity, stock_names)
    part.one_line = _one_line(sections, part)
    if paper_unknown:
        unknown = [section.stock_label for section in sections if section.paper_unknown]
        named = ", ".join(unknown)
        extra = (
            "This total is the click cost only."
            if staple_count == 0
            else "This total is the click cost and staples only."
        )
        part.notes.append(
            f"Paper price for {named} is unknown, so the paper is not included. "
            f"{extra} Look up the CMP carton price."
        )
    return part


def _int(
    spec: dict, key: str, default: int, *, minimum: int, maximum: int, label: str
) -> int:
    raw = spec.get(key, default)
    if raw is None or raw == "":
        raw = default
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise PricingError(f"{label} must be a whole number.") from exc
    if value < minimum or value > maximum:
        raise PricingError(f"{label} must be between {minimum} and {maximum}.")
    return value


def _inks(spec: dict, sides: int, side1_key: str, side2_key: str) -> list[str]:
    inks = [str(spec.get(side1_key) or "color")]
    if sides == 2:
        inks.append(str(spec.get(side2_key) or "color"))
    return inks


def _spoilage(spec: dict) -> Decimal:
    pct = _dec(spec.get("spoilage_pct"), "0")
    if pct < 0:
        raise PricingError("Spoilage cannot be negative.")
    return pct


def _suggest_spoilage(pct: Decimal, stocks: list[Stock], quantity: int) -> str | None:
    if pct > 0:
        return None
    cover = any(stock.is_cover for stock in stocks)
    if cover or quantity >= LARGE_JOB_QUANTITY:
        return "No spoilage added. Cover stocks and large jobs usually add 2–3%."
    return None


def _price_flat(spec: dict, job: str) -> PartQuote:
    quantity = _int(spec, "quantity", 0, minimum=1, maximum=1_000_000, label="Quantity")
    spoilage = _spoilage(spec)
    sides = _int(spec, "sides", 1, minimum=1, maximum=2, label="Sides")
    staples_each = _int(
        spec, "staples_each", 0, minimum=0, maximum=20, label="Staples per piece"
    )
    notes: list[str] = []

    if job == "envelope":
        sheets_per_piece = 1
        pieces_per_sheet = 1
        stock, defaulted = _resolve_stock(
            str(spec.get("stock_key") or ""),
            custom_name=str(spec.get("custom_stock_name") or ""),
            custom_price=spec.get("custom_price_per_m"),
            kind="envelope",
            size="envelope",
        )
        if stock.kind != "envelope":
            raise PricingError(
                "That stock is a sheet. Switch this part to a sheet, or pick an envelope."
            )
        notes.append(
            "Envelope price is the blank stock plus the clicks to print it. "
            "Pre-printed logo envelopes use this same blank stock."
        )
    elif job == "cut_9_5x13":
        sheets_per_piece = _int(
            spec,
            "sheets_per_piece",
            1,
            minimum=1,
            maximum=100,
            label="Sheets per piece",
        )
        pieces_per_sheet = 2
        stock, defaulted = _resolve_stock(
            str(spec.get("stock_key") or ""),
            custom_name=str(spec.get("custom_stock_name") or ""),
            custom_price=spec.get("custom_price_per_m"),
            kind="sheet",
            size="13x19",
            default_key=DEFAULT_13X19_STOCK,
        )
        if stock.key != "custom" and stock.size != "13x19":
            raise PricingError(
                "A 9.5×13 piece prints on 13×19 stock. Pick a 13×19 stock."
            )
    else:
        sheets_per_piece = _int(
            spec,
            "sheets_per_piece",
            1,
            minimum=1,
            maximum=100,
            label="Sheets per piece",
        )
        pieces_per_sheet = _int(
            spec,
            "pieces_per_sheet",
            1,
            minimum=1,
            maximum=100,
            label="Pieces per sheet",
        )
        stock, defaulted = _resolve_stock(
            str(spec.get("stock_key") or ""),
            custom_name=str(spec.get("custom_stock_name") or ""),
            custom_price=spec.get("custom_price_per_m"),
            kind="sheet",
            size="8.5x11",
            default_key=DEFAULT_SHEET_STOCK,
        )
        if stock.kind == "envelope":
            raise PricingError(
                "That stock is an envelope. Switch this part to Envelope, or pick a sheet."
            )
        if defaulted:
            notes.append(
                "No stock was named, so this uses the core "
                "8.5×11 60# White Omnilux Opaque Offset."
            )

    raw_sheets = _ceil_div(quantity * sheets_per_piece, pieces_per_sheet)
    sheets, spoil_note = _apply_spoilage(raw_sheets, spoilage)
    if pieces_per_sheet > 1:
        notes.append(
            f"{pieces_per_sheet} per sheet: {quantity} pieces use "
            f"{_plural(raw_sheets, 'sheet')} before spoilage."
        )
    if sheets_per_piece > 1 and job != "envelope":
        notes.append(f"{sheets_per_piece} sheets in each piece.")
    if spoil_note:
        notes.append(spoil_note)
    if job == "cut_9_5x13":
        notes.extend(_cut_notes(quantity, sheets_per_piece, raw_sheets, sheets, stock))

    section = _press_section(
        name="",
        stock=stock,
        sheets=sheets,
        side_inks=_inks(spec, sides, "side1", "side2"),
    )
    suggestion = _suggest_spoilage(spoilage, [stock], quantity)
    if suggestion:
        notes.append(suggestion)
    if staples_each:
        notes.append(
            f"{staples_each} {'staple' if staples_each == 1 else 'staples'} "
            f"per piece ({STAPLE_SKU}, ${STAPLE_EACH} each)."
        )
        if spoilage > 0:
            notes.append(
                "Staples are counted on the ordered quantity, not the spoilage sheets."
            )
    return _finish_part(
        spec,
        quantity=quantity,
        sections=[section],
        stock_names=[stock.name],
        notes=notes,
        staples_each=staples_each,
    )


def _cut_notes(
    quantity: int,
    sheets_per_piece: int,
    raw_sheets: int,
    charged_sheets: int,
    stock: Stock,
) -> list[str]:
    pieces = quantity * sheets_per_piece
    yield_count = raw_sheets * 2
    leftover = yield_count - pieces
    notes = [
        "Printed 2-up on 13×19. A 9.5×13 print is still one full click "
        "because the click is the 13×19 side."
    ]
    if leftover:
        notes.append(
            f"{pieces} pieces need {_plural(raw_sheets, 'sheet')} of 13×19, "
            f"which yields {yield_count}, so {leftover} "
            f"{'is' if leftover == 1 else 'are'} extra."
        )
    if stock.price_per_sheet is not None:
        half = half_sheet_price(stock)
        notes.append(
            f"9.5×13 {stock.name} is ${half} a sheet, half of the 13×19 price. "
            f"This quote charges {_plural(charged_sheets, 'full 13×19 sheet')}."
        )
    return notes


def _round_pages(pages: int, name: str) -> tuple[int, str | None]:
    if pages < 1:
        raise PricingError(f"Enter the {name.lower()} page count.")
    rounded = ((pages + 3) // 4) * 4
    if rounded == pages:
        return rounded, None
    return rounded, (
        f"{name} page count {pages} is not a multiple of 4, "
        f"so this is priced as {rounded} pages."
    )


@dataclass(frozen=True)
class BookletSize:
    label: str
    stock_size: str  # the press sheet the pages are printed on
    halved: bool  # 6×9 pages are 9.5×13, two per 13×19 sheet; the others fill a sheet


BOOKLET_SIZES: dict[str, BookletSize] = {
    "6x9": BookletSize("6×9", "13x19", True),
    "8x10": BookletSize("8×10", "11x17", False),
    "8.5x11": BookletSize("8.5×11", "12x18", False),
    "5x8": BookletSize("5×8", "8.5x11", False),
}
DEFAULT_BOOKLET_SIZE = "6x9"
_STOCK_SIZE_NAMES = {
    "13x19": "13×19",
    "12x18": "12×18",
    "11x17": "11×17",
    "8.5x11": "8.5×11",
}


def _default_booklet_stock(stock_size: str, *, cover: bool) -> str | None:
    if stock_size == "13x19":
        return DEFAULT_COVER_STOCK if cover else DEFAULT_13X19_STOCK
    if stock_size == "8.5x11" and not cover:
        return DEFAULT_SHEET_STOCK
    return next(
        (
            stock.key
            for stock in active_stocks()
            if stock.size == stock_size and stock.kind == "sheet"
        ),
        None,
    )


def _booklet_section(
    *,
    name: str,
    quantity: int,
    pages: int,
    stock: Stock,
    side1: str,
    side2: str,
    spoilage: Decimal,
    sides: int = 2,
    size: BookletSize = BOOKLET_SIZES[DEFAULT_BOOKLET_SIZE],
) -> SectionQuote:
    rounded, round_note = _round_pages(pages, name)
    per_book = rounded // 4
    units = quantity * per_book
    raw_parent = _ceil_div(units, 2) if size.halved else units
    parent, spoil_note = _apply_spoilage(raw_parent, spoilage)
    section = _press_section(
        name=name,
        stock=stock,
        sheets=parent,
        side_inks=[side1, side2][:sides],
    )
    if round_note:
        section.notes.append(round_note)
    if size.halved:
        section.notes.append(
            f"{_plural(rounded, 'page')} make {_plural(per_book, 'sheet')} of "
            f"9.5×13 per booklet, {units} in all. Printed 2-up, that is "
            f"{_plural(raw_parent, 'sheet')} of 13×19 and one click per side of "
            f"each 13×19 sheet."
        )
    else:
        section.notes.append(
            f"{_plural(rounded, 'page')} make {_plural(per_book, 'sheet')} per "
            f"booklet, {units} in all. Each {_STOCK_SIZE_NAMES[size.stock_size]} "
            f"sheet folds to 4 pages of {size.label}."
        )
    if spoil_note:
        section.notes.append(spoil_note)
    if size.halved and stock.price_per_sheet is not None:
        half = half_sheet_price(stock)
        section.notes.append(
            f"9.5×13 {stock.name} is ${half} a sheet, half of the 13×19 price. "
            f"This quote charges {_plural(parent, 'full 13×19 sheet')}."
        )
    return section


def _price_booklet(spec: dict) -> PartQuote:
    quantity = _int(spec, "quantity", 0, minimum=1, maximum=1_000_000, label="Quantity")
    spoilage = _spoilage(spec)
    staples_each = _int(
        spec, "staples_each", 0, minimum=0, maximum=20, label="Staples per booklet"
    )
    size_key = str(spec.get("booklet_size") or DEFAULT_BOOKLET_SIZE)
    size = BOOKLET_SIZES.get(size_key)
    if size is None:
        raise PricingError("Pick a booklet size: 6×9, 8×10, 8.5×11, or 5×8.")
    inside_pages = _int(
        spec, "inside_pages", 0, minimum=1, maximum=400, label="Inside pages"
    )
    cover_pages = _int(
        spec, "cover_pages", 0, minimum=0, maximum=64, label="Cover pages"
    )
    inside, _defaulted = _resolve_stock(
        str(spec.get("inside_stock_key") or spec.get("stock_key") or ""),
        custom_name=str(spec.get("custom_stock_name") or ""),
        custom_price=spec.get("custom_price_per_m"),
        kind="sheet",
        size=size.stock_size,
        default_key=_default_booklet_stock(size.stock_size, cover=False),
    )
    if inside.key != "custom" and inside.size != size.stock_size:
        raise PricingError(
            f"{size.label} booklet pages print on "
            f"{_STOCK_SIZE_NAMES[size.stock_size]} stock."
        )

    sections = [
        _booklet_section(
            name="Inside",
            quantity=quantity,
            pages=inside_pages,
            stock=inside,
            side1=str(spec.get("inside_side1") or "color"),
            side2=str(spec.get("inside_side2") or "color"),
            spoilage=spoilage,
            size=size,
        )
    ]
    stocks = [inside]
    names = [inside.name]
    if cover_pages:
        cover, _defaulted = _resolve_stock(
            str(spec.get("cover_stock_key") or ""),
            custom_name=str(spec.get("cover_custom_name") or ""),
            custom_price=spec.get("cover_custom_price_per_m"),
            kind="sheet",
            size=size.stock_size,
            default_key=_default_booklet_stock(size.stock_size, cover=True),
        )
        if cover.key != "custom" and cover.size != size.stock_size:
            raise PricingError(
                f"The {size.label} booklet cover prints on "
                f"{_STOCK_SIZE_NAMES[size.stock_size]} stock."
            )
        sections.append(
            _booklet_section(
                name="Cover",
                quantity=quantity,
                pages=cover_pages,
                stock=cover,
                side1=str(spec.get("cover_side1") or "color"),
                side2=str(spec.get("cover_side2") or "color"),
                spoilage=spoilage,
                sides=_int(
                    spec, "cover_sides", 2, minimum=1, maximum=2, label="Cover sides"
                ),
                size=size,
            )
        )
        stocks.append(cover)
        names.append(cover.name)

    if size.halved:
        notes: list[str] = [
            "Each 9.5×13 sheet folds to 4 booklet pages, then trims to 6×9. "
            "Both sides of the 13×19 sheet print."
        ]
    else:
        notes = [
            f"Each {_STOCK_SIZE_NAMES[size.stock_size]} sheet folds to 4 booklet "
            f"pages, then trims to {size.label}. Both sides of the sheet print."
        ]
    if cover_pages == 0:
        notes.append("Self-cover: the cover is part of the inside page count.")
    suggestion = _suggest_spoilage(spoilage, stocks, quantity)
    if suggestion:
        notes.append(suggestion)
    if staples_each == 0:
        notes.append(
            "No staples included. A saddle-stitched booklet usually takes "
            f"2 staples (${STAPLE_EACH} each)."
        )
    else:
        notes.append(
            f"{staples_each} {'staple' if staples_each == 1 else 'staples'} "
            f"per booklet ({STAPLE_SKU}, ${STAPLE_EACH} each)."
        )
        if spoilage > 0:
            notes.append(
                "Staples are counted on the ordered quantity, not the spoilage sheets."
            )
    # Heading should say "booklets" and the priced page counts.
    spec = dict(spec)
    if not str(spec.get("finished_size") or "").strip():
        size = BOOKLET_SIZES.get(str(spec.get("booklet_size") or DEFAULT_BOOKLET_SIZE))
        spec["finished_size"] = f"{size.label if size else '6×9'} booklets"
    return _finish_part(
        spec,
        quantity=quantity,
        sections=sections,
        stock_names=names,
        notes=notes,
        staples_each=staples_each,
    )


def price_job(spec: dict) -> PartQuote:
    job = str(spec.get("job_type") or "sheet")
    if job == "booklet":
        return _price_booklet(spec)
    if job in {"sheet", "cut_9_5x13", "envelope"}:
        return _price_flat(spec, job)
    raise PricingError("Choose a sheet, a 9.5×13, a 6×9 booklet, or an envelope.")


def price_estimate(specs: list[dict]) -> EstimateQuote:
    if not specs:
        raise PricingError("Add at least one part.")
    parts = [price_job(spec) for spec in specs]
    total = sum((part.total for part in parts), Decimal("0"))
    paper_unknown = any(part.paper_unknown for part in parts)
    per_piece = parts[0].per_piece if len(parts) == 1 else None
    if len(parts) == 1:
        one_line = parts[0].one_line
    else:
        one_line = " ".join(part.one_line for part in parts)
    return EstimateQuote(
        parts=parts,
        total=money(total),
        per_piece=per_piece,
        paper_unknown=paper_unknown,
        one_line=one_line,
    )


# Press sheet sizes in points (1 in = 72 pt) and the stock size each one uses.
_STOCK_SIZE_BY_POINTS = {
    (612, 792): "8.5x11",
    (792, 1224): "11x17",
    (864, 1296): "12x18",
    (936, 1368): "13x19",
}


def stock_size_for_sheet(width, height) -> str:
    """The stock size ("8.5x11", "13x19"...) for a template's sheet, or "" if unknown."""
    if width is None or height is None:
        return ""
    w, h = round(float(width)), round(float(height))
    return _STOCK_SIZE_BY_POINTS.get((w, h)) or _STOCK_SIZE_BY_POINTS.get((h, w), "")
