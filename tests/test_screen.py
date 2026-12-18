import pytest
from PIL import Image

from parachute import cli, paths
from parachute.screen import capture
from parachute.screen.actions import ACTION_TOOL, ActionError, Executor, parse_action, parse_keys
from parachute.screen.capture import Frame, Monitor, Screen

# Two monitors: a 4K one at 150% scaling (primary) and a 1920x1080 one to its LEFT.
MONS = [
    Monitor(0, -1920, 0, 1920 + 3840, 2160),
    Monitor(1, 0, 0, 3840, 2160, 1.5),
    Monitor(2, -1920, 600, 1920, 1080, 1.0),
]


class FakeGrabber:
    def __init__(self):
        self.grabs = []

    def monitors(self):
        return MONS

    def grab(self, m):
        self.grabs.append(m.index)
        return Image.new("RGB", (m.width, m.height), (10, 20, 30))


class FakeInput:
    def __init__(self):
        self.log = []
        self.pos = (0, 0)

    def move(self, x, y):
        self.pos = (x, y)
        self.log.append(("move", x, y))

    def position(self):
        return self.pos

    def click(self, button, clicks):
        self.log.append(("click", button, clicks))

    def mouse_down(self):
        self.log.append(("down",))

    def mouse_up(self):
        self.log.append(("up",))

    def scroll(self, steps):
        self.log.append(("scroll", steps))

    def type_text(self, text):
        if self.log and self.log[-1][0] == "type":  # typing comes in small chunks
            self.log[-1] = ("type", self.log[-1][1] + text)
        else:
            self.log.append(("type", text))

    def hotkey(self, keys):
        self.log.append(("hotkey", keys))


@pytest.fixture
def screen():
    return Screen(FakeGrabber(), max_width=1280)


def test_capture_downscales_and_keeps_aspect(screen):
    f = screen.capture(1)
    assert f.size == (1280, 720)
    assert f.data_url().startswith("data:image/jpeg;base64,")


def test_mapping_primary_4k(screen):
    f = screen.capture(1)
    assert f.to_screen(0, 0) == (1, 1)
    assert f.to_screen(640, 360) == (1921, 1081)  # centre, scaled x3
    assert f.to_screen(1279, 719) == (3838, 2158)


def test_mapping_left_monitor_negative_coordinates(screen):
    f = screen.capture(2)
    assert f.size == (1280, 720)
    x, y = f.to_screen(0, 0)
    assert -1920 <= x < -1918 and 600 <= y < 602
    x, y = f.to_screen(1279, 719)
    assert -2 <= x < 0 and 1678 <= y < 1680
    assert f.monitor.contains(x, y)


def test_mapping_all_monitors(screen):
    f = screen.capture(0)
    assert f.size == (1280, 480)
    x, y = f.to_screen(0, 0)
    assert x < -1915  # leftmost pixel is on the left monitor
    assert MONS[1].contains(*f.to_screen(1279, 479))


def test_round_trip(screen):
    f = screen.capture(2)
    for pt in [(10, 10), (640, 360), (1200, 700)]:
        assert f.to_image(*f.to_screen(*pt)) == pt


def test_outside_point_rejected(screen):
    f = screen.capture(1)
    with pytest.raises(ValueError):
        f.to_screen(1280, 10)


def test_unknown_monitor(screen):
    with pytest.raises(ValueError, match="monitors 1 to 2"):
        screen.capture(5)


def test_nothing_saved_by_default(screen, isolated_home):
    screen.capture(1)
    assert not (paths.data_dir() / "screenshots").exists()


def test_saving_only_when_enabled(tmp_path):
    s = Screen(FakeGrabber(), save_dir=tmp_path / "shots", clock=lambda: 1.5)
    s.capture(1)
    assert [p.name for p in (tmp_path / "shots").iterdir()] == ["shot-1500.jpg"]


# ------------------------------------------------------------------ actions


