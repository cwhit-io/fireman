"""HTTP client for the live Fireman PrintOps API.

Calls the existing Django Ninja API only. Does not talk to CUPS/Fiery
directly and does not start a second print pipeline.
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

import httpx

DEFAULT_BASE_URL = "http://127.0.0.1:8085"
DEFAULT_TIMEOUT = 30.0

# Status values from apps.jobs.models.PrintJob.Status
TERMINAL_STATUSES = frozenset({"imposed", "sent", "routing", "error"})
WAIT_STATUSES = frozenset({"pending", "processing"})

# Per-job duplex override values accepted by the Fireman API:
DUPLEX_MODES = ("simplex", "duplex_long", "duplex_short")
#   apps.jobs.models.PrintJob.FitMode
#   cover  = stretch artwork to fill trim + bleed (Fireman default)
#   center = fit inside the cut size at its own size, centred
FIT_MODES = ("cover", "center")
#   apps.jobs.models.PrintJob.JobType (product_type choices)
PRODUCT_TYPES = (
    "business_card",
    "postcard",
    "rack_card",
    "flyer",
    "brochure",
    "envelope",
    "sticker",
    "other",
)

# Fireman API paths (as they appear in /api/openapi.json) that take the
# per-job duplex / fit_mode options.
UPLOAD_PATH = "/api/jobs/upload"
IMPOSE_PATH = "/api/impose/{job_id}/impose"
SEND_PATH = "/api/routing/{job_id}/send"
OPENAPI_PATH = "/api/openapi.json"
_OPENAPI_TTL = 60.0


class UnsupportedByApi(RuntimeError):
    """The live Fireman API does not (yet) accept a requested parameter."""

    def __init__(self, method: str, path: str, missing: list[str]):
        self.method = method
        self.path = path
        self.missing = missing
        super().__init__(
            f"The live Fireman PrintOps API does not accept {', '.join(missing)} "
            f"on {method.upper()} {path} yet, so the request was NOT sent "
            "(nothing was uploaded, imposed, or printed). The Fireman API needs "
            "the job-options patch (fireman-mcp docs/fireman-api-job-options.patch) "
            "deployed first. Retry without that option to use the product "
            "option defaults."
        )


class FiremanError(RuntimeError):
    """Raised when Fireman returns a non-success HTTP status."""

    def __init__(self, status_code: int, body: Any, method: str, url: str):
        self.status_code = status_code
        self.body = body
        self.method = method
        self.url = url
        super().__init__(f"{method} {url} -> HTTP {status_code}: {body!r}")


def _env_base_url() -> str:
    return os.environ.get("FIREMAN_BASE_URL", DEFAULT_BASE_URL).rstrip("/") + "/"


def _env_timeout() -> float:
    raw = os.environ.get("FIREMAN_TIMEOUT", "")
    if not raw:
        return DEFAULT_TIMEOUT
    return float(raw)


def _load_local_env() -> None:
    """Fill unset env vars from fireman-mcp/.env (does not override process env)."""
    env_path = Path(__file__).resolve().parents[1] / ".env"
    if not env_path.is_file():
        return
    for raw in env_path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip("'").strip('"')
        if key:
            os.environ.setdefault(key, value)


_load_local_env()


def _auth_headers() -> dict[str, str]:
    """Bearer token from FIREMAN_API_TOKEN (required by live PrintOps)."""
    headers: dict[str, str] = {"Accept": "application/json"}
    token = os.environ.get("FIREMAN_API_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    extra = os.environ.get("FIREMAN_API_HEADER", "").strip()
    if extra and ":" in extra:
        name, value = extra.split(":", 1)
        headers[name.strip()] = value.strip()
    return headers


class FiremanClient:
    def __init__(
        self,
        base_url: str | None = None,
        timeout: float | None = None,
    ) -> None:
        self.base_url = (base_url or _env_base_url()).rstrip("/") + "/"
        self.timeout = timeout if timeout is not None else _env_timeout()

    def _url(self, path: str) -> str:
        return urljoin(self.base_url, path.lstrip("/"))

    def _client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self.timeout,
            headers=_auth_headers(),
            follow_redirects=True,
        )

    def _parse(self, response: httpx.Response) -> Any:
        try:
            return response.json()
        except Exception:
            return {"raw": response.text}

    def _check(self, response: httpx.Response, method: str, url: str) -> Any:
        body = self._parse(response)
        if response.status_code >= 400:
            raise FiremanError(response.status_code, body, method, url)
        return body

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = self._url(path)
        with self._client() as client:
            response = client.get(url, params=params)
        return self._check(response, "GET", url)

    def delete(self, path: str) -> Any:
        url = self._url(path)
        with self._client() as client:
            response = client.delete(url)
        return self._check(response, "DELETE", url)

    def post(
        self,
        path: str,
        *,
        json: Any | None = None,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        url = self._url(path)
        with self._client() as client:
            response = client.post(
                url, json=json, data=data, files=files, params=params
            )
        return self._check(response, "POST", url)

    # --- PrintOps endpoints -------------------------------------------------

    def hello(self) -> Any:
        return self.get("/api/hello")

    def list_jobs(self) -> Any:
        return self.get("/api/jobs/")

    def get_job(self, job_id: str) -> Any:
        return self.get(f"/api/jobs/{job_id}")

    def upload_pdf(
        self,
        *,
        filename: str,
        content: bytes,
        name: str = "",
        product_type: str = "",
        product_id: int | None = None,
        cutter_profile_id: int | None = None,
        paper_stock_id: int | None = None,
        duplex: str | None = None,
        fit_mode: str | None = None,
    ) -> Any:
        """POST /api/jobs/upload.

        Fireman's Ninja signature takes ``file`` as multipart and every scalar
        (name, product_type, product_id, ...) as a *query* parameter.
        Scalars sent as multipart form fields are silently ignored, which is
        why name/product_type used to be dropped (job named after the file).

        ``product_id`` + ``cutter_profile_id`` + ``paper_stock_id`` select one
        derived product option (validated by Fireman against the product).
        """
        if not content.startswith(b"%PDF"):
            raise ValueError(
                f"{filename!r} does not look like a PDF (missing %PDF header)"
            )
        params: dict[str, Any] = {}
        if name:
            params["name"] = name
        if product_type:
            params["product_type"] = product_type
        if product_id is not None:
            params["product_id"] = product_id
        if cutter_profile_id is not None:
            params["cutter_profile_id"] = cutter_profile_id
        if paper_stock_id is not None:
            params["paper_stock_id"] = paper_stock_id
        if duplex:
            params["duplex"] = duplex
        if fit_mode:
            params["fit_mode"] = fit_mode
        files = {"file": (filename, content, "application/pdf")}
        return self.post(UPLOAD_PATH, files=files, params=params or None)

    # --- Products + derived options (Option A) --------------------------------

    def list_products(self) -> Any:
        return self.get("/api/impose/products")

    def get_product(self, product_id: int) -> Any:
        return self.get(f"/api/impose/products/{product_id}")

    # --- API capability discovery --------------------------------------------

    _openapi_cache: tuple[float, dict[str, Any]] | None = None

    def openapi(self, *, refresh: bool = False) -> dict[str, Any]:
        cached = FiremanClient._openapi_cache
        if not refresh and cached and time.monotonic() - cached[0] < _OPENAPI_TTL:
            return cached[1]
        doc = self.get(OPENAPI_PATH)
        if not isinstance(doc, dict):
            doc = {}
        FiremanClient._openapi_cache = (time.monotonic(), doc)
        return doc

    def accepted_params(self, method: str, path: str) -> set[str]:
        """Query/path parameter names the live API declares for one operation."""
        op = (self.openapi().get("paths", {}).get(path, {}) or {}).get(
            method.lower(), {}
        ) or {}
        return {p.get("name") for p in op.get("parameters", []) if p.get("name")}

    def require_params(self, method: str, path: str, names: list[str]) -> None:
        """Raise UnsupportedByApi unless the live API declares every name.

        Fireman (Django Ninja) silently ignores unknown query parameters, so
        without this check a duplex/fit override could be dropped quietly.
        """
        if not names:
            return
        accepted = self.accepted_params(method, path)
        missing = [n for n in names if n not in accepted]
        if missing:
            # One forced refresh in case Fireman was just redeployed.
            self.openapi(refresh=True)
            accepted = self.accepted_params(method, path)
            missing = [n for n in names if n not in accepted]
        if missing:
            raise UnsupportedByApi(method, path, missing)

    def job_option_support(self) -> dict[str, dict[str, bool]]:
        """Which per-job options the live Fireman API accepts, per endpoint."""
        out: dict[str, dict[str, bool]] = {}
        for label, path in (
            ("upload", UPLOAD_PATH),
            ("impose", IMPOSE_PATH),
            ("send", SEND_PATH),
        ):
            accepted = self.accepted_params("post", path)
            out[label] = {
                "duplex": "duplex" in accepted,
                "fit_mode": "fit_mode" in accepted,
            }
        return out

    def list_stock_presets(self) -> Any:
        """GET /api/routing/printer-profiles (deprecated path returning presets)."""
        return self.get("/api/routing/printer-profiles")

    def list_printer_profiles(self) -> Any:
        """Deprecated alias for :meth:`list_stock_presets` (PrinterProfile retired)."""
        return self.list_stock_presets()

    def list_presets(self) -> Any:
        """Deprecated alias for :meth:`list_stock_presets`."""
        return self.list_stock_presets()

    def send_job(
        self,
        job_id: str,
        duplex: str | None = None,
    ) -> Any:
        params: dict[str, Any] = {}
        if duplex:
            params["duplex"] = duplex
        return self.post(f"/api/routing/{job_id}/send", params=params or None)

    def get_job_file(self, job_id: str) -> Any:
        return self.get(f"/api/jobs/{job_id}/file")

    def estimate_options(self) -> Any:
        return self.get("/api/estimates/options")

    def create_estimate(self, body: dict[str, Any]) -> Any:
        return self.post("/api/estimates/", json=body)

    def create_link(self, destination: str, vanity: str = "", note: str = "") -> Any:
        return self.post(
            "/api/links/",
            json={"destination": destination, "vanity": vanity, "note": note},
        )

    def impose_job(
        self,
        job_id: str,
        product_id: int | None = None,
        cutter_profile_id: int | None = None,
        paper_stock_id: int | None = None,
        duplex: str | None = None,
        fit_mode: str | None = None,
    ) -> Any:
        """POST /api/impose/{job_id}/impose (imposition only; never prints).

        ``product_id`` + ``cutter_profile_id`` + ``paper_stock_id`` optionally
        (re)assign the job's derived product option before imposing.
        """
        params: dict[str, Any] = {}
        if product_id is not None:
            params["product_id"] = product_id
        if cutter_profile_id is not None:
            params["cutter_profile_id"] = cutter_profile_id
        if paper_stock_id is not None:
            params["paper_stock_id"] = paper_stock_id
        if duplex:
            params["duplex"] = duplex
        if fit_mode:
            params["fit_mode"] = fit_mode
        return self.post(f"/api/impose/{job_id}/impose", params=params or None)


# --- Remote PDF fetch (file_url) -------------------------------------------

DEFAULT_URL_MAX_BYTES = 50 * 1024 * 1024  # 50 MB
DEFAULT_URL_TIMEOUT = 60.0
MAX_URL_REDIRECTS = 5
# Content types that may carry a PDF. Anything else is still accepted when
# the body starts with %PDF (upload_pdf enforces that check anyway).
_PDF_CONTENT_TYPES = frozenset(
    {
        "application/pdf",
        "application/x-pdf",
        "application/acrobat",
        "application/octet-stream",
        "binary/octet-stream",
        "application/force-download",
        "application/download",
    }
)


def _env_url_max_bytes() -> int:
    raw = os.environ.get("FIREMAN_MCP_URL_MAX_BYTES", "").strip()
    return int(raw) if raw else DEFAULT_URL_MAX_BYTES


def _env_url_timeout() -> float:
    raw = os.environ.get("FIREMAN_MCP_URL_TIMEOUT", "").strip()
    return float(raw) if raw else DEFAULT_URL_TIMEOUT


def _redact_url(url: str) -> str:
    """Drop query/fragment/userinfo so signed-URL tokens never hit logs or replies."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.port:
            host = f"{host}:{parts.port}"
        return urlunsplit((parts.scheme, host, parts.path, "", ""))
    except Exception:
        return "<unparseable url>"


