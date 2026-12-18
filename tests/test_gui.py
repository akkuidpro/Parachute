"""Desktop app widgets, run without a screen (Qt offscreen)."""

import os
import threading
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

from parachute import config  # noqa: E402
from parachute.gui import popups  # noqa: E402
from parachute.gui.app import Invoker, ParachuteApp  # noqa: E402
from parachute.gui.pill import Pill, top_left  # noqa: E402
from parachute.voice.listener import ACTING, LISTENING, PAUSED  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def pump(qapp, until, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end and not until():
        qapp.processEvents()
        time.sleep(0.01)
    return until()


def test_pill_has_fixed_size_sits_at_top_and_ignores_the_mouse(qapp):
    p = Pill()
    p.set_status("listening", "Listening", "")
    w = p.width()
    p.set_status("acting", "Working", "Step 3 · type 40 characters (write the note) " * 5)
    assert p.width() == w  # never resized: no flicker
    p.appear()
    assert pump(qapp, lambda: p.windowOpacity() >= 1.0 and p.pos() == top_left(p.width()))
    geo = qapp.primaryScreen().availableGeometry()
    assert abs(p.x() + p.width() // 2 - geo.center().x()) <= 1 and p.y() <= geo.top() + 20
    assert p.windowFlags() & Qt.WindowType.WindowTransparentForInput
    p.disappear()
    assert pump(qapp, lambda: not p.isVisible())


def test_heard_bar_goes_away_if_no_command_follows(qapp, monkeypatch):
    from parachute.gui import pill as pill_mod

    monkeypatch.setattr(pill_mod, "HEARD_HIDE_S", 0.1)
    p = Pill()
    p.set_status("heard", "Listening…", "Say your command")
    p.appear()
    assert pump(qapp, lambda: not p.isVisible() and not p.wanted)


def test_confirm_card_enter_and_esc(qapp):
    results = []
    for key in (Qt.Key.Key_Return, Qt.Key.Key_Escape):
        card = popups.ConfirmCard("click Send", "Sending a message or email")
        card.finished.connect(results.append)
        card.present()
        QTest.keyClick(card, key)
    assert results == [True, False]


def test_preview_runs_out_or_cancels(qapp):
    got = []
    card = popups.PreviewCard("open notepad", "", 0.2)
    card.finished.connect(got.append)
    card.present()
    assert pump(qapp, lambda: got == [True])
    card = popups.PreviewCard("open notepad", "", 5)
    card.finished.connect(got.append)
    card.present()
    card.finish(False)
    assert got == [True, False]


def test_input_card_returns_text(qapp):
    got = []
    card = popups.InputCard("Type a command", "", "", "Run", "Cancel")
    card.finished.connect(got.append)
    card.present()
    QTest.keyClicks(card.edit, "open notepad")
    QTest.keyClick(card.edit, Qt.Key.Key_Return)
    assert got == ["open notepad"]


def test_invoker_waits_for_gui_result(qapp):
    inv = Invoker()
    out = {}

    def worker():
        out["v"] = inv.wait(lambda done: done(42))

    t = threading.Thread(target=worker)
    t.start()
    assert pump(qapp, lambda: "v" in out)
    t.join(1)
    assert out["v"] == 42


def test_invoker_stops_waiting_when_stopped(qapp):
    inv = Invoker()
    out = {}
    stopped = threading.Event()

    def worker():
        out["v"] = inv.wait(lambda done: None, stopped=stopped.is_set, default="nope")

    t = threading.Thread(target=worker)
    t.start()
    stopped.set()
    assert pump(qapp, lambda: "v" in out)
    assert out["v"] == "nope"


class FakeListener:
    def __init__(self, wanted):
        self.listening_wanted = wanted


def test_bar_only_after_wake_phrase_and_while_working(qapp):
    app = ParachuteApp(qapp, config.Config())
    app.listener = FakeListener(True)
    app.show_state(LISTENING, "")
    assert pump(qapp, lambda: app.dot.isVisible() and not app.pill.isVisible())  # only the tiny line
    app.show_state(LISTENING, "Yes? Say the command.")
    assert pump(qapp, lambda: app.pill.isVisible() and not app.dot.isVisible())
    assert app.pill.state == "heard"
    app.show_state(ACTING, "open notepad")
    assert app.pill.isVisible() and app.pill.state == "acting"
    app.show_state(LISTENING, "")  # task finished: back to listening, bar goes away
    assert pump(qapp, lambda: not app.pill.isVisible() and app.dot.isVisible())
    app.listener = FakeListener(False)
    app.show_state(PAUSED, "")
    assert pump(qapp, lambda: not app.pill.isVisible() and not app.dot.isVisible())
    assert "Start listening" in app.act_toggle.text()
    app.tray.hide()


def test_cards_stack_under_the_bar_without_overlap(qapp):
    app = ParachuteApp(qapp, config.Config())
    app.listener = FakeListener(True)
    app.show_state(ACTING, "open notepad")
    card = popups.PreviewCard("open notepad", "", 30)
    card.present()
    app.toast("Done after 3 steps: Notepad is open.", "ok")
    toast = app._toast

    def settled():
        return (app.pill.windowOpacity() >= 1 and card.windowOpacity() >= 1 and toast.windowOpacity() >= 1
                and card.pos() == popups.Stack.target(card) and toast.pos() == popups.Stack.target(toast))

    assert pump(qapp, settled)
    bar_bottom = app.pill.y() + 10 + 48
    assert card.y() + 10 > bar_bottom                       # card's visible top under the bar
    assert toast.y() + 10 > card.y() + card.height() - 14   # toast under the card
    assert card.width() == toast.width() == app.pill.width() + 4  # same visible width (440)
    card.finish(False)
    assert pump(qapp, lambda: toast.pos() == popups.Stack.target(toast) and card not in popups.Stack.open)
    toast.finish(None)
    app.tray.hide()


def test_confirm_from_a_worker_thread_uses_the_popup(qapp):
    app = ParachuteApp(qapp, config.Config())
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("v", app.confirm("click Send\n\nWhy Parachute asks: Sending.")))
    t.start()
    def visible():
        return [w for w in qapp.topLevelWidgets() if isinstance(w, popups.ConfirmCard) and w.isVisible()]

    assert pump(qapp, lambda: bool(visible()))
    card = visible()[0]
    QTest.keyClick(card, Qt.Key.Key_Return)
    assert pump(qapp, lambda: "v" in out)
    assert out["v"] is True
    app.tray.hide()


def test_app_starts_and_runs_a_typed_command(qapp, monkeypatch, consented):
    """Start-up flow with fakes: consent given, model present, agent ready -> listener runs
    a typed command through the preview card and the agent."""
    from parachute import cli
    from parachute.agent.loop import Agent
    from parachute.screen import capture
    from parachute.screen.actions import Executor
    from parachute.voice import app as voice_app, transcribe
    from tests.test_agent import Scripted, act
    from tests.test_screen import FakeGrabber, FakeInput

    cfg, path, _ = config.load()
    cfg.listening.confirm_delay_seconds = 0.1
    inp = FakeInput()
    agent = Agent(Scripted([act(action="click", x=10, y=10, reason="open it"), act(action="done", text="ok"),
                            act(action="done", text="ok", confirmed=True)]),
                  capture.Screen(FakeGrabber()), Executor(inp, sleep=lambda s: None),
                  sleep=lambda s: None, window_title=lambda: "")

    class P:
        def close(self):
            pass

    monkeypatch.setattr(cli, "_make_agent", lambda cfg, interactive=True: (agent, P()))
    monkeypatch.setattr(cli, "_APPS", ["Notepad"])
    monkeypatch.setattr(transcribe, "is_downloaded", lambda name: True)
    monkeypatch.setattr(voice_app, "load_transcriber", lambda cfg, hot="": (lambda audio: ""))
    app = ParachuteApp(qapp, cfg, path)
    app.start()
    assert pump(qapp, lambda: app._worker is not None, timeout=10)
    app.listener.submit("open notepad")
    assert pump(qapp, lambda: ("click", ) in [e[:1] for e in inp.log], timeout=10)
    assert pump(qapp, lambda: app._toast is not None and "Done" in app._toast.findChildren(QtWidgets.QLabel)[0].text(),
                timeout=10)
    app.listener.quit()
    app._worker.join(3)
    app.tray.hide()


def test_preview_card_has_only_cancel_and_esc_cancels(qapp):
    card = popups.PreviewCard("open notepad", "", 5)
    texts = [b.text() for b in card.findChildren(QtWidgets.QPushButton)]
    assert len(texts) == 1 and "Cancel" in texts[0]
    assert not any("Do it now" in t for t in texts)
    got = []
    card.finished.connect(got.append)
    card.present()
    card.findChildren(QtWidgets.QPushButton)[0].click()
    assert got == [False]


def test_default_countdown_is_four_seconds():
    assert config.Config().listening.confirm_delay_seconds == 4.0


def test_worker_threads_get_plain_window_handles(qapp):
    """The freeze after 'Do it now': a worker thread created a window handle. Now the handles are
    made on the GUI thread and workers only read ints."""
    cfg = config.Config()
    app = ParachuteApp(qapp, cfg)
    try:
        app.toast("hello")
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("h", app.overlay_handles()))
        t.start()
        t.join(2)
        assert all(isinstance(h, int) and h for h in out["h"])
        assert len(out["h"]) == 4  # bar, edge line, quick panel, message
        app._toast.finish(None)
        assert len(app.overlay_handles()) == 3
        from parachute.gui import win

        with win.hidden(out["h"]):  # off Windows a no-op, must not touch Qt
            pass
    finally:
        app.tray.hide()


