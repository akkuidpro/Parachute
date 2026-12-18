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
HEARD_YOU = "Yes? Say the command."   # LISTENING detail: the wake phrase was heard
UNDERSTANDING = "Understanding…"      # LISTENING detail: the sentence is being transcribed
RESTARTING = "Restarting the microphone…"  # LISTENING detail: the watchdog is reopening it
MIC_PROBLEM = "Microphone problem"    # LISTENING detail: it could not be opened, retrying
SILENT_MIC_S = 4.0   # an open microphone that delivers nothing this long is restarted
MIC_RETRY_S = 3.0    # wait between attempts to open the microphone
GATE_HEAD_S = 4.0    # the quick model reads this much of a finished sentence before the big one
BACKLOG_FRAMES = 10
LONG_FOR_WAKE_S = 2.5  # longer than "hey sky" alone: if only the wake phrase came out, read it again  # skip the early check when this much audio waits (catch up first)

# Early wake check while speaking: from 0.6 s of speech on, every 0.3 s, until 3 s.
WAKE_FIRST_S, WAKE_EVERY_S, WAKE_UNTIL_S, WAKE_WINDOW_S = 0.35, 0.2, 3.0, 1.5
FRAME_S = 0.03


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
        spotter=None,
    ):
        self.spotter = spotter  # quick wake check while speaking (WakeSpotter), or None
        self._woke = False
        self._checked_at = 0.0
        self._speech_t0 = 0.0
        self._last_frame = time.monotonic()
        self._mic_warned = False
        self.restarts = 0
        self.task_no = 0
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

    def stop_task(self, why: str = "") -> None:
        """Stop the running task (the round stop button). Listening stays on."""
        log.info("Stopping the task%s", f" ({why})" if why else "")
        self._stop_task.set()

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
        """Never ends on its own until quit: a crash or a silent microphone is logged and the
        microphone is simply opened again (the watchdog). The on-screen bar is only a display;
        listening never depends on it."""
        try:
            while not self._quit.is_set():
                try:
                    self._step()
                except Exception:
                    log.exception("Listener hiccup: restarting the microphone")
                    self._restart_mic()
                    self._quit.wait(1.0)
        finally:
            self.mic.close()
            log.info("Listener stopped")

    def _restart_mic(self) -> None:
        self.restarts += 1
        try:
            self.mic.close()
        except Exception as e:
            log.debug("Closing the microphone failed: %s", e)
        self._woke, self._checked_at = False, 0.0
        if self._want.is_set():
            self._set_state(LISTENING, RESTARTING)

    def _step(self) -> None:
        if self._run_typed():
            return
        if not self._want.is_set():
            self.mic.close()
            self._set_state(PAUSED)
            self._changed.wait(0.5)
            self._changed.clear()
            return
        if not self.mic.is_open:
            self.segmenter.reset()
            try:
                self.mic.open()
            except Exception as e:  # no microphone, blocked by Windows privacy settings, ...
                log.warning("Microphone could not be opened: %s", e)
                if not self._mic_warned:
                    self._mic_warned = True
                    self.notify(f"Microphone could not be opened: {e}. "
                                "Check Windows Settings > Privacy & security > Microphone. Trying again…")
                self._set_state(LISTENING, MIC_PROBLEM)
                self._changed.wait(MIC_RETRY_S)  # try again; listening stays on
                self._changed.clear()
                return
            self._mic_warned = False
            self._last_frame = time.monotonic()
            self._set_state(LISTENING)
        frame = self.mic.read(0.2)
        if frame is None:
            if time.monotonic() - self._last_frame > SILENT_MIC_S:
                log.warning("No sound data from the microphone for %.0fs: restarting it", SILENT_MIC_S)
                self._restart_mic()
            return
        self._last_frame = time.monotonic()
        if self._detail in (RESTARTING, MIC_PROBLEM):
            self._set_state(LISTENING)
        audio = self.segmenter.push(frame)
        if audio is not None:
            self.handle(audio)
            self._woke, self._checked_at = False, 0.0
        elif getattr(self.segmenter, "active", False):
            self._early_wake()

    def _early_wake(self) -> None:
        """While you speak: as soon as the wake phrase is in, show "Listening…" (recording goes on)."""
        if self.spotter is None or self._woke or self.filter.mode != "wake":
            return
        frames = self.segmenter.frames
        spoken = len(frames) * FRAME_S
        if spoken < 0.1:
            self._speech_t0 = time.monotonic()
        every = max(WAKE_EVERY_S, 1.5 * self.spotter.last_seconds)  # never fall behind the microphone
        if spoken < WAKE_FIRST_S or spoken > WAKE_UNTIL_S or spoken - self._checked_at < every:
            return
        backlog = getattr(self.mic, "backlog", None)
        if backlog is not None and backlog() > BACKLOG_FRAMES:
            return
        self._checked_at = spoken
        window = b"".join(frames[: int(WAKE_WINDOW_S / FRAME_S)])
        text = self.spotter.text(window)
        if text and self.filter.maybe_wake(text):  # lenient: the box shows at once, the big model decides
            self._woke = True
            log.info("Wake phrase heard after %.1fs of speech (quick check %.2fs)", spoken, self.spotter.last_seconds)
            self._set_state(LISTENING, HEARD_YOU)

    def _worth_transcribing(self, audio: bytes) -> bool:
        """Wake mode: the quick model reads the start of the sentence first. Without anything like
        the name in it, the slow big model is skipped (it took 10 s per sentence and the microphone
        fell behind). Lenient on purpose: a near miss still goes to the big model."""
        if self.spotter is None or self._woke or self.filter.mode != "wake" or self.filter.armed:
            return True
        text = self.spotter.text(audio[: int(GATE_HEAD_S * 32000)])
        if text is None:
            return True  # the quick check failed: let the big model decide
        if self.filter.maybe_wake(text):
            if not self._woke:
                log.info("Wake phrase heard at the end of the sentence (quick check %.2fs)", self.spotter.last_seconds)
            self._woke = True  # the quick model heard the name: this sentence is meant for Parachute
            return True
        log.info("Sentence ignored: no wake word in it (quick check %.2fs)", self.spotter.last_seconds)
        return False

    def handle(self, audio: bytes) -> None:
        if not self._worth_transcribing(audio):
            self._set_state(LISTENING)
            return
        if self._woke:
            self._set_state(LISTENING, UNDERSTANDING)
        started, seconds = time.monotonic(), len(audio) / 32000
        meant_for_us = self._woke or self.filter.armed or self.filter.mode == "open"
        try:
            text = self.transcribe(audio)
            log.info("Speech transcribed in %.2fs (%.1fs of audio)", time.monotonic() - started, seconds)
            decision = self.filter.decide(text)
            again = getattr(self.transcribe, "again", None)
            if (self._woke and decision.kind in {"wake_only", "discard"} and seconds >= LONG_FOR_WAKE_S
                    and callable(again)):
                # A long sentence but only "hey sky" (or nothing) came out: the speech model dropped
                # words (seen with the quick model and a wrong language guess). Read it once more.
                retry = again(audio)
                if retry and len(retry.split()) > len(text.split()):
                    log.info("Read the sentence again: %d words instead of %d", len(retry.split()), len(text.split()))
                    text = retry
                    decision = self.filter.decide(text)
        except Exception as e:
            log.warning("Transcription failed: %s", e)
            return
        finally:
            del audio  # audio is never kept
        if meant_for_us:  # speech after the wake phrase is meant for Parachute: its text helps fixing problems
            lang = (getattr(self.transcribe, "last", None) or {}).get("language", "?")
            log.info("Heard for Parachute (%s): %r -> %s", lang, text[:200], decision.kind)
        if decision.kind == "discard" and self._woke and self.filter.mode == "wake":
            # The quick check already heard the name, but the big model wrote it differently
            # (for example "Hey Skye," or "Hey guy"). Trust the quick check instead of dropping it.
            decision = self.filter.after_heard_wake(text)
            log.info("Wake phrase was heard while you spoke but written differently: kept as a %s",
                     "command" if decision.kind == "command" else decision.kind)
        if decision.kind == "discard":
            log.info("Speech ignored: no wake phrase in the transcript (%d words)", len(text.split()))
            self._set_state(LISTENING)  # clears an old "Yes? Say the command."
            return
        if decision.kind == "pause":
            self.set_listening(False, "voice command")
            self.notify("Listening paused by voice. Press the hotkey or use the tray to resume.")
            return
        if decision.kind == "wake_only":
            log.info("Only the wake phrase was heard: the next sentence within %.0fs is the command",
                     self.filter.follow_up_s)
            self._set_state(LISTENING, HEARD_YOU)
            return
        if self._quit.is_set() or not self._want.is_set():
            log.info("Command dropped: listening was turned off meanwhile")
            return
        try:
            command = self.correct(decision.text) or decision.text
        except Exception:
            # The sense check, question check or display failed: run the command as heard.
            log.exception("Checking the command failed; running it as heard")
            command = decision.text
        if command != decision.text:
            log.info("Heard %r, corrected to %r", decision.text, command)
        self.act(command)

    def act(self, command: str) -> None:
        self.mic.close()  # nothing is heard while a command is shown or runs
        self._stop_task.clear()
        self.task_no += 1
        n = self.task_no
        log.info("Voice command: %s", command)
        log.info("Task #%d: showing the command card", n)
        self._set_state(ACTING, command)
        stop = self._stop_task.is_set
        if not self.preview(command, stop) or stop():
            log.info("Task #%d: cancelled at the card", n)
            self.notify("Cancelled.")
            return
        log.info("Task #%d: running", n)
        try:
            summary = self.run_task(command, stop)
        except Exception as e:
            log.exception("Task failed")
            summary = f"Failed: {e}"
        self.notify(summary)
