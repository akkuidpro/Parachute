"""Streaming client for the OpenAI Responses API (ChatGPT sign-in and API key)."""

from __future__ import annotations

import json
from typing import Any, Iterator

import httpx

from parachute.providers.base import Done, Event, ProviderError, TextDelta

USAGE_LINK = "ChatGPT > Settings > Usage"

# Plain messages for the error codes in
# https://developers.openai.com/siwc/token-sharing-open-source/errors-and-recovery
PLAN_ERRORS: dict[str, tuple[str, bool, bool]] = {
    # code: (message, retryable, stop_provider)
    "subscription_sharing_usage_limit_exceeded": (
        f"You have reached your ChatGPT plan's usage limit for apps. See {USAGE_LINK}. "
        'Parachute will not send more ChatGPT requests until you restart it. You can set [provider] kind = "api_key" '
        "or use a local server meanwhile.",
        False,
        True,
    ),
    "subscription_sharing_usage_unavailable": ("ChatGPT plan usage is temporarily unavailable. Retrying.", True, False),
    "subscription_sharing_user_unavailable": ("Your ChatGPT account is temporarily unavailable. Retrying.", True, False),
    "subscription_sharing_user_not_eligible": (
        "Your ChatGPT account or plan cannot be used by apps like Parachute. Use OPENAI_API_KEY or a local server instead.",
        False,
        True,
    ),
    "subscription_sharing_unsupported_capability": (
        "The model refused part of this request as unsupported with ChatGPT plan usage",
        False,
        False,
    ),
    "subscription_sharing_route_not_supported": ("This request type is not supported with ChatGPT plan usage.", False, False),
    "subscription_sharing_invalid_user": ("OpenAI did not accept your ChatGPT sign-in.", False, False),
    "chatpass_v2_scope_not_authorized": (
        "Parachute's ChatGPT permission is not set up correctly. Run: python -m parachute signin --new-account",
        False,
        True,
    ),
    "chatpass_v2_invalid_authorization_context": (
        "Parachute's ChatGPT permission is not set up correctly. Run: python -m parachute signin --new-account",
        False,
        True,
    ),
}

API_ERRORS: dict[str, tuple[str, bool]] = {
    "insufficient_quota": ("Your OpenAI API account is out of credit. Check billing at platform.openai.com.", False),
    "rate_limit_exceeded": ("OpenAI rate limit reached. Retrying.", True),
    "invalid_api_key": ("OPENAI_API_KEY was rejected by OpenAI. Check the key.", False),
    "model_not_found": ("That model is not available to this account. Check [provider] model.", False),
}


def error_from(code: str, status: int, param: str = "", detail: str = "") -> ProviderError:
    if code in PLAN_ERRORS:
        msg, retry, stop = PLAN_ERRORS[code]
        if code == "subscription_sharing_unsupported_capability" and param:
            msg = f"{msg} (field: {param})."
        elif code == "subscription_sharing_unsupported_capability":
            msg += "."
        return ProviderError(msg, retryable=retry, code=code, stop_provider=stop)
    if code in API_ERRORS:
        msg, retry = API_ERRORS[code]
        return ProviderError(msg, retryable=retry, code=code)
    if status == 401:
        return ProviderError("OpenAI did not accept the credentials (HTTP 401).", code=code or "http_401")
    if status == 403:
        extra = f": {detail}" if detail else ""
        return ProviderError(f"OpenAI blocked this request (HTTP 403{extra}).", code=code or "http_403")
    if status == 429:
        return ProviderError("Too many requests to OpenAI. Retrying.", retryable=True, code=code or "http_429")
    if status >= 500:
        return ProviderError(f"OpenAI is having trouble (HTTP {status}). Retrying.", retryable=True, code=code or f"http_{status}")
    label = code or f"HTTP {status}"
    return ProviderError(f"The model request failed ({label}{': ' + detail if detail else ''}).", code=code)


def _parse_error_body(resp: httpx.Response) -> tuple[str, str, str]:
    try:
        body = json.loads(resp.read() or b"{}")
    except ValueError:
        return "", "", ""
    err = body.get("error") if isinstance(body, dict) else None
    if isinstance(err, dict):
        return str(err.get("code") or ""), str(err.get("param") or ""), str(err.get("message") or "")[:200]
    detail = body.get("detail") if isinstance(body, dict) else ""
    return "", "", str(detail or "")[:200]


def iter_sse(resp: httpx.Response) -> Iterator[dict[str, Any]]:
    data_lines: list[str] = []
    for line in resp.iter_lines():
        if line == "":
            if data_lines:
                payload = "\n".join(data_lines)
                data_lines = []
                if payload.strip() == "[DONE]":
                    return
                try:
                    yield json.loads(payload)
                except ValueError:
                    continue
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    if data_lines:
        payload = "\n".join(data_lines)
        if payload.strip() != "[DONE]":
            try:
                yield json.loads(payload)
            except ValueError:
                pass


def stream_responses(http: httpx.Client, url: str, headers: dict[str, str], body: dict[str, Any]) -> Iterator[Event]:
    parts: list[str] = []
    try:
        with http.stream("POST", url, headers=headers, json=body) as resp:
            if resp.status_code != 200:
                code, param, detail = _parse_error_body(resp)
                raise error_from(code, resp.status_code, param, detail)
            for event in iter_sse(resp):
                kind = event.get("type", "")
                if kind == "response.output_text.delta":
                    delta = event.get("delta", "")
                    parts.append(delta)
                    yield TextDelta(delta)
                elif kind == "response.completed":
                    output = (event.get("response") or {}).get("output") or []
                    yield Done(text="".join(parts), output=output)
                    return
                elif kind == "response.failed":
                    err = (event.get("response") or {}).get("error") or {}
                    raise error_from(str(err.get("code") or ""), 200, str(err.get("param") or ""), str(err.get("message") or ""))
                elif kind == "response.incomplete":
                    reason = ((event.get("response") or {}).get("incomplete_details") or {}).get("reason", "unknown")
                    raise ProviderError(f"The model stopped before finishing ({reason}).", code="incomplete")
                elif kind == "error":
                    err = event.get("error") if isinstance(event.get("error"), dict) else event
                    raise error_from(str(err.get("code") or ""), 200, str(err.get("param") or ""), str(err.get("message") or ""))
    except httpx.HTTPError as e:
        raise ProviderError(f"Lost the connection to OpenAI ({e.__class__.__name__}). Retrying.", retryable=True, code="network") from None
    raise ProviderError("The model reply ended before it was complete. Retrying.", retryable=True, code="stream_cut")