def test_hotkey_combo_for_windows():
    from parachute.gui import hotkey

    flags, vk = hotkey.win32_combo("ctrl+alt+p")
    assert flags == hotkey.MOD_CONTROL | hotkey.MOD_ALT | hotkey.MOD_NOREPEAT and vk == ord("P")
    flags, vk = hotkey.win32_combo("ctrl+shift+f9")
    assert flags & hotkey.MOD_SHIFT and vk == 0x78


def test_hotkey_fallback_runs_on_gui_thread(qapp, monkeypatch):
    from parachute.gui import hotkey
    from parachute.ui import keys

    started = {}

    class FakeHotkey:
        def __init__(self, combo, cb):
            started["cb"] = cb

        def start(self):
            pass

        def stop(self):
            pass

    monkeypatch.setattr(keys, "Hotkey", FakeHotkey)
    monkeypatch.setattr(hotkey.sys, "platform", "linux")
    seen = []
    h = hotkey.make_hotkey(qapp, "ctrl+alt+p", lambda: seen.append(threading.current_thread()))
    threading.Thread(target=started["cb"]).start()
    assert pump(qapp, lambda: seen)
    assert seen[0] is threading.main_thread()
    h.stop()


def test_errors_in_threads_are_logged_not_fatal(caplog, tmp_path, monkeypatch):
    import logging

    from parachute import paths
    from parachute.gui import app as gui_app

    monkeypatch.setattr(paths, "log_file", lambda: tmp_path / "parachute.log")
    old_hook, old_thread_hook = __import__("sys").excepthook, threading.excepthook
    try:
        gui_app.install_crash_logging()
        with caplog.at_level(logging.ERROR, logger="parachute.gui"):
            t = threading.Thread(target=lambda: 1 / 0, name="boom")
            t.start()
            t.join()
        assert any("boom" in r.getMessage() for r in caplog.records)
        assert (tmp_path / "crash-report.txt").exists()
    finally:
        import faulthandler
        import sys

        faulthandler.disable()
        sys.excepthook, threading.excepthook = old_hook, old_thread_hook


