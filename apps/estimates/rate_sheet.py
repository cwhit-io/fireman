"""Frozen approved local rate sheet (2026-11-04) for audit checks only.

Runtime pricing reads active ``PaperStock`` rows; this snapshot exists so the
paper catalog shadow report and parity command can verify local pricing has not
drifted from the approved carton rates without hardcoding STOCKS in pricing.py.
"""

from __future__ import annotations

import json
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

RATE_SHEET_PATH = Path(__file__).with_name("rate_sheet_2026-11-04.json")


@lru_cache(maxsize=1)
def load_rate_sheet() -> tuple[dict, ...]:
    payload = json.loads(RATE_SHEET_PATH.read_text())
    rows = []
    for row in payload.get("stocks", []):
        item = dict(row)
        raw_price = item.get("price_per_m")
        item["price_per_m"] = Decimal(str(raw_price)) if raw_price is not None else None
        rows.append(item)
    return tuple(rows)
