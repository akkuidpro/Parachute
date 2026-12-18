import json
import os
from pathlib import Path

import pytest

from parachute import cli, config, paths
from parachute.auth import siwc
from parachute.providers import codex
from parachute.providers.base import ProviderError, TextDelta
from parachute.providers.select import choose


def fake_state():
    p = Path(os.environ["FAKE_CODEX_STATE"])
    return json.loads(p.read_text()) if p.exists() else {}


def set_state(**kw):
    s = fake_state()
    s.update(kw)
    Path(os.environ["FAKE_CODEX_STATE"]).write_text(json.dumps(s))


def server():
    return codex.CodexServer(codex.find_codex())


def test_uses_own_codex_home_with_safe_config(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-leak-123456")
    with server() as s:
        assert codex.read_account(s).signed_in is False
    st = fake_state()
    assert st["codex_home"] == str(paths.codex_home())
    assert st["saw_api_key"] is False
    cfg = (paths.codex_home() / "config.toml").read_text()
    for line in ('cli_auth_credentials_store = "keyring"', 'forced_login_method = "chatgpt"',
                 "check_for_update_on_startup = false", 'web_search = "disabled"', 'persistence = "none"',
                 "shell_tool = false", 'metrics_exporter = "none"'):
        assert line in cfg
    init = fake_state()["calls"][0]
    assert init["method"] == "initialize" and init["params"]["clientInfo"]["name"] == "parachute"


def test_login_opens_openai_page_and_completes():
    opened = []
    with server() as s:
        acct = codex.login(s, open_browser=opened.append)
    assert opened == ["https://auth.openai.com/oauth/authorize?x=1"]
    assert acct.signed_in and acct.email == "me@example.com" and acct.plan == "plus"


def test_login_refuses_unexpected_address():
    set_state(auth_url="https://evil.example/login")
    with server() as s, pytest.raises(codex.CodexError, match="unexpected sign-in address"):
        codex.login(s, open_browser=lambda u: True)


def test_login_failure_reported():
    set_state(login_fails=True)
    with server() as s, pytest.raises(codex.CodexError, match="did not finish"):
        codex.login(s, open_browser=lambda u: True)


def test_vision_models_default_first_hidden_dropped():
    with server() as s:
        assert [m["model"] for m in codex.vision_models(s)] == ["vision-a", "vision-b"]


def test_provider_streams_reply_with_safe_thread():
    set_state(signed_in=True)
    p = codex.CodexProvider()
    try:
        events = list(p.stream(instructions="Be brief.", input=[{"role": "user", "content": "hi"}]))
    finally:
        p.close()
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["Hello", ", world!"]
    assert events[-1].text == "Hello, world!"
    calls = {c["method"]: c["params"] for c in fake_state()["calls"]}
    t = calls["thread/start"]
    assert t["model"] == "vision-a" and t["ephemeral"] is True
    assert t["sandbox"] == "read-only" and t["approvalPolicy"] == "never"
    assert calls["turn/start"]["input"] == [{"type": "text", "text": "hi"}]


def test_provider_requires_sign_in():
    p = codex.CodexProvider()
    try:
        with pytest.raises(ProviderError, match="signin"):
            list(p.stream(instructions="", input=[{"role": "user", "content": "hi"}]))
    finally:
        p.close()


def test_usage_limit_is_plain_and_stops():
    set_state(signed_in=True, turn_error={"message": "limit", "codexErrorInfo": "usageLimitExceeded"})
    p = codex.CodexProvider()
    try:
        with pytest.raises(ProviderError) as e:
            p.complete(instructions="", input=[{"role": "user", "content": "hi"}])
        assert "usage limit" in e.value.message and "paid API" in e.value.message
        assert e.value.stop_provider
        with pytest.raises(ProviderError):
            p.complete(instructions="", input=[{"role": "user", "content": "again"}])
        assert sum(c["method"] == "turn/start" for c in fake_state()["calls"]) == 1
    finally:
        p.close()


@pytest.mark.parametrize("info, retry", [({"responseStreamDisconnected": {"httpStatusCode": 502}}, True),
                                         ("serverOverloaded", True), ("unauthorized", False)])
def test_turn_errors(info, retry):
    err = codex.turn_error({"message": "x", "codexErrorInfo": info})
    assert err.retryable is retry


def test_auto_prefers_codex_when_signed_in():
    set_state(signed_in=True)
    c = choose(config.Config(), siwc.ChatGPTAuth())
    try:
        assert isinstance(c.provider, codex.CodexProvider)
        assert "via Codex" in c.provider.describe()
    finally:
        c.provider.close()


def test_auto_skips_codex_when_not_installed(monkeypatch):
    monkeypatch.setenv("PARACHUTE_CODEX_CMD", json.dumps(["/nonexistent/codex"]))
    with pytest.raises(ProviderError, match="No fallback"):
        choose(config.Config(), siwc.ChatGPTAuth())


def test_cli_signin_account_ask_signout(capsys, monkeypatch, consented):
    monkeypatch.setenv("CODEX_INTERNAL_ORIGINATOR_OVERRIDE", "someone_else")
    assert cli.main(["signin"]) == 0
    out = capsys.readouterr().out
    assert "Signed in as me@example.com (plus plan)" in out and "vision-a" in out
    st = fake_state()
    assert st["login_home"] == str(paths.codex_home())  # official `codex login`, own folder
    assert st["login_originator_override"] is False  # never pretends to be another app
    assert codex.plaintext_credentials() is None
    assert cli.main(["account"]) == 0
    assert "ChatGPT via Codex (me@example.com, plus plan)" in capsys.readouterr().out
    assert cli.main(["ask", "hi"]) == 0
    assert "Hello, world!" in capsys.readouterr().out
    assert cli.main(["signout"]) == 0
    assert "Signed out of ChatGPT in Codex" in capsys.readouterr().out
    assert fake_state()["signed_in"] is False


def test_find_codex_npm_shim(tmp_path, monkeypatch):
    monkeypatch.delenv("PARACHUTE_CODEX_CMD")
    shim = tmp_path / "codex.cmd"
    shim.write_text("@echo off")
    js = tmp_path / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
    js.parent.mkdir(parents=True)
    js.write_text("")
    monkeypatch.setattr(codex.shutil, "which", lambda name: "/usr/bin/node" if name == "node" else None)
    assert codex.find_codex(str(shim)) == ["/usr/bin/node", str(js)]


def test_find_codex_missing_gives_install_hint(monkeypatch):
    monkeypatch.delenv("PARACHUTE_CODEX_CMD")
    monkeypatch.setattr(codex.shutil, "which", lambda name: None)
    monkeypatch.setenv("APPDATA", "/nonexistent")
    with pytest.raises(codex.CodexError, match="npm install -g @openai/codex"):
        codex.find_codex()


def test_cli_signin_failure(capsys):
    set_state(login_fails=True)
    assert cli.main(["signin"]) == 1
    assert "did not finish" in capsys.readouterr().err


def test_provider_sends_screenshot_to_codex():
    set_state(signed_in=True)
    p = codex.CodexProvider()
    try:
        p.complete(instructions="x", input=[{"role": "user", "content": [
            {"type": "input_text", "text": "what now"},
            {"type": "input_image", "image_url": "data:image/jpeg;base64,AA=="}]}])
    finally:
        p.close()
    turn = [c for c in fake_state()["calls"] if c["method"] == "turn/start"][0]["params"]
    assert turn["input"] == [{"type": "text", "text": "what now"}, {"type": "image", "url": "data:image/jpeg;base64,AA=="}]
    assert turn["effort"] == "low"