def test_a_two_second_countdown_chosen_in_settings_stays(tmp_path):
    from parachute.gui import app as gui_app

    path = tmp_path / "config.toml"
    cfg, _, _ = config.load(path)
    config.set_value("listening", "confirm_delay_seconds", 2.0, path)
    cfg, _, _ = config.load(path)
    assert cfg.listening.confirm_delay_seconds == 2.0
    gui_app._migrate_settings(cfg, path)
    assert cfg.listening.confirm_delay_seconds == 2.0
    assert config.load(path)[0].listening.confirm_delay_seconds == 2.0


def test_screenshot_selftest_reports_each_method(monkeypatch):
    from parachute.screen import capture, selftest
    from tests.test_screen import FakeGrabber

    class G(capture.MssGrabber):
        def __init__(self):
            self.fake = FakeGrabber()
            self._preferred = "mss"
            self._sleep = lambda s: None

        def monitors(self):
            return self.fake.monitors()

        def _mss_grab(self, monitor, fresh):
            raise RuntimeError("gdi32.BitBlt() failed")

        @staticmethod
        def _pillow_grab(monitor):
            from PIL import Image

            return Image.linear_gradient("L").convert("RGB")

        def close(self):
            pass

    def no_gdi(monitor):
        raise OSError("plain GDI failed on purpose")

    monkeypatch.setattr(capture, "MssGrabber", G)
    monkeypatch.setattr(capture, "gdi_grab", no_gdi)  # independent of the real screen
    ok, report = selftest.run()
    assert ok
    assert "1 mss (this thread): FAILED RuntimeError" in report
    assert "2 mss (other thread): FAILED" in report
    assert "3 Pillow ImageGrab: OK" in report
    assert "4 plain GDI: FAILED" in report  # no Windows here
    assert "5 normal Parachute capture: OK" in report
    assert "DPI awareness" in report and "administrator" in report


