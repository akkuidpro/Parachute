"""Parachute as a desktop app: the listening bar, clean pop-ups and a tray icon.

Ctrl+Alt+P shows the pill and listens; pressing it again hides the pill and closes the
microphone. Parachute starts hidden (paused). No console window; logs go to the text log only.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
from typing import Callable

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QIcon, QPainter, QPixmap, QRadialGradient
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from parachute import config, logging_setup, net, paths
from parachute.voice.app import ListenApp
from parachute.voice.listener import ACTING, MIC_PROBLEM, PAUSED, RESTARTING, UNDERSTANDING

log = logging.getLogger("parachute.gui")


class Invoker(QObject):
    """Run code on the GUI thread from any thread, optionally waiting for a result."""

    _call = Signal(object)

    def __init__(self):
        super().__init__()
        self._call.connect(self._run, Qt.ConnectionType.QueuedConnection)

    def _run(self, fn) -> None:
        try:
            fn()
        except Exception:
            log.exception("GUI call failed")

    def post(self, fn: Callable[[], None]) -> None:
        self._call.emit(fn)

    def wait(self, start: Callable[[Callable[[object], None]], None], *, stopped: Callable[[], bool] = lambda: False,
             on_stop: Callable[[], None] | None = None, default=None):
        """start(done) runs on the GUI thread and must call done(result) once."""
        event, box = threading.Event(), {"value": default}

        def done(value) -> None:
            box["value"] = value
            event.set()

        self.post(lambda: start(done))
        while not event.wait(0.05):
            if stopped():
                if on_stop:
                    self.post(on_stop)
                event.wait(1.0)
                return default
        return box["value"]


def tray_icon(active: bool) -> QIcon:
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    g = QRadialGradient(32, 32, 30)
    if active:
        g.setColorAt(0, QColor(140, 196, 255))
        g.setColorAt(1, QColor(40, 110, 240))
    else:
        g.setColorAt(0, QColor(200, 204, 212))
        g.setColorAt(1, QColor(130, 136, 148))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(g)
    p.drawEllipse(4, 4, 56, 56)
    p.setBrush(QColor(255, 255, 255, 235))
    p.drawEllipse(22, 22, 20, 20)
    p.end()
    return QIcon(pm)


class GuiListenApp(ListenApp):
    """The voice loop of `listen`, with the bar and pop-ups instead of console text."""

    def __init__(self, ui: "ParachuteApp", cfg, agent, provider, config_path, apps):
        self.ui = ui
        super().__init__(cfg, agent, provider, config_path, apps)
        self.indicator = _HideOverlays(ui)
        self._capture_without_dot()
        agent.confirm = ui.confirm
        agent.ask_user = self._ask_aloud
        agent.executor.on_point = ui.point  # your real mouse pointer does the clicking

    def show(self, state: str, detail: str = "") -> None:
        self._last = (state, detail)
        self.ui.invoker.post(lambda: self.ui.show_state(state, detail))

    def _ask_aloud(self, question: str) -> str:
        """Parachute needs you: the card shows the question, the voice (if on) says it."""
        threading.Thread(target=self.say, args=(question,), daemon=True).start()
        try:
            return self.ui.ask(question)
        finally:
            self.speaker.stop()  # answering the card silences it

    def show_answer(self, question: str, text: str) -> None:
        self.ui.invoker.post(lambda: self.ui.notes.add(question, text, "answer"))

    def show_note(self, title: str, text: str) -> None:
        self.ui.invoker.post(lambda: self.ui.notes.add(title, text, "note"))

    def notify(self, message: str) -> None:
        if message.startswith("Answered: "):
            log.info("Notice: answered a question (shown as a note)")
            return  # the answer note is the message
        log.info("Notice: %s", message)
        kind = "ok" if message.startswith("Done") else "warn" if message.startswith(("Needs", "Stopped", "Cancelled")) \
            else "error" if message.startswith("Failed") else "info"
        self.ui.invoker.post(lambda: self.ui.toast(message, kind))

    def checking(self, command: str) -> None:
        def show() -> None:
            self.ui.pill.set_status("acting", "Understanding…", command)
            self.ui.dot.disappear()
            self.ui.pill.appear()

        self.ui.invoker.post(show)

    def on_step(self, n: int, text: str) -> None:
        pass  # the bar shows on_phase instead: plain words, always moving

    def on_phase(self, n: int, text: str, command: str) -> None:
        limit = getattr(self.agent, "max_steps", 25)
        self.ui.invoker.post(lambda: self.ui.show_phase(n, limit, text, command))

    def preview(self, command: str, stopped) -> bool:
        from parachute.ui.keys import EscWatcher

        heard = self._heard.pop(command, "")
        cards = {}

        def start(done) -> None:
            cards["card"] = self.ui.preview_card(command, heard, self.cfg.listening.confirm_delay_seconds, done)

        def cancel() -> None:
            if "card" in cards:
                cards["card"].finish(False)

        try:
            watcher = EscWatcher().__enter__()
        except Exception:  # keyboard hook not available
            watcher = None
        try:
            return bool(self.ui.invoker.wait(start, stopped=lambda: stopped() or bool(watcher and watcher.pressed),
                                             on_stop=cancel, default=False))
        finally:
            if watcher:
                watcher.__exit__()

    def run_task(self, command: str, stopped) -> str:
        self.ui.hang.arm()
        try:
            return super().run_task(command, stopped)
        finally:
            self.ui.hang.disarm()

    def _killed(self) -> None:
        super()._killed()
        self.ui.invoker.post(lambda: self.ui.toast("Stopped: Esc was pressed twice. Listening is paused.", "warn"))


class _HideOverlays:
    """Used by ListenApp._capture_without_dot: hide our windows while the model's screenshot is taken."""

    def __init__(self, ui: "ParachuteApp"):
        self.ui = ui

    def hidden(self):
        from parachute.gui import win

        return win.hidden(self.ui.overlay_handles())


