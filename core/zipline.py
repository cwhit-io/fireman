"""Client for the shop Zipline instance (short links and view counts)."""

import json
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit

from django.conf import settings

# Zipline's file host. Short links are served from ZIPLINE_URL instead.
_STORAGE_HOST = "b2-storage.bhm.li"

# Cloudflare in front of Zipline rejects the default Python user agent.
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)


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
    data = None
    headers = {
        "Authorization": token,
        "Accept": "application/json",
        "User-Agent": _USER_AGENT,
    }
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        base + path, data=data, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raise ZiplineError(_error_message(exc)) from exc
    except urllib.error.URLError as exc:
        raise ZiplineError("Could not reach Zipline.") from exc
    if not raw:
        return None
    return json.loads(raw.decode())


def _error_message(exc: urllib.error.HTTPError) -> str:
    try:
        payload = json.loads(exc.read().decode())
    except (json.JSONDecodeError, UnicodeDecodeError):
        return f"Zipline returned HTTP {exc.code}."
    message = payload.get("message") or payload.get("error") or ""
    if isinstance(message, list):
        message = " ".join(str(item) for item in message)
    text = str(message).strip()
    return text or f"Zipline returned HTTP {exc.code}."
