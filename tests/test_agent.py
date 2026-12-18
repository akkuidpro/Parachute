import json

import pytest

from parachute import cli
from parachute.agent import loop
from parachute.agent.loop import Agent, extract_json
from parachute.providers.base import Done, Provider, ProviderError
from parachute.providers.local import _to_chat_messages
from parachute.screen import capture
from parachute.screen.actions import ActionError, Executor
from parachute.screen.capture import Screen
from tests.test_screen import FakeGrabber, FakeInput


class Scripted(Provider):
    """Answers with the next scripted reply (str) or raises it (Exception)."""

    name = "scripted"

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def describe(self):
        return "scripted test model"

    def list_models(self):
        return []

    def stream(self, *, instructions, input, tools=None):
        self.requests.append({"instructions": instructions, "input": input})
        r = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]  # last reply repeats
        if isinstance(r, Exception):
            raise r
        yield Done(text=r)


class ChangingGrabber(FakeGrabber):
    """The screen changes after every action, like a real one."""

    def grab(self, m):
        from PIL import Image

        self.grabs.append(m.index)
        return Image.new("RGB", (m.width, m.height), (len(self.grabs) * 40 % 256, 20, 30))


def act(**kw):
    kw.setdefault("reason", "test")
    return json.dumps(kw)


def make(replies, **kw):
    provider = Scripted(replies)
    grabber = kw.pop("grabber", None) or ChangingGrabber()
    inp = FakeInput()
    executor = Executor(inp, dry_run=kw.pop("dry_run", False), sleep=lambda s: None, printer=lambda s: None)
    agent = Agent(provider, Screen(grabber), executor, sleep=lambda s: None, **kw)
    return agent, provider, grabber, inp


def test_click_then_done():
    agent, provider, grabber, inp = make([act(action="click", x=640, y=360), act(action="done", text="Opened it"), act(action="done", text="Opened it", confirmed=True)])
    res = agent.run("open the thing")
    assert (res.status, res.steps, res.message) == ("done", 3, "Opened it")  # done is checked once more
    assert inp.log == [("move", 1921, 1081), ("click", "left", 1)]
    assert grabber.grabs == [1, 1, 1]  # a fresh screenshot before every model call
    assert "RECHECK" in provider.requests[2]["input"][0]["content"][0]["text"]
    first = provider.requests[0]
    parts = first["input"][0]["content"]
    assert parts[0]["type"] == "input_text" and "Task: open the thing" in parts[0]["text"]
    assert parts[1]["type"] == "input_image" and parts[1]["image_url"].startswith("data:image/jpeg;base64,")
    assert "1280x720" in first["instructions"] and "Never type" in first["instructions"]
    second = provider.requests[1]["input"][0]["content"][0]["text"]
    assert "Step 1: click at (640, 360) - Done:" in second


def test_invalid_reply_is_fed_back():
    agent, provider, _, _ = make(["I think I should click", act(action="click", x=9999, y=1),
                                  act(action="done", text="ok"), act(action="done", text="ok", confirmed=True)])
    res = agent.run("task")
    assert res.status == "done" and res.steps == 4
    text = provider.requests[2]["input"][0]["content"][0]["text"]
    assert "not a valid action" in text and "outside" in text


def test_step_limit():
    agent, _, _, inp = make([act(action="key", keys="tab"), act(action="key", keys="down"),
                             act(action="key", keys="tab")], max_steps=3)
    res = agent.run("loop forever")
    assert res.status == "step_limit" and res.steps == 3 and len(inp.log) == 3


def test_retry_then_success():
    agent, provider, _, _ = make([ProviderError("busy", retryable=True), act(action="done", text="ok"),
                                  act(action="done", text="ok", confirmed=True)])
    assert agent.run("t").status == "done"
    assert len(provider.requests) == 3  # failed call, done, confirmed done


def test_hard_error_fails_with_plain_message():
    agent, _, _, inp = make([ProviderError("You have reached your ChatGPT plan's usage limit.")])
    res = agent.run("t")
    assert res.status == "failed" and "usage limit" in res.message and inp.log == []


