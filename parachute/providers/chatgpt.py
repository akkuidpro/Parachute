"""Model calls billed to the user's ChatGPT plan (Sign in with ChatGPT)."""

from __future__ import annotations

from typing import Any, Callable, Iterator

import httpx

from parachute import net
from parachute.auth.siwc import AuthError, ChatGPTAuth, SignInRequired, TemporaryAuthError
from parachute.providers.base import Event, Provider, ProviderError
from parachute.providers.responses import error_from, stream_responses

API_BASE = "https://api.openai.com/v1"


class ChatGPTProvider(Provider):
    name = "chatgpt"

    def __init__(self, auth: ChatGPTAuth, model: str = "", http_factory: Callable[[], httpx.Client] = net.client):
        self.auth = auth
        self._model = model
        self._http_factory = http_factory
        self._stopped: ProviderError | None = None

    def _token(self, *, force_refresh: bool = False) -> str:
        try:
            if force_refresh:
                return self.auth.refresh(force=True).access_token
            return self.auth.access_token()
        except TemporaryAuthError as e:
            raise ProviderError(e.args[0], retryable=True, code="auth_temporary") from None
        except SignInRequired as e:
            raise ProviderError(e.args[0], code="signin_required") from None
        except AuthError as e:
            raise ProviderError(e.args[0], code="auth") from None

    @property
    def model(self) -> str:
        if not self._model:
            models = self.list_models()
            if not models:
                raise ProviderError("Your ChatGPT account lists no models for apps. Set [provider] model.")
            self._model = models[0]
        return self._model

    def describe(self) -> str:
        email = self.auth.status().email
        return f"ChatGPT plan ({email or 'signed in'}), model {self._model or 'auto'}"

    def list_models(self) -> list[str]:
        with self._http_factory() as http:
            try:
                resp = http.get(f"{API_BASE}/models", headers={"Authorization": f"Bearer {self._token()}"})
            except httpx.HTTPError as e:
                raise ProviderError(f"Could not reach OpenAI ({e.__class__.__name__}).", retryable=True) from None
        if resp.status_code != 200:
            raise error_from("", resp.status_code)
        data = resp.json()
        # Keep the server's order; only entries meant to be listed.
        return [m["slug"] for m in data.get("models", []) if m.get("visibility") == "list" and m.get("slug")]

    def stream(self, *, instructions: str, input: list[dict[str, Any]], tools=None) -> Iterator[Event]:
        if self._stopped:
            raise self._stopped
        body: dict[str, Any] = {"model": self.model, "input": input, "store": False, "stream": True}
        if instructions:
            body["instructions"] = instructions
        if tools:
            body["tools"] = tools
        refreshed = False
        while True:
            headers = {"Authorization": f"Bearer {self._token(force_refresh=refreshed)}"}
            try:
                with self._http_factory() as http:
                    yield from stream_responses(http, f"{API_BASE}/responses", headers, body)
                return
            except ProviderError as e:
                # One forced refresh on an auth rejection; the docs say to ask for
                # a new sign-in only after a terminal refresh error.
                if not refreshed and e.code in {"http_401", "subscription_sharing_invalid_user"}:
                    refreshed = True
                    continue
                if e.stop_provider:
                    self._stopped = e
                raise
