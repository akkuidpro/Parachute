"""The show/hide hotkey for the desktop app.

Uses Windows' own RegisterHotKey: Windows delivers the key to the app's GUI thread as a message,
so it keeps working however busy the agent is, and no keyboard hook is needed. Only if another
program already owns the combination does it fall back to the pynput hook."""

from __future__ import annotations

import logging
import sys
from typing import Callable

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget

from parachute import config

log = logging.getLogger("parachute.gui")

WM_HOTKEY = 0x0312
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
_MODS = {"alt": MOD_ALT, "ctrl": MOD_CONTROL, "shift": MOD_SHIFT, "win": MOD_WIN}
HOTKEY_ID = 0x5041  # "PA"


def win32_combo(hotkey: str) -> tuple[int, int]:
    """'ctrl+alt+p' -> (MOD_CONTROL|MOD_ALT|MOD_NOREPEAT, VK of P). 'ctrl+shift+f9' -> (..., VK_F9)."""
    mods, key = config.parse_hotkey(hotkey)
    flags = MOD_NOREPEAT
    for m in mods:
        flags |= _MODS[m]
    if len(key) == 1:
        vk = ord(key.upper())
    else:
        vk = 0x70 + int(key[1:]) - 1  # VK_F1 = 0x70
    return flags, vk


class _HotkeyWindow(QWidget):
    """Never shown: only receives WM_HOTKEY."""

    def __init__(self, callback: Callable[[], None]):
        super().__init__()
        self.callback = callback

    def nativeEvent(self, event_type, message):
        try:
            if bytes(event_type) == b"windows_generic_MSG":
                from ctypes import wintypes

                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    # Run after the message is handled, so a slow action never blocks Windows.
                    QTimer.singleShot(0, self._fire)
                    return True, 0
        except Exception:
            log.exception("Hotkey message could not be read")
        return False, 0

    def _fire(self) -> None:
        log.info("Hotkey pressed")
        try:
            self.callback()
        except Exception:
            log.exception("Hotkey action failed")


class WindowsHotkey:
    def __init__(self, hotkey: str, callback: Callable[[], None]):
        self.flags, self.vk = win32_combo(hotkey)
        self.window = _HotkeyWindow(callback)
        self.hwnd = int(self.window.winId())
        import ctypes

        if not ctypes.windll.user32.RegisterHotKey(self.hwnd, HOTKEY_ID, self.flags, self.vk):
            raise OSError(f"Windows refused the hotkey {hotkey} (another program may use it)")
        log.info("Hotkey %s active (Windows hotkey)", hotkey)

    def stop(self) -> None:
        import ctypes

        ctypes.windll.user32.UnregisterHotKey(self.hwnd, HOTKEY_ID)


class _PynputHotkey:
    """Fallback. The callback is moved onto the GUI thread before it runs."""

    def __init__(self, hotkey: str, callback: Callable[[], None]):
        from parachute.gui.app import Invoker
        from parachute.ui.keys import Hotkey

        self.invoker = Invoker()
        self.inner = Hotkey(hotkey, lambda: self.invoker.post(callback))
        self.inner.start()

    def stop(self) -> None:
        self.inner.stop()


def make_hotkey(qapp, hotkey: str, callback: Callable[[], None]):
    """Call on the GUI thread. The callback always runs on the GUI thread."""
    if sys.platform == "win32":
        try:
            return WindowsHotkey(hotkey, callback)
        except Exception as e:
            log.warning("%s; using the keyboard hook instead", e)
    return _PynputHotkey(hotkey, callback)
