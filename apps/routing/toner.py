"""Read-only Fiery toner levels for the Ember sidebar.

The sidebar meters are a nice-to-have: they must never slow down or break a
page when the press is unreachable. Values come from the Fiery REST API using
the same client/settings conventions as routing, are read only, cached for a
minute, and never expose credentials, API keys, or cookies to the browser.
"""

from __future__ import annotations

import logging
import math
import re
from typing import Any

from django.conf import settings
from django.core.cache import cache

from .fiery_api import FieryClient

logger = logging.getLogger(__name__)

CACHE_KEY = "fiery:sidebar:toner"
CACHE_TTL = 60
FETCH_TIMEOUT = 2.0

# Canonical C/M/Y/K order and colours. Black uses the theme's text colour so
# the bar stays visible on both the cream and espresso themes.
_TONER_SPECS = (
    ("cyan", "Cyan", "C", "#00ADE9"),
    ("magenta", "Magenta", "M", "#E3008E"),
    ("yellow", "Yellow", "Y", "#FFE100"),
    ("black", "Black", "K", "var(--color-base-content)"),
)
_TONER_KEYS = {spec[0] for spec in _TONER_SPECS}


def _canonical_key(*values: Any) -> str | None:
    """Map a payload colorant name to one of the four toner keys."""
    for value in values:
        if not isinstance(value, str):
            continue
        normalized = re.sub(r"[^a-z0-9]", "", value.lower())
        for suffix in ("toner", "ink"):
            if normalized.endswith(suffix) and len(normalized) > len(suffix):
                normalized = normalized[: -len(suffix)]
        if normalized in _TONER_KEYS:
            return normalized
    return None


def _parse_level(value: Any) -> int | None:
    """Return a 0-100 integer level, or None when the value is unusable."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        number = float(value)
    elif isinstance(value, str):
        match = re.match(r"\s*(-?\d+(?:\.\d+)?)", value)
        if not match:
            return None
        number = float(match.group(1))
    else:
        return None
    if not math.isfinite(number) or number < 0 or number > 100:
        return None
    return int(round(number))


def _looks_like_toner(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    return _canonical_key(entry.get("name"), entry.get("i18n")) is not None


def _find_colorants(payload: Any) -> list[Any]:
    """Locate the colorants list inside v1 or v5 consumables envelopes."""
    if isinstance(payload, dict):
        colorants = payload.get("colorants")
        if isinstance(colorants, list):
            return colorants
        for key in ("item", "data", "result"):
            if key in payload:
                found = _find_colorants(payload[key])
                if found:
                    return found
        items = payload.get("items")
        if isinstance(items, list):
            if any(_looks_like_toner(entry) for entry in items):
                return items
            for entry in items:
                found = _find_colorants(entry)
                if found:
                    return found
        return []
    if isinstance(payload, list):
        if any(_looks_like_toner(entry) for entry in payload):
            return payload
        for entry in payload:
            found = _find_colorants(entry)
            if found:
                return found
    return []


def parse_consumables(payload: Any) -> list[dict[str, Any]]:
    """Extract C/M/Y/K toner levels from a Fiery consumables payload.

    Accepts the v1 ``{"colorants": [...]}`` shape and the v5
    ``{"data": {"item": {"colorants": [...]}}}`` envelope. Unknown colorants,
    trays, and malformed levels are ignored; an empty list means unavailable.
    """
    levels: dict[str, int] = {}
    for entry in _find_colorants(payload):
        if not isinstance(entry, dict):
            continue
        key = _canonical_key(entry.get("name"), entry.get("i18n"))
        if key is None or key in levels:
            continue
        level = _parse_level(entry.get("level"))
        if level is not None:
            levels[key] = level

    result: list[dict[str, Any]] = []
    for key, name, short, color in _TONER_SPECS:
        if key in levels:
            result.append(
                {
                    "key": key,
                    "name": name,
                    "short": short,
                    "level": levels[key],
                    "color": color,
                }
            )
    return result


def _fiery_configured() -> bool:
    host = str(
        getattr(settings, "FIERY_IP", "") or getattr(settings, "FIERY_HOST", "") or ""
    )
    password = str(getattr(settings, "FIERY_API_PASS", "") or "")
    api_key = str(getattr(settings, "FIERY_API_KEY", "") or "")
    return bool(host.strip() and (password.strip() or api_key.strip()))


def _fetch_fiery_consumables(timeout: float = FETCH_TIMEOUT) -> Any:
    # Skip the v4 login fallback so an unreachable press costs at most one
    # timeout instead of two before the sidebar degrades to no meters.
    client = FieryClient.from_settings(timeout=timeout, allow_v4_login_fallback=False)
    with client:
        return client.list_consumables()


def get_sidebar_toners() -> list[dict[str, Any]]:
    """Return cached C/M/Y/K levels for the sidebar, or [] if unavailable."""
    if not _fiery_configured():
        return []

    try:
        cached = cache.get(CACHE_KEY)
    except Exception:
        cached = None
    if isinstance(cached, list):
        return cached

    try:
        levels = parse_consumables(_fetch_fiery_consumables())
    except Exception as exc:
        logger.debug("Fiery toner levels unavailable: %s", type(exc).__name__)
        levels = []

    try:
        cache.set(CACHE_KEY, levels, CACHE_TTL)
    except Exception:
        logger.debug("Could not cache Fiery toner levels.")
    return levels
