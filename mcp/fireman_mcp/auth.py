"""OAuth 2.1 for the MCP HTTP surface via Ember username/password.

MCP clients (Cursor, etc.) authenticate with OAuth 2.1/PKCE. The login page
checks the same Django credentials staff use at Ember /accounts/login/
(EmailOrUsernameBackend). MCP ↔ Fireman stays FIREMAN_API_TOKEN bearer.

Do not invent users. Do not use Google OAuth.
"""

from __future__ import annotations

import contextvars
import html
import json
import logging
import os
import re
import secrets
import threading
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx
from fastmcp import FastMCP
from fastmcp.server.auth.auth import (
    AccessToken,
    ClientRegistrationOptions,
    RevocationOptions,
)
from fastmcp.server.auth.providers.in_memory import InMemoryOAuthProvider
from mcp.server.auth.provider import (
    AuthorizationParams,
)
from mcp.server.auth.provider import (
    RefreshToken as ProviderRefreshToken,
)
from mcp.shared.auth import OAuthClientInformationFull
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from fireman_mcp.client import _load_local_env

logger = logging.getLogger("fireman_mcp.auth")

PUBLIC_BASE_URL = "https://ember.bhm.li"
PUBLIC_HOSTNAME = "ember.bhm.li"
# Every hostname this HTTP surface answers on, comma-separated. Ember forwards
# /mcp and the OAuth paths here (see fireman/core/mcp_proxy.py), so both the
# Ember hostname and the direct MCP hostname are accepted.
DEFAULT_PUBLIC_HOSTNAMES = "ember.bhm.li,fireman-mcp.bhm.li"
DEFAULT_EMBER_LOGIN_URL = "http://127.0.0.1:8085/accounts/login/"
SCOPES = ["mcp"]

# Durable DCR client (+ token) store. InMemoryOAuthProvider alone wipes clients
# on every process restart, which breaks Cursor re-auth after fireman-mcp
# restarts (invalid_client / failed refresh with a stale client_id).
DEFAULT_OAUTH_STORE_PATH = "data/oauth_store.json"

# Endpoints whose OAuth parameters some clients (e.g. the Composio bridge) put
# in the query string instead of the POST form body.
_QUERY_CREDENTIAL_PATHS = frozenset({"/token", "/revoke"})

_current_target: contextvars.ContextVar[str] = contextvars.ContextVar(
    "mcp_oauth_target", default=""
)

_CSRF_INPUT_RE = re.compile(
    r'name=["\']csrfmiddlewaretoken["\']\s+value=["\']([^"\']+)["\']'
    r'|value=["\']([^"\']+)["\']\s+name=["\']csrfmiddlewaretoken["\']',
    re.IGNORECASE,
)


def _env(*names: str) -> str:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def public_base_url() -> str:
    _load_local_env()
    return (_env("PUBLIC_BASE_URL") or PUBLIC_BASE_URL).rstrip("/")


def public_hostnames() -> list[str]:
    """Hostnames accepted by the HTTP host/origin guard.

    The first entry is the advertised one (it backs PUBLIC_BASE_URL); the rest
    are kept so the direct MCP hostname keeps working alongside Ember's.
    """
    _load_local_env()
    raw = _env("PUBLIC_HOSTNAMES") or DEFAULT_PUBLIC_HOSTNAMES
    hosts = [h.strip() for h in raw.split(",") if h.strip()]
    advertised = urlparse(public_base_url()).hostname
    if advertised and advertised not in hosts:
        hosts.insert(0, advertised)
    return hosts


def ember_login_url() -> str:
    _load_local_env()
    return _env("EMBER_LOGIN_URL") or DEFAULT_EMBER_LOGIN_URL


def _is_login_url(candidate: str, login_url: str) -> bool:
    login_path = urlparse(login_url).path.rstrip("/") or "/accounts/login"
    path = urlparse(candidate).path.rstrip("/")
    return path == login_path.rstrip("/")