def _ip_is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )


def _validate_fetch_url(url: str) -> str:
    """Allow only https URLs whose host resolves to public addresses.

    Blocks file://, http://, credentials in the URL, and hosts that resolve to
    loopback / RFC1918 / link-local (cloud metadata) / other non-global ranges.
    Note: DNS is resolved here and again by httpx; this is a best-effort SSRF
    guard, not a defence against an attacker-controlled rebinding resolver.
    """
    if not isinstance(url, str) or not url.strip():
        raise ValueError("file_url is empty")
    url = url.strip()
    parts = urlsplit(url)
    if parts.scheme.lower() != "https":
        raise ValueError(
            f"file_url must use https:// (got {parts.scheme or 'no'} scheme)"
        )
    if parts.username or parts.password:
        raise ValueError("file_url must not contain user:password@ credentials")
    host = parts.hostname
    if not host:
        raise ValueError("file_url has no hostname")
    if host.lower() in {"localhost", "localhost.localdomain"} or host.lower().endswith(
        ".localhost"
    ):
        raise ValueError("file_url host is not allowed (localhost)")
    try:
        port = parts.port or 443
    except ValueError as exc:
        raise ValueError(f"file_url has an invalid port: {exc}") from None

    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        addrs = [literal]
    else:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise ValueError(f"file_url host {host!r} did not resolve: {exc}") from None
        addrs = []
        for info in infos:
            try:
                addrs.append(ipaddress.ip_address(info[4][0].split("%", 1)[0]))
            except ValueError:
                continue
        if not addrs:
            raise ValueError(f"file_url host {host!r} did not resolve")
    for ip in addrs:
        if not _ip_is_public(ip):
            raise ValueError(
                f"file_url host {host!r} resolves to a non-public address; refusing"
            )
    return url


_SAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]+")


def _filename_from_response(response: httpx.Response, url: str) -> str:
    name = ""
    cd = response.headers.get("content-disposition", "")
    if cd:
        m = re.search(r"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)", cd)
        if m:
            name = unquote(m.group(1).strip().strip('"'))
        else:
            m = re.search(r'filename\s*=\s*"?([^";]+)"?', cd)
            if m:
                name = m.group(1).strip()
    if not name:
        name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    name = _SAFE_NAME.sub("_", name.replace("\\", "/").rsplit("/", 1)[-1]).strip(" .")
    if not name:
        name = "download"
    if not name.lower().endswith(".pdf"):
        name = f"{name}.pdf"
    return name[:200]


def fetch_pdf_from_url(
    url: str,
    *,
    max_bytes: int | None = None,
    timeout: float | None = None,
) -> tuple[str, bytes, dict[str, Any]]:
    """Download a PDF from an https URL with size/time limits.

    Redirects are followed manually (max 5) so every hop is re-validated
    (https + public address). Returns (filename, content, source_info).
    source_info never contains the query string.
    """
    limit = max_bytes if max_bytes is not None else _env_url_max_bytes()
    tmo = timeout if timeout is not None else _env_url_timeout()
    current = _validate_fetch_url(url)
    headers = {
        "Accept": "application/pdf, application/octet-stream;q=0.9, */*;q=0.1",
        "User-Agent": "fireman-mcp/0.1 (+https://ember.bhm.li)",
    }
    # httpx timeouts are per phase; also enforce an overall deadline so a
    # slow-drip server cannot hold the tool call open indefinitely.
    deadline = time.monotonic() + tmo * 2
    with httpx.Client(
        timeout=httpx.Timeout(tmo, connect=min(tmo, 15.0)),
        follow_redirects=False,
        headers=headers,
        trust_env=False,  # never route through env proxies / netrc
    ) as client:
        for _hop in range(MAX_URL_REDIRECTS + 1):
            with client.stream("GET", current) as response:
                if response.is_redirect:
                    location = response.headers.get("location", "")
                    if not location:
                        raise ValueError("file_url redirect without Location header")
                    current = _validate_fetch_url(urljoin(current, location))
                    continue
                if response.status_code >= 400:
                    raise ValueError(
                        f"file_url fetch failed: HTTP {response.status_code} "
                        f"from {_redact_url(current)}"
                    )
                declared = response.headers.get("content-length", "").strip()
                if declared.isdigit() and int(declared) > limit:
                    raise ValueError(
                        f"file_url is {int(declared)} bytes; limit is {limit} bytes"
                    )
                content_type = (
                    response.headers.get("content-type", "")
                    .split(";", 1)[0]
                    .strip()
                    .lower()
                )
                buf = bytearray()
                for chunk in response.iter_bytes():
                    if time.monotonic() > deadline:
                        raise ValueError(
                            f"file_url download exceeded {tmo * 2:.0f}s; aborted"
                        )
                    buf.extend(chunk)
                    if len(buf) > limit:
                        raise ValueError(
                            f"file_url exceeded the {limit}-byte limit; aborted"
                        )
                content = bytes(buf)
                if not content.startswith(b"%PDF"):
                    hint = ""
                    if content_type and content_type not in _PDF_CONTENT_TYPES:
                        hint = (
                            f" (Content-Type {content_type!r}; is this a share/"
                            "preview page instead of a direct download link?)"
                        )
                    raise ValueError(
                        "file_url did not return a PDF (missing %PDF header)" + hint
                    )
                filename = _filename_from_response(response, current)
                info = {
                    "kind": "url",
                    "url": _redact_url(current),
                    "content_type": content_type or None,
                    "bytes": len(content),
                }
                return filename, content, info
    raise ValueError(f"file_url exceeded {MAX_URL_REDIRECTS} redirects")


