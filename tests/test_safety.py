import pytest

from parachute import cli, config, net
from parachute.providers import select
from parachute.screen import capture
from parachute.agent.loop import Agent
from parachute.safety import consent, guard
from parachute.safety.killswitch import KillSwitch
from parachute.screen.actions import Executor, parse_action
from parachute.screen.capture import Screen
from tests.test_agent import Scripted, act
from tests.test_screen import FakeGrabber, FakeInput


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


# --- kill switch ----------------------------------------------------------------

def test_esc_twice_within_window_triggers():
    clock = Clock()
    ks = KillSwitch(0.6, clock=clock)
    fired = []
    ks.on_kill(lambda: fired.append(1))
    ks.esc_pressed()
    clock.t = 0.4
    ks.esc_pressed()
    assert ks.triggered and fired == [1]
    ks.esc_pressed()
    clock.t = 0.5
    ks.esc_pressed()
    assert fired == [1]  # fires once until reset
    ks.reset()
    assert not ks.triggered


def test_slow_or_injected_esc_does_not_trigger():
    clock = Clock()
    ks = KillSwitch(0.6, clock=clock)
    ks.esc_pressed()
    clock.t = 1.0
    ks.esc_pressed()
    assert not ks.triggered
    ks.esc_pressed(injected=True)  # Parachute's own key presses never count
    clock.t = 1.1
    ks.esc_pressed(injected=True)
    assert not ks.triggered


def test_kill_stops_typing_mid_text():
    inp = FakeInput()
    calls = {"n": 0}

    def stop():
        calls["n"] += 1
        return calls["n"] > 3  # killed after the first chunk

    ex = Executor(inp, sleep=lambda s: None, should_stop=stop)
    ex.run(parse_action({"action": "type_text", "text": "hello world, a long sentence", "reason": "r"}, None), None)
    typed = "".join(e[1] for e in inp.log if e[0] == "type")
    assert 0 < len(typed) < len("hello world, a long sentence")


# --- risky actions -----------------------------------------------------------------

def a(**kw):
    kw.setdefault("reason", "")
    return parse_action(kw, FakeFrame())


class FakeFrame:
    size = (1280, 720)


def test_key_names_in_action_field_become_key_presses():
    for name, keys in [("press_enter", "enter"), ("ctrl+l", "ctrl+l"), ("win", "win"), ("alt+tab", "alt+tab"),
                       ("alt+f4", "alt+f4")]:
        parsed = parse_action({"action": name, "reason": "r"}, None)
        assert parsed.action == "key" and parsed.keys == keys


@pytest.mark.parametrize("action,expected", [
    (dict(action="click", x=10, y=10, reason="click Send"), True),
    (dict(action="click", x=10, y=10, reason="click the Buy now button"), True),
    (dict(action="click", x=10, y=10, reason="move the files to the archive folder"), True),
    (dict(action="key", keys="enter", reason="submit the form"), True),
    (dict(action="key", keys="shift+delete", reason="clean up"), False),  # no file involved
    (dict(action="key", keys="delete", reason="delete the selected file"), True),
    (dict(action="key", keys="backspace", reason="delete the selected text"), False),
    (dict(action="key", keys="delete", reason="delete the word"), False),
    (dict(action="click", x=10, y=10, reason="open the File menu", risky=True), True),
    (dict(action="click", x=10, y=10, reason="open the File menu"), False),
    (dict(action="click", x=10, y=10, reason="click Format to change the font"), False),
    (dict(action="type_text", text="please send me the file", reason="type the message"), False),
    (dict(action="key", keys="enter", reason="open the search result"), False),
    (dict(action="wait", seconds=1, reason="send is loading"), False),
])
def test_risky_detection(action, expected):
    assert bool(guard.risky(a(**action))) is expected


# --- secrets and sensitive screens -------------------------------------------------

@pytest.mark.parametrize("text,kind", [
    ("4111 1111 1111 1111", "card number"),
    ("my card 5500-0000-0000-0004 thanks", "card number"),
    ("sk-abcdefghijklmnopqrstuvwxyz123456", "token"),
    ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abc", "token"),
    ("Xk9mQ2vL8pR4tW7yZ1aB3cD5eF", "token"),
    ("hello world", ""),
    ("call me at 079 123 45 67", ""),
    ("1234567890123", ""),  # fails the card checksum
    ("https://www.example.com/SomeLongPathWith123Numbers", ""),
])
def test_secret_kind(text, kind):
    assert guard.secret_kind(text) == kind


@pytest.mark.parametrize("title,sensitive", [
    ("Sign in - Google Accounts - Zen", True),
    ("Anmelden – Microsoft-Konto", True),
    ("Checkout | Shop", True),
    ("Windows Security", True),
    ("Untitled - Notepad", False),
    ("YouTube - Zen", False),
    ("", False),
])
def test_sensitive_window(title, sensitive):
    assert guard.sensitive_window(title) is sensitive


