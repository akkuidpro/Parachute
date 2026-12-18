"""Pick the model provider from config and what is available."""

from __future__ import annotations

from dataclasses import dataclass

from parachute.auth.siwc import ChatGPTAuth
from parachute.auth.store import StoreError
from parachute.config import Config
from parachute.providers.base import Provider, ProviderError
from parachute.providers.chatgpt import ChatGPTProvider
from parachute.providers.codex import CodexError, CodexProvider
from parachute.providers.local import LocalProvider
from parachute.providers.openai_key import ENV_VAR, ApiKeyProvider, key_from_env


@dataclass
class Choice:
    provider: Provider
    note: str = ""  # plain explanation when a fallback was used


def _chatgpt_ready(auth: ChatGPTAuth) -> tuple[bool, str]:
    try:
        st = auth.status()
    except StoreError as e:
        return False, str(e)
    if not st.signed_in:
        return False, "Not signed in to ChatGPT."
    if not st.plan_usage_enabled:
        return False, "Signed in to ChatGPT, but plan usage was not allowed for Parachute."
    return True, ""


def choose(cfg: Config, auth: ChatGPTAuth) -> Choice:
    from parachute.providers import codex as codex_mod

    codex_mod.WEB_SEARCH = bool(cfg.privacy.web_search)
    p = cfg.provider
    if p.kind == "chatgpt":
        ok, why = _chatgpt_ready(auth)
        if not ok:
            raise ProviderError(f"{why} Run: python -m parachute signin")
        return Choice(ChatGPTProvider(auth, p.model))
    if p.kind == "codex":
        provider = CodexProvider(p.model, p.codex_path)
        if not provider.account().signed_in:
            provider.close()
            raise ProviderError("Not signed in to ChatGPT through Codex. Run: python -m parachute signin")
        return Choice(provider)
    if p.kind == "api_key":
        return Choice(ApiKeyProvider(p.model))
    if p.kind == "local":
        return Choice(LocalProvider(p.base_url, p.model))

    # auto: ChatGPT plan (direct, then Codex), then the API key, then the local server.
    ok, why = _chatgpt_ready(auth)
    if ok:
        return Choice(ChatGPTProvider(auth, p.model))
    try:
        codex = CodexProvider(p.model, p.codex_path)
        if codex.account().signed_in:
            return Choice(codex)
        codex.close()
        why = "Not signed in to ChatGPT."
    except CodexError:
        pass
    if key_from_env():
        return Choice(ApiKeyProvider(p.model), note=f"{why} Using your OpenAI API key instead.")
    if p.base_url:
        return Choice(LocalProvider(p.base_url, p.model), note=f"{why} Using the local server instead.")
    raise ProviderError(
        f"{why} No fallback is set up either. Do one of these: "
        f"run `python -m parachute signin`, run `python -m parachute apikey set` (or set {ENV_VAR}), "
        "or set [provider] base_url to a local server."
    )