def test_tray_has_screenshot_test_and_logs(qapp):
    app = ParachuteApp(qapp, config.Config())
    try:
        names = [a.text() for a in app._menu.actions()]
        assert "Test screenshot" in names and "Open log folder" in names
    finally:
        app.tray.hide()


def test_three_tasks_in_a_row_and_hotkey_toggles_keep_the_bar_working(qapp):
    """After the first task the bar once stayed away (a crash in show_state)."""
    app = ParachuteApp(qapp, config.Config())
    app.listener = FakeListener(True)
    for n in range(3):
        app.show_state(LISTENING, "Yes? Say the command.")
        assert pump(qapp, lambda: app.pill.isVisible() and app.pill.windowOpacity() >= 1), f"task {n}"
        app.show_state(ACTING, "open notepad")
        app.show_state(LISTENING, "")
        assert pump(qapp, lambda: not app.pill.isVisible() and app.dot.isVisible())
        for _ in range(2):  # Ctrl+Alt+P off and on again
            app.listener = FakeListener(False)
            app.show_state(PAUSED, "")
            assert pump(qapp, lambda: not app.dot.isVisible())
            app.listener = FakeListener(True)
            app.show_state(LISTENING, "")
            assert pump(qapp, lambda: app.dot.isVisible())
    app.tray.hide()


def test_settings_window_saves_and_says_when_a_restart_is_needed(qapp, tmp_path):
    from parachute.gui import settings

    path = tmp_path / "config.toml"
    cfg, _, _ = config.load(path)
    card = settings.SettingsCard(cfg, signed_in="ChatGPT (Codex)", microphones=[("3", "Mic array")])
    got = []
    card.finished.connect(got.append)
    card.present()
    assert card.start.name == "sky" and not card.needs_restart()
    card.permission.setCurrentIndex(card.permission.findData("strict"))
    card.countdown.setValue(6)
    assert not card.needs_restart() and card.restart_note.text() == ""
    card.name.setText("Hey Nova")
    assert card.needs_restart() and "restarts" in card.restart_note.text()
    assert "hello nova" in card.name_hint.text()
    card._save()
    new = got[0]
    changes = settings.apply(cfg, card.start, new, path)
    assert set(changes) >= {"name", "permission", "countdown"}
    saved = config.load(path)[0]
    assert saved.listening.wake_phrase == "hey nova" and saved.safety.confirm_level == "strict"
    assert saved.listening.confirm_delay_seconds == 6.0 and saved.listening.wake_alternates == ""
    assert "#" in path.read_text(encoding="utf-8")  # comments kept


def test_settings_cannot_turn_off_safety(qapp):
    from parachute.gui import settings

    card = settings.SettingsCard(config.Config())
    options = [card.permission.itemData(i) for i in range(card.permission.count())]
    assert options == ["big", "important", "strict"]  # no "never ask"
    texts = " ".join(lab.text() for lab in card.findChildren(QtWidgets.QLabel))
    assert "Esc twice stops everything" in texts
    card.finish(None)


def test_tray_settings_opens_the_window(qapp):
    from parachute.gui import settings

    app = ParachuteApp(qapp, config.Config())
    app.open_settings()
    assert isinstance(app._settings, settings.SettingsCard) and app._settings.isVisible()
    app._settings.finish(None)
    assert app._settings is None
    app.tray.hide()


def test_top_line_shows_the_true_state(qapp):
    from parachute.gui.pill import EdgeDot

    dot = EdgeDot()
    dot.set_tone("restarting")
    assert dot.tone == "restarting"
    dot.set_tone("nonsense")
    assert dot.tone == "restarting"
    dot.appear()
    assert dot._timer.isActive() or __import__("parachute.gui.motion", fromlist=["x"]).reduce_motion()
    dot.disappear()
    assert not dot._timer.isActive()