# --- agent integration -------------------------------------------------------------

def make_agent(script, *, title="Untitled - Notepad", confirm=None, dry_run=False):
    inp = FakeInput()
    agent = Agent(Scripted(script), Screen(FakeGrabber()), Executor(inp, dry_run=dry_run, sleep=lambda s: None),
                  sleep=lambda s: None, window_title=lambda: title, confirm=confirm)
    return agent, inp


def test_agent_refuses_to_type_a_card_number():
    agent, inp = make_agent([act(action="click", x=100, y=100, reason="focus the field"),
                             act(action="type_text", text="4111111111111111", reason="fill in")])
    res = agent.run("pay")
    assert res.status == "ask_user" and "card number" in res.message
    assert [e[0] for e in inp.log] == ["move", "click"]


def test_agent_stops_on_login_screen():
    agent, inp = make_agent([act(action="click", x=100, y=100, reason="click the email field")],
                            title="Sign in - Google Accounts")
    res = agent.run("open gmail")
    assert res.status == "ask_user" and "sign-in" in res.message and inp.log == []


def test_first_typing_waits_for_focus():
    agent, inp = make_agent([act(action="type_text", text="test", reason="type"),
                             act(action="click", x=100, y=100, reason="click into Notepad"),
                             act(action="type_text", text="test", reason="type"),
                             act(action="done", text="ok"), act(action="done", text="ok", confirmed=True)])
    assert agent.run("type test").status == "done"
    assert [e[0] for e in inp.log] == ["move", "click", "type"]


def test_select_all_then_delete_text_does_not_ask():
    agent, inp = make_agent([act(action="click", x=100, y=100, reason="click into Notepad"),
                             act(action="key", keys="ctrl+a", reason="select all"),
                             act(action="key", keys="backspace", reason="delete the selected text", risky=True),
                             act(action="done", text="ok"), act(action="done", text="ok", confirmed=True)],
                            confirm=lambda what: pytest.fail("asked for a text edit"))
    assert agent.run("clear notepad").status == "done"
    assert ("hotkey", ["backspace"]) in inp.log


def test_strict_mode_asks_for_select_all_then_delete():
    prev = a(action="key", keys="ctrl+a")
    assert guard.risky(a(action="key", keys="backspace", reason="clear"), prev, "strict")
    assert not guard.risky(a(action="key", keys="backspace", reason="clear"), prev, "important")
    assert not guard.risky(a(action="click", x=1, y=1, reason="click Send"), None, "off")


def test_repeating_the_same_action_stops():
    agent, inp = make_agent([act(action="key", keys="win", reason="open start")] * 5)
    res = agent.run("open zen")
    assert res.status == "failed" and "3 times in a row" in res.message
    assert len(inp.log) == 2


def test_agent_stops_when_model_talks_about_a_password():
    agent, inp = make_agent([act(action="click", x=100, y=100, reason="click the password field")])
    assert agent.run("log in").status == "ask_user" and inp.log == []


def test_risky_action_needs_enter():
    asked = []
    agent, inp = make_agent([act(action="click", x=100, y=100, reason="click Send"),
                             act(action="done", text="sent"), act(action="done", text="sent", confirmed=True)],
                            confirm=lambda what: asked.append(what) or True)
    assert agent.run("send the mail").status == "done"
    assert asked and "click Send" in asked[0]
    assert inp.log[-1][0] == "click"


def test_refused_risky_action_is_not_executed():
    agent, inp = make_agent([act(action="click", x=100, y=100, reason="click Delete to delete the file")],
                            confirm=lambda what: False)
    res = agent.run("delete the file")
    assert res.status == "stopped" and inp.log == []


def test_dry_run_never_asks():
    agent, _ = make_agent([act(action="click", x=100, y=100, reason="click Send"),
                           act(action="done", text="x"), act(action="done", text="x", confirmed=True)],
                          confirm=lambda what: pytest.fail("asked in a dry run"), dry_run=True)
    assert agent.run("send").status == "done"


# --- consent ---------------------------------------------------------------------

def test_consent_lists_what_leaves(tmp_path):
    cfg = config.Config()
    text = consent.notice(cfg)
    for part in ("text of your command", "Screenshots of monitor 1", "NAMES of the apps", "Audio",
                 "Esc twice", "press Enter"):
        assert part in text


def test_consent_yes_is_saved_and_no_sends_nothing(tmp_path):
    path = tmp_path / "config.toml"
    cfg, _, _ = config.load(path)
    shown = []
    assert consent.ensure(cfg, path, ask=lambda q: "no", show=shown.append) is False
    assert config.load(path)[0].privacy.consent_given is False
    assert consent.ensure(cfg, path, ask=lambda q: "yes", show=shown.append) is True
    assert config.load(path)[0].privacy.consent_given is True
    assert consent.ensure(cfg, path, ask=lambda q: pytest.fail("asked again"), show=shown.append)
    consent.revoke(path)
    assert config.load(path)[0].privacy.consent_given is False


