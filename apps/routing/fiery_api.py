"""
Fiery REST API v5 client and preset attribute mapper.

Verified against Fiery-C4070 v3.0 (AgaliVersion 5.2.72.00):
- Auth:       POST /live/api/v5/login  (JSON {username, password, accessrights})
              with optional fallback to POST /live/api/v4/login
- Logout:     POST /live/logout        (HTTP 201)
- Health:     GET  /live/api/v5/status (unauthenticated; data.item.fiery == "running")
- Submit:     POST /live/api/v5/jobs   (multipart file + attributes[...])
- Inspect:    GET  /live/api/v5/jobs/{id}
- Edit attrs: PUT  /live/api/v5/jobs/{id} (JSON {"attributes": {...}})
- Delete:     DELETE /live/api/v5/jobs/{id} (HTTP 204, async removal)
- Discovery:  GET  /live/api/v5/{queues,papercatalog,presets,consumables}
- Properties: GET  /live/api/v4/properties
              (NOTE: /live/api/v5/properties timed out on Fiery-C4070;
               always use v4 for /properties!)

Safety guardrails:
- Hold-only submission: submit_pdf_to_hold unconditionally forces Hold
  (action=hold, queue=hold, job action=hold) and rejects print/direct overrides.
- Exact-ID operations only: get_job, update_job_attributes, and delete_job
  strictly validate job_id format (no slashes, whitespace, wildcards, or '..').
- Never logs or includes passwords, API keys, or session cookies in errors.
"""

from __future__ import annotations

import atexit
import logging
import os
import re
import shlex
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests

from apps.routing.fiery_options import FIERY_OPTION_SECTIONS

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 15.0
DEFAULT_UPLOAD_TIMEOUT = 120.0

# Strict allowlist for exact Fiery job IDs (e.g. "A00244361.6B2993A6.1289").
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")

# Attribute keys (normalized with whitespace/hyphens/underscores collapsed)
# that control queue/print action and must never bypass Hold.
_HOLD_QUEUE_KEYS = frozenset(
    {
        "queue",
        "action",
        "jobaction",
    }
)
# Allowlist of EFRaster values known to stay on the Hold queue.
_HOLD_SAFE_EFRASTER_VALUES = frozenset(
    {
        "hold",
        "true",
        "ripnhold",
    }
)

# Known Fiery PPD option keys sourced from EF604620.PPD (apps/routing/fiery_options.py)
# plus standard Fiery job attributes used by Ember.
KNOWN_FIERY_PPD_KEYS: frozenset[str] = frozenset(
    key for _, options in FIERY_OPTION_SECTIONS for key, _, _ in options
) | frozenset(
    {
        "PageSize",
        "EFScaleToFit",
        "EFCreateMaster",
        "EFUseMaster",
        "num copies",
    }
)

_DUPLEX_OVERRIDE_TO_EF: dict[str, str] = {
    "duplex_long": "TopTop",
    "duplex_short": "TopBottom",
    "simplex": "False",
}

_CUPS_SIDES_TO_EF: dict[str, str] = {
    "one-sided": "False",
    "two-sided-long-edge": "TopTop",
    "two-sided-short-edge": "TopBottom",
}

_CUPS_FIT_TO_EF: dict[str, str] = {
    "false": "OFF",
    "off": "OFF",
    "0": "OFF",
    "no": "OFF",
    "true": "ON",
    "on": "ON",
    "1": "ON",
    "yes": "ON",
}

_CUPS_COLOR_TO_EF: dict[str, str] = {
    "gray": "Grayscale",
    "grayscale": "Grayscale",
    "black": "Grayscale",
    "cmyk": "CMYK",
    "rgb": "CMYK",
    "color": "CMYK",
}

_ATTR_WRAPPER_RE = re.compile(r"^attributes\[(.+)\]$", re.IGNORECASE)


class FieryApiError(Exception):
    """Raised when a Fiery REST API call or validation fails.

    Messages are sanitized so passwords, API keys, and cookies are never exposed.
    """

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class FieryValidationError(FieryApiError, ValueError):
    """Raised when caller input violates Fiery client safety guardrails."""


@dataclass(frozen=True)
class FierySubmitResult:
    """Result returned by :meth:`FieryClient.submit_pdf_to_hold`."""

    job_id: str
    status: str
    queue: str
    elapsed_ms: float
    warnings: list[str] = field(default_factory=list)


def _sanitize_text(text: str, secrets: Iterable[str] = ()) -> str:
    """Redact any secret substrings or cookie values from an error string."""
    cleaned = str(text)
    for secret in secrets:
        if secret and len(secret) >= 3:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    # Strip any Cookie / Set-Cookie header fragments that could appear in reprs.
    cleaned = re.sub(
        r"(?i)(set-cookie|cookie)\s*[:=]\s*[^\r\n;]+",
        r"\1=[REDACTED]",
        cleaned,
    )
    return cleaned


def _unwrap_attr_key(raw_key: str) -> str:
    """Unwrap optional ``attributes[...]`` notation and strip outer whitespace."""
    key = raw_key.strip()
    match = _ATTR_WRAPPER_RE.match(key)
    if match:
        key = match.group(1).strip()
    return key


def _normalize_attr_key(raw_key: str) -> str:
    """Unwrap ``attributes[...]`` and collapse whitespace, hyphens, and underscores."""
    key = _unwrap_attr_key(raw_key)
    return re.sub(r"[\s_-]+", "", key).lower()