@pytest.mark.parametrize(
    "data, msg",
    [
        ({"action": "fly"}, "Unknown action"),
        ({"action": "click", "x": 5}, "needs x and y"),
        ({"action": "click", "x": 2000, "y": 5}, "outside"),
        ({"action": "click", "x": "5", "y": 5}, "must be a number"),
        ({"action": "scroll", "x": 5, "y": 5}, "amount"),
        ({"action": "scroll", "x": 5, "y": 5, "amount": 99}, "at most"),
        ({"action": "type_text", "text": ""}, "needs text"),
        ({"action": "type_text", "text": "a" * 3000}, "limited"),
        ({"action": "key", "keys": "ctrl+banana"}, "Unknown key"),
        ({"action": "key", "keys": "q+c"}, "not a modifier"),
        ({"action": "wait", "seconds": 60}, "between"),
        ({"action": "drag", "x": 1, "y": 1}, "x2 and y2"),
        ({"action": "done"}, "summary"),
        ({"action": "ask_user", "text": " "}, "question"),
    ],
)
def test_invalid_actions(screen, data, msg):
    with pytest.raises(ActionError, match=msg):
        parse_action(data, screen.capture(1))


def test_keys_parsing():
    assert parse_keys("Ctrl + Shift + Esc") == ["ctrl", "shift", "esc"]
    assert parse_keys("escape") == ["esc"]
    assert parse_keys("win+e") == ["win", "e"]


def run(screen, data, **kw):
    inp = FakeInput()
    f = screen.capture(kw.pop("monitor", 1))
    res = Executor(inp, sleep=lambda s: None, **kw).run(parse_action(data, f), f)
    return res, inp.log


def test_click_maps_to_real_pixels(screen):
    res, log = run(screen, {"action": "click", "x": 640, "y": 360, "reason": "r"})
    assert res.ok and log == [("move", 1921, 1081), ("click", "left", 1)]


def test_click_on_left_monitor(screen):
    _, log = run(screen, {"action": "double_click", "x": 0, "y": 0}, monitor=2)
    (_, x, y), click = log
    assert x < -1900 and y >= 600 and click == ("click", "left", 2)


def test_scroll_drag_type_key(screen):
    _, log = run(screen, {"action": "scroll", "x": 10, "y": 10, "amount": -3})
    assert log[-1] == ("scroll", -3)
    _, log = run(screen, {"action": "drag", "x": 0, "y": 0, "x2": 100, "y2": 0})
    assert log[1] == ("down",) and log[-1] == ("up",) and log[-2][0] == "move"
    _, log = run(screen, {"action": "type_text", "text": "Grüezi"})
    assert log == [("type", "Grüezi")]
    _, log = run(screen, {"action": "key", "keys": "ctrl+c"})
    assert log == [("hotkey", ["ctrl", "c"])]


def test_done_and_ask_user_finish_without_input(screen):
    res, log = run(screen, {"action": "done", "text": "Opened Notepad"})
    assert res.finished and res.message == "Opened Notepad" and log == []
    res, _ = run(screen, {"action": "ask_user", "text": "Which file?"})
    assert res.finished


def test_dry_run_prints_and_does_nothing(screen):
    printed = []
    inp = FakeInput()
    f = screen.capture(1)
    res = Executor(inp, dry_run=True, printer=printed.append).run(
        parse_action({"action": "click", "x": 640, "y": 360, "reason": "open menu"}, f), f)
    assert res.ok and inp.log == []
    assert printed == ["     (not executed) click at (640, 360) = screen (1921, 1081)"]
    assert "dry" not in res.message.lower() and res.message.startswith("Done:")


def test_stop_flag_prevents_action(screen):
    _, log = run(screen, {"action": "click", "x": 1, "y": 1}, should_stop=lambda: True)
    assert log == []


def test_failsafe_reported(screen):
    class Boom(FakeInput):
        def click(self, button, clicks):
            raise type("FailSafeException", (Exception,), {})()

    f = screen.capture(1)
    res = Executor(Boom(), sleep=lambda s: None).run(parse_action({"action": "click", "x": 1, "y": 1}, f), f)
    assert not res.ok and res.finished and "fail-safe" in res.message


def test_tool_schema_lists_all_actions():
    assert set(ACTION_TOOL["parameters"]["properties"]["action"]["enum"]) == {
        "click", "double_click", "right_click", "move", "drag", "scroll", "type_text", "key", "wait", "open_app", "show_note", "done", "ask_user"}


# ---------------------------------------------------------------------- CLI


@pytest.fixture
def fake_screen(monkeypatch):
    monkeypatch.setattr(capture, "MssGrabber", FakeGrabber)