def test_run_without_consent_does_nothing(monkeypatch, capsys):
    from parachute.providers import select

    monkeypatch.setattr("builtins.input", lambda q="": "no")
    monkeypatch.setattr(select, "choose", lambda cfg, auth: pytest.fail("provider used without consent"))
    assert cli.main(["run", "open", "notepad"]) == 1
    assert "Nothing was sent" in capsys.readouterr().out


# --- network guard -----------------------------------------------------------------

def test_network_guard_hosts(monkeypatch):
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("https_proxy", raising=False)
    assert net.host_allowed_by_guard("api.openai.com")
    assert net.host_allowed_by_guard("auth.openai.com")
    assert net.host_allowed_by_guard("127.0.0.1") and net.host_allowed_by_guard(b"localhost")
    assert not net.host_allowed_by_guard("example.com")
    assert not net.host_allowed_by_guard("huggingface.co")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.local:8080")
    assert net.host_allowed_by_guard("proxy.local")


def test_network_guard_blocks_lookups():
    import socket

    net.install_guard()
    try:
        with pytest.raises(net.BlockedHostError):
            socket.getaddrinfo("example.com", 443)
        socket.getaddrinfo("127.0.0.1", 443)  # this PC is fine
    finally:
        net.guard_enabled = False



# A real run: step 1 ctrl+a, step 2 backspace in Notepad. No box is wanted for that.
def test_cli_replay_select_all_then_backspace_runs_without_box(monkeypatch, capsys, consented):
    provider = Scripted([act(action="key", keys="ctrl+a", reason="select all text in Notepad"),
                         act(action="key", keys="backspace", reason="delete the selected text"),
                         act(action="done", text="x"), act(action="done", text="x", confirmed=True)])
    monkeypatch.setattr(select, "choose", lambda cfg, auth: select.Choice(provider))
    monkeypatch.setattr(capture, "MssGrabber", FakeGrabber)
    asked = []
    monkeypatch.setattr(guard, "confirm_with_enter", lambda w: asked.append(w) or False)
    import parachute.screen.actions as A
    monkeypatch.setattr(A.Executor, "_execute", lambda self, a, p: None)
    rc = cli.main(["run", "in Notepad select all text and delete it"])
    out = capsys.readouterr().out
    assert not asked and "WAITING FOR YOU" not in out  # editing text never asks
    assert rc == 0


@pytest.mark.parametrize("action", [
    dict(action="key", keys="delete", reason="delete the selected file"),
    dict(action="click", x=10, y=10, reason="click Delete to remove the photos"),
    dict(action="click", x=10, y=10, reason="click the Send button to send the email"),
    dict(action="click", x=10, y=10, reason="click Pay now"),
    dict(action="click", x=10, y=10, reason="click Buy"),
    dict(action="click", x=10, y=10, reason="click Submit to submit the form"),
    dict(action="key", keys="ctrl+enter", reason="send the mail"),
])
def test_file_delete_send_pay_submit_ask_first(action):
    assert guard.risky(a(**action))


def test_delete_in_file_explorer_asks():
    title = "Test - File Explorer"
    assert guard.risky(a(action="key", keys="delete", reason="remove it"), None, "important", title)
    assert guard.risky(a(action="click", x=1, y=1, reason="click Delete in the context menu"), None, "important", title)
    assert not guard.risky(a(action="key", keys="delete", reason="remove it"), None, "important", "Untitled - Notepad")


@pytest.mark.parametrize("action", [
    dict(action="click", x=10, y=10, reason="open the File menu"),
    dict(action="key", keys="enter", reason="open the search result"),
    dict(action="click", x=10, y=10, reason="click Format to change the font"),
    dict(action="key", keys="ctrl+a", reason="select all"),
    dict(action="click", x=10, y=10, reason="open Zen"),
])
def test_everyday_steps_never_ask(action):
    assert not guard.risky(a(**action))


def test_real_runs_use_the_popup_box(monkeypatch, consented):
    """The terminal line is only extra: confirmations always go to the pop-up box."""
    from parachute.agent.loop import Agent as A

    monkeypatch.setattr(select, "choose", lambda cfg, auth: select.Choice(Scripted([])))
    monkeypatch.setattr(capture, "MssGrabber", FakeGrabber)
    monkeypatch.setattr(cli, "_APPS", [])
    cfg, _, _ = config.load()
    agent, _ = cli._make_agent(cfg)
    assert agent.confirm is guard.confirm_with_enter
    assert isinstance(agent, A)