def test_ask_user_answer_continues():
    agent, provider, _, _ = make([act(action="ask_user", text="Which file?"), act(action="done", text="ok"),
                                  act(action="done", text="ok", confirmed=True)],
                                 ask_user=lambda q: "the budget one")
    assert agent.run("open my file").status == "done"
    assert "The user answered: the budget one" in provider.requests[1]["input"][0]["content"][0]["text"]


def test_ask_user_without_answer_ends():
    agent, _, _, _ = make([act(action="ask_user", text="Password needed. Please log in.")], ask_user=lambda q: "")
    res = agent.run("t")
    assert res.status == "ask_user" and "log in" in res.message


def test_dry_run_executes_nothing():
    agent, _, _, inp = make([act(action="click", x=1, y=1), act(action="done", text="ok"),
                             act(action="done", text="ok", confirmed=True)], dry_run=True)
    assert agent.run("t").status == "done" and inp.log == []


def test_stop_flag():
    agent, provider, grabber, _ = make([act(action="done", text="x")], should_stop=lambda: True)
    res = agent.run("t")
    assert res.status == "stopped" and grabber.grabs == [] and provider.requests == []


def test_failsafe_stops_task():
    class Boom(FakeInput):
        def click(self, button, clicks):
            raise type("FailSafeException", (Exception,), {})()

    provider = Scripted([act(action="click", x=1, y=1), act(action="done", text="x")])
    agent = Agent(provider, Screen(FakeGrabber()), Executor(Boom(), sleep=lambda s: None), sleep=lambda s: None)
    res = agent.run("t")
    assert res.status == "stopped" and "fail-safe" in res.message


def test_empty_task():
    agent, provider, _, _ = make([])
    assert agent.run("  ").status == "failed" and provider.requests == []


@pytest.mark.parametrize("text", [
    '{"action": "done", "text": "ok", "reason": "r"}',
    'Sure! ```json\n{"action": "done", "text": "a } brace", "reason": "r"}\n```',
    'first {not json} then {"action": "done", "text": "ok", "reason": "r"}',
])
def test_extract_json(text):
    assert extract_json(text)["action"] == "done"


def test_extract_json_none():
    with pytest.raises(ActionError):
        extract_json("no json here")


