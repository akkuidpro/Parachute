"""Global hotkey and Esc watching (pynput). Nothing typed is recorded: only the
configured hotkey and the Esc key are looked at."""

from __future__ import annotations

import logging
import threading
from typing import Callable

from parachute import config

log = logging.getLogger("parachute.ui")

_PYNPUT_MODS = {"ctrl": "<ctrl>", "alt": "<alt>", "shift": "<shift>", "win": "<cmd>"}


def to_pynput(hotkey: str) -> str:
    """'ctrl+alt+p' -> '<ctrl>+<alt>+p', 'ctrl+shift+f9' -> '<ctrl>+<shift>+<f9>'."""
    mods, key = config.parse_hotkey(hotkey)
    order = [m for m in ("ctrl", "alt", "shift", "win") if m in mods]
    key_part = f"<{key}>" if len(key) > 1 else key
    return "+".join([_PYNPUT_MODS[m] for m in order] + [key_part])


class Hotkey:
    def __init__(self, hotkey: str, callback: Callable[[], None]):
        self.combo = to_pynput(hotkey)
        self.callback = callback
        self._listener = None

    def start(self) -> None:
        from pynput import keyboard

        def fire() -> None:
            try:
                self.callback()
            except Exception:
                log.exception("Hotkey action failed")

        self._listener = keyboard.GlobalHotKeys({self.combo: fire})
        self._listener.daemon = True
        self._listener.start()
        log.info("Hotkey %s active", self.combo)

    def stop(self) -> None:
        if self._listener:
            self._listener.stop()
            self._listener = None


class EscWatcher:
    """with EscWatcher() as esc: ... esc.pressed tells whether Esc was hit."""

    def __init__(self):
        self._event = threading.Event()
        self._listener = None

    @property
    def pressed(self) -> bool:
        return self._event.is_set()

    def __enter__(self) -> "EscWatcher":
        from pynput import keyboard

        def on_press(key, injected=False) -> None:
            if key == keyboard.Key.esc and not injected:
                self._event.set()

        self._listener = keyboard.Listener(on_press=on_press)
        self._listener.daemon = True
        self._listener.start()
        return self

    def __exit__(self, *exc) -> None:
        if self._listener:
            self._listener.stop()
            self._listener = None
