"""Credential storage in Windows Credential Manager (through `keyring`).

Nothing here ever touches a file. Three records live under the service name
"Parachute":

  host_id   stable ext_agent_host_id (urn:uuid:...), kept on sign-out
  profile   JSON: issued client_id, account sub and email, kept on sign-out
  tokens    JSON: access, refresh and ID tokens, expiry, granted scopes
  openai_api_key   optional OpenAI API key (set with `parachute apikey set`)

Windows limits one credential to 2560 bytes, and JWTs are larger than that,
so the token record is split into chunks. A new token set is written under a
new generation and only then made current, so a crash mid-write never leaves
a half-written token set behind.
"""

from __future__ import annotations

import json
import threading
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

import keyring
from keyring.errors import KeyringError, PasswordDeleteError

SERVICE = "Parachute"
CHUNK_CHARS = 1000  # Credential Manager stores UTF-16; 2560 bytes ~ 1280 chars

_lock = threading.RLock()


class StoreError(RuntimeError):
    pass


@dataclass
class Profile:
    client_id: str  # issued oaiapp_... id, never dynamic_agent_client
    sub: str
    email: str = ""


@dataclass
class TokenSet:
    access_token: str
    refresh_token: str
    id_token: str
    expires_at: float  # unix seconds
    scope: list[str] = field(default_factory=list)
    earliest_refresh_at: float = 0.0

    def to_json(self) -> str:
        return json.dumps(asdict(self), separators=(",", ":"))

    @classmethod
    def from_json(cls, text: str) -> "TokenSet":
        return cls(**json.loads(text))


def _get(key: str) -> str | None:
    try:
        return keyring.get_password(SERVICE, key)
    except KeyringError as e:
        raise StoreError(f"Windows Credential Manager could not be read: {e.__class__.__name__}") from None


def _set(key: str, value: str) -> None:
    try:
        keyring.set_password(SERVICE, key, value)
    except KeyringError as e:
        raise StoreError(f"Windows Credential Manager could not be written: {e.__class__.__name__}") from None


def _delete(key: str) -> None:
    try:
        keyring.delete_password(SERVICE, key)
    except PasswordDeleteError:
        pass
    except KeyringError as e:
        raise StoreError(f"Windows Credential Manager entry could not be deleted: {e.__class__.__name__}") from None


def host_id() -> str:
    """Return the stable host id, creating it once per PC."""
    with _lock:
        value = _get("host_id")
        if not value:
            value = f"urn:uuid:{uuid.uuid4()}"
            _set("host_id", value)
        return value


def load_profile() -> Profile | None:
    raw = _get("profile")
    return Profile(**json.loads(raw)) if raw else None


def save_profile(profile: Profile) -> None:
    if profile.client_id == "dynamic_agent_client":
        raise StoreError("Refusing to save dynamic_agent_client as the issued client id.")
    _set("profile", json.dumps(asdict(profile)))


def delete_profile() -> None:
    _delete("profile")


def load_api_key() -> str:
    return _get("openai_api_key") or ""


def save_api_key(key: str) -> None:
    _set("openai_api_key", key)


def delete_api_key() -> None:
    _delete("openai_api_key")


def _pointer() -> dict[str, Any] | None:
    raw = _get("tokens")
    return json.loads(raw) if raw else None


def load_tokens() -> TokenSet | None:
    with _lock:
        ptr = _pointer()
        if not ptr:
            return None
        parts = []
        for i in range(ptr["count"]):
            part = _get(f"tokens.{ptr['gen']}.{i}")
            if part is None:
                raise StoreError("Stored sign-in is incomplete. Run: python -m parachute signin")
            parts.append(part)
        return TokenSet.from_json("".join(parts))


def save_tokens(tokens: TokenSet) -> None:
    with _lock:
        old = _pointer()
        gen = (old["gen"] + 1) if old else 1
        data = tokens.to_json()
        chunks = [data[i : i + CHUNK_CHARS] for i in range(0, len(data), CHUNK_CHARS)]
        for i, chunk in enumerate(chunks):
            _set(f"tokens.{gen}.{i}", chunk)
        _set("tokens", json.dumps({"gen": gen, "count": len(chunks)}))
        if old:
            _delete_generation(old)


def _delete_generation(ptr: dict[str, Any]) -> None:
    for i in range(ptr["count"]):
        _delete(f"tokens.{ptr['gen']}.{i}")


def delete_tokens() -> None:
    """Remove access, refresh and ID tokens. Keeps host_id and profile."""
    with _lock:
        ptr = _pointer()
        if ptr:
            _delete_generation(ptr)
        _delete("tokens")