def _is_hold_override(raw_key: str, raw_value: Any) -> bool:
    """Return True if *raw_key*/*raw_value* attempts to bypass the Hold queue."""
    key_norm = _normalize_attr_key(raw_key)
    val_norm = str(raw_value).strip().lower()
    if key_norm in _HOLD_QUEUE_KEYS:
        return val_norm != "hold"
    if key_norm == "efraster":
        return val_norm not in _HOLD_SAFE_EFRASTER_VALUES
    return False


def validate_job_id(job_id: str) -> str:
    """Validate an exact Fiery job ID for single-job API operations.

    Refuses empty strings, whitespace, slashes, query strings, wildcards,
    and path traversal sequences so substring or batch deletes are impossible.
    """
    if not isinstance(job_id, str) or not job_id:
        raise FieryValidationError("Fiery job_id must be a non-empty string.")
    if any(ch.isspace() for ch in job_id):
        raise FieryValidationError("Invalid Fiery job_id: whitespace is not allowed.")
    if ".." in job_id or job_id in {".", ".."}:
        raise FieryValidationError(
            "Invalid Fiery job_id: path traversal sequences are not allowed."
        )
    if not _JOB_ID_RE.match(job_id):
        raise FieryValidationError(
            "Invalid Fiery job_id: only alphanumeric characters, '.', '-', and '_' are allowed."
        )
    return job_id


