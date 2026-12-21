"""Client for the shop Zipline instance (short links and view counts)."""

from urllib.parse import urlsplit, urlunsplit

import requests
from django.conf import settings
from django.core.cache import cache

# Zipline's file host. Short links are served from ZIPLINE_URL instead.
_STORAGE_HOST = "b2-storage.bhm.li"

# Cloudflare in front of Zipline rejects the default Python user agent.
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)

ZIPLINE_LINKS_CACHE_KEY = "zipline:short_links:list"

_session: requests.Session | None = None


def _get_session() -> requests.Session:
    """Return a shared keep-alive HTTP session for Zipline requests."""
    global _session
    if _session is None:
        session = requests.Session()
        session.headers.update(
            {
                "Accept": "application/json",
                "User-Agent": _USER_AGENT,
            }
        )
        _session = session
    return _session


def invalidate_short_links_cache() -> None:
    """Clear the cached Zipline short-links listing."""
    cache.delete(ZIPLINE_LINKS_CACHE_KEY)


class ZiplineError(Exception):
    """The Zipline request failed or the instance is not configured."""


def public_short_url(url: str) -> str:
    """Show a short link on the public Zipline host, not the storage host."""
    base = (settings.ZIPLINE_URL or "").strip().rstrip("/")
    if not url or not base:
        return url
    parsed = urlsplit(url)
    if parsed.netloc.lower() != _STORAGE_HOST:
        return url
    public = urlsplit(base if "://" in base else f"https://{base}")
    return urlunsplit(
        (
            public.scheme or "https",
            public.netloc,
            parsed.path,
            parsed.query,
            parsed.fragment,
        )
    )


def configured() -> bool:
    return bool(
        (settings.ZIPLINE_URL or "").strip() and (settings.ZIPLINE_TOKEN or "").strip()
    )


def create_short_link(destination: str, vanity: str = "") -> dict:
    body = {"destination": destination}
    if vanity:
        body["vanity"] = vanity
    payload = _request("POST", "/api/user/urls", body)
    if not isinstance(payload, dict) or not payload.get("url") or not payload.get("id"):
        raise ZiplineError("Zipline did not return a short link.")
    invalidate_short_links_cache()
    return payload


def list_short_links() -> list[dict]:
    payload = _request("GET", "/api/user/urls")
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        page = payload.get("page") or payload.get("urls") or []
        if isinstance(page, list):
            return page
    return []


def _request(method: str, path: str, body: dict | None = None):
    base = (settings.ZIPLINE_URL or "").strip().rstrip("/")
    token = (settings.ZIPLINE_TOKEN or "").strip()
    if not base or not token:
        raise ZiplineError("Zipline is not configured.")
    headers = {"Authorization": token}
    try:
        response = _get_session().request(
            method,
            base + path,
            json=body,
            headers=headers,
            timeout=20,
        )
    except requests.RequestException as exc:
        raise ZiplineError("Could not reach Zipline.") from exc
    if response.status_code >= 400:
        raise ZiplineError(_error_message(response))
    if not response.content:
        return None
    try:
        return response.json()
    except ValueError as exc:
        raise ZiplineError("Zipline returned invalid JSON.") from exc


def _error_message(response: requests.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return f"Zipline returned HTTP {response.status_code}."
    if not isinstance(payload, dict):
        return f"Zipline returned HTTP {response.status_code}."
    message = payload.get("message") or payload.get("error") or ""
    if isinstance(message, list):
        message = " ".join(str(item) for item in message)
    text = str(message).strip()
    return text or f"Zipline returned HTTP {response.status_code}."
