"""Sign in with ChatGPT for an open-source local app.

Follows https://developers.openai.com/siwc/token-sharing-open-source/sign-in
(read 2026-12-18):

* First sign-in registers this app dynamically: client_id=dynamic_agent_client
  plus a stable ext_agent_host_id and agent_name_hint. The browser callback
  returns the issued client_id (oaiapp_...), which is saved and reused.
* System browser, PKCE S256, fresh state and nonce per attempt, loopback
  redirect http://127.0.0.1:<port>/auth/callback (never "localhost").
* The ID token is verified against OpenAI's JWKS (issuer, audience = issued
  client_id, expiry, nonce). Plan usage needs the chatgpt.tokens.use.direct scope.
* Refresh rotates the refresh token; all token fields are replaced together.
* Sign-out revokes the refresh token at the discovery revocation_endpoint,
  then deletes the tokens. The client mapping and host id are kept.

This module never sees or asks for a ChatGPT password.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import logging
import secrets
import socket
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass
from typing import Callable
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
import jwt

from parachute import net
from parachute.auth import store
from parachute.auth.store import Profile, TokenSet

log = logging.getLogger("parachute.auth")

ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = "https://auth.openai.com/api/accounts/authorize"
TOKEN_URL = "https://auth.openai.com/api/accounts/oauth/token"
DISCOVERY_URL = "https://auth.openai.com/.well-known/openid-configuration"
RESOURCE = "https://api.openai.com/v1"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
DYNAMIC_CLIENT = "dynamic_agent_client"
AGENT_NAME = "Parachute"
CALLBACK_PATH = "/auth/callback"
DEFAULT_PORT = 1455
REFRESH_MARGIN_SECONDS = 300

TERMINAL_REFRESH_ERRORS = frozenset(
    {
        "invalid_grant",
        "invalid_refresh_token",
        "token_expired",
        "refresh_token_expired",
        "refresh_token_invalidated",
        "refresh_token_reused",
    }
)

SIGN_IN_HINT = "Run: python -m parachute signin"


class AuthError(RuntimeError):
    """A sign-in problem, with a message meant for the user."""


class SignInRequired(AuthError):
    pass


class SignInCancelled(AuthError):
    pass


class PlanNotAvailable(AuthError):
    """ChatGPT sign-in did not produce plan access for this account or workspace."""


class TemporaryAuthError(AuthError):
    """Network or server trouble. Credentials are kept; try again later."""


# ---------------------------------------------------------------- helpers


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def make_pkce() -> tuple[str, str]:
    verifier = _b64url(secrets.token_bytes(48))  # 64 chars, within RFC 7636 43..128
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


@dataclass
class PendingSignIn:
    client_id: str
    new_registration: bool
    redirect_uri: str
    state: str
    nonce: str
    verifier: str


def build_authorize_url(
    pending: PendingSignIn,
    challenge: str,
    host_id: str,
    *,
    login_hint: str = "",
    id_token_hint: str = "",
) -> str:
    params = {
        "client_id": pending.client_id,
        "ext_agent_host_id": host_id,
        "response_type": "code",
        "redirect_uri": pending.redirect_uri,
        "scope": SCOPES,
        "resource": RESOURCE,
        "state": pending.state,
        "nonce": pending.nonce,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
    }
    if pending.new_registration:
        params["agent_name_hint"] = AGENT_NAME
    else:
        if id_token_hint:
            params["id_token_hint"] = id_token_hint
        if login_hint:
            params["login_hint"] = login_hint
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


def parse_callback(params: dict[str, str], pending: PendingSignIn) -> tuple[str, str]:
    """Validate the browser callback. Returns (code, client_id to use)."""
    if not secrets.compare_digest(params.get("state", ""), pending.state):
        raise AuthError("The sign-in reply did not match this attempt and was ignored. Try signing in again.")
    error = params.get("error")
    if error == "access_denied":
        raise SignInCancelled("Sign-in was cancelled in the browser. Nothing was saved.")
    if error:
        desc = params.get("error_description", "")
        raise AuthError(f"OpenAI refused the sign-in ({error}{': ' + desc if desc else ''}).")
    code = params.get("code")
    if not code:
        raise AuthError("The sign-in reply had no authorization code. Try again.")
    returned_client = params.get("client_id", "")
    if pending.new_registration:
        if not returned_client or returned_client == DYNAMIC_CLIENT:
            raise AuthError(
                "OpenAI did not finish registering Parachute (no client id in the reply). "
                "Sign in with ChatGPT may not be available for this app or account yet."
            )
        return code, returned_client
    if returned_client and returned_client != pending.client_id:
        raise AuthError("The sign-in reply named a different app registration and was rejected. Try again.")
    return code, pending.client_id


def _error_code(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return ""
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, dict):
        return str(err.get("code") or err.get("type") or "")
    return str(err or "")


def _error_description(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return ""
    if not isinstance(body, dict):
        return ""
    err = body.get("error")
    desc = body.get("error_description") or (err.get("message") if isinstance(err, dict) else "") or ""
    return str(desc)[:300]


def _scopes(value: str | list[str] | None) -> list[str]:
    if not value:
        return []
    return value.split() if isinstance(value, str) else list(value)


def _shape(value: str) -> str:
    """Describe a secret without revealing it: length and character classes."""
    classes = []
    if any(c.isalnum() for c in value):
        classes.append("alnum")
    for ch, name in ((" ", "SPACE"), ("+", "plus"), ("%", "PERCENT"), ("/", "slash"), ("=", "equals"),
                     ("-", "dash"), ("_", "underscore"), (".", "dot"), ("~", "tilde")):
        if ch in value:
            classes.append(name)
    return f"len={len(value)} chars={'+'.join(classes) or 'none'}"


def _debug_exchange(params: dict[str, str], pending: "PendingSignIn", form: dict[str, str],
                    challenge: str, callback_at: float) -> None:
    """Debug view of the code exchange. Prints shapes of secrets, never their values."""
    if not log.isEnabledFor(logging.DEBUG):
        return
    recomputed = _b64url(hashlib.sha256(form["code_verifier"].encode("ascii")).digest())
    log.debug("callback parameter names: %s", sorted(params))
    log.debug("callback client_id=%s, pending client_id=%s, new registration=%s",
              params.get("client_id", "(absent)"), pending.client_id, pending.new_registration)
    log.debug("callback scope=%s", params.get("scope", "(absent)"))
    log.debug("exchange: url=%s client_id=%s redirect_uri=%s resource=%s grant_type=%s",
              TOKEN_URL, form["client_id"], form["redirect_uri"], form["resource"], form["grant_type"])
    log.debug("exchange: auth code shape: %s", _shape(form["code"]))
    log.debug("exchange: verifier shape: %s; challenge sent matches verifier: %s",
              _shape(form["code_verifier"]), recomputed == challenge)
    log.debug("exchange: redirect_uri identical to authorize request: %s", form["redirect_uri"] == pending.redirect_uri)
    log.debug("exchange: starting %.0f ms after the browser reply", (time.monotonic() - callback_at) * 1000)


def _debug_response(resp: httpx.Response, callback_at: float) -> None:
    if not log.isEnabledFor(logging.DEBUG):
        return
    req = resp.request
    log.debug("exchange request: %s %s, content-type=%s, body field names=%s", req.method, req.url,
              req.headers.get("content-type"), sorted(parse_qs(req.content.decode()).keys()))
    keep = ("content-type", "x-request-id", "openai-request-id", "cf-ray", "date", "www-authenticate")
    log.debug("exchange response: HTTP %s after %.0f ms, headers: %s", resp.status_code,
              (time.monotonic() - callback_at) * 1000, {k: v for k, v in resp.headers.items() if k.lower() in keep})
    if resp.status_code != 200:
        log.debug("exchange error body: %s", resp.text[:500])


# ---------------------------------------------------------- callback server


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    server: "_CallbackServer"

    def do_GET(self) -> None:  # noqa: N802 (http.server API)
        url = urlparse(self.path)
        if url.path != CALLBACK_PATH:
            self.send_error(404)
            return
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        ok = "code" in query and "error" not in query
        body = (
            "<html><body style='font-family:sans-serif'><h2>Parachute</h2><p>"
            + ("Signed in. You can close this tab." if ok else "Sign-in did not finish. You can close this tab.")
            + "</p></body></html>"
        ).encode()
        self.server.deliver(query)  # record before answering, so a caller sees it at once
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:  # never print request lines: they contain the code
        pass


class _CallbackServer(http.server.HTTPServer):
    # HTTPServer turns on SO_REUSEADDR. On Windows that lets a second program bind
    # a port that is already listening, so the browser's reply could reach the
    # wrong program. Bind exclusively instead.
    allow_reuse_address = False

    def __init__(self, port: int):
        self.result: dict[str, str] | None = None
        self.hits = 0
        self.done = threading.Event()
        super().__init__(("127.0.0.1", port), _CallbackHandler)

    def server_bind(self) -> None:
        if sys.platform == "win32":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def deliver(self, query: dict[str, str]) -> None:
        self.hits += 1
        if not self.done.is_set():
            self.result = query
            self.done.set()


class CallbackListener:
    """Loopback listener, started before the browser opens."""

    def __init__(self, port: int = DEFAULT_PORT):
        self.requested_port = port
        try:
            self._server = _CallbackServer(port)
        except OSError:
            self._server = _CallbackServer(0)  # port in use: only the port may change
            log.warning("Port %d is in use by another program; using port %d for the sign-in reply",
                        port, self._server.server_address[1])
        self.port = self._server.server_address[1]
        self.redirect_uri = f"http://127.0.0.1:{self.port}{CALLBACK_PATH}"
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True)
        self._thread.start()

    def wait(self, timeout: float) -> dict[str, str] | None:
        self._server.done.wait(timeout)
        return self._server.result

    @property
    def hits(self) -> int:
        return self._server.hits

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


# ------------------------------------------------------------------- main


@dataclass
class AuthStatus:
    signed_in: bool
    email: str = ""
    plan_usage_enabled: bool = False
    expires_at: float = 0.0
    registered: bool = False


class ChatGPTAuth:
    def __init__(
        self,
        http_factory: Callable[[], httpx.Client] = net.client,
        open_browser: Callable[[str], bool] = webbrowser.open,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._http_factory = http_factory
        self._open_browser = open_browser
        self._clock = clock
        self._sleep = sleep
        self._refresh_lock = threading.Lock()
        self._discovery: dict | None = None

    # --------------------------------------------------------- discovery

    def _discover(self, http: httpx.Client) -> dict:
        if self._discovery is None:
            try:
                resp = http.get(DISCOVERY_URL)
                resp.raise_for_status()
            except httpx.HTTPError as e:
                raise TemporaryAuthError(f"Could not reach OpenAI sign-in ({e.__class__.__name__}).") from None
            self._discovery = resp.json()
        return self._discovery

    def validate_id_token(self, http: httpx.Client, id_token: str, client_id: str, nonce: str | None) -> dict:
        disco = self._discover(http)
        try:
            jwks = http.get(disco["jwks_uri"])
            jwks.raise_for_status()
        except (httpx.HTTPError, KeyError) as e:
            raise TemporaryAuthError(f"Could not load OpenAI signing keys ({e.__class__.__name__}).") from None
        try:
            kid = jwt.get_unverified_header(id_token).get("kid")
            keyset = jwt.PyJWKSet.from_dict(jwks.json())
            key = next((k for k in keyset.keys if k.key_id == kid), None)
            if key is None:
                raise AuthError("The ID token was signed with an unknown key.")
            claims = jwt.decode(
                id_token,
                key.key,
                algorithms=["RS256"],
                audience=client_id,
                issuer=ISSUER,
                leeway=60,
                options={"require": ["exp", "iat", "sub", "iss", "aud"]},
            )
        except jwt.PyJWTError as e:
            raise AuthError(f"The ID token from OpenAI failed verification ({e.__class__.__name__}).") from None
        if nonce is not None and not secrets.compare_digest(str(claims.get("nonce", "")), nonce):
            raise AuthError("The ID token nonce did not match this sign-in attempt.")
        return claims

    # ------------------------------------------------------------ sign-in

    def sign_in(
        self,
        *,
        new_account: bool = False,
        port: int = DEFAULT_PORT,
        timeout: float = 300,
        on_url: Callable[[str], None] = lambda url: None,
        listener_factory: Callable[[int], CallbackListener] = CallbackListener,
    ) -> AuthStatus:
        profile = None if new_account else store.load_profile()
        old_tokens = None
        if profile:
            try:
                old_tokens = store.load_tokens()
            except store.StoreError:
                old_tokens = None
        host = store.host_id()
        verifier, challenge = make_pkce()

        listener = listener_factory(port)
        try:
            pending = PendingSignIn(
                client_id=profile.client_id if profile else DYNAMIC_CLIENT,
                new_registration=profile is None,
                redirect_uri=listener.redirect_uri,
                state=secrets.token_urlsafe(32),
                nonce=secrets.token_urlsafe(32),
                verifier=verifier,
            )
            url = build_authorize_url(
                pending,
                challenge,
                host,
                login_hint=profile.email if profile else "",
                id_token_hint=old_tokens.id_token if old_tokens else "",
            )
            log.info("Opening the system browser for ChatGPT sign-in (new registration: %s)", pending.new_registration)
            on_url(url)
            self._open_browser(url)
            params = listener.wait(timeout)
            callback_at = time.monotonic()
            log.info("Browser reply received %d time(s) on port %s", getattr(listener, "hits", 1), getattr(listener, "port", "?"))
        finally:
            listener.close()
        if params is None:
            raise SignInCancelled(f"No reply from the browser within {int(timeout // 60)} minutes. Nothing was saved.")

        code, client_id = parse_callback(params, pending)
        if pending.new_registration:
            # The registration exists at OpenAI now. Keep its issued id even if the
            # code exchange fails, so the next attempt reuses it (per the docs).
            store.save_profile(Profile(client_id=client_id, sub="", email=""))
        form = {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "code_verifier": pending.verifier,
            "redirect_uri": pending.redirect_uri,
            "resource": RESOURCE,
        }
        _debug_exchange(params, pending, form, challenge, callback_at)
        with self._http_factory() as http:
            resp = http.post(TOKEN_URL, data=form)
            _debug_response(resp, callback_at)
            if resp.status_code != 200:
                err = _error_code(resp)
                desc = _error_description(resp)
                log.warning("Code exchange refused: HTTP %s, error=%s, description=%s", resp.status_code, err, desc)
                detail = f" OpenAI said: {err or 'HTTP ' + str(resp.status_code)}{' - ' + desc if desc else ''}."
                if err == "invalid_grant":
                    raise PlanNotAvailable(
                        "OpenAI refused the sign-in code (invalid_grant).\n"
                        "If OpenAI's page said \"A required permission is unavailable. You can't continue with this "
                        "workspace and plan.\", your ChatGPT plan or workspace cannot let apps like Parachute use "
                        "its usage, and signing in again will not change that.\n"
                        "If you did not see that message, run signin again: Parachute keeps its app registration."
                    )
                raise AuthError("OpenAI did not issue tokens." + detail)
            body = resp.json()
            claims = self.validate_id_token(http, body["id_token"], client_id, pending.nonce)

        if profile and profile.sub and claims["sub"] != profile.sub:
            raise AuthError(
                "You chose a different ChatGPT account than the one Parachute is registered with. "
                "Nothing was changed. To switch accounts run: python -m parachute signin --new-account"
            )
        scopes = _scopes(body.get("scope") or params.get("scope"))
        tokens = self._token_set(body, scopes)
        store.save_profile(Profile(client_id=client_id, sub=claims["sub"], email=str(claims.get("email", ""))))
        store.save_tokens(tokens)
        log.info("Signed in; plan usage scope granted: %s", PLAN_SCOPE in scopes)
        return self.status()

    def _token_set(self, body: dict, scopes: list[str], previous: TokenSet | None = None) -> TokenSet:
        now = self._clock()
        refresh = body.get("refresh_token") or (previous.refresh_token if previous else "")
        if not refresh:
            raise AuthError("OpenAI returned no refresh token (offline_access was not granted).")
        return TokenSet(
            access_token=body["access_token"],
            refresh_token=refresh,
            id_token=body.get("id_token") or (previous.id_token if previous else ""),
            expires_at=now + float(body.get("expires_in", 3600)),
            scope=scopes,
            earliest_refresh_at=float(body.get("earliest_refresh_at") or 0),
        )

    # ------------------------------------------------------------ status

    def status(self) -> AuthStatus:
        profile = store.load_profile()
        tokens = store.load_tokens()
        if not tokens:
            return AuthStatus(signed_in=False, email=profile.email if profile else "", registered=profile is not None)
        return AuthStatus(
            signed_in=True,
            email=profile.email if profile else "",
            plan_usage_enabled=PLAN_SCOPE in tokens.scope,
            expires_at=tokens.expires_at,
            registered=True,
        )

    # ----------------------------------------------------------- refresh

    def access_token(self) -> str:
        """A usable access token, refreshed if it is close to expiry."""
        tokens = store.load_tokens()
        if not tokens:
            raise SignInRequired(f"Not signed in to ChatGPT. {SIGN_IN_HINT}")
        if PLAN_SCOPE not in tokens.scope:
            raise AuthError(
                "You are signed in, but ChatGPT plan usage was not allowed for Parachute. "
                "Run signin again and allow it, or use OPENAI_API_KEY."
            )
        if self._needs_refresh(tokens):
            tokens = self.refresh()
        return tokens.access_token

    def _needs_refresh(self, tokens: TokenSet) -> bool:
        now = self._clock()
        if now >= tokens.expires_at:
            return True
        if now < tokens.earliest_refresh_at:
            return False
        return now >= tokens.expires_at - REFRESH_MARGIN_SECONDS

    def refresh(self, *, force: bool = False) -> TokenSet:
        with self._refresh_lock:  # rotating tokens: never refresh twice at once
            tokens = store.load_tokens()
            profile = store.load_profile()
            if not tokens or not profile:
                raise SignInRequired(f"Not signed in to ChatGPT. {SIGN_IN_HINT}")
            if not force and not self._needs_refresh(tokens):
                return tokens  # another caller already refreshed
            try:
                with self._http_factory() as http:
                    resp = http.post(
                        TOKEN_URL,
                        data={
                            "grant_type": "refresh_token",
                            "client_id": profile.client_id,
                            "refresh_token": tokens.refresh_token,
                            "resource": RESOURCE,
                        },
                    )
                    if resp.status_code == 200:
                        body = resp.json()
                        if body.get("id_token"):
                            claims = self.validate_id_token(http, body["id_token"], profile.client_id, None)
                            if claims["sub"] != profile.sub:
                                raise AuthError("Refreshed tokens belong to a different account. Sign in again.")
            except httpx.HTTPError as e:
                raise TemporaryAuthError(
                    f"Could not refresh the ChatGPT sign-in ({e.__class__.__name__}). Check your connection."
                ) from None
            if resp.status_code != 200:
                err = _error_code(resp)
                if err in TERMINAL_REFRESH_ERRORS:
                    store.delete_tokens()
                    log.warning("Refresh token no longer valid (%s); tokens cleared", err)
                    raise SignInRequired(f"Your ChatGPT sign-in has expired or was disconnected. {SIGN_IN_HINT}")
                if err == "invalid_client":
                    raise AuthError(
                        "OpenAI no longer accepts this app registration. "
                        "Run: python -m parachute signin --new-account"
                    )
                if resp.status_code >= 500 or resp.status_code == 429:
                    raise TemporaryAuthError(f"OpenAI sign-in is busy (HTTP {resp.status_code}). Try again shortly.")
                raise AuthError(f"Token refresh failed (HTTP {resp.status_code}{', ' + err if err else ''}).")
            scopes = _scopes(body.get("scope")) or tokens.scope
            new = self._token_set(body, scopes, previous=tokens)
            store.save_tokens(new)
            log.info("Access token refreshed")
            return new

    # ---------------------------------------------------------- sign-out

    def sign_out(self, retries: int = 3) -> tuple[bool, bool]:
        """Revoke, then delete tokens. Returns (was_signed_in, revocation_confirmed)."""
        tokens = store.load_tokens()
        profile = store.load_profile()
        if not tokens:
            return False, False
        revoked = False
        if profile:
            delay = 1.0
            for attempt in range(retries):
                try:
                    with self._http_factory() as http:
                        endpoint = self._discover(http)["revocation_endpoint"]
                        resp = http.post(
                            endpoint,
                            data={
                                "token": tokens.refresh_token,
                                "token_type_hint": "refresh_token",
                                "client_id": profile.client_id,
                            },
                        )
                    if resp.status_code == 200:
                        revoked = True
                        break
                    if resp.status_code < 500:
                        break  # a 4xx will not get better by retrying
                except (httpx.HTTPError, TemporaryAuthError, KeyError):
                    pass
                if attempt < retries - 1:
                    self._sleep(delay)
                    delay *= 2
        store.delete_tokens()
        log.info("Signed out; tokens deleted; revocation confirmed: %s", revoked)
        return True, revoked