def _parse_extra_lpr_options(
    extra_lpr_options: str,
) -> list[tuple[str, str | None, str]]:
    """Parse ``extra_lpr_options`` text into ``(key, value_or_None, raw_entry)`` items.

    Supports both bare ``key=value`` lines (including keys with spaces such as
    ``num copies=2`` or ``job action=print``) and CUPS ``-o key=value`` /
    ``-okey=value`` forms.
    """
    parsed: list[tuple[str, str | None, str]] = []
    for raw_line in (extra_lpr_options or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        # Fast path: single bare "key=val" line (exactly one '=') without -o prefix.
        # Multi-pair lines fall through to shlex splitting so a second pair such
        # as "InputSlot=Tray5 queue=print" cannot bypass Hold validation.
        if not line.startswith("-o") and line.count("=") == 1 and " -o" not in line:
            key, val = line.split("=", 1)
            parsed.append((key.strip(), val.strip(), line))
            continue

        try:
            tokens = shlex.split(line)
        except ValueError:
            tokens = line.split()

        idx = 0
        while idx < len(tokens):
            tok = tokens[idx]
            if tok == "-o":
                if idx + 1 < len(tokens):
                    arg = tokens[idx + 1]
                    idx += 2
                else:
                    parsed.append((tok, None, line))
                    idx += 1
                    continue
            elif tok.startswith("-o") and len(tok) > 2:
                arg = tok[2:]
                idx += 1
            else:
                arg = tok
                idx += 1

            if "=" in arg:
                key, val = arg.split("=", 1)
                parsed.append((key.strip(), val.strip(), arg))
            else:
                parsed.append((arg.strip(), None, arg))

    return parsed


def _map_single_option(
    raw_key: str,
    raw_val: str,
    raw_entry: str,
    attributes: dict[str, str],
    warnings: list[str],
) -> None:
    """Map one PPD/CUPS key-value pair into *attributes*, appending warnings if blocked/unmapped."""
    key = _unwrap_attr_key(raw_key)
    val = str(raw_val).strip()
    if not key or not val:
        return

    key_lower = key.lower()
    key_norm = _normalize_attr_key(key)

    # Hold-only safety check: never allow a preset or extra_lpr_options entry to
    # switch the destination queue/action away from Hold.
    if _is_hold_override(key, val):
        warnings.append(
            f"Blocked Hold override ({raw_entry!r}): Fiery API submissions are Hold-only."
        )
        return
    if key_norm in _HOLD_QUEUE_KEYS:
        # Redundant explicit Hold setting; submit_pdf_to_hold forces these unconditionally.
        return

    # Generic CUPS aliases -> Fiery PPD/API equivalents.
    if key_lower in {"copies", "num copies"}:
        try:
            n = int(val)
            if n < 1:
                raise ValueError
            attributes["num copies"] = str(n)
        except ValueError:
            warnings.append(f"Unmapped/invalid copies option ignored: {raw_entry!r}")
        return

    if key_lower == "sides":
        mapped = _CUPS_SIDES_TO_EF.get(val.lower())
        if mapped is not None:
            attributes["EFDuplex"] = mapped
        else:
            warnings.append(f"Unmapped sides option ignored: {raw_entry!r}")
        return

    if key_lower == "fit-to-page":
        mapped = _CUPS_FIT_TO_EF.get(val.lower())
        if mapped is not None:
            attributes["EFScaleToFit"] = mapped
        else:
            warnings.append(f"Unmapped fit-to-page option ignored: {raw_entry!r}")
        return

    if key_lower == "media":
        attributes["PageSize"] = val
        return

    if key_lower == "colormodel":
        mapped = _CUPS_COLOR_TO_EF.get(val.lower())
        if mapped is not None:
            attributes["EFColorMode"] = mapped
        else:
            warnings.append(f"Unmapped ColorModel option ignored: {raw_entry!r}")
        return

    # Fiery API Paper Catalog identity is a top-level pcmid parameter; keep it
    # in the attributes map and let the transport split it to the wire field.
    if key_lower in {"pcmid", "efpcmid"}:
        attributes["pcmid"] = val
        return

    # Direct known Fiery PPD key.
    if key in KNOWN_FIERY_PPD_KEYS:
        attributes[key] = val
        return

    warnings.append(f"Unmapped Fiery/LPR option ignored: {raw_entry!r}")


def map_preset_to_fiery_attributes(
    preset,
    pdf_path: str | None = None,
    sheet_size_pt: tuple[float, float] | None = None,
    copies: int | None = None,
    duplex_override: str | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Map a preset-shaped object to Fiery API v5 attributes.

    Maps:
    - ``EFScaleToFit=OFF`` by default (matching the CUPS no-scaling policy)
    - PPD ``PageSize`` via :func:`apps.routing.services._page_size_ppd_name`
    - ``preset.fiery_options`` known Fiery PPD keys
    - ``copies`` (or ``preset.copies``) -> ``num copies``
    - ``duplex_override`` -> ``EFDuplex``
    - Recognizable ``preset.extra_lpr_options`` (``-o key=val`` or ``key=val``)

    Returns ``(attributes, warnings)``. Any unrecognized option or attempted Hold
    queue/action override is recorded in *warnings* and never silently ignored
    or allowed to override Hold.
    """
    from apps.routing.services import _page_size_ppd_name

    attributes: dict[str, str] = {"EFScaleToFit": "OFF"}
    warnings: list[str] = []

    effective_copies = copies
    if effective_copies is None:
        effective_copies = getattr(preset, "copies", 1) if preset is not None else 1
    try:
        effective_copies_int = int(effective_copies)
    except (TypeError, ValueError) as exc:
        raise FieryValidationError(
            f"Invalid copies value: {effective_copies!r}"
        ) from exc
    if effective_copies_int < 1:
        raise FieryValidationError("copies must be at least 1.")
    attributes["num copies"] = str(effective_copies_int)

    fiery_options = (getattr(preset, "fiery_options", None) or {}) if preset else {}
    extra_lpr_options = (
        (getattr(preset, "extra_lpr_options", None) or "") if preset else ""
    )

    # 1. Preset fiery_options (PPD key/value pairs)
    for key, value in fiery_options.items():
        if value is None or str(value).strip() == "":
            continue
        _map_single_option(str(key), str(value), f"{key}={value}", attributes, warnings)

    # 2. Per-job duplex override (applied after preset options, matching CUPS)
    if duplex_override:
        ef_duplex = _DUPLEX_OVERRIDE_TO_EF.get(duplex_override)
        if ef_duplex is not None:
            attributes["EFDuplex"] = ef_duplex
        else:
            warnings.append(f"Unmapped duplex_override ignored: {duplex_override!r}")

    # 3. Free-text extra_lpr_options
    for key, val, raw_entry in _parse_extra_lpr_options(extra_lpr_options):
        if val is None:
            warnings.append(f"Unmapped extra_lpr_options entry ignored: {raw_entry!r}")
            continue
        _map_single_option(key, val, raw_entry, attributes, warnings)

    # 4. Derive PageSize from sheet_size_pt / PDF mediabox if not explicitly set
    if "PageSize" not in attributes and (sheet_size_pt is not None or pdf_path):
        page_size = _page_size_ppd_name(
            str(pdf_path) if pdf_path else "",
            sheet_size_pt=sheet_size_pt,
        )
        if page_size:
            attributes["PageSize"] = page_size

    return attributes, warnings


def _is_default_pseudo_value(value: Any) -> bool:
    """Return True for legacy Fiery PPD ``*DEF`` pseudo values (printer default).

    ``EFMediaColorDEF`` and friends are CUPS PPD placeholder values rather than
    live Fiery v4 property values.  Treat them as "omit, use printer default"
    when building new-model attributes so v4 validation stays honest.
    """
    text = str(value if value is not None else "").strip().upper()
    return bool(text) and (
        text.endswith("DEF") or text in {"EFMEDIATYPEDEF", "EFMEDIACOLORDEF"}
    )


def map_job_spec_to_fiery_attributes(
    spec: Any,
    pdf_path: str | None = None,
    sheet_size_pt: tuple[float, float] | None = None,
    copies: int | None = None,
    duplex_override: str | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Map an immutable JobSpec to Fiery API attributes.

    Print settings come from ``spec.print`` (PaperStock preset settings and raw
    Fiery options); media identity comes from ``spec.media`` (PaperStock
    ``pcmid`` plus catalog media attributes) and overrides legacy media options
    when present.  Returns ``(attributes, warnings)``; ``pcmid`` is included in
    ``attributes`` and the transport lifts it to the top-level ``pcmid`` field
    documented by the Fiery API.
    """
    from apps.routing.services import _page_size_ppd_name

    attributes: dict[str, str] = {"EFScaleToFit": "OFF"}
    warnings: list[str] = []
    print_spec = getattr(spec, "print", spec)
    media_spec = getattr(spec, "media", None)

    effective_copies = copies
    if effective_copies is None:
        effective_copies = getattr(print_spec, "copies", 1)
    try:
        effective_copies_int = int(effective_copies)
    except (TypeError, ValueError) as exc:
        raise FieryValidationError(
            f"Invalid copies value: {effective_copies!r}"
        ) from exc
    if effective_copies_int < 1:
        raise FieryValidationError("copies must be at least 1.")
    attributes["num copies"] = str(effective_copies_int)

    fiery_options = getattr(print_spec, "fiery_options", None) or {}
    extra_lpr_options = getattr(print_spec, "extra_lpr_options", None) or ""

    # 1. Profile Fiery PPD options
    for key, value in fiery_options.items():
        if value is None or str(value).strip() == "":
            continue
        if _is_default_pseudo_value(value):
            continue
        _map_single_option(str(key), str(value), f"{key}={value}", attributes, warnings)

    # 2. Profile structured print settings (authoritative over raw options)
    duplex = str(getattr(print_spec, "duplex", "auto") or "auto").strip().lower()
    if duplex and duplex != "auto":
        ef_duplex = _DUPLEX_OVERRIDE_TO_EF.get(duplex)
        if ef_duplex is not None:
            attributes["EFDuplex"] = ef_duplex
        else:
            warnings.append(f"Unmapped duplex setting ignored: {duplex!r}")

    color_mode = (
        str(getattr(print_spec, "color_mode", "auto") or "auto").strip().lower()
    )
    if color_mode == "color":
        attributes["EFColorMode"] = "CMYK"
    elif color_mode in {"bw", "black", "grayscale", "gray"}:
        attributes["EFColorMode"] = "Grayscale"
    elif color_mode and color_mode != "auto":
        warnings.append(f"Unmapped color_mode setting ignored: {color_mode!r}")

    # 3. Media identity from the resolved PaperStock (pcmid + catalog attrs)
    if media_spec is not None:
        pcmid = str(getattr(media_spec, "pcmid", "") or "").strip()
        has_stock_identity = bool(
            getattr(media_spec, "paper_stock_id", None)
            or str(getattr(media_spec, "paper_stock_key", "") or "").strip()
            or str(getattr(media_spec, "paper_stock_name", "") or "").strip()
            or str(getattr(media_spec, "catalog_name", "") or "").strip()
        )
        if has_stock_identity and not pcmid:
            raise FieryValidationError(
                "Paper stock "
                f"{getattr(media_spec, 'paper_stock_key', '') or getattr(media_spec, 'paper_stock_name', '')!r} "
                "has no Fiery paper catalog pcmid. Link a catalog entry in the "
                "PaperStock admin before sending."
            )
        if pcmid:
            attributes["pcmid"] = pcmid
        for source_attr, target_key in (
            ("media_type", "EFMediaType"),
            ("media_weight", "EFMediaWeight"),
            ("media_color", "EFMediaColor"),
            ("print_size", "EFPrintSize"),
        ):
            value = str(getattr(media_spec, source_attr, "") or "").strip()
            if value and not _is_default_pseudo_value(value):
                attributes[target_key] = value

    finishing = str(getattr(print_spec, "finishing", "") or "").strip()
    if finishing:
        attributes.setdefault("Notes1", finishing[:500])

    if not bool(getattr(print_spec, "hold", False)):
        warnings.append(
            "Print preset hold is false; the Fiery API transport is Hold-only "
            "and will still submit to the Hold queue."
        )

    # 4. Per-job duplex override (applied after profile settings)
    if duplex_override:
        ef_duplex = _DUPLEX_OVERRIDE_TO_EF.get(duplex_override)
        if ef_duplex is not None:
            attributes["EFDuplex"] = ef_duplex
        else:
            warnings.append(f"Unmapped duplex_override ignored: {duplex_override!r}")

    # 5. Free-text extra_lpr_options
    for key, val, raw_entry in _parse_extra_lpr_options(extra_lpr_options):
        if val is None:
            warnings.append(f"Unmapped extra_lpr_options entry ignored: {raw_entry!r}")
            continue
        if _is_default_pseudo_value(val):
            continue
        _map_single_option(key, val, raw_entry, attributes, warnings)

    # 6. Derive PageSize from geometry/PDF mediabox if not explicitly set
    if "PageSize" not in attributes and (sheet_size_pt is not None or pdf_path):
        page_size = _page_size_ppd_name(
            str(pdf_path) if pdf_path else "",
            sheet_size_pt=sheet_size_pt,
        )
        if page_size:
            attributes["PageSize"] = page_size

    return attributes, warnings


def _extract_response_error(resp: requests.Response, secrets: Iterable[str]) -> str:
    """Build a concise, secret-free error summary from a failed HTTP response."""
    detail = ""
    try:
        payload = resp.json()
        if isinstance(payload, dict):
            data = payload.get("data")
            if isinstance(data, dict):
                detail = str(
                    data.get("error") or data.get("message") or data.get("status") or ""
                )
            if not detail:
                detail = str(payload.get("error") or payload.get("message") or "")
    except ValueError:
        detail = ""

    detail = _sanitize_text(detail.strip(), secrets)
    if detail:
        return f"HTTP {resp.status_code}: {detail}"
    return f"HTTP {resp.status_code}"


def _extract_list_or_data(payload: Any) -> Any:
    """Unwrap Fiery ``{"data": {"items": [...]}}`` envelopes when present."""
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, dict) and "items" in data:
            return data["items"]
        if data is not None:
            return data
    return payload


class FieryClient:
    """Context-managed client for the Fiery REST API v5.

    Usage::

        with FieryClient.from_settings() as client:
            result = client.submit_pdf_to_hold(pdf_path, title="flyer", preset=preset)
            job = client.get_job(result.job_id)
            client.update_job_attributes(result.job_id, {"InputSlot": "Tray5"})

    For unauthenticated health checks, :meth:`status` can be called without
    entering the context manager or logging in.
    """

    def __init__(
        self,
        host: str,
        username: str = "",
        password: str = "",
        api_key: str = "",
        *,
        verify_ssl: bool = False,
        timeout: float = DEFAULT_TIMEOUT,
        upload_timeout: float = DEFAULT_UPLOAD_TIMEOUT,
        allow_v4_login_fallback: bool = True,
        session: requests.Session | None = None,
    ) -> None:
        cleaned_host = (host or "").strip().rstrip("/")
        if not cleaned_host:
            raise FieryValidationError("Fiery host must be configured.")
        if cleaned_host.startswith(("http://", "https://")):
            self.base_origin = cleaned_host
        else:
            self.base_origin = f"https://{cleaned_host}"

        self.username = username
        self._password = password
        self._api_key = api_key
        self.verify_ssl = verify_ssl
        self.timeout = timeout
        self.upload_timeout = upload_timeout
        self.allow_v4_login_fallback = allow_v4_login_fallback

        self._lock = threading.RLock()
        self._pooled = False
        self._owns_session = session is None
        self._session = session if session is not None else requests.Session()
        self._authenticated = False
        self._login_api_version: str | None = None

    @classmethod
    def from_settings(cls, **overrides: Any) -> FieryClient:
        """Build a :class:`FieryClient` from Django settings."""
        from django.conf import settings

        host = overrides.pop(
            "host",
            getattr(settings, "FIERY_IP", "")
            or getattr(settings, "FIERY_HOST", "")
            or "10.10.96.103",
        )
        username = overrides.pop(
            "username", getattr(settings, "FIERY_API_USER", "admin")
        )
        password = overrides.pop("password", getattr(settings, "FIERY_API_PASS", ""))
        api_key = overrides.pop("api_key", getattr(settings, "FIERY_API_KEY", ""))
        verify_ssl = overrides.pop(
            "verify_ssl", getattr(settings, "FIERY_VERIFY_SSL", False)
        )
        return cls(
            host=host,
            username=username,
            password=password,
            api_key=api_key,
            verify_ssl=verify_ssl,
            **overrides,
        )

    def __repr__(self) -> str:
        return (
            f"FieryClient(origin={self.base_origin!r}, "
            f"authenticated={self._authenticated!r})"
        )

    @property
    def _secrets(self) -> tuple[str, ...]:
        cookie_vals: list[str] = []
        try:
            cookie_vals = [str(v) for v in self._session.cookies.values() if v]
        except Exception:
            cookie_vals = []
        return tuple(s for s in (self._password, self._api_key, *cookie_vals) if s)

    def __enter__(self) -> FieryClient:
        try:
            self.login()
        except Exception:
            self.close()
            raise
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def _url(self, path: str) -> str:
        if not path.startswith("/"):
            path = f"/{path}"
        return f"{self.base_origin}{path}"

    def _request(self, method, path, **kwargs):
        with self._lock:
            if path.endswith("/login"):
                return self._send(method, path, **kwargs)
            if self._pooled and not self._authenticated:
                self.login()
            try:
                return self._send(method, path, **kwargs)
            except FieryApiError as exc:
                if exc.status_code != 401:
                    raise
            self._authenticated = False
            self.login()
            if "files" in kwargs:
                fh = kwargs["files"]["file"][1]
                fh.seek(0)
            return self._send(method, path, **kwargs)

    def _send(
        self,
        method: str,
        path: str,
        *,
        timeout: float | None = None,
        allow_empty_json: bool = False,
        **kwargs: Any,
    ) -> Any:
        url = self._url(path)
        req_timeout = timeout if timeout is not None else self.timeout
        try:
            resp = self._session.request(
                method,
                url,
                verify=self.verify_ssl,
                timeout=req_timeout,
                **kwargs,
            )
        except requests.RequestException as exc:
            safe_msg = _sanitize_text(str(exc), self._secrets)
            raise FieryApiError(
                f"Fiery API {method} {path} request failed: {safe_msg}"
            ) from None

        if not (200 <= resp.status_code < 300):
            err_summary = _extract_response_error(resp, self._secrets)
            raise FieryApiError(
                f"Fiery API {method} {path} failed ({err_summary})",
                status_code=resp.status_code,
            )

        if resp.status_code == 204 or (allow_empty_json and not resp.content):
            return None

        try:
            return resp.json()
        except ValueError as exc:
            raise FieryApiError(
                f"Fiery API {method} {path} returned invalid JSON.",
                status_code=resp.status_code,
            ) from exc

    def login(self) -> str:
        """Authenticate with Fiery REST API v5 (optional v4 fallback).

        Returns the API version string used (``"v5"`` or ``"v4"``).
        """
        payload = {
            "username": self.username,
            "password": self._password,
            "accessrights": self._api_key,
        }
        attempts = [("v5", "/live/api/v5/login")]
        if self.allow_v4_login_fallback:
            attempts.append(("v4", "/live/api/v4/login"))

        last_error: FieryApiError | None = None
        for version, path in attempts:
            try:
                self._request("POST", path, json=payload, allow_empty_json=True)
                self._authenticated = True
                self._login_api_version = version
                logger.info(
                    "Authenticated with Fiery REST API %s at %s",
                    version,
                    self.base_origin,
                )
                return version
            except FieryApiError as exc:
                last_error = exc
                logger.warning(
                    "Fiery REST API %s login failed at %s (status=%s)",
                    version,
                    self.base_origin,
                    exc.status_code,
                )

        assert last_error is not None
        raise FieryApiError(
            f"Fiery login failed at {self.base_origin}: {last_error}",
            status_code=last_error.status_code,
        )

    def logout(self) -> None:
        """Log out via ``POST /live/logout`` (best-effort)."""
        if not self._authenticated:
            return
        self._authenticated = False
        try:
            self._session.post(
                self._url("/live/logout"),
                verify=self.verify_ssl,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            safe_msg = _sanitize_text(str(exc), self._secrets)
            logger.debug("Fiery logout request failed: %s", safe_msg)

    def close(self) -> None:
        """Log out if authenticated, clear cookies, and close the HTTP session."""
        try:
            self.logout()
        finally:
            try:
                self._session.cookies.clear()
            except Exception:
                pass
            if self._owns_session:
                self._session.close()

    def status(self) -> dict[str, Any]:
        """Unauthenticated health check via ``GET /live/api/v5/status``."""
        with self._lock:
            return self._status()

    def _status(self):
        url = self._url("/live/api/v5/status")
        try:
            resp = self._session.request(
                "GET",
                url,
                verify=self.verify_ssl,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            safe_msg = _sanitize_text(str(exc), self._secrets)
            raise FieryApiError(f"Fiery status check failed: {safe_msg}") from None

        if not (200 <= resp.status_code < 300):
            err_summary = _extract_response_error(resp, self._secrets)
            raise FieryApiError(
                f"Fiery status check failed ({err_summary})",
                status_code=resp.status_code,
            )
        try:
            data = resp.json()
        except ValueError as exc:
            raise FieryApiError(
                "Fiery status check returned invalid JSON.",
                status_code=resp.status_code,
            ) from exc
        return data if isinstance(data, dict) else {"data": data}

    def submit_pdf_to_hold(
        self,
        pdf_path: str | Path,
        *,
        title: str,
        preset: Any = None,
        attributes: dict[str, Any] | None = None,
        pcmid: str | None = None,
        preset_id: str | None = None,
        sheet_size_pt: tuple[float, float] | None = None,
        copies: int | None = None,
        duplex_override: str | None = None,
        extra_attributes: dict[str, Any] | None = None,
    ) -> FierySubmitResult:
        """Stream *pdf_path* to ``POST /live/api/v5/jobs`` and force the Hold queue.

        Unconditionally sets ``attributes[action]=hold``, ``attributes[queue]=hold``,
        and ``attributes[job action]=hold``. Rejects any attempt in
        *extra_attributes* to pass ``print`` / ``direct`` or bypass Hold.

        ``attributes`` may be supplied directly (e.g. from a mapped JobSpec);
        otherwise *preset* is mapped as before.  ``pcmid`` (Paper Catalog id)
        and ``preset_id`` (Fiery server preset id) are sent as the top-level
        multipart fields documented by the Fiery API.
        """
        path = Path(pdf_path)
        if not path.is_file():
            raise FileNotFoundError(f"PDF file not found: {path}")

        mapped_attrs: dict[str, str] = {}
        warnings: list[str] = []
        pcmid_value = str(pcmid).strip() if pcmid is not None else ""
        preset_value = str(preset_id).strip() if preset_id is not None else ""

        if attributes is not None:
            if not isinstance(attributes, dict):
                raise FieryValidationError("attributes must be a dict.")
            for raw_key, raw_val in attributes.items():
                key = _unwrap_attr_key(str(raw_key))
                if not key:
                    raise FieryValidationError(
                        "attributes keys must be non-empty strings."
                    )
                if raw_val is None:
                    continue
                if _is_hold_override(key, raw_val):
                    raise FieryValidationError(
                        f"submit_pdf_to_hold is Hold-only; disallowed attribute {key}={raw_val!r}."
                    )
                norm = _normalize_attr_key(key)
                if norm in _HOLD_QUEUE_KEYS:
                    continue
                if norm == "pcmid":
                    pcmid_value = pcmid_value or str(raw_val).strip()
                    continue
                if norm == "preset":
                    preset_value = preset_value or str(raw_val).strip()
                    continue
                mapped_attrs[key] = str(raw_val)
        elif preset is not None:
            mapped, map_warnings = map_preset_to_fiery_attributes(
                preset,
                pdf_path=str(path),
                sheet_size_pt=sheet_size_pt,
                copies=copies,
                duplex_override=duplex_override,
            )
            mapped_attrs.update(mapped)
            warnings.extend(map_warnings)
        else:
            effective_copies = 1 if copies is None else copies
            try:
                effective_copies_int = int(effective_copies)
            except (TypeError, ValueError) as exc:
                raise FieryValidationError(
                    f"Invalid copies value: {effective_copies!r}"
                ) from exc
            if effective_copies_int < 1:
                raise FieryValidationError("copies must be at least 1.")
            mapped_attrs["num copies"] = str(effective_copies_int)
            if duplex_override:
                ef_duplex = _DUPLEX_OVERRIDE_TO_EF.get(duplex_override)
                if ef_duplex is not None:
                    mapped_attrs["EFDuplex"] = ef_duplex
                else:
                    warnings.append(
                        f"Unmapped duplex_override ignored: {duplex_override!r}"
                    )
            if sheet_size_pt is not None:
                from apps.routing.services import _page_size_ppd_name

                page_size = _page_size_ppd_name(str(path), sheet_size_pt=sheet_size_pt)
                if page_size:
                    mapped_attrs["PageSize"] = page_size

        # Lift pcmid/preset pseudo-attributes to the documented top-level fields.
        if "pcmid" in mapped_attrs:
            pcmid_value = pcmid_value or str(mapped_attrs.pop("pcmid")).strip()
        if "preset" in mapped_attrs:
            preset_value = preset_value or str(mapped_attrs.pop("preset")).strip()

        if extra_attributes is not None:
            if not isinstance(extra_attributes, dict):
                raise FieryValidationError("extra_attributes must be a dict.")
            for raw_key, raw_val in extra_attributes.items():
                key = _unwrap_attr_key(str(raw_key))
                if not key:
                    raise FieryValidationError(
                        "extra_attributes keys must be non-empty strings."
                    )
                if _is_hold_override(key, raw_val):
                    raise FieryValidationError(
                        f"submit_pdf_to_hold is Hold-only; disallowed attribute {key}={raw_val!r}."
                    )
                norm = _normalize_attr_key(key)
                if norm in _HOLD_QUEUE_KEYS:
                    continue
                if norm == "pcmid":
                    pcmid_value = str(raw_val).strip()
                    continue
                if norm == "preset":
                    preset_value = str(raw_val).strip()
                    continue
                mapped_attrs[key] = str(raw_val)

        form_data: dict[str, str] = {
            f"attributes[{k}]": str(v) for k, v in mapped_attrs.items()
        }
        if pcmid_value:
            form_data["pcmid"] = pcmid_value
        if preset_value:
            form_data["preset"] = preset_value
        # Unconditionally enforce Hold in the wire payload.
        form_data["attributes[action]"] = "hold"
        form_data["attributes[queue]"] = "hold"
        form_data["attributes[job action]"] = "hold"

        from apps.jobs.services import sanitize_fiery_title

        clean_title = sanitize_fiery_title(title or "", fallback="")
        if clean_title:
            upload_name = f"{clean_title}.pdf"
        else:
            upload_name = f"{sanitize_fiery_title(path.name, fallback='Ember Job')}.pdf"

        t0 = time.perf_counter()
        with path.open("rb") as fh:
            payload = self._request(
                "POST",
                "/live/api/v5/jobs",
                files={"file": (upload_name, fh, "application/pdf")},
                data=form_data,
                timeout=self.upload_timeout,
            )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        item = (
            payload.get("data", {}).get("item", {})
            if isinstance(payload, dict) and isinstance(payload.get("data"), dict)
            else {}
        )
        job_id = str(item.get("id") or "").strip() if isinstance(item, dict) else ""
        if not job_id:
            raise FieryApiError(
                "Fiery API job submission succeeded but did not return data.item.id."
            )

        status = str(item.get("status") or item.get("state") or "")
        queue = str(item.get("queue") or "hold")
        return FierySubmitResult(
            job_id=job_id,
            status=status,
            queue=queue,
            elapsed_ms=elapsed_ms,
            warnings=warnings,
        )

    def get_job(self, job_id: str) -> dict[str, Any]:
        """Fetch a single job's metadata and attributes via ``GET /live/api/v5/jobs/{id}``."""
        clean_id = validate_job_id(job_id)
        payload = self._request("GET", f"/live/api/v5/jobs/{clean_id}")
        if (
            isinstance(payload, dict)
            and isinstance(payload.get("data"), dict)
            and isinstance(payload["data"].get("item"), dict)
        ):
            return payload["data"]["item"]
        return payload if isinstance(payload, dict) else {"data": payload}

    def update_job_attributes(
        self,
        job_id: str,
        attributes: dict[str, Any],
        *,
        pcmid: str | None = None,
        preset_id: str | None = None,
    ) -> dict[str, Any]:
        """Update job attributes via ``PUT /live/api/v5/jobs/{id}``.

        ``attributes`` are sent as JSON ``{"attributes": ...}`` (verified live).
        ``pcmid`` and ``preset_id`` are sent as the query parameters documented
        by the Fiery API; callers may also pass them inside *attributes*.

        Queue/action changes (e.g. ``queue=print``, ``job action=proof``) are
        permitted — use :meth:`set_job_queue` for a typed convenience wrapper.
        """
        clean_id = validate_job_id(job_id)
        if not isinstance(attributes, dict) or not attributes:
            if not pcmid and not preset_id:
                raise FieryValidationError("attributes must be a non-empty dictionary.")
            attributes = {}
        cleaned: dict[str, Any] = {}
        pcmid_value = str(pcmid).strip() if pcmid is not None else ""
        preset_value = str(preset_id).strip() if preset_id is not None else ""
        for k, v in attributes.items():
            key = _unwrap_attr_key(str(k))
            if not key:
                raise FieryValidationError("attribute keys must be non-empty strings.")
            if v is None:
                raise FieryValidationError(f"attribute {key!r} value must not be None.")
            norm = _normalize_attr_key(key)
            if norm == "pcmid":
                pcmid_value = pcmid_value or str(v).strip()
                continue
            if norm == "preset":
                preset_value = preset_value or str(v).strip()
                continue
            cleaned[key] = v
        if not cleaned and not pcmid_value and not preset_value:
            raise FieryValidationError("attributes must be a non-empty dictionary.")

        # Verified live on Fiery-C4070: PUT /jobs/{id}?pcmid=... with an empty
        # {"attributes": {}} silently returns {"attributes": False, "pcmid": False}.
        # Always include a harmless InputSlot=AutoSelect attribute when only pcmid
        # is being updated so Fiery applies the paper catalog entry reliably.
        if pcmid_value and not cleaned:
            cleaned["InputSlot"] = "AutoSelect"

        kwargs: dict[str, Any] = {"json": {"attributes": cleaned}}
        params: dict[str, str] = {}
        if pcmid_value:
            params["pcmid"] = pcmid_value
        if preset_value:
            params["preset"] = preset_value
        if params:
            kwargs["params"] = params
        payload = self._request(
            "PUT",
            f"/live/api/v5/jobs/{clean_id}",
            **kwargs,
        )
        if isinstance(payload, dict):
            data = payload.get("data")
            item = data.get("item") if isinstance(data, dict) else None
            if isinstance(item, dict):
                if pcmid_value and item.get("pcmid") is False:
                    raise FieryApiError(
                        f"Fiery rejected paper catalog (pcmid={pcmid_value}) update for job {clean_id}."
                    )
                if cleaned and item.get("attributes") is False:
                    raise FieryApiError(
                        f"Fiery rejected attribute update for job {clean_id}."
                    )
            return payload
        return {"data": payload}

    def set_job_queue(
        self, job_id: str, queue: str, action: str | None = None
    ) -> dict[str, Any]:
        """Trigger a job action via ``PUT /live/api/v5/jobs/{id}/{action}``.

        Uses the Fiery's dedicated action endpoints rather than attribute
        updates. Verified against Fiery-C4070 (AgaliVersion 5.2.72.00):
        - ``print`` / ``reprint`` / ``restart`` -> ``/print`` (Fiery v5 has no
          ``/restart`` endpoint; ``/print`` both prints and reprints jobs)
        - ``hold`` -> ``/hold``
        - ``rip`` / ``process`` -> ``/rip`` (process and hold)
        - ``print_and_hold`` -> ``/print_and_hold``
        - ``cancel`` -> ``/cancel``

        Fiery returns HTTP 200 with ``data.item.method: true|false``; an
        explicit ``false`` raises :class:`FieryApiError` instead of silently
        succeeding.
        """
        clean_id = validate_job_id(job_id)
        q = str(queue).strip().lower()
        if not q:
            raise FieryValidationError("queue must be a non-empty string.")

        action_map = {
            "print": "print",
            "reprint": "print",
            "restart": "print",
            "direct": "print",
            "hold": "hold",
            "rip": "rip",
            "process": "rip",
            "process_hold": "rip",
            "print_and_hold": "print_and_hold",
            "proof": "print_and_hold",
            "cancel": "cancel",
            "duplicate": "duplicate",
        }
        endpoint_action = action_map.get(q, q)

        payload = self._request(
            "PUT",
            f"/live/api/v5/jobs/{clean_id}/{endpoint_action}",
            allow_empty_json=True,
        )
        if isinstance(payload, dict):
            data = payload.get("data")
            if isinstance(data, dict):
                item = data.get("item")
                if isinstance(item, dict) and item.get("method") is False:
                    raise FieryApiError(
                        f"Fiery rejected '{endpoint_action}' for job {clean_id}."
                    )
                if data.get("error"):
                    raise FieryApiError(
                        f"Fiery '{endpoint_action}' failed for job {clean_id}: "
                        f"{_sanitize_text(str(data['error']), self._secrets)}"
                    )
            return payload
        return {"data": payload}

    def delete_job(self, job_id: str) -> bool:
        """Delete a single job by exact ID via ``DELETE /live/api/v5/jobs/{id}``."""
        clean_id = validate_job_id(job_id)
        self._request(
            "DELETE",
            f"/live/api/v5/jobs/{clean_id}",
            allow_empty_json=True,
        )
        return True

    def list_jobs(self, params=None):
        rows = _extract_list_or_data(
            self._request("GET", "/live/api/v5/jobs", params=params)
        )
        if isinstance(rows, dict):
            rows = rows.get("jobs")
        if not isinstance(rows, list):
            raise FieryApiError("Unexpected jobs response")
        return rows

    def list_queues(self) -> Any:
        """List Fiery queues via ``GET /live/api/v5/queues``."""
        return _extract_list_or_data(self._request("GET", "/live/api/v5/queues"))

    def list_paper_catalog(self) -> Any:
        """List Paper Catalog entries via ``GET /live/api/v5/papercatalog``."""
        return _extract_list_or_data(self._request("GET", "/live/api/v5/papercatalog"))

    def list_presets(self) -> Any:
        """List Fiery server presets via ``GET /live/api/v5/presets``."""
        return _extract_list_or_data(self._request("GET", "/live/api/v5/presets"))

    def list_consumables(self, *, timeout: float | None = None) -> Any:
        """List printer consumables via ``GET /live/api/v5/consumables``."""
        kwargs = {"timeout": timeout} if timeout is not None else {}
        return _extract_list_or_data(
            self._request("GET", "/live/api/v5/consumables", **kwargs)
        )

    def list_properties(self) -> Any:
        """List Fiery job properties and constraints via ``GET /live/api/v4/properties``.

        Always uses ``v4`` instead of ``v5`` because ``/live/api/v5/properties``
        timed out on Fiery-C4070 (AgaliVersion 5.2.72.00), while ``v4/properties``
        returns HTTP 200 with all 375 properties and allowed values/constraints.
        """
        return _extract_list_or_data(self._request("GET", "/live/api/v4/properties"))


_pool_lock = threading.Lock()
_pool_pid = None
_pool_client = None


def get_pooled_fiery_client() -> FieryClient:
    global _pool_client, _pool_pid
    with _pool_lock:
        if _pool_client is None or _pool_pid != os.getpid():
            client = FieryClient.from_settings()
            client._pooled = True
            client._session.mount(
                "https://",
                requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=4),
            )
            atexit.register(client._session.close)
            _pool_client, _pool_pid = client, os.getpid()
        return _pool_client