def _extract_csrf_token(html_body: str) -> str:
    match = _CSRF_INPUT_RE.search(html_body)
    if not match:
        return ""
    return match.group(1) or match.group(2) or ""


async def verify_ember_credentials(
    username: str,
    password: str,
    *,
    login_url: str | None = None,
) -> bool:
    """Return True if Ember Django accepts username/password at /accounts/login/.

    GET the login page for CSRF, then POST username + password. Success is a
    redirect away from login (302/303/...) or a session without returning to
    the login page with errors. Network/CSRF failures fail closed.
    """
    username = username.strip()
    if not username or not password:
        return False

    url = login_url or ember_login_url()
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    headers = {
        "Referer": url,
        "Origin": origin,
    }

    try:
        async with httpx.AsyncClient(
            timeout=15.0,
            follow_redirects=False,
        ) as client:
            get = await client.get(url, headers=headers)
            if get.status_code != 200:
                logger.warning(
                    "Ember login GET failed: HTTP %s from %s",
                    get.status_code,
                    url,
                )
                return False

            csrf = _extract_csrf_token(get.text) or get.cookies.get("csrftoken", "")
            if not csrf:
                logger.warning("Ember login page had no CSRF token")
                return False

            post_headers = {
                **headers,
                "X-CSRFToken": csrf,
            }
            post = await client.post(
                url,
                data={
                    "username": username,
                    "password": password,
                    "csrfmiddlewaretoken": csrf,
                    "next": "",
                },
                headers=post_headers,
            )
    except httpx.HTTPError:
        logger.warning("Ember login request failed", exc_info=True)
        return False

    if post.status_code in {301, 302, 303, 307, 308}:
        location = post.headers.get("location", "")
        if not location:
            return False
        absolute = urljoin(url, location)
        if _is_login_url(absolute, url):
            return False
        return True

    # Session established and not bounced back to the login form.
    if post.status_code == 200:
        has_session = bool(post.cookies.get("sessionid"))
        still_login = "id_password" in post.text and "csrfmiddlewaretoken" in post.text
        if has_session and not still_login:
            return True
        return False

    logger.warning(
        "Ember login POST unexpected status HTTP %s",
        post.status_code,
    )
    return False


def oauth_store_path() -> Path:
    """Owner-only JSON store for DCR clients (and optional tokens)."""
    _load_local_env()
    raw = _env("OAUTH_STORE_PATH")
    if raw:
        return Path(raw).expanduser()
    # Prefer repo-local data/ when cwd is the fireman-mcp tree.
    return Path(__file__).resolve().parent.parent / DEFAULT_OAUTH_STORE_PATH


def _jsonable(value):
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    return str(value)


