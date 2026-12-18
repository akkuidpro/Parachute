"""The listening state machine: paused -> listening -> acting -> listening.

- Paused: the microphone stream is closed. Nothing is recorded.
- Listening: 30 ms frames go through VAD; finished utterances are transcribed on
  this PC and then dropped. Only commands (wake phrase, or open mode) are kept, as text.
- Acting: the microphone is closed again while a command is previewed and run,
  so the agent's own sounds (videos, calls) can't trigger anything.

UI-free so it can be tested with fakes; the app wires in the tray, dot and hotkey.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Callable

from parachute.voice.commands import CommandFilter

log = logging.getLogger("parachute.voice")

PAUSED, LISTENING, ACTING = "paused", "listening", "acting"


def wait_for_cancel(seconds: float, cancelled: Callable[[], bool], sleep=time.sleep, step: float = 0.05) -> bool:
    """Wait up to `seconds`. True = time ran out (go ahead), False = cancelled."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cancelled():
            return False
        sleep(step)
    return not cancelled()


class Listener:
    def __init__(
        self,
        *,
        mic,
        segmenter,
        transcribe: Callable[[bytes], str],
        command_filter: CommandFilter,
        run_task: Callable[[str, Callable[[], bool]], str],
        preview: Callable[[str, Callable[[], bool]], bool],
        on_state: Callable[[str, str], None] = lambda state, detail: None,
        notify: Callable[[str], None] = lambda message: None,
        correct: Callable[[str], str] = lambda text: text,
        start_listening: bool = False,
    ):
        self.mic = mic
        self.segmenter = segmenter
        self.transcribe = transcribe
        self.filter = command_filter
        self.run_task = run_task
        self.preview = preview
        self.on_state = on_state
        self.notify = notify
        self.correct = correct
        self.state = None
        self._detail = ""
        self._want = threading.Event()
        self._quit = threading.Event()
        self._stop_task = threading.Event()
        self._changed = threading.Event()
        self._typed: queue.Queue[str] = queue.Queue()
        if start_listening:
            self._want.set()

    # --- controls (any thread: hotkey, tray, voice) -------------------------

    @property
    def listening_wanted(self) -> bool:
        return self._want.is_set()

    def set_listening(self, on: bool, why: str = "") -> None:
        if on:
            self._want.set()
        else:
            self._want.clear()
            self._stop_task.set()  # pausing also stops a running task
        log.info("Listening %s%s", "on" if on else "paused", f" ({why})" if why else "")
        self._changed.set()

    def toggle(self, why: str = "") -> None:
        self.set_listening(not self.listening_wanted, why)

    def submit(self, command: str) -> None:
        """A typed command (from the app window); runs like a spoken one, even while paused."""
        if command.strip():
            self._typed.put(command.strip())
            self._changed.set()

    def _run_typed(self) -> bool:
        try:
            command = self._typed.get_nowait()
        except queue.Empty:
            return False
        self.act(command)
        return True

    def quit(self) -> None:
        self._quit.set()
        self._stop_task.set()
        self._changed.set()

    @property
    def quitting(self) -> bool:
        return self._quit.is_set()

    # --- worker thread -----------------------------------------------------

    def _set_state(self, state: str, detail: str = "") -> None:
        if (state, detail) != (self.state, self._detail):
            self.state, self._detail = state, detail
            self.on_state(state, detail)

    def run(self) -> None:
        try:
            while not self._quit.is_set():
                if self._run_typed():
                    continue
                if not self._want.is_set():
                    self.mic.close()
                    self._set_state(PAUSED)
                    self._changed.wait(0.5)
                    self._changed.clear()
                    continue
                if not self.mic.is_open:
                    self.segmenter.reset()
                    try:
                        self.mic.open()
                    except Exception as e:  # no microphone, blocked by Windows privacy settings, ...
                        log.warning("Microphone could not be opened: %s", e)
                        self.notify(f"Microphone could not be opened: {e}. "
                                    "Check Windows Settings > Privacy & security > Microphone.")
                        self._want.clear()
                        continue
                    self._set_state(LISTENING)
                frame = self.mic.read(0.2)
                if frame is None:
                    continue
                audio = self.segmenter.push(frame)
                if audio is not None:
                    self.handle(audio)
        finally:
            self.mic.close()
            log.info("Listener stopped")

    def handle(self, audio: bytes) -> None:
        try:
            text = self.transcribe(audio)
        except Exception as e:
            log.warning("Transcription failed: %s", e)
            return
        finally:
            del audio  # audio is never kept
        decision = self.filter.decide(text)
        if decision.kind == "discard":
            log.debug("Speech discarded (not a command)")  # the words themselves are not logged
            self._set_state(LISTENING)  # clears an old "Yes? Say the command."
            return
        if decision.kind == "pause":
            self.set_listening(False, "voice command")
            self.notify("Listening paused by voice. Press the hotkey or use the tray to resume.")
            return
        if decision.kind == "wake_only":
            self._set_state(LISTENING, "Yes? Say the command.")
            return
        if self._quit.is_set() or not self._want.is_set():
            return
        command = self.correct(decision.text)
        if command != decision.text:
            log.info("Heard %r, corrected to %r", decision.text, command)
        self.act(command)

    def act(self, command: str) -> None:
        self.mic.close()  # nothing is heard while a command is shown or runs
        self._stop_task.clear()
        log.info("Voice command: %s", command)
        self._set_state(ACTING, command)
        stop = self._stop_task.is_set
        if not self.preview(command, stop) or stop():
            log.info("Voice command cancelled")
            self.notify("Cancelled.")
            return
        try:
            summary = self.run_task(command, stop)
        except Exception as e:
            log.exception("Task failed")
            summary = f"Failed: {e}"
        self.notify(summary)
