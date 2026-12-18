import json

import httpx
import pytest

from parachute import config, net
from parachute.auth import siwc, store
from parachute.providers import base
from parachute.providers.base import Done, ProviderError, TextDelta
from parachute.providers.chatgpt import ChatGPTProvider
from parachute.providers.local import LocalProvider
from parachute.providers.openai_key import ApiKeyProvider
from parachute.providers.responses import stream_responses
from parachute.providers.select import choose
from tests.fake_openai import FakeListener, FakeOpenAI, ok_reply


def sse(*events) -> bytes:
    return b"".join(f"event: {e.get('type','')}\ndata: {json.dumps(e)}\n\n".encode() for e in events)


HELLO = sse(
    {"type": "response.created"},
    {"type": "response.output_text.delta", "delta": "Hello"},
    {"type": "response.output_text.delta", "delta": ", world!"},
    {"type": "response.completed", "response": {"output": [{"type": "message"}]}},
)


def mock_client(handler):
    return net.client(transport=httpx.MockTransport(handler))


def run(events_iter):
    return list(events_iter)


def test_stream_text_and_completed():
    events = run(stream_responses(mock_client(lambda r: httpx.Response(200, content=HELLO)), "https://api.openai.com/v1/responses", {}, {}))
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["Hello", ", world!"]
    assert isinstance(events[-1], Done) and events[-1].text == "Hello, world!"


def test_stream_without_completed_is_retryable_failure():
    body = sse({"type": "response.output_text.delta", "delta": "Hel"})
    with pytest.raises(ProviderError) as e:
        run(stream_responses(mock_client(lambda r: httpx.Response(200, content=body)), "https://api.openai.com/v1/responses", {}, {}))
    assert e.value.retryable


def test_usage_limit_after_stream_started_is_plain_and_stops():
    body = sse(
        {"type": "response.output_text.delta", "delta": "x"},
        {"type": "response.failed", "response": {"error": {"code": "subscription_sharing_usage_limit_exceeded"}}},
    )
    with pytest.raises(ProviderError) as e:
        run(stream_responses(mock_client(lambda r: httpx.Response(200, content=body)), "https://api.openai.com/v1/responses", {}, {}))
    assert "usage limit" in e.value.message and "Settings > Usage" in e.value.message
    assert e.value.stop_provider and not e.value.retryable


@pytest.mark.parametrize(
    "status, code, retryable",
    [
        (429, "subscription_sharing_usage_limit_exceeded", False),
        (503, "subscription_sharing_usage_unavailable", True),
        (503, "", True),
        (403, "subscription_sharing_user_not_eligible", False),
        (400, "subscription_sharing_unsupported_capability", False),
    ],
)
def test_http_errors_before_stream(status, code, retryable):
    def handler(r):
        return httpx.Response(status, json={"error": {"code": code, "param": "temperature"}} if code else {"detail": "busy"})

    with pytest.raises(ProviderError) as e:
        run(stream_responses(mock_client(handler), "https://api.openai.com/v1/responses", {}, {}))
    assert e.value.retryable is retryable
    if code == "subscription_sharing_unsupported_capability":
        assert "temperature" in e.value.message


def test_network_guard_blocks_other_hosts():
    with net.client() as http, pytest.raises(net.BlockedHostError):
        http.get("https://example.com/")


# ---------------------------------------------------------------- ChatGPT


@pytest.fixture
def signed_in():
    fake = FakeOpenAI()
    listener = FakeListener(fake, ok_reply())
    auth = siwc.ChatGPTAuth(http_factory=fake.client_factory(), open_browser=listener.browser,
                            clock=lambda: fake.now, sleep=lambda s: None)
    auth.sign_in(listener_factory=listener.factory)
    return fake, auth


def test_chatgpt_request_shape(signed_in):
    fake, auth = signed_in
    seen = []

    def responses(request):
        seen.append(request)
        return httpx.Response(200, content=HELLO)

    fake.responses_handler = responses
    p = ChatGPTProvider(auth, http_factory=fake.client_factory())
    done = p.complete(instructions="Be brief.", input=[{"role": "user", "content": "hi"}])
    assert done.text == "Hello, world!"
    body = json.loads(seen[0].content)
    assert body == {"model": "gpt-test", "input": [{"role": "user", "content": "hi"}],
                    "store": False, "stream": True, "instructions": "Be brief."}
    assert seen[0].headers["authorization"] == "Bearer access-1"


def test_chatgpt_lists_only_visible_models(signed_in):
    fake, auth = signed_in
    assert ChatGPTProvider(auth, http_factory=fake.client_factory()).list_models() == ["gpt-test"]


