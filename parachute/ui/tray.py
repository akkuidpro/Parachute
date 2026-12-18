"""Tray icon: colour shows the state; menu toggles listening, switches modes, quits."""

from __future__ import annotations

import logging
import sys
from typing import Callable

from parachute.ui.indicator import COLORS

log = logging.getLogger("parachute.ui")

OPEN_MODE_WARNING = (
    "Open mode treats EVERYTHING the microphone hears as a command for your PC: "
    "your TV, videos, phone calls and other people in the room too.\n\n"
    "Every command is still shown for a few seconds and Esc cancels it.\n\n"
    "Switch to open mode?"
)


def icon_image(state: str, size: int = 64):
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((4, 4, size - 4, size - 4), fill=COLORS.get(state, COLORS["paused"]), outline=(31, 41, 55, 255), width=4)
    return img


def confirm_open_mode() -> bool:
    """Windows warning box. True only if the user clicks OK."""
    if sys.platform != "win32":
        return False
    import ctypes

    MB_OKCANCEL, MB_ICONWARNING, MB_TOPMOST, MB_DEFBUTTON2 = 0x1, 0x30, 0x40000, 0x100
    IDOK = 1
    flags = MB_OKCANCEL | MB_ICONWARNING | MB_TOPMOST | MB_DEFBUTTON2
    return ctypes.windll.user32.MessageBoxW(None, OPEN_MODE_WARNING, "Parachute: open mode", flags) == IDOK


class Tray:
    def __init__(
        self,
        *,
        is_listening: Callable[[], bool],
        toggle: Callable[[], None],
        get_mode: Callable[[], str],
        set_mode: Callable[[str], None],
        quit: Callable[[], None],
        wake_phrase: str,
        hotkey: str,
    ):
        import pystray

        self.get_mode = get_mode
        self.set_mode = set_mode

        def switch_to_open(icon, item) -> None:
            if get_mode() != "open" and confirm_open_mode():
                set_mode("open")
                icon.update_menu()

        def switch_to_wake(icon, item) -> None:
            if get_mode() != "wake":
                set_mode("wake")
                icon.update_menu()

        menu = pystray.Menu(
            pystray.MenuItem(
                lambda item: f"Pause listening ({hotkey})" if is_listening() else f"Start listening ({hotkey})",
                lambda icon, item: toggle(), default=True,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(f'Wake mode: only after "{wake_phrase}"', switch_to_wake,
                             checked=lambda item: get_mode() == "wake", radio=True),
            pystray.MenuItem("Open mode: everything you say (warning)", switch_to_open,
                             checked=lambda item: get_mode() == "open", radio=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit Parachute", lambda icon, item: quit()),
        )
        self.icon = pystray.Icon("Parachute", icon_image("paused"), "Parachute: paused", menu)

    def start(self) -> None:
        self.icon.run_detached()

    def set(self, state: str, text: str) -> None:
        try:
            self.icon.icon = icon_image(state)
            self.icon.title = f"Parachute: {text}"[:120]  # Windows tooltip limit is 128
            self.icon.update_menu()
        except Exception:
            log.debug("Tray update failed", exc_info=True)

    def notify(self, message: str) -> None:
        try:
            self.icon.notify(message[:250], "Parachute")
        except Exception:
            log.debug("Tray notification failed", exc_info=True)

    def stop(self) -> None:
        try:
            self.icon.stop()
        except Exception:
            pass
