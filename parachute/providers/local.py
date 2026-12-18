"""Local OpenAI-compatible server (Ollama, LM Studio, llama.cpp) via /chat/completions."""

from __future__ import annotations

import json
from typing import Any, Callable, Iterator

import httpx

from parachute import net
from parachute.providers.base import Done, Event, Provider, ProviderError, TextDelta
from parachute.providers.responses import iter_sse


def _to_chat_messages(instructions: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []
    if instructions:
        messages.append({"role": "system", "content": instructions})
    for item in items:
        role = item.get("role", "user")
        content = item.get("content", "")
        if isinstance(content, list):  # Responses-style parts -> chat-completions parts
            parts = []
            for p in content:
                if not isinstance(p, dict):
                    continue
                if p.get("type") in {"input_text", "text"}:
                    parts.append({"type": "text", "text": p.get("text", "")})
                elif p.get("type") in {"input_image", "image"}:
                    parts.append({"type": "image_url", "image_url": {"url": p.get("image_url") or p.get("url")}})
            content = parts
        messages.append({"role": "system" if role == "developer" else role, "content": content})
    return messages


class LocalProvider(Provider):
    name = "local"

    def __init__(self, base_url: str, model: str, http_factory: Callable[..., httpx.Client] = net.client):
        if not base_url:
            raise ProviderError("No local server set: [provider] base_url is empty.")
        if not model:
            raise ProviderError("A local server needs a model name: set [provider] model in config.toml.")
        self.base_url = base_url.rstrip("/")
        self.model = model
        net.allow_local_server(base_url)
        self._http_factory = http_factory

    def describe(self) -> str:
        return f"Local server {self.base_url}, model {self.model}"

    def list_models(self) -> list[str]:
        with self._http_factory() as http:
            try:
                resp = http.get(f"{self.base_url}/models")
            except httpx.HTTPError as e:
                raise ProviderError(f"Local server not reachable at {self.base_url} ({e.__class__.__name__}).") from None
        if resp.status_code != 200:
            raise ProviderError(f"Local server answered HTTP {resp.status_code} for /models.")
        return sorted(m.get("id", "") for m in resp.json().get("data", []))

    def stream(self, *, instructions: str, input: list[dict[str, Any]], tools=None) -> Iterator[Event]:
        body: dict[str, Any] = {"model": self.model, "messages": _to_chat_messages(instructions, input), "stream": True}
        parts: list[str] = []
        try:
            with self._http_factory(timeout=120.0) as http:
                with http.stream("POST", f"{self.base_url}/chat/completions", json=body) as resp:
                    if resp.status_code != 200:
                        text = resp.read().decode("utf-8", "replace")[:200]
                        raise ProviderError(
                            f"Local server answered HTTP {resp.status_code}: {text}", retryable=resp.status_code >= 500
                        )
                    for chunk in iter_sse(resp):
                        for choice in chunk.get("choices", []):
                            delta = (choice.get("delta") or {}).get("content") or ""
                            if delta:
                                parts.append(delta)
                                yield TextDelta(delta)
        except httpx.HTTPError as e:
            raise ProviderError(
                f"Local server not reachable at {self.base_url} ({e.__class__.__name__}).", retryable=True
            ) from None
        yield Done(text="".join(parts))