def test_cli_screen_info_and_shot(capsys, fake_screen, tmp_path):
    assert cli.main(["screen", "info"]) == 0
    out = capsys.readouterr().out
    assert "monitor 2" in out and "-1920" in out and "150%" in out and "<- agent looks here" in out
    assert cli.main(["screen", "shot", "--save", str(tmp_path / "s.jpg")]) == 0
    assert "model sees 1280x720" in capsys.readouterr().out
    assert (tmp_path / "s.jpg").stat().st_size > 0


def test_cli_act_dry_run(capsys, fake_screen):
    assert cli.main(["--dry-run", "act", "click", "x=640", "y=360"]) == 0
    assert "(not executed) click at (640, 360) = screen (1921, 1081)" in capsys.readouterr().out


def test_cli_act_invalid(capsys, fake_screen):
    assert cli.main(["--dry-run", "act", "click", "x=9999", "y=1"]) == 2
    assert "outside" in capsys.readouterr().err


def test_cli_calibrate_dry_run(capsys, fake_screen):
    assert cli.main(["--dry-run", "screen", "calibrate", "--monitor", "2"]) == 0
    assert "bottom-right" in capsys.readouterr().out


@pytest.mark.parametrize("data, expect", [
    ({"type": "key", "keys": "win"}, ("key", "win")),
    ({"type": "key", "keys": "WIN"}, ("key", "win")),
    ({"action": {"type": "key", "keys": "enter"}}, ("key", "enter")),
    ({"action": "press", "key": "ctrl+s"}, ("key", "ctrl+s")),
    ({"action": "key", "keys": ["ctrl", "c"]}, ("key", "ctrl+c")),
    ({"type": "type", "text": "hello"}, ("type_text", "hello")),
    ({"action": "type_text", "arguments": {"content": "hi"}}, ("type_text", "hi")),
    ({"type": "click", "x": 530, "y": 700, "reason": "Start"}, ("click", (530, 700))),
    ({"action": "left_click", "coordinate": [10, 20]}, ("click", (10, 20))),
    ({"type": "done", "text": "finished"}, ("done", "finished")),
    ({"action": "scroll", "x": 5, "y": 5, "clicks": 3, "direction": "down"}, ("scroll", -3)),
])
def test_real_model_shapes_accepted(screen, data, expect):
    a = parse_action(data, screen.capture(1))
    name, value = expect
    assert a.action == name
    got = {"key": a.keys, "type_text": a.text, "done": a.text, "scroll": a.amount}.get(name, (a.x, a.y))
    assert got == value


class _FakeShot:
    def __init__(self, w, h):
        self.size = (w, h)
        self.bgra = b"\x10\x20\x30\xff" * (w * h)


class _FakeMss:
    """Like mss on Windows: handles only work on the thread that made them."""

    made = []
    fail_next = 0

    def __init__(self):
        import threading

        self.thread = threading.current_thread()
        self.monitors = [{"left": 0, "top": 0, "width": 4, "height": 2}, {"left": 0, "top": 0, "width": 4, "height": 2}]
        _FakeMss.made.append(self)

    def grab(self, box):
        import threading

        if threading.current_thread() is not self.thread or _FakeMss.fail_next:
            _FakeMss.fail_next = max(0, _FakeMss.fail_next - 1)
            raise RuntimeError("gdi32.BitBlt() failed")
        return _FakeShot(box["width"], box["height"])

    def close(self):
        pass


@pytest.fixture
def fake_mss(monkeypatch):
    import sys
    import types

    mod = types.ModuleType("mss")
    mod.mss = _FakeMss
    monkeypatch.setitem(sys.modules, "mss", mod)
    _FakeMss.made, _FakeMss.fail_next = [], 0
    return _FakeMss


def test_capture_from_worker_thread_uses_its_own_handles(fake_mss):
    """The desktop app makes the grabber on one thread and captures on another."""
    import threading

    g = capture.MssGrabber(sleep=lambda s: None)
    mon = g.monitors()[1]  # handles made on this thread
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("img", g.grab(mon)))
    t.start()
    t.join(5)
    assert out["img"].size == (4, 2)
    assert len(fake_mss.made) == 2  # one per thread
    g.close()


