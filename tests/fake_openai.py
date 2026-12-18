"""A fake auth.openai.com / api.openai.com for tests, built on httpx.MockTransport."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from parachute import net
from parachute.auth import siwc

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "test-key"


def jwks() -> dict:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
    jwk.update(kid=KID, use="sig", alg="RS256")
    return {"keys": [jwk]}


class FakeOpenAI:
    def __init__(self):
        self.now = 1_000_000.0
        self.sub = "user-sub-1"
        self.email = "user@example.com"
        self.issued_client = "oaiapp_test123"
        self.nonce = ""
        self.challenge = ""
        self.requests: list[httpx.Request] = []
        self.token_calls: list[dict] = []
        self.revoke_calls: list[dict] = []
        self.revoke_status = 200
        self.refresh_error: tuple[int, str] | None = None
        self.grant_scope = siwc.SCOPES
        self.id_overrides: dict = {}
        self.access_counter = 0
        self.responses_handler = None
        self.models = {"models": [{"slug": "gpt-test", "display_name": "GPT Test", "visibility": "list"},
                                  {"slug": "hidden", "visibility": "hide"}]}

    # --- tokens -----------------------------------------------------------
    def id_token(self, aud: str, nonce: str | None) -> str:
        claims = {"iss": siwc.ISSUER, "aud": aud, "sub": self.sub, "email": self.email,
                  "iat": int(time.time()), "exp": int(time.time()) + 3600}
        if nonce is not None:
            claims["nonce"] = nonce
        claims.update(self.id_overrides)
        return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": KID})

    def _new_access(self) -> str:
        self.access_counter += 1
        return f"access-{self.access_counter}"

    # --- transport -----------------------------------------------------------
    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if url == siwc.DISCOVERY_URL:
            return httpx.Response(200, json={
                "issuer": siwc.ISSUER,
                "jwks_uri": "https://auth.openai.com/.well-known/jwks.json",
                "revocation_endpoint": "https://auth.openai.com/api/accounts/oauth/revoke",
            })
        if url == "https://auth.openai.com/.well-known/jwks.json":
            return httpx.Response(200, json=jwks())
        if url == siwc.TOKEN_URL:
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.token_calls.append(form)
            if form["grant_type"] == "authorization_code":
                verifier = form["code_verifier"].encode()
                expected = base64.urlsafe_b64encode(hashlib.sha256(verifier).digest()).rstrip(b"=").decode()
                if expected != self.challenge or form["code"] != "the-code":
                    return httpx.Response(400, json={"error": "invalid_grant"})
                return httpx.Response(200, json={
                    "access_token": self._new_access(), "refresh_token": "refresh-1",
                    "id_token": self.id_token(form["client_id"], self.nonce),
                    "token_type": "Bearer", "expires_in": 3600, "scope": self.grant_scope,
                })
            if form["grant_type"] == "refresh_token":
                if self.refresh_error:
                    status, code = self.refresh_error
                    return httpx.Response(status, json={"error": code})
                n = self.access_counter + 1
                return httpx.Response(200, json={
                    "access_token": self._new_access(), "refresh_token": f"refresh-{n}",
                    "token_type": "Bearer", "expires_in": 3600, "scope": self.grant_scope,
                })
        if url == "https://auth.openai.com/api/accounts/oauth/revoke":
            self.revoke_calls.append({k: v[0] for k, v in parse_qs(request.content.decode()).items()})
            return httpx.Response(self.revoke_status)
        if url == "https://api.openai.com/v1/models":
            return httpx.Response(200, json=self.models)
        if url == "https://api.openai.com/v1/responses" and self.responses_handler:
            return self.responses_handler(request)
        return httpx.Response(404)

    def client_factory(self):
        def make(**kwargs):
            kwargs.pop("timeout", None)
            return net.client(transport=httpx.MockTransport(self.handler))
        return make


class FakeListener:
    """Replaces the loopback server: answers with whatever `reply` builds."""

    def __init__(self, fake: FakeOpenAI, reply):
        self.fake = fake
        self.reply = reply
        self.redirect_uri = "http://127.0.0.1:1455/auth/callback"
        self.url = ""

    def factory(self, port):
        return self

    def browser(self, url: str) -> bool:
        self.url = url
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        self.fake.nonce = q["nonce"]
        self.fake.challenge = q["code_challenge"]
        self.query = q
        return True

    def wait(self, timeout):
        return self.reply(self.query)

    def close(self):
        pass


def ok_reply(client_id="oaiapp_test123"):
    def reply(q):
        r = {"code": "the-code", "state": q["state"], "scope": siwc.SCOPES}
        if client_id:
            r["client_id"] = client_id
        return r
    return reply