def test_buttons_animate_on_hover_and_respect_reduce_motion(qapp, monkeypatch):
    from PySide6.QtCore import QEvent

    from parachute.gui import motion

    b = motion.Button("Save", True)
    b.event(QEvent(QEvent.Type.Enter))
    assert b.hover.anim.duration() == motion.HOVER_MS or b.hover.value == 1
    monkeypatch.setenv("PARACHUTE_REDUCE_MOTION", "1")
    motion.reduce_motion.cache_clear()
    try:
        b2 = motion.Button("Cancel")
        b2.event(QEvent(QEvent.Type.Enter))
        assert b2.hover.value == 1.0  # jumps straight to the end, no animation
        b2.event(QEvent(QEvent.Type.Leave))
        assert b2.hover.value == 0.0
    finally:
        motion.reduce_motion.cache_clear()


def test_settings_fields_get_hover_effects(qapp):
    from parachute import config
    from parachute.gui.motion import FieldHover
    from parachute.gui.settings import SettingsCard

    card = SettingsCard(config.Config())
    assert any(isinstance(c, FieldHover) for c in card.model.children())
    assert any(isinstance(c, FieldHover) for c in card.sense.children())


def test_hover_panel_opens_only_when_allowed_and_sends_typed_commands(qapp):
    from parachute.gui.panel import QuickPanel

    cfg = config.Config()
    app = ParachuteApp(qapp, cfg)

    class L:
        state = "listening"
        listening_wanted = True
        sent = []

        def submit(self, c):
            self.sent.append(c)

    app.listener = L()
    assert app._panel_allowed()
    app._open_panel()
    assert app.panel.is_open
    app.panel.edit.setText("open notepad")
    app.panel._send()
    assert L.sent == ["open notepad"] and not app.panel.is_open
    L.state = "acting"
    assert not app._panel_allowed()  # never during a task
    p = QuickPanel()
    p.set_recent(["open zen", "search for dt swiss wheels"])
    assert len(p._chips) == 2 and p.height() > 100


def test_bar_shows_live_progress_words(qapp):
    cfg = config.Config()
    app = ParachuteApp(qapp, cfg)
    app.pill.set_status("acting", "Starting…", "open zen")
    app.show_phase(3, 25, "Opening Zen", "open zen")
    assert app.pill.text == "Opening Zen…" and app.pill.sub.startswith("Step 3 of up to 25")


def test_sticky_notes_stay_step_aside_during_tasks_and_close(qapp):
    from parachute.gui.notes import Board

    b = Board()
    n1 = b.add("Answer", "500-700 CHF", "answer")
    n2 = b.add("Shipping", "5.99 EUR")
    assert b.notes == [n1, n2] and n2.y() >= n1.y()
    b.step_aside()
    n3 = b.add("Later", "made during a task")
    assert b.stepped_aside and n3 in b.notes
    b.come_back()
    assert not b.stepped_aside
    n1.copy()
    from PySide6.QtWidgets import QApplication

    assert QApplication.clipboard().text() in ("500-700 CHF", "")  # offscreen clipboard may be empty
    n1.dismiss()
    assert b.notes == [n2, n3]


def test_settings_has_web_search_switch_off_by_default(qapp):
    from parachute.gui.settings import SettingsCard

    card = SettingsCard(config.Config())
    assert not card.web.isChecked() and card.choices().web_search is False
    card.web.setChecked(True)
    assert card.needs_restart()


def test_consent_notice_lists_questions_and_web_search():
    from parachute.safety.consent import notice

    cfg = config.Config()
    assert "WITHOUT screenshots" in notice(cfg) and "Web search is ON" not in notice(cfg)
    cfg.privacy.web_search = True
    assert "Web search is ON" in notice(cfg)


def test_codex_web_search_only_when_switched_on():
    from parachute.providers import codex

    assert 'web_search = "disabled"' in codex.codex_config(False)
    assert 'web_search = "cached"' in codex.codex_config(True)


def test_copy_diagnostics_takes_the_last_lines_without_secrets(tmp_path, monkeypatch):
    from parachute import paths
    from parachute.gui import app as gui_app

    log_file = tmp_path / "parachute.log"
    log_file.write_text("".join(f"line {i}\n" for i in range(300)) + "token sk-abcdefghijklmnopqrstuvwxyz123\n",
                        encoding="utf-8")
    monkeypatch.setattr(paths, "log_file", lambda: log_file)
    text = gui_app.diagnostics()
    assert "line 299" in text and "line 50\n" not in text
    assert "sk-abcdefghijklmnopqrstuvwxyz123" not in text