class ParachuteApp(QObject):
    def __init__(self, qapp: QApplication, cfg: config.Config, config_path=None):
        super().__init__()
        from parachute.gui import popups
        from parachute.gui.pill import EdgeDot, Pill

        self.qapp = qapp
        self.cfg = cfg
        self.config_path = config_path
        self.invoker = Invoker()
        self.pill = Pill()
        self.dot = EdgeDot()
        popups.Stack.top = self._cards_top
        self.listen_app: GuiListenApp | None = None
        self.listener = None
        self.provider = None
        self.hotkey = None
        self._toast = None
        self._worker = None
        # Window handles are created here, on the GUI thread. Worker threads only ever get these
        # plain numbers (a worker creating a window handle froze the app after "Do it now").
        from parachute.gui.panel import HoverWatch, QuickPanel

        self.panel = QuickPanel()
        self.panel.submitted.connect(self._panel_command)
        self.panel.toggled.connect(self._panel_toggle)
        self.pill.stop.clicked.connect(self._stop_clicked)
        self._stop_handle = int(self.pill.stop.winId())
        self._handles = [int(self.pill.winId()), int(self.dot.winId()), int(self.panel.winId()), self._stop_handle]
        self.hover = HoverWatch(self.dot, self._panel_allowed, self._open_panel)
        from parachute.gui.notes import Board

        self.notes = Board()
        self._toast_handle = 0
        self.hang = HangWatch()
        self._make_tray()

    # --- tray ------------------------------------------------------------------
    def _make_tray(self) -> None:
        self.tray = QSystemTrayIcon(tray_icon(False))
        self.tray.setToolTip("Parachute: starting")
        menu = QMenu()
        hk = self.cfg.listening.pause_hotkey.title().replace("+", "+")
        self.act_toggle = QAction(f"Start listening  ({hk})", menu)
        self.act_toggle.triggered.connect(self.toggle)
        menu.addAction(self.act_toggle)
        act_type = QAction("Type a command…", menu)
        act_type.triggered.connect(self.type_command)
        menu.addAction(act_type)
        menu.addSeparator()
        group = QActionGroup(menu)
        self.act_wake = QAction(f"Wake mode: after “{self.cfg.listening.wake_phrase}”", menu, checkable=True)
        self.act_open = QAction("Open mode: everything you say", menu, checkable=True)
        for a in (self.act_wake, self.act_open):
            group.addAction(a)
            menu.addAction(a)
        (self.act_open if self.cfg.listening.mode == "open" else self.act_wake).setChecked(True)
        self.act_wake.triggered.connect(lambda: self.set_mode("wake"))
        self.act_open.triggered.connect(lambda: self.set_mode("open"))
        menu.addSeparator()
        act_settings = QAction("Settings…", menu)
        act_settings.triggered.connect(self.open_settings)
        menu.addAction(act_settings)
        act_test = QAction("Test screenshot", menu)
        act_test.triggered.connect(self.test_screenshot)
        menu.addAction(act_test)
        self.act_debug = QAction("Save screenshots when a task fails (debug)", menu, checkable=True)
        self.act_debug.setChecked(self.cfg.debug.save_failed_task_screenshots)
        self.act_debug.toggled.connect(self.set_debug_shots)
        menu.addAction(self.act_debug)
        self.act_speech = QAction("Better speech recognition…", menu)
        self.act_speech.triggered.connect(self.better_speech)
        self.act_speech.setVisible(self.cfg.listening.whisper_model not in ("large-v3-turbo", "turbo", "large-v3"))
        menu.addAction(self.act_speech)
        act_logs = QAction("Open log folder", menu)
        act_logs.triggered.connect(self.open_logs)
        menu.addAction(act_logs)
        act_diag = QAction("Copy diagnostics", menu)
        act_diag.triggered.connect(self.copy_diagnostics)
        menu.addAction(act_diag)
        act_signout = QAction("Sign out of ChatGPT", menu)
        act_signout.triggered.connect(self.sign_out)
        menu.addAction(act_signout)
        menu.addSeparator()
        act_quit = QAction("Quit Parachute", menu)
        act_quit.triggered.connect(self.quit)
        menu.addAction(act_quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self.toggle() if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        self._menu = menu
        self.tray.show()

    # --- state shown on screen ---------------------------------------------------
    def overlays(self) -> list:
        items = [self.pill, self.dot]
        if self._toast is not None:
            items.append(self._toast)
        return items

    def overlay_handles(self) -> list[int]:
        """Safe to call from any thread: plain ints, no Qt calls."""
        return [h for h in (*self._handles, self._toast_handle) if h]

    def _cards_top(self) -> int:
        """Cards start right under the bar when it is shown, else near the top."""
        from parachute.gui.pill import MARGIN, TOP, top_left

        if self.pill.wanted:
            return self.pill.bottom() - 10
        return top_left(self.pill.width()).y() + TOP + MARGIN - 20

    def show_state(self, state: str, detail: str) -> None:
        """Paused: nothing on screen. Listening: only a tiny line at the top edge. After the wake
        phrase and while working: the bar."""
        from parachute.gui import popups

        listening = self.listener.listening_wanted if self.listener else False
        hk = self.cfg.listening.pause_hotkey
        self.act_toggle.setText(("Stop listening" if listening else "Start listening") + f"  ({hk})")
        self.tray.setIcon(tray_icon(state != PAUSED))
        was = self.pill.wanted
        if state != ACTING:
            self.notes.come_back()
        if state == PAUSED:
            self.tray.setToolTip(f"Parachute: paused, microphone off. {hk} to listen")
            self.pill.disappear()
            self.dot.disappear()
        elif state == ACTING and detail.startswith("Thinking about: "):  # a question: no PC control
            self.panel.close_panel()
            question = detail.removeprefix("Thinking about: ")
            self.tray.setToolTip(f"Parachute: thinking about “{question}”")
            self.pill.set_status("acting", "Thinking about your question…", question)
            self.dot.disappear()
            self.pill.appear()
        elif state == ACTING:
            self.panel.close_panel()  # never in the way (or holding the keyboard) during a task
            self.notes.step_aside()   # notes never cover what Parachute clicks
            self.tray.setToolTip(f"Parachute: working on “{detail}”")
            self.pill.set_status("acting", "Starting…", detail)
            self.dot.disappear()
            self._safe(self._clear_cards)  # old messages go away when a task starts
            self.pill.appear()
        elif detail in (RESTARTING, MIC_PROBLEM):  # still listening; the line at the top says why
            problem = detail == MIC_PROBLEM
            self.tray.setToolTip("Parachute: microphone problem, trying again…" if problem
                                 else "Parachute: restarting the microphone…")
            self.pill.disappear()
            self.dot.set_tone("problem" if problem else "restarting")
            self.dot.appear()
        elif detail == UNDERSTANDING:  # you stopped speaking; the sentence is being read
            self.pill.set_status("acting", "Understanding…", "")
            self.dot.disappear()
            self.pill.appear()
        elif detail:  # the wake phrase was heard
            self.tray.setToolTip("Parachute: listening for your command")
            self.pill.set_status("heard", "Listening…", "Say your command")
            self.dot.disappear()
            self.pill.appear()
        else:
            mode = self.listen_app.filter.mode if self.listen_app else "wake"
            self.tray.setToolTip("Parachute: listening" + (f" for “{self.cfg.listening.wake_phrase}”"
                                                             if mode == "wake" else " to everything"))
            self.pill.disappear()
            self.dot.set_tone("listening")
            self.dot.appear()

        if was != self.pill.wanted:
            popups.Stack.relayout()

    def _clear_cards(self) -> None:
        """Close messages (not questions): they must never cover what the agent works on."""
        from parachute.gui import popups

        for card in list(popups.Stack.open):
            if isinstance(card, popups.Toast):
                card.finish(None)

    @staticmethod
    def _safe(fn) -> None:
        """A cosmetic part failing must never stop the bar from updating."""
        try:
            fn()
        except Exception:
            log.exception("Overlay update failed")

    def _stop_clicked(self) -> None:
        if self.listener:
            self.listener.stop_task("stop button")
        self.pill.set_status("acting", "Stopping…", "")

    # --- quick panel (hover over the line at the top) ------------------------------
    def _panel_allowed(self) -> bool:
        from parachute.gui import popups

        if self.listener is None or self.listener.state == ACTING:
            return False
        return not any(not isinstance(c, popups.Toast) for c in popups.Stack.open)

    def _panel_state_text(self) -> tuple[str, bool]:
        on = bool(self.listener and self.listener.listening_wanted)
        if not on:
            return "Paused · microphone off", False
        mode = self.listen_app.filter.mode if self.listen_app else "wake"
        name = self.cfg.listening.wake_phrase
        return (f"Listening for “{name}”" if mode == "wake" else "Listening to everything"), True

    def _open_panel(self) -> None:
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QGuiApplication

        text, on = self._panel_state_text()
        self.panel.set_state(text, on)
        self.panel.set_recent(getattr(self.listen_app, "recent", []) if self.listen_app else [])
        geo = QGuiApplication.primaryScreen().geometry()
        self.panel.open_at(QPoint(geo.center().x(), geo.top()))

    def _panel_command(self, command: str) -> None:
        if self.listener:
            self.listener.submit(command)

    def _panel_toggle(self) -> None:
        if self.listener:
            self.listener.toggle("panel")
            QTimer.singleShot(150, lambda: self.panel.set_state(*self._panel_state_text()))

    def show_phase(self, n: int, limit: int, text: str, command: str) -> None:
        if self.pill.state == "acting":
            self.pill.set_status("acting", f"{text}…", f"Step {n} of up to {limit} · {command}")

    def toast(self, text: str, kind: str = "info") -> None:
        from parachute.gui.popups import Toast

        if self._toast is not None:
            try:
                self._toast.finish(None)
            except RuntimeError:
                pass
        t = Toast(text, kind)

        def gone(_=None, t=t) -> None:
            if self._toast is t:
                self._toast = None
                self._toast_handle = 0

        t.finished.connect(gone)
        self._toast = t
        self._toast_handle = int(t.winId())
        t.present()

    # --- pop-ups used by the agent (called from worker threads) ------------------
    def preview_card(self, command: str, heard: str, seconds: float, done):
        from parachute.gui.popups import PreviewCard

        card = PreviewCard(command, heard, seconds)
        card.finished.connect(done)
        card.present()
        return card

    def confirm(self, what: str) -> bool:
        from parachute.gui.popups import ConfirmCard

        text, _, why = what.partition("\n\nWhy Parachute asks: ")

        def start(done) -> None:
            card = ConfirmCard(text, why.rstrip("."))
            card.finished.connect(done)
            card.present()

        log.info("Asking for confirmation in a pop-up")
        self.hang.disarm()  # waiting for you is not a hang
        try:
            return bool(self.invoker.wait(start, default=False))
        finally:
            self.hang.arm()

    def ask(self, question: str) -> str:
        from parachute.gui.popups import InputCard

        def start(done) -> None:
            card = InputCard("Parachute needs you", question, "Your answer", "Answer", "Stop the task")
            card.finished.connect(done)
            card.present()

        self.hang.disarm()
        try:
            return str(self.invoker.wait(start, default="") or "")
        finally:
            self.hang.arm()

    def point(self, kind: str, x: int, y: int) -> None:
        from parachute.gui import win

        hit = win.window_at(x, y)
        if hit and hit == self._stop_handle:
            # The agent clicks where our stop button sits (it cannot see it): step it aside briefly.
            gone = threading.Event()
            self.invoker.post(lambda: (self.pill.stop.hide(), gone.set()))
            gone.wait(1.0)
            self.invoker.post(lambda: QTimer.singleShot(1500, self.pill._place_stop))
            return
        if hit and win.owned_by_us(hit) and hit not in self._handles:
            # A Parachute card is under the click: put it away so the click reaches the app.
            log.warning("A Parachute card was under the click at (%d, %d); closing it first", x, y)
            gone = threading.Event()
            self.invoker.post(lambda: (self._clear_cards(), gone.set()))
            gone.wait(1.0)
            import time

            time.sleep(0.2)  # let the fade-out finish

    # --- actions -------------------------------------------------------------------
    def toggle(self) -> None:
        if self.listener:
            self.listener.toggle("hotkey")
        else:
            self.toast("Parachute is still starting. One moment…")

    def type_command(self) -> None:
        from parachute.gui.popups import InputCard

        if not self.listener:
            self.toast("Parachute is still starting. One moment…")
            return
        card = InputCard("Type a command", "", "e.g. open Notepad and type hello", "Run", "Cancel")
        card.finished.connect(lambda text: self.listener.submit(text) if text else None)
        card.present()

    def set_mode(self, mode: str) -> None:
        from parachute.gui.popups import NoticeCard
        from parachute.ui.tray import OPEN_MODE_WARNING

        if mode == "open":
            card = NoticeCard("Switch to open mode?", OPEN_MODE_WARNING.replace("\n\nSwitch to open mode?", ""),
                              ok="Switch", cancel="Keep wake mode")

            def chosen(ok) -> None:
                if ok:
                    self._apply_mode("open")
                else:
                    self.act_wake.setChecked(True)

            card.finished.connect(chosen)
            card.present()
        else:
            self._apply_mode("wake")

    def _apply_mode(self, mode: str) -> None:
        if self.listen_app:
            self.listen_app.set_mode(mode)
        else:
            config.set_value("listening", "mode", mode, self.config_path)
        (self.act_open if mode == "open" else self.act_wake).setChecked(True)
        self.toast("Open mode: everything you say is a command." if mode == "open"
                   else f"Wake mode: say “{self.cfg.listening.wake_phrase}” first.", "warn" if mode == "open" else "info")

    def open_settings(self) -> None:
        from parachute.gui import settings

        if getattr(self, "_settings", None) is not None:
            return
        signed_in = ""
        if self.provider is not None:
            try:
                signed_in = self.provider.describe()
            except Exception:
                signed_in = "yes"
        from parachute.voice.speak import installed_voices

        card = settings.SettingsCard(self.cfg, signed_in=signed_in, microphones=microphones(),
                                     voices=installed_voices())
        self._settings = card

        def chosen(result) -> None:
            self._settings = None
            if result == "sign out":
                self.sign_out()
                return
            if result is None:
                return
            restart = card.needs_restart()
            try:
                changes = settings.apply(self.cfg, card.start, result, self.config_path)
            except Exception as e:
                log.warning("Settings not saved: %s", e)
                self.toast(f"Settings could not be saved: {e}", "error")
                return
            log.info("Settings changed: %s", ", ".join(changes) or "nothing")
            self._apply_live(changes)
            if restart:
                self.toast("Saved. Parachute restarts…", "ok")
                self.restart()
            elif changes:
                self.toast("Settings saved.", "ok")

        card.finished.connect(chosen)
        card.present()

    def _apply_live(self, changes: list[str]) -> None:
        """Settings that work without a restart."""
        if "mode" in changes:
            (self.act_open if self.cfg.listening.mode == "open" else self.act_wake).setChecked(True)
            if self.listen_app:
                self.listen_app.filter.mode = self.cfg.listening.mode
        if self.listen_app and "voice" in changes:
            from parachute.voice.speak import Speaker

            self.listen_app.speaker.stop()
            self.listen_app.speaker = Speaker.from_config(self.cfg)
            self.notes.on_touch = self.listen_app.speaker.stop
            if self.cfg.voice.enabled:
                threading.Thread(target=self.listen_app.say, args=("Hello, I will talk to you like this.",),
                                 daemon=True).start()
        if self.listen_app:
            self.listen_app.agent.confirm_level = self.cfg.safety.confirm_level
            self.listen_app.agent.debug_dir = ((paths.log_dir() / "failed-tasks")
                                               if self.cfg.debug.save_failed_task_screenshots else None)
        self.act_debug.blockSignals(True)
        self.act_debug.setChecked(self.cfg.debug.save_failed_task_screenshots)
        self.act_debug.blockSignals(False)

    def test_screenshot(self) -> None:
        """Runs the screenshot self-test off the GUI thread (like a real task) and shows the result."""
        self.toast("Testing screenshots…")

        def work() -> None:
            from parachute.screen import selftest

            try:
                ok, report = selftest.run()
            except Exception as e:
                log.exception("Screenshot self-test crashed")
                ok, report = False, f"The test itself failed: {e.__class__.__name__}: {e}"
            self.invoker.post(lambda: self._show_report(ok, report))

        threading.Thread(target=work, name="selftest", daemon=True).start()

    def _show_report(self, ok: bool, report: str, then=None) -> None:
        from parachute.gui.popups import NoticeCard

        title = "Screenshots work" if ok else "Screenshots don't work"
        card = NoticeCard(title, report + "\n\nThis text is also in the log (tray icon > Open log folder).",
                          ok="OK", width=620)
        if then:
            card.finished.connect(lambda _: then())
        card.present()

    def better_speech(self) -> None:
        """Switch to the large-v3-turbo speech model: a one-time download, then Parachute restarts."""
        from parachute.gui.popups import NoticeCard
        from parachute.voice import transcribe

        name = transcribe.RECOMMENDED
        card = NoticeCard("Better speech recognition",
                          f"Parachute can use a bigger speech model ({name}) that understands English and German "
                          f"much better. It is downloaded once from Hugging Face (about {transcribe.size_of(name)}); "
                          "after that it runs on this PC only, and no audio ever leaves it. "
                          "Each command may take a moment longer to understand. Parachute restarts for this.",
                          ok="Download and restart", cancel="Not now")

        def chosen(ok) -> None:
            if not ok:
                return
            config.set_value("listening", "whisper_model", name, self.config_path)
            log.info("Speech model switched to %s; restarting", name)
            self.restart()

        card.finished.connect(chosen)
        card.present()

    def restart(self) -> None:
        if getattr(sys, "frozen", False):
            subprocess.Popen([sys.executable, "--restarted"], close_fds=True)
        else:
            subprocess.Popen([sys.executable, "-m", "parachute", "app", "--restarted"], close_fds=True)
        self.quit()

    def set_debug_shots(self, on: bool) -> None:
        """Local only: the last 3 screenshots of a failed task go to Logs\\failed-tasks."""
        self.cfg.debug.save_failed_task_screenshots = on
        try:
            config.set_value("debug", "save_failed_task_screenshots", on, self.config_path)
        except Exception as e:
            log.warning("Could not save the debug setting: %s", e)
        if self.listen_app:
            self.listen_app.agent.debug_dir = (paths.log_dir() / "failed-tasks") if on else None
        log.info("Debug screenshots of failed tasks %s", "on" if on else "off")
        self.toast("Screenshots of failed tasks are now saved on this PC (log folder > failed-tasks)."
                   if on else "Screenshots of failed tasks are no longer saved.")

    def copy_diagnostics(self) -> None:
        """The last 200 log lines (text only, secrets removed) to the clipboard, to paste in a chat."""
        text = diagnostics()
        QApplication.clipboard().setText(text)
        log.info("Diagnostics copied (%d lines)", text.count("\n"))
        self.toast("Copied the last 200 log lines. Paste them in the chat (Ctrl+V).", "ok")

    def open_logs(self) -> None:
        folder = paths.log_file().parent
        folder.mkdir(parents=True, exist_ok=True)
        log.info("Opening the log folder")
        if sys.platform == "win32":
            os.startfile(str(folder))  # local Explorer window, no network
        else:
            self.toast(f"Logs are in {folder}")

    def sign_out(self) -> None:
        from parachute.gui.popups import NoticeCard

        card = NoticeCard("Sign out of ChatGPT?", "Parachute will delete its stored sign-in and quit. "
                          "Next time it asks you to sign in again.", ok="Sign out", cancel="Cancel")

        def chosen(ok) -> None:
            if ok:
                threading.Thread(target=self._sign_out_worker, daemon=True).start()

        card.finished.connect(chosen)
        card.present()

    def _sign_out_worker(self) -> None:
        from parachute import cli

        try:
            cli._codex_signout(self.cfg)
            cli._auth().sign_out()
        except Exception as e:
            log.warning("Sign-out failed: %s", e)
        self.invoker.post(self.quit)

    def quit(self) -> None:
        log.info("Quitting")
        if self.listener:
            self.listener.quit()
        if self._worker:
            self._worker.join(timeout=10)
        if self.hotkey:
            try:
                self.hotkey.stop()
            except Exception:
                pass
        if self.provider:
            try:
                self.provider.close()
            except Exception:
                pass
        self.tray.hide()
        self.qapp.quit()

    # --- start-up (runs step by step, slow parts off the GUI thread) ------------------
    def start(self) -> None:
        self.toast("Starting Parachute…")
        if not self.cfg.privacy.consent_given:
            self._ask_consent()
        else:
            self._check_speech_model()

    def _ask_consent(self) -> None:
        from parachute.gui.popups import ConsentCard
        from parachute.safety import consent

        card = ConsentCard(consent.notice(self.cfg))

        def chosen(ok) -> None:
            if not ok:
                log.info("Consent declined in the app")
                self.quit()
                return
            config.set_value("privacy", "consent_given", True, self.config_path)
            self.cfg.privacy.consent_given = True
            log.info("Consent given in the app")
            self._check_speech_model()

        card.finished.connect(chosen)
        card.present()

    def _check_speech_model(self) -> None:
        from parachute.gui.popups import NoticeCard
        from parachute.voice import transcribe

        if transcribe.is_downloaded(self.cfg.listening.whisper_model):
            self._offer_wake_model()
            return
        card = NoticeCard("Download the speech model?",
                          "Parachute understands your voice on this PC with a speech model "
                          f"(about {transcribe.size_of(self.cfg.listening.whisper_model)}). "
                          "It is downloaded once from Hugging Face; after that, speech never needs the internet.",
                          ok="Download", cancel="Quit")

        def chosen(ok) -> None:
            if not ok:
                self.quit()
                return
            self.toast("Downloading the speech model… this can take a few minutes.")
            threading.Thread(target=self._download_worker, daemon=True).start()

        card.finished.connect(chosen)
        card.present()

    def _offer_wake_model(self) -> None:
        """Once: a tiny extra model (about 75 MB) that spots "hey sky" while you are still speaking."""
        from parachute.gui.popups import NoticeCard
        from parachute.voice import wake

        li = self.cfg.listening
        if not wake.wants_download(li.wake_model, li.whisper_model):
            self._connect()
            return
        card = NoticeCard("Faster wake word?",
                          "A tiny extra speech model (about 75 MB) lets Parachute show \"Listening…\" the moment "
                          "you say its name. It is downloaded once from Hugging Face and then runs offline on this PC. "
                          "No audio leaves your PC.",
                          ok="Download", cancel="Not now")

        def chosen(ok) -> None:
            if not ok:
                config.set_value("listening", "wake_model", "", self.config_path)
                li.wake_model = ""
                self._connect()
                return
            self.toast("Downloading the tiny wake model…")
            threading.Thread(target=self._wake_download_worker, args=(li.wake_model,), daemon=True).start()

        card.finished.connect(chosen)
        card.present()

    def _wake_download_worker(self, name: str) -> None:
        from parachute.voice import transcribe

        net.guard_enabled = False  # the one download you agreed to
        os.environ.pop("HF_HUB_OFFLINE", None)
        try:
            transcribe.download(name)
        except Exception as e:
            log.warning("Wake model download failed: %s", e)  # not fatal: the main model checks instead
        finally:
            os.environ["HF_HUB_OFFLINE"] = "1"
            net.guard_enabled = True
        self.invoker.post(self._connect)

    def _download_worker(self) -> None:
        from parachute.voice import transcribe

        net.guard_enabled = False  # the one download you agreed to
        os.environ.pop("HF_HUB_OFFLINE", None)
        try:
            transcribe.download(self.cfg.listening.whisper_model)
        except Exception as e:
            log.warning("Speech model download failed: %s", e)
            msg = (f"The speech model could not be downloaded ({e.__class__.__name__}). "
                   "Check the internet connection and start Parachute again.")
            self.invoker.post(lambda: self._fatal(msg))
            return
        finally:
            os.environ["HF_HUB_OFFLINE"] = "1"
            net.guard_enabled = True
        self.invoker.post(self._offer_wake_model)

    def _connect(self) -> None:
        threading.Thread(target=self._connect_worker, daemon=True).start()

    def _connect_worker(self) -> None:
        from parachute import cli
        from parachute.providers.base import ProviderError

        try:
            agent, provider = cli._make_agent(self.cfg, interactive=False)
        except ProviderError as e:
            log.info("No model provider yet: %s", e)
            self.invoker.post(self._offer_sign_in)
            return
        except Exception as e:
            log.exception("Start-up failed")
            msg = f"Parachute could not start: {e}"
            self.invoker.post(lambda: self._fatal(msg))
            return
        self.provider = provider
        try:
            self.listen_app = GuiListenApp(self, self.cfg, agent, provider, self.config_path, cli._apps())
            self.notes.on_touch = self.listen_app.speaker.stop
        except Exception as e:
            log.exception("Voice start-up failed")
            msg = f"The microphone or speech model could not start: {e}"
            self.invoker.post(lambda: self._fatal(msg))
            return
        self.listener = self.listen_app.listener
        self.invoker.post(self._ready)

    def _offer_sign_in(self) -> None:
        from parachute.gui.popups import NoticeCard

        card = NoticeCard("Sign in with ChatGPT",
                          "Parachute uses your ChatGPT account through OpenAI's Codex app. Your browser opens "
                          "OpenAI's sign-in page; you sign in there, never in Parachute.",
                          ok="Sign in", cancel="Quit")

        def chosen(ok) -> None:
            if not ok:
                self.quit()
                return
            self.toast("Finish the sign-in in your browser…")
            threading.Thread(target=self._sign_in_worker, daemon=True).start()

        card.finished.connect(chosen)
        card.present()

    def _sign_in_worker(self) -> None:
        from parachute.providers import codex

        try:
            cmd = codex.find_codex(self.cfg.provider.codex_path)
            codex.run_official_login(cmd, quiet=True)
        except codex.CodexError as e:
            msg = f"{e}\n\nInstall Codex first (see the guide), then start Parachute again."
            self.invoker.post(lambda: self._fatal(msg))
            return
        self._connect_worker()

    def _ready(self) -> None:
        from parachute.gui.hotkey import make_hotkey

        self._worker = threading.Thread(target=self.listener.run, name="listener", daemon=True)
        self._worker.start()
        try:
            self.hotkey = make_hotkey(self.qapp, self.cfg.listening.pause_hotkey, self.toggle)
        except Exception as e:
            log.warning("Hotkey not available: %s", e)
        hk = self.cfg.listening.pause_hotkey.upper().replace("CTRL", "Ctrl").replace("ALT", "Alt").replace("SHIFT", "Shift")
        if self.cfg.listening.start_paused:
            self.toast(f"Parachute is ready. Press {hk} to start listening.", "ok")
        else:
            self.listener.set_listening(True, "start")
            self.toast("Parachute is listening.", "ok")
        log.info("App ready")

    def _fatal(self, message: str) -> None:
        from parachute.gui.popups import NoticeCard

        card = NoticeCard("Parachute can't start", message, ok="Quit")
        card.finished.connect(lambda _: self.quit())
        card.present()


def microphones() -> list[tuple[str, str]]:
    """(setting value, shown name) for each microphone, once per device."""
    try:
        from parachute.voice import app as voice_app

        out = []
        for line in voice_app.list_devices():
            num, _, name = line.strip().partition("  ")
            name = name.replace("<- Windows default", "").strip()
            if num.isdigit() and name:
                out.append((num, name))
        return out
    except Exception as e:
        log.warning("Microphone list not available: %s", e)
        return []


def install_crash_logging() -> None:
    """Any error is written to the log instead of silently killing a thread or the app."""
    import faulthandler

    def on_error(kind, value, tb) -> None:
        if issubclass(kind, KeyboardInterrupt):
            return
        log.error("Unexpected error (Parachute keeps running)", exc_info=(kind, value, tb))

    def on_thread_error(args) -> None:
        if args.exc_type is SystemExit:
            return
        log.error("Unexpected error in thread %s (Parachute keeps running)",
                  getattr(args.thread, "name", "?"), exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = on_error
    threading.excepthook = on_thread_error
    try:  # hard crashes (not Python errors) go to a separate text file next to the log
        global _crash_file
        _crash_file = open(paths.log_file().parent / "crash-report.txt", "a", encoding="utf-8")
        faulthandler.enable(_crash_file)
    except Exception as e:
        log.warning("Crash report file not available: %s", e)


_crash_file = None


class HangWatch:
    """While a task runs: if nothing happens for a long time, write where every thread is stuck
    into hang-report.txt (text only) so the problem can be found."""

    def __init__(self, seconds: float = 120.0):
        self.seconds = seconds

    def arm(self) -> None:
        import faulthandler

        if _crash_file is None:
            return
        try:
            faulthandler.dump_traceback_later(self.seconds, repeat=False, file=_crash_file)
        except Exception:
            pass

    def disarm(self) -> None:
        import faulthandler

        try:
            faulthandler.cancel_dump_traceback_later()
        except Exception:
            pass


def _migrate_settings(cfg: config.Config, path) -> None:
    """Nothing to change any more. (Earlier versions raised a 2 s countdown to 4 s on every start,
    which undid a 2 s countdown chosen in Settings.)"""


def _prefer_quick_model(cfg: config.Config, path) -> None:
    """Once: the big speech model took about 10 s per sentence on a laptop CPU. Switch to the
    quick one (already on this PC) one time; Settings can switch back to Best."""
    from parachute.voice import transcribe

    marker = paths.data_dir() / "switched-to-quick-model"
    if marker.exists() or cfg.listening.whisper_model not in ("large-v3-turbo", "turbo"):
        return
    if not transcribe.is_downloaded("small"):
        return
    try:
        config.set_value("listening", "whisper_model", "small", path)
        cfg.listening.whisper_model = "small"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("1", encoding="utf-8")
        log.info("Speech model switched once from large-v3-turbo to small (much faster on this PC)")
    except Exception as e:
        log.warning("Could not switch the speech model: %s", e)


def diagnostics(lines: int = 200) -> str:
    from parachute.logging_setup import redact

    try:
        with open(paths.log_file(), encoding="utf-8", errors="replace") as f:
            tail = f.readlines()[-lines:]
    except OSError as e:
        return f"Parachute diagnostics: the log could not be read ({e.__class__.__name__})."
    return f"Parachute diagnostics ({build_info()})\n" + redact("".join(tail))


def build_info() -> str:
    from parachute import __version__

    if getattr(sys, "frozen", False):
        import datetime

        built = datetime.datetime.fromtimestamp(os.path.getmtime(sys.executable)).strftime("%Y-%m-%d %H:%M")
        return f"version {__version__}, app built {built}"
    return f"version {__version__}, from Python"


_instance_mutex = None


def single_instance(wait: float = 0.0) -> bool:
    """Only one Parachute at a time (two copies both ran every command). After a restart,
    wait up to `wait` seconds for the old copy to close."""
    global _instance_mutex
    if sys.platform != "win32":
        return True
    import ctypes
    import time

    k = ctypes.windll.kernel32
    k.CreateMutexW.restype = ctypes.c_void_p
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    end = time.monotonic() + wait
    while True:
        _instance_mutex = k.CreateMutexW(None, False, "Local\\ParachuteVoiceAgent")
        if ctypes.GetLastError() != 183:  # ERROR_ALREADY_EXISTS
            return True
        k.CloseHandle(_instance_mutex)
        _instance_mutex = None
        if time.monotonic() >= end:
            return False
        time.sleep(0.3)


def _selftest_only(qapp, cfg) -> int:
    """Parachute.exe --selftest-capture: test screenshots, show the result, quit."""
    from parachute.screen import selftest

    ok, report = selftest.run()
    try:
        (paths.log_file().parent / "screenshot-test.txt").write_text(report, encoding="utf-8")
    except OSError:
        pass
    app = ParachuteApp(qapp, cfg)
    app.tray.hide()
    app._show_report(ok, report, then=qapp.quit)
    return qapp.exec()


def main(argv: list[str] | None = None) -> int:
    # No console in the .exe: make sure nothing writes to a missing one.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ["HF_HUB_OFFLINE"] = "1"

    qapp = QApplication.instance() or QApplication(argv or sys.argv)
    qapp.setQuitOnLastWindowClosed(False)
    qapp.setApplicationName("Parachute")
    try:
        cfg, path, _ = config.load()
    except config.ConfigError as e:
        from parachute.gui.popups import NoticeCard

        card = NoticeCard("Settings problem", f"{e}\n\nFix the file or delete it to get the defaults:\n{paths.config_file()}",
                          ok="Quit")
        card.finished.connect(lambda _: qapp.quit())
        card.present()
        return qapp.exec()
    logging_setup.setup(cfg.logging.level, paths.log_file(), console=False)
    install_crash_logging()
    _migrate_settings(cfg, path)
    _prefer_quick_model(cfg, path)
    log.info("Parachute app starting (%s)", build_info())
    args = argv if argv is not None else sys.argv[1:]
    if "--selftest-capture" in args:
        return _selftest_only(qapp, cfg)
    if not single_instance(wait=15.0 if "--restarted" in args else 0.0):
        log.info("Parachute is already running; this second copy closes")
        from parachute.gui.popups import NoticeCard

        card = NoticeCard("Parachute is already running",
                          "Look for the Parachute icon in the taskbar corner. Press Ctrl+Alt+P to show it.", ok="OK")
        card.finished.connect(lambda _: qapp.quit())
        card.present()
        return qapp.exec()
    if cfg.provider.base_url:
        net.allow_local_server(cfg.provider.base_url)
    net.install_guard()
    app = ParachuteApp(qapp, cfg)
    app.start()
    return qapp.exec()


if __name__ == "__main__":
    sys.exit(main())
