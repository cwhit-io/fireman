from django.core.cache import cache

from .fiery_api import get_pooled_fiery_client
from .services import get_fiery_transport


def _fetch(method, ttl):
    if get_fiery_transport() != "api":
        return {"ok": False, "items": [], "error": "Fiery API disabled"}
    key = f"fiery:discovery:{method}"
    try:
        result = cache.get(key)
        if result is None:
            result = {"ok": True, "items": getattr(get_pooled_fiery_client(), method)()}
            cache.set(key, result, ttl)
        return result
    except Exception:
        return {"ok": False, "items": [], "error": "Fiery discovery unavailable"}


def get_paper_catalog():
    return _fetch("list_paper_catalog", 600)


def get_presets():
    return _fetch("list_presets", 600)


def get_properties():
    return _fetch("list_properties", 3600)


def get_consumables():
    return _fetch("list_consumables", 30)


def get_status():
    return _fetch("status", 30)