def test_chatgpt_401_forces_one_refresh(signed_in):
    fake, auth = signed_in
    calls = []

    def responses(request):
        calls.append(request.headers["authorization"])
        if len(calls) == 1:
            return httpx.Response(401, json={"error": {"code": "subscription_sharing_invalid_user"}})
        return httpx.Response(200, content=HELLO)

    fake.responses_handler = responses
    p = ChatGPTProvider(auth, model="gpt-test", http_factory=fake.client_factory())
    assert p.complete(instructions="", input=[{"role": "user", "content": "hi"}]).text == "Hello, world!"
    assert calls == ["Bearer access-1", "Bearer access-2"]


def test_chatgpt_usage_limit_stops_provider(signed_in):
    fake, auth = signed_in
    n = []

    def responses(request):
        n.append(1)
        return httpx.Response(429, json={"error": {"code": "subscription_sharing_usage_limit_exceeded"}})

    fake.responses_handler = responses
    p = ChatGPTProvider(auth, model="gpt-test", http_factory=fake.client_factory())
    for _ in range(2):
        with pytest.raises(ProviderError, match="usage limit"):
            p.complete(instructions="", input=[{"role": "user", "content": "hi"}])
    assert len(n) == 1  # second call never left the PC


def test_chatgpt_expired_sign_in_message(signed_in):
    fake, auth = signed_in
    fake.refresh_error = (400, "refresh_token_expired")
    fake.now += 5000
    p = ChatGPTProvider(auth, model="gpt-test", http_factory=fake.client_factory())
    with pytest.raises(ProviderError, match="python -m parachute signin"):
        p.complete(instructions="", input=[{"role": "user", "content": "hi"}])


# --------------------------------------------------------- fallbacks / select


def test_choose_auto_prefers_chatgpt(signed_in):
    _, auth = signed_in
    assert isinstance(choose(config.Config(), auth).provider, ChatGPTProvider)


def test_choose_auto_falls_back_to_api_key_with_note(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-1234567890")
    cfg = config.from_dict({"provider": {"model": "gpt-test"}})
    c = choose(cfg, siwc.ChatGPTAuth())
    assert isinstance(c.provider, ApiKeyProvider)
    assert "Not signed in to ChatGPT" in c.note and "API key" in c.note


def test_choose_auto_api_key_needs_model(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-1234567890")
    with pytest.raises(ProviderError, match="model"):
        choose(config.Config(), siwc.ChatGPTAuth())


def test_choose_auto_local(monkeypatch):
    cfg = config.from_dict({"provider": {"base_url": "http://127.0.0.1:11434/v1", "model": "llama3"}})
    c = choose(cfg, siwc.ChatGPTAuth())
    assert isinstance(c.provider, LocalProvider) and "local server" in c.note


def test_choose_nothing_available_explains():
    with pytest.raises(ProviderError) as e:
        choose(config.Config(), siwc.ChatGPTAuth())
    for hint in ("signin", "OPENAI_API_KEY", "base_url"):
        assert hint in e.value.message


def test_choose_chatgpt_only_when_not_signed_in():
    cfg = config.from_dict({"provider": {"kind": "chatgpt"}})
    with pytest.raises(ProviderError, match="signin"):
        choose(cfg, siwc.ChatGPTAuth())


def test_api_key_provider_request(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-1234567890")
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, content=HELLO)

    p = ApiKeyProvider("gpt-test", http_factory=lambda **k: mock_client(handler))
    assert p.complete(instructions="", input=[{"role": "user", "content": "hi"}]).text == "Hello, world!"
    assert seen[0].headers["authorization"] == "Bearer sk-test-1234567890"
    assert str(seen[0].url) == "https://api.openai.com/v1/responses"


def test_local_provider_chat_completions():
    seen = []

    def handler(request):
        seen.append(request)
        chunks = [{"choices": [{"delta": {"content": "Hi"}}]}, {"choices": [{"delta": {"content": " there"}}]}]
        body = b"".join(f"data: {json.dumps(c)}\n\n".encode() for c in chunks) + b"data: [DONE]\n\n"
        return httpx.Response(200, content=body)

    p = LocalProvider("http://127.0.0.1:11434/v1", "llama3", http_factory=lambda **k: mock_client(handler))
    done = p.complete(instructions="Be brief.", input=[{"role": "user", "content": "hi"}])
    assert done.text == "Hi there"
    assert str(seen[0].url) == "http://127.0.0.1:11434/v1/chat/completions"
    assert json.loads(seen[0].content)["messages"][0] == {"role": "system", "content": "Be brief."}


def test_with_retries_backoff():
    sleeps, calls = [], []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise ProviderError("busy", retryable=True)
        return "ok"

    assert base.with_retries(flaky, max_retries=5, sleep=sleeps.append) == "ok"
    assert len(sleeps) == 2 and sleeps[1] > sleeps[0] * 0.9


def test_with_retries_gives_up():
    def always():
        raise ProviderError("busy", retryable=True)

    with pytest.raises(ProviderError):
        base.with_retries(always, max_retries=2, sleep=lambda s: None)