class EmberLoginOAuthProvider(InMemoryOAuthProvider):
    """OAuth 2.1 provider with Ember login + durable DCR client store.

    FastMCP's InMemoryOAuthProvider keeps ``clients`` (and tokens) only in
    process memory. A fireman-mcp restart therefore drops every Dynamic Client
    Registration, so Cursor's saved ``client_id`` becomes invalid_client until
    a full reconnect. Clients (and issued tokens) are persisted to an
    owner-only JSON file so restarts keep registrations.
    """

    def __init__(
        self,
        public_url: str,
        ember_login: str,
        scopes: list[str],
        *,
        store_path: Path | None = None,
    ) -> None:
        super().__init__(
            base_url=public_url,
            issuer_url=public_url,
            client_registration_options=ClientRegistrationOptions(
                enabled=True,
                valid_scopes=scopes,
                default_scopes=scopes,
            ),
            revocation_options=RevocationOptions(enabled=True),
            required_scopes=scopes,
        )
        self._public_url = public_url.rstrip("/")
        self._ember_login = ember_login
        self._scopes = list(scopes)
        self._pending: dict[
            str, tuple[OAuthClientInformationFull, AuthorizationParams]
        ] = {}
        self._code_user: dict[str, str] = {}
        self._refresh_user: dict[str, str] = {}
        self._store_path = store_path or oauth_store_path()
        self._store_lock = threading.Lock()
        self._load_store()

    def _load_store(self) -> None:
        path = self._store_path
        if not path.is_file():
            logger.info("OAuth store empty (no file yet): %s", path)
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning(
                "OAuth store unreadable; starting empty: %s", path, exc_info=True
            )
            return
        if not isinstance(raw, dict):
            logger.warning("OAuth store root is not an object; ignoring %s", path)
            return

        clients_loaded = 0
        for client_id, payload in (raw.get("clients") or {}).items():
            try:
                self.clients[client_id] = OAuthClientInformationFull.model_validate(
                    payload
                )
                clients_loaded += 1
            except Exception:
                logger.warning(
                    "Skipping corrupt OAuth client %s in store",
                    client_id,
                    exc_info=True,
                )

        for token, payload in (raw.get("access_tokens") or {}).items():
            try:
                self.access_tokens[token] = AccessToken.model_validate(payload)
            except Exception:
                logger.warning("Skipping corrupt access token in store", exc_info=True)

        for token, payload in (raw.get("refresh_tokens") or {}).items():
            try:
                # Prefer the provider RefreshToken shape used by InMemoryOAuthProvider.
                self.refresh_tokens[token] = ProviderRefreshToken.model_validate(
                    payload
                )
            except Exception:
                try:
                    self.refresh_tokens[token] = ProviderRefreshToken(**payload)
                except Exception:
                    logger.warning(
                        "Skipping corrupt refresh token in store", exc_info=True
                    )

        access_to_refresh = raw.get("access_to_refresh") or {}
        refresh_to_access = raw.get("refresh_to_access") or {}
        if isinstance(access_to_refresh, dict):
            self._access_to_refresh_map.update(
                {str(k): str(v) for k, v in access_to_refresh.items()}
            )
        if isinstance(refresh_to_access, dict):
            self._refresh_to_access_map.update(
                {str(k): str(v) for k, v in refresh_to_access.items()}
            )

        refresh_user = raw.get("refresh_user") or {}
        if isinstance(refresh_user, dict):
            self._refresh_user.update({str(k): str(v) for k, v in refresh_user.items()})

        logger.info(
            "OAuth store loaded from %s (%s clients, %s access, %s refresh)",
            path,
            clients_loaded,
            len(self.access_tokens),
            len(self.refresh_tokens),
        )

    def _save_store(self) -> None:
        path = self._store_path
        payload = {
            "version": 1,
            "clients": {
                client_id: _jsonable(info) for client_id, info in self.clients.items()
            },
            "access_tokens": {
                token: _jsonable(info) for token, info in self.access_tokens.items()
            },
            "refresh_tokens": {
                token: _jsonable(info) for token, info in self.refresh_tokens.items()
            },
            "access_to_refresh": dict(self._access_to_refresh_map),
            "refresh_to_access": dict(self._refresh_to_access_map),
            "refresh_user": dict(self._refresh_user),
        }
        with self._store_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(
                json.dumps(payload, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            os.chmod(tmp, 0o600)
            tmp.replace(path)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        await super().register_client(client_info)
        self._save_store()
        logger.info(
            "OAuth DCR client persisted client_id=%s redirect_uris=%s",
            client_info.client_id,
            [str(u) for u in (client_info.redirect_uris or [])],
        )

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        """Park the request and send the browser to the Ember login page."""
        txn = secrets.token_urlsafe(24)
        self._pending[txn] = (client, params)
        return f"{self._public_url}/login?txn={txn}"

    async def complete_login(self, txn: str, username: str) -> str:
        """Mint an authorization code via the parent InMemoryOAuthProvider."""
        client, params = self._pending.pop(txn)
        if not params.scopes:
            params = params.model_copy(update={"scopes": list(self._scopes)})
        redirect_url = await InMemoryOAuthProvider.authorize(self, client, params)
        code = parse_qs(urlparse(redirect_url).query).get("code", [None])[0]
        if code:
            self._code_user[code] = username
        return redirect_url

    async def exchange_authorization_code(self, client, authorization_code):
        username = self._code_user.pop(authorization_code.code, None)
        token = await super().exchange_authorization_code(client, authorization_code)
        self._stamp_user(token, username)
        self._save_store()
        return token

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        username = self._refresh_user.pop(refresh_token.token, None)
        token = await super().exchange_refresh_token(client, refresh_token, scopes)
        self._stamp_user(token, username)
        self._save_store()
        return token

    async def revoke_token(self, token) -> None:
        await super().revoke_token(token)
        self._save_store()

    def _stamp_user(self, token, username: str | None) -> None:
        if username is None:
            return
        access = self.access_tokens.get(token.access_token)
        if access is not None:
            data = access.model_dump()
            data["subject"] = username
            claims = dict(data.get("claims") or {})
            claims["username"] = username
            data["claims"] = claims
            self.access_tokens[token.access_token] = AccessToken(**data)
        if token.refresh_token:
            self._refresh_user[token.refresh_token] = username


class _QueryCredentialMiddleware:
    """Normalize OAuth token/revoke requests into the form shape the SDK reads.

    The MCP SDK reads ``client_id`` only from the form body, then the client
    secret from wherever the registered auth method says. Real clients vary:

    - the Composio bridge PUTS THE CREDENTIALS IN THE QUERY STRING
      (``POST /token?client_id=…&client_secret=…``);
    - confidential clients may instead use an RFC 6749 §2.3.1 Basic
      Authorization header and leave ``client_id`` out of the body, which the
      SDK rejects with ``Missing client_id`` before reading the header;
    - some clients POST the grant as JSON, which Starlette's ``form()``
      parser silently returns as empty.

    This middleware drains the original body, converts JSON payloads to
    urlencoded form data, folds Basic-header credentials into the body when
    ``client_id`` is absent, and appends query-string parameters (form values
    win on collisions). Because the SDK requires credentials to arrive via the
    client's registered auth method, requests carrying the pair some other way
    get a synthetic Basic header built from the resolved values so every
    registration method authenticates. Failures are logged with non-secret
    parameters so a misbehaving client can be diagnosed from ``logs/mcp.log``.
    """

    def __init__(self, app) -> None:
        self._app = app

    async def __call__(self, scope, receive, send) -> None:
        if (
            scope.get("type") == "http"
            and scope.get("method") == "POST"
            and urlparse(scope.get("path", "")).path in _QUERY_CREDENTIAL_PATHS
        ):
            scope, receive = await self._normalize(scope, receive)
            send = self._logging_send(send)
        await self._app(scope, receive, send)

    @staticmethod
    def _logging_send(send):
        async def wrapped(message) -> None:
            if (
                message.get("type") == "http.response.start"
                and message.get("status", 200) >= 400
            ):
                logger.warning(
                    "%s rejected with HTTP %s (see access log for the request)",
                    _current_target.get(),
                    message.get("status"),
                )
            await send(message)

        return wrapped

    @staticmethod
    def _header_value(scope: dict, name: str) -> str:
        for key, value in scope.get("headers") or []:
            if key.decode("latin-1").lower() == name:
                return value.decode("latin-1")
        return ""

    async def _normalize(self, scope: dict, receive) -> tuple[dict, object]:
        from urllib.parse import urlencode

        target = urlparse(scope.get("path", "")).path
        _current_target.set(target)

        chunks: list[bytes] = []
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            chunks.append(message.get("body", b""))
            if not message.get("more_body"):
                break
        body = b"".join(chunks)

        content_type = self._header_value(scope, "content-type")
        rewrote = False
        if body.startswith(b"{") or content_type.lower().startswith("application/json"):
            import json as _json

            try:
                payload = _json.loads(body or b"{}")
            except ValueError:
                payload = {}
            if isinstance(payload, dict):
                rewrote = True
                body = urlencode(
                    {
                        key: value if isinstance(value, str) else _json.dumps(value)
                        for key, value in payload.items()
                    }
                ).encode("latin-1")

        query_pairs: list[tuple[str, str]] = [
            (key, value)
            for key, values in parse_qs(
                scope.get("query_string", b"").decode("latin-1"),
                keep_blank_values=True,
            ).items()
            for value in values
        ]

        params: dict[str, str] = {
            key: values[0] if values else ""
            for key, values in parse_qs(
                body.decode("latin-1"), keep_blank_values=True
            ).items()
        }
        # A Basic Authorization header carries client_id:client_secret per
        # RFC 6749 §2.3.1; the SDK needs client_id in the form to find the
        # client, so fold both in when the body does not name a client. The
        # SDK percent-decodes Basic parts before comparing, so mirror that.
        auth_header = self._header_value(scope, "authorization")
        basic_note = ""
        if not params.get("client_id") and auth_header.startswith("Basic "):
            import base64 as _base64

            try:
                decoded = _base64.b64decode(auth_header[6:]).decode("utf-8")
                basic_id, basic_secret = decoded.split(":", 1)
                params.setdefault("client_id", unquote(basic_id))
                params.setdefault("client_secret", unquote(basic_secret))
                basic_note = unquote(basic_id)
            except (ValueError, UnicodeDecodeError):
                basic_note = "unparseable"

        # The SDK requires credentials via the registered auth method
        # (client_secret_basic demands the header, client_secret_post the
        # body), so make the resolved pair available in BOTH places: keep the
        # original header when present, otherwise synthesize one. RFC 6749
        # §2.3.1 requires the values to be form-urlencoded first.
        merged_params = dict(params)
        for key, value in query_pairs:
            # Form values keep precedence over query values.
            merged_params.setdefault(key, value)

        new_headers = list(scope.get("headers") or [])
        synthetic = False
        if (
            merged_params.get("client_id")
            and merged_params.get("client_secret")
            and not auth_header.startswith("Basic ")
        ):
            import base64 as _base64
            from urllib.parse import quote as _quote

            encoded = _base64.b64encode(
                f"{_quote(merged_params['client_id'], safe='')}:{_quote(merged_params['client_secret'], safe='')}".encode()
            ).decode("ascii")
            new_headers = [
                (b"authorization", f"Basic {encoded}".encode("latin-1"))
                if key.decode("latin-1").lower() == "authorization"
                else (key, value)
                for key, value in new_headers
            ]
            if not any(
                key.decode("latin-1").lower() == "authorization"
                for key, _ in new_headers
            ):
                new_headers.append(
                    (b"authorization", f"Basic {encoded}".encode("latin-1"))
                )
            synthetic = True

        redacted = {
            key: (
                value[:8] + "…" if key in {"client_secret", "code_verifier"} else value
            )
            for key, value in merged_params.items()
        }
        logger.warning(
            "POST %s (content-type %s, basic-auth client %s) params: %s",
            target,
            content_type or "none",
            basic_note or "none",
            redacted,
        )

        final_body = urlencode(merged_params).encode("latin-1")
        served = False

        if rewrote or synthetic:
            scope = dict(scope)
            scope["headers"] = [
                (
                    b"content-type",
                    b"application/x-www-form-urlencoded",
                )
                if rewrote and key.decode("latin-1").lower() == "content-type"
                else (key, value)
                for key, value in new_headers
            ]

        async def channel() -> dict:
            nonlocal served
            if not served:
                served = True
                return {"type": "http.request", "body": final_body, "more_body": False}
            return {"type": "http.request", "body": b"", "more_body": False}

        return dict(scope), channel


def build_ember_auth() -> EmberLoginOAuthProvider:
    """Always return an EmberLoginOAuthProvider (fail closed; never Google)."""
    base = public_base_url()
    login = ember_login_url()
    store = oauth_store_path()
    logger.info(
        "Ember login OAuth enabled. public_base_url=%s ember_login=%s dcr=on store=%s",
        base,
        login,
        store,
    )
    return EmberLoginOAuthProvider(
        public_url=base,
        ember_login=login,
        scopes=SCOPES,
        store_path=store,
    )


def _login_page(
    txn: str,
    client_name: str,
    scopes: list[str],
    error: str = "",
) -> str:
    scope_text = ", ".join(scopes) if scopes else "MCP tools"
    error_html = f'<p class="error">{html.escape(error)}</p>' if error else ""
    safe_txn = html.escape(txn)
    safe_client = html.escape(client_name)
    safe_scope = html.escape(scope_text)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Sign in to Fireman PrintOps</title>
  <style>
    body {{ font-family: system-ui, sans-serif; background: #f5f6f8; margin: 0;
            display: flex; min-height: 100vh; align-items: center; justify-content: center; }}
    .box {{ background: #fff; padding: 2rem; border-radius: 12px; width: 320px;
            box-shadow: 0 6px 24px rgba(0,0,0,.08); }}
    h1 {{ font-size: 1.25rem; margin: 0 0 .25rem; }}
    p.sub {{ color: #666; font-size: .9rem; margin: 0 0 1.25rem; }}
    label {{ display: block; font-size: .8rem; color: #444; margin: .75rem 0 .25rem; }}
    input {{ width: 100%; padding: .6rem; border: 1px solid #ccc; border-radius: 8px;
             box-sizing: border-box; font-size: 1rem; }}
    button {{ width: 100%; margin-top: 1.25rem; padding: .7rem; border: 0; border-radius: 8px;
              background: #1d4ed8; color: #fff; font-size: 1rem; cursor: pointer; }}
    .error {{ color: #c0392b; font-size: .85rem; margin: .5rem 0 0; }}
    .hint {{ color: #999; font-size: .75rem; margin-top: 1rem; text-align: center; }}
  </style>
</head>
<body>
  <form class="box" method="post" action="/login">
    <h1>Sign in to Fireman PrintOps</h1>
    <p class="sub"><strong>{safe_client}</strong> wants to access your account ({safe_scope}).</p>
    {error_html}
    <input type="hidden" name="txn" value="{safe_txn}" />
    <label for="username">Username or email</label>
    <input id="username" name="username" autocomplete="username" autofocus />
    <label for="password">Password</label>
    <input id="password" name="password" type="password" autocomplete="current-password" />
    <button type="submit">Sign in &amp; authorize</button>
    <p class="hint">Use the same Ember / Fireman credentials as /accounts/login/.</p>
  </form>
</body>
</html>"""


def _message_page(message: str) -> str:
    return f"""<!doctype html><html><head><meta charset="utf-8">
<title>Fireman PrintOps</title></head><body style="font-family:system-ui;padding:2rem">
<p>{html.escape(message)}</p></body></html>"""


def register_login_routes(mcp: FastMCP, provider: EmberLoginOAuthProvider) -> None:
    """Attach GET+POST /login (Ember username/password form)."""

    @mcp.custom_route("/login", methods=["GET", "POST"])
    async def login(request: Request) -> Response:
        if request.method == "GET":
            txn = request.query_params.get("txn", "")
            pending = provider._pending.get(txn) if txn else None
            if pending is None:
                return HTMLResponse(
                    _login_page(txn, "Cursor / MCP client", provider._scopes)
                )
            client, params = pending
            client_name = client.client_name or client.client_id or "An application"
            return HTMLResponse(
                _login_page(txn, client_name, params.scopes or provider._scopes)
            )

        form = await request.form()
        txn = str(form.get("txn", ""))
        username = str(form.get("username", "")).strip()
        password = str(form.get("password", ""))

        pending = provider._pending.get(txn)
        if pending is None:
            return HTMLResponse(
                _message_page("This sign-in link is invalid or has expired."),
                status_code=400,
            )
        client, params = pending
        client_name = client.client_name or client.client_id or "An application"

        ok = await verify_ember_credentials(
            username,
            password,
            login_url=provider._ember_login,
        )
        if not ok:
            return HTMLResponse(
                _login_page(
                    txn,
                    client_name,
                    params.scopes or provider._scopes,
                    error="Invalid username or password.",
                ),
                status_code=401,
            )

        redirect_url = await provider.complete_login(txn, username)
        return RedirectResponse(redirect_url, status_code=302)
