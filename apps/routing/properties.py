"""Pure validation of Fiery job attributes against live v4 property metadata.

The live Fiery exposes ``GET /live/api/v4/properties`` as a list of property
objects with ``id``, allowed ``values``, and per-value ``constraints``.  This
module normalizes that payload and checks an attribute mapping without doing
any I/O, so both the JobSpec resolver and the send path can validate the exact
attributes they are about to submit.
"""

from __future__ import annotations

from typing import Any

PROPERTIES_CACHE_KEY = "fiery:v4:properties:normalized"
PROPERTIES_CACHE_TTL = 3600

# Attributes that are API-level parameters rather than PPD properties, plus
# legacy PPD keys the live press accepts even though they are not enumerated
# in /v4/properties.
_EXEMPT_KEYS = frozenset(
    {
        "num copies",
        "user name",
        "pcmid",
        "preset",
        "action",
        "queue",
        "job action",
        "efscaletofit",
    }
)

# Properties whose values are user-defined at runtime (free-form text/custom
# dimension) rather than a fixed enum.  The live payload reports these with a
# single empty-string value, which we treat as free-form.
_FREE_FORM_IDS = frozenset({"Notes1", "Notes2", "CustomPageSize", "CustomPrintSize"})


def _extract_items(raw: Any) -> list[dict]:
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    if isinstance(raw, dict):
        if isinstance(raw.get("items"), list):
            return [item for item in raw["items"] if isinstance(item, dict)]
        if isinstance(raw.get("data"), list):
            return [item for item in raw["data"] if isinstance(item, dict)]
        if isinstance(raw.get("data"), dict) and isinstance(
            raw["data"].get("items"), list
        ):
            return [item for item in raw["data"]["items"] if isinstance(item, dict)]
    return []


def normalize_fiery_properties(raw: Any) -> dict[str, dict[str, Any]]:
    """Return ``{property_id: {values, constraints, polymorphic}}``."""
    normalized: dict[str, dict[str, Any]] = {}
    for item in _extract_items(raw):
        prop_id = item.get("id")
        if not isinstance(prop_id, str) or not prop_id.strip():
            continue
        values = item.get("values")
        if not isinstance(values, list):
            values = []
        constraints = item.get("constraints")
        if not isinstance(constraints, dict):
            constraints = {}
        normalized[prop_id] = {
            "values": tuple(str(v) for v in values),
            "constraints": constraints,
            "polymorphic": str(item.get("polymorphic") or "").lower() == "yes",
        }
    return normalized


def cache_fiery_properties(raw: Any) -> dict[str, dict[str, Any]]:
    """Normalize *raw* and store it in the Django cache (best effort)."""
    normalized = normalize_fiery_properties(raw)
    if not normalized:
        return normalized
    try:
        from django.core.cache import cache

        cache.set(PROPERTIES_CACHE_KEY, normalized, PROPERTIES_CACHE_TTL)
    except Exception:
        pass
    return normalized


def get_cached_fiery_properties() -> dict[str, dict[str, Any]] | None:
    """Return cached normalized properties without doing any network I/O."""
    try:
        from django.core.cache import cache

        cached = cache.get(PROPERTIES_CACHE_KEY)
    except Exception:
        return None
    return cached if isinstance(cached, dict) and cached else None


def fetch_live_fiery_properties(client: Any = None) -> dict[str, dict[str, Any]] | None:
    """Fetch and cache ``/live/api/v4/properties``; None when unavailable.

    A provided *client* is used first.  Otherwise the pooled Fiery client is
    used only when the API transport is enabled.  Failures are swallowed so
    callers can fall back to the last cached snapshot or skip validation.
    """
    cached = get_cached_fiery_properties()
    if cached:
        return cached
    try:
        if client is None:
            from django.conf import settings

            transport = str(getattr(settings, "FIERY_TRANSPORT", "cups") or "cups")
            if transport.strip().lower() != "api":
                return None
            from .fiery_api import get_pooled_fiery_client

            client = get_pooled_fiery_client()
        raw = client.list_properties()
    except Exception:
        return None
    if not isinstance(raw, list | dict):
        return None
    normalized = cache_fiery_properties(raw)
    return normalized or None


def _ensure_normalized(
    properties: Any,
) -> dict[str, dict[str, Any]]:
    if isinstance(properties, dict) and all(
        isinstance(value, dict) and "values" in value for value in properties.values()
    ):
        return properties
    return normalize_fiery_properties(properties)


def validate_fiery_attributes(
    attributes: dict[str, Any] | None,
    properties: Any,
) -> list[str]:
    """Return human-readable constraint violations for *attributes*.

    Unknown API-only keys (``num copies``, ``pcmid``, etc.) are ignored.  Every
    known enumerated PPD property must use an allowed value, and pair
    constraints advertised by the press must not be violated.
    """
    if not attributes or not properties:
        return []
    normalized = _ensure_normalized(properties)
    if not normalized:
        return []

    attrs = {str(k): str(v) for k, v in attributes.items()}
    errors: list[str] = []
    for key in sorted(attrs):
        if key.lower() in _EXEMPT_KEYS:
            continue
        prop = normalized.get(key)
        if prop is None:
            continue
        value = attrs[key]
        if prop.get("polymorphic"):
            continue
        values = prop.get("values") or ()
        is_free_form = key in _FREE_FORM_IDS or (
            bool(values) and all(not str(v).strip() for v in values)
        )
        if values and not is_free_form and value not in values:
            errors.append(
                f"{key}={value!r} is not an allowed Fiery v4 value "
                f"({', '.join(values[:12])}{', …' if len(values) > 12 else ''})"
            )

        constraints = prop.get("constraints") or {}
        value_constraints = constraints.get(value)
        if not isinstance(value_constraints, dict):
            continue
        for other_key, blocked in value_constraints.items():
            if other_key not in attrs:
                continue
            if not isinstance(blocked, list | tuple | set):
                continue
            blocked_values = {str(item) for item in blocked}
            if attrs[other_key] in blocked_values:
                errors.append(
                    f"{key}={value!r} conflicts with {other_key}={attrs[other_key]!r} "
                    "on the Fiery's v4 property constraints"
                )
    return errors
