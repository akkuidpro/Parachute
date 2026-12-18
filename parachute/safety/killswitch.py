"""Global kill switch: press Esc twice quickly to stop everything.

Only real key presses count; Esc keys that Parachute itself sends (injected) are ignored.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

log = logging.getLogger("parachute.safety")


class KillSwitch:
    def __init__(self, window_s: float = 0.6, clock=time.monotonic):
        self.window_s = window_s
        self.clock = clock
        self._event = threading.Event()
        self._last = None
        self._callbacks: list[Callable[[], None]] = []
        self._listener = None

    @property
    def triggered(self) -> bool:
        return self._event.is_set()

    def on_kill(self, fn: Callable[[], None]) -> None:
        self._callbacks.append(fn)

    def reset(self) -> None:
        self._event.clear()
        self._last = None

    def trigger(self) -> None:
        if self._event.is_set():
            return
        self._event.set()
        log.warning("Kill switch: Esc pressed twice, stopping everything")
        for fn in self._callbacks:
            try:
                fn()
            except Exception:
                log.exception("Kill switch callback failed")

    def esc_pressed(self, injected: bool = False) -> None:
        if injected:
            return
        now = self.clock()
        if self._last is not None and now - self._last <= self.window_s:
            self._last = None
            self.trigger()
        else:
            self._last = now

    def start(self) -> "KillSwitch":
        from pynput import keyboard

        def on_press(key, injected=False):
            if key == keyboard.Key.esc:
                self.esc_pressed(injected)

        self._listener = keyboard.Listener(on_press=on_press)
        self._listener.daemon = True
        self._listener.start()
        return self

    def stop(self) -> None:
        if self._listener:
            self._listener.stop()
            self._listener = None

    def __enter__(self) -> "KillSwitch":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()