def test_local_provider_keeps_screenshot():
    msgs = _to_chat_messages("sys", [{"role": "user", "content": [
        {"type": "input_text", "text": "hi"}, {"type": "input_image", "image_url": "data:image/jpeg;base64,AA=="}]}])
    assert msgs[1]["content"] == [{"type": "text", "text": "hi"},
                                  {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA=="}}]


def test_cli_run_dry(monkeypatch, capsys, consented):
    from parachute.providers import select

    provider = Scripted([act(action="click", x=640, y=360, reason="open menu"), act(action="done", text="All set"),
                         act(action="done", text="All set", confirmed=True)])
    monkeypatch.setattr(select, "choose", lambda cfg, auth: select.Choice(provider))
    monkeypatch.setattr(capture, "MssGrabber", FakeGrabber)
    assert cli.main(["--dry-run", "run", "open", "the", "menu"]) == 0
    out = capsys.readouterr().out
    assert "practice run" in out and "1. click at (640, 360)  (open menu)" in out
    assert "(not executed) click at (640, 360) = screen (1921, 1081)" in out
    history = provider.requests[1]["input"][0]["content"][0]["text"]
    assert "Step 1: click at (640, 360) - Done:" in history and "dry" not in history.lower()
    assert "dry" not in provider.requests[0]["instructions"].lower()
    assert "Done after 3 step(s): All set" in out


def test_nested_action_shape_from_codex_runs():
    agent, _, _, inp = make(['{"action": {"type": "key", "keys": "win"}}', '{"type": "done", "text": "ok"}',
                             '{"type": "done", "text": "ok", "confirmed": "true"}'])
    res = agent.run("open start")
    assert res.status == "done" and inp.log == [("hotkey", ["win"])]


def test_premature_done_is_caught():
    """The Notepad case: model claims done before typing; the recheck lets it continue."""
    agent, provider, _, inp = make([
        act(action="key", keys="win"),
        act(action="done", text="Notepad shows hello"),
        act(action="type_text", text="hello"),
        act(action="done", text="Notepad shows hello"),
        act(action="done", text="Notepad shows hello", confirmed=True),
    ])
    res = agent.run("open Notepad and type hello")
    assert res.status == "done" and inp.log == [("hotkey", ["win"]), ("type", "hello")]
    assert 'typed "hello"' in provider.requests[-1]["input"][0]["content"][0]["text"]


def test_waits_while_screen_unchanged():
    from tests.test_screen import FakeGrabber as StillGrabber

    slept = []
    provider = Scripted([act(action="key", keys="enter"), act(action="done", text="x")])
    grabber = StillGrabber()
    agent = Agent(provider, Screen(grabber), Executor(FakeInput(), sleep=lambda s: None), sleep=slept.append)
    agent.run("t")
    assert sum(slept) >= loop.CHANGE_WAIT_SECONDS  # waited for the app to appear


def test_instructions_cover_exact_app_and_title_check():
    text = loop.instructions(1280, 720)
    assert "Notepad is not Notepad++" in text and "title bar" in text and "CURRENT screenshot" in text


def test_unconfirmed_recheck_continues():
    """A real run: the recheck answered done but said hello is missing. That must not end the task."""
    agent, provider, _, inp = make([
        act(action="done", text="Notepad shows hello"),
        act(action="done", text="Notepad is open, but it shows existing text rather than hello"),
        act(action="key", keys="ctrl+end"),
        act(action="type_text", text="hello"),
        act(action="done", text="Notepad shows hello"),
        act(action="done", text="Notepad shows hello", confirmed=True),
    ])
    res = agent.run("open Notepad and type hello")
    assert res.status == "done" and res.message == "Notepad shows hello"
    assert inp.log == [("hotkey", ["ctrl", "end"]), ("type", "hello")]
    assert "did not confirm" in provider.requests[2]["input"][0]["content"][0]["text"]


def test_never_confirmed_hits_step_limit():
    agent, _, _, _ = make([act(action="done", text="not really")], max_steps=6)
    assert agent.run("t").status == "step_limit"


def test_screenshot_failure_ends_task_with_plain_message():
    from parachute.agent.loop import Agent
    from parachute.screen import capture
    from parachute.screen.actions import Executor
    from tests.test_screen import FakeGrabber, FakeInput

    class Broken(FakeGrabber):
        def grab(self, monitor):
            raise capture.CaptureError("Parachute could not take a screenshot of your screen, so it stopped.")

    agent = Agent(Scripted([act(action="done", text="ok")]), capture.Screen(Broken()),
                  Executor(FakeInput(), sleep=lambda s: None), sleep=lambda s: None, window_title=lambda: "")
    result = agent.run("open notepad")
    assert result.status == "failed" and "screenshot" in result.message


def test_clicking_the_same_field_again_and_again_gets_a_nudge_then_a_plain_stop():
    """Like the bikeshop search field: clicks a few pixels apart, nothing happens."""
    clicks = [act(action="click", x=716 + i % 5, y=119, reason="click the button") for i in range(12)]
    agent, provider, _, inp = make(clicks, window_title=lambda: "Zen")
    res = agent.run("search bikeshop for dt swiss")
    assert sum(1 for e in inp.log if e[0] == "click") == 2  # never more than twice
    assert res.status == "failed" and "same spot" in res.message and "click into it yourself" in res.message
    nudged = [r for r in provider.requests if "Do not click there again" in str(r["input"])]
    assert nudged  # the model was told to try another way


def test_nudge_lets_the_model_recover_with_another_way():
    replies = [act(action="click", x=700, y=119), act(action="click", x=705, y=121), act(action="click", x=702, y=118),
               act(action="key", keys="ctrl+l"), act(action="type_text", text="bikeshop.example dt swiss"),
               act(action="done", text="ok"), act(action="done", text="ok", confirmed=True)]
    agent, provider, _, inp = make(replies, window_title=lambda: "Zen")
    res = agent.run("search bikeshop for dt swiss")
    assert res.status == "done"
    assert sum(1 for e in inp.log if e[0] == "click") == 2


def test_instructions_explain_web_search_fields():
    from parachute.agent.loop import instructions

    text = instructions(1280, 720, "")
    assert "Never click the\n  same spot more than twice" in text and "ctrl+l" in text and "type immediately with type_text" in text


def test_failed_task_screenshots_only_when_turned_on(tmp_path):
    clicks = [act(action="click", x=100, y=50 + i % 3, reason="click the button") for i in range(12)]
    agent, _, _, _ = make(clicks, window_title=lambda: "Zen")
    agent.run("search")
    assert not list(tmp_path.iterdir())  # off: nothing saved
    agent, _, _, _ = make(clicks, window_title=lambda: "Zen")
    agent.debug_dir = tmp_path
    res = agent.run("search")
    assert res.status == "failed"
    folders = list(tmp_path.iterdir())
    assert len(folders) == 1
    shots = sorted(p.name for p in folders[0].glob("*.jpg"))
    assert 1 <= len(shots) <= 3 and (folders[0] / "result.txt").read_text(encoding="utf-8") == res.message


def test_config_adds_debug_section_keeping_comments(tmp_path):
    from parachute import config

    path = tmp_path / "config.toml"
    path.write_text("# my comment\n[listening]\nmode = \"wake\"\n", encoding="utf-8")
    config.set_value("debug", "save_failed_task_screenshots", True, path)
    text = path.read_text(encoding="utf-8")
    assert "# my comment" in text and "[debug]" in text
    assert config.load(path)[0].debug.save_failed_task_screenshots is True


def test_after_clicking_a_search_field_it_types_instead_of_clicking_around():
    """A real run: the first click hit the field, then 7 more clicks 20-100 px around it."""
    replies = [act(action="click", x=713, y=120, reason="focus the search field"),
               act(action="click", x=695, y=119, reason="focus the search field"),
               act(action="click", x=616, y=120, reason="focus the search field"),
               act(action="type_text", text="bergtech grips", reason="search"),
               act(action="done", text="ok"), act(action="done", text="ok", confirmed=True)]
    agent, provider, _, inp = make(replies, window_title=lambda: "Zen")
    res = agent.run("search the shop for bergtech grips")
    assert res.status == "done"
    assert sum(1 for e in inp.log if e[0] == "click") == 1  # only the first click happened
    assert any("It is active even if no text cursor is visible" in str(r["input"]) for r in provider.requests)


def test_clicking_elsewhere_after_a_field_is_fine():
    replies = [act(action="click", x=700, y=120, reason="focus the search field"),
               act(action="click", x=300, y=500, reason="open the product"),
               act(action="done", text="ok"), act(action="done", text="ok", confirmed=True)]
    agent, _, _, inp = make(replies, window_title=lambda: "Zen")
    assert agent.run("x").status == "done"
    assert sum(1 for e in inp.log if e[0] == "click") == 2


def test_progress_is_reported_for_every_phase():
    from parachute.agent.loop import friendly
    from parachute.screen.actions import Action

    agent, _, _, _ = make([act(action="key", keys="ctrl+t", reason="new tab"),
                           act(action="done", text="ok", reason="r"),
                           act(action="done", text="ok", confirmed=True, reason="r")])
    phases = []
    agent.on_phase = lambda n, t: phases.append((n, t))
    agent.run("open a tab")
    assert (1, "Looking at the screen") in phases and (1, "Thinking") in phases
    assert (1, "Pressing ctrl+t") in phases
    assert friendly(Action("open_app", app="Zen", url="bike24.com")) == "Opening Zen · bike24.com"


def test_agent_can_leave_a_note_for_the_user():
    agent, _, _, inp = make([act(action="show_note", title="Shipping", text="5.99 EUR"),
                             act(action="done", text="ok"), act(action="done", text="ok", confirmed=True)])
    notes = []
    agent.show_note = lambda t, x: notes.append((t, x))
    res = agent.run("tell me the shipping cost")
    assert notes == [("Shipping", "5.99 EUR")] and res.status == "done"
    assert not inp.log  # a note is not a click or a key