def load_pdf_bytes(
    *,
    file_path: str | None = None,
    pdf_base64: str | None = None,
    file_url: str | None = None,
) -> tuple[str, bytes]:
    """Load PDF bytes from a local path, base64 string, or https URL.

    Exactly one source is required.
    """
    filename, content, _info = load_pdf_source(
        file_path=file_path, pdf_base64=pdf_base64, file_url=file_url
    )
    return filename, content


def load_pdf_source(
    *,
    file_path: str | None = None,
    pdf_base64: str | None = None,
    file_url: str | None = None,
) -> tuple[str, bytes, dict[str, Any]]:
    """Like load_pdf_bytes but also returns a small, secret-free source summary."""
    import base64

    has_path = bool(file_path and file_path.strip())
    has_b64 = bool(pdf_base64 and pdf_base64.strip())
    has_url = bool(file_url and file_url.strip())
    if (has_path + has_b64 + has_url) != 1:
        raise ValueError("Provide exactly one of file_path, pdf_base64, or file_url")

    if has_url:
        return fetch_pdf_from_url(file_url)

    if has_path:
        path = Path(file_path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"PDF not found: {path}")
        content = path.read_bytes()
        return path.name, content, {"kind": "file_path", "bytes": len(content)}

    raw = pdf_base64.strip()
    if "," in raw and raw.lower().startswith("data:"):
        raw = raw.split(",", 1)[1]
    content = base64.b64decode(raw)
    return "upload.pdf", content, {"kind": "pdf_base64", "bytes": len(content)}


def job_as_dict(job: Any) -> dict[str, Any]:
    if isinstance(job, dict):
        return job
    return {"value": job}


def error_payload(exc: BaseException) -> dict[str, Any]:
    if isinstance(exc, UnsupportedByApi):
        return {
            "ok": False,
            "error": str(exc),
            "unsupported_params": exc.missing,
            "endpoint": f"{exc.method.upper()} {exc.path}",
            "side_effects": "none",
        }
    if isinstance(exc, FiremanError):
        return {
            "ok": False,
            "error": str(exc),
            "status_code": exc.status_code,
            "body": exc.body,
            "url": exc.url,
        }
    return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
