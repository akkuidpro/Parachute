"""Fallback: OpenAI API billed to OPENAI_API_KEY (read from the environment only)."""

from __future__ import annotations

import os
from typing import Any, Callable, Iterator

import httpx

from parachute import net
from parachute.providers.base import Event, Provider, ProviderError
from parachute.providers.responses import error_from, stream_responses

API_BASE = "https://api.openai.com/v1"
ENV_VAR = "OPENAI_API_KEY"


def key_and_source() -> tuple[str, str]:
    """The API key and where it came from. The environment variable wins."""
    env = os.environ.get(ENV_VAR, "").strip()
    if env:
        return env, f"the {ENV_VAR} environment variable"
    from parachute.auth import store

    try:
        stored = store.load_api_key().strip()
    except store.StoreError:
        stored = ""
    return (stored, "Windows Credential Manager") if stored else ("", "")


def key_from_env() -> str:
    return key_and_source()[0]


class ApiKeyProvider(Provider):
    name = "api_key"

    def __init__(self, model: str, http_factory: Callable[[], httpx.Client] = net.client):
        if not key_from_env():
            raise ProviderError(f"No OpenAI API key. Run: python -m parachute apikey set   (or set {ENV_VAR}).")
        if not model:
            raise ProviderError('Using an OpenAI API key needs a model name: set [provider] model in config.toml.')
        self.model = model
        self._http_factory = http_factory

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {key_from_env()}"}

    def describe(self) -> str:
        return f"OpenAI API key from {key_and_source()[1]}, model {self.model}"

    def list_models(self) -> list[str]:
        with self._http_factory() as http:
            try:
                resp = http.get(f"{API_BASE}/models", headers=self._headers())
            except httpx.HTTPError as e:
                raise ProviderError(f"Could not reach OpenAI ({e.__class__.__name__}).", retryable=True) from None
        if resp.status_code != 200:
            raise error_from("", resp.status_code)
        return sorted(m["id"] for m in resp.json().get("data", []))

    def stream(self, *, instructions: str, input: list[dict[str, Any]], tools=None) -> Iterator[Event]:
        body: dict[str, Any] = {"model": self.model, "input": input, "store": False, "stream": True}
        if instructions:
            body["instructions"] = instructions
        if tools:
            body["tools"] = tools
        with self._http_factory() as http:
            yield from stream_responses(http, f"{API_BASE}/responses", self._headers(), body)