def test_capture_retries_then_uses_backup_then_plain_error(fake_mss, monkeypatch):
    def no_gdi(m):
        raise OSError("plain GDI failed on purpose")

    monkeypatch.setattr(capture, "gdi_grab", no_gdi)  # independent of the real screen
    g = capture.MssGrabber(sleep=lambda s: None)
    mon = g.monitors()[1]
    fake_mss.fail_next = 1
    assert g.grab(mon).size == (4, 2)  # second try works
    fake_mss.fail_next = 2
    monkeypatch.setattr(capture.MssGrabber, "_pillow_grab", staticmethod(lambda m: Image.new("RGB", (4, 2))))
    assert g.grab(mon).size == (4, 2)  # backup method
    fake_mss.fail_next = 2

    def broken(m):
        raise OSError("screen grab failed")

    monkeypatch.setattr(capture.MssGrabber, "_pillow_grab", staticmethod(broken))
    with pytest.raises(capture.CaptureError) as e:
        g.grab(mon)
    assert "could not take a screenshot" in str(e.value)
    assert "BitBlt" not in str(e.value)


def test_real_pointer_glides_smoothly_before_a_click():
    from parachute.screen.actions import Action, Executor

    inp = FakeInput()
    inp.pos = (0, 0)
    slept = []
    ex = Executor(inp, sleep=slept.append, glide_seconds=0.35)
    mon = capture.Monitor(1, 0, 0, 1000, 800)
    frame = capture.Frame(mon, Image.new("RGB", (1000, 800)), 0.0)
    assert ex.run(Action(action="click", x=500, y=400, reason="t"), frame).ok
    moves = [e for e in inp.log if e[0] == "move"]
    assert len(moves) > 10  # many small steps, not one jump
    xs = [m[1] for m in moves]
    assert xs == sorted(xs) and moves[-1][1:] == (500, 400)
    assert inp.log[-1] == ("click", "left", 1)
    assert 0.3 <= sum(slept) <= 0.8  # glide plus the short hover pause


class FakeWindows:
    def __init__(self, open_apps):
        self.open = list(open_apps)
        self.fronted = []

    def find(self, name):
        from parachute.screen.windows import Window, pick

        return pick([Window(i + 1, t, e) for i, (t, e) in enumerate(self.open)], name)

    def bring_to_front(self, hwnd):
        self.fronted.append(hwnd)
        return True


def test_open_app_reuses_an_open_browser_with_a_new_tab():
    inp, wins = FakeInput(), FakeWindows([("Bike24 – Zen Browser", "zen")])
    ex = Executor(inp, sleep=lambda s: None, windows=wins)
    res = ex.run(parse_action({"action": "open_app", "app": "Zen Browser", "url": "velofactory.ch", "reason": "r"}, None), None)
    assert res.ok and "already open" in res.message and "new tab" in res.message
    assert wins.fronted == [1]
    assert inp.log == [("hotkey", ["ctrl", "t"]), ("type", "velofactory.ch"), ("hotkey", ["enter"])]
    assert ("hotkey", ["win"]) not in inp.log  # no second browser window


def test_open_app_starts_the_app_only_when_it_is_not_open():
    inp, wins = FakeInput(), FakeWindows([("Document - Word", "winword")])
    ex = Executor(inp, sleep=lambda s: None, windows=wins)
    res = ex.run(parse_action({"action": "open_app", "app": "OneNote", "reason": "r"}, None), None)
    assert "started OneNote" in res.message and wins.fronted == []
    assert inp.log == [("hotkey", ["win"]), ("type", "OneNote"), ("hotkey", ["enter"])]


def test_finding_open_windows():
    from parachute.screen.windows import Window, pick

    wins = [Window(1, "Parachute", "parachute"), Window(2, "Google - Mozilla Firefox", "firefox"),
            Window(3, "Notes about Zen - Notepad", "notepad"), Window(4, "Personal - OneNote", "onenote")]
    assert pick(wins, "Zen") is None  # a page title mentioning Zen is not the Zen browser
    assert pick(wins, "Firefox").hwnd == 2
    assert pick(wins, "onenote").hwnd == 4
    assert pick(wins, "Microsoft Edge") is None


def test_waits_are_kept_short():
    from parachute.screen.actions import WAIT_CAP

    inp, slept = FakeInput(), []
    ex = Executor(inp, sleep=slept.append, windows=FakeWindows([]))
    ex.run(parse_action({"action": "wait", "seconds": 8, "reason": "r"}, None), None)
    assert sum(slept) <= WAIT_CAP + 0.01


def test_instructions_say_never_open_a_second_window():
    from parachute.agent.loop import instructions

    text = instructions(1280, 720, "")
    assert "Never open a second window of an app that is" in text and "open_app" in text
