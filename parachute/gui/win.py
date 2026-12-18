"""Small Win32 helpers for the overlay windows. Everything is a no-op off Windows."""

from __future__ import annotations

import contextlib
import logging
import sys
import time

log = logging.getLogger("parachute.gui")

WIN = sys.platform == "win32"
GWL_EXSTYLE = -20
WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x80000, 0x20, 0x80, 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x11
SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
HWND_TOPMOST = -1
SWP_NOSIZE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x10, 0x40


def _user32():
    import ctypes

    return ctypes.windll.user32


def hwnd_of(widget) -> int:
    return int(widget.winId())


_excluded: set[int] = set()


def prepare_overlay(widget, *, click_through: bool = False) -> None:
    """Keep our windows out of the model's screenshots.

    Window styles (tool window, no focus, click-through) come from Qt's own window flags.
    Changing them behind Qt's back left stale, boxy images of the bar on screen, so this
    only sets the capture exclusion."""
    exclude_from_capture(widget)


def exclude_from_capture(widget) -> bool:
    if not WIN:
        return False
    h = hwnd_of(widget)
    ok = bool(_user32().SetWindowDisplayAffinity(h, WDA_EXCLUDEFROMCAPTURE))
    if ok:
        _excluded.add(h)
    else:
        log.debug("Window not excluded from capture; it is hidden during screenshots instead")
    return ok


def move_physical(widget, x: int, y: int) -> None:
    """Place the window's top-left at physical screen pixels (the same pixels the mouse uses),
    whatever the scaling of the monitor."""
    if not WIN:
        widget.move(x, y)
        return
    _user32().SetWindowPos(hwnd_of(widget), HWND_TOPMOST, int(x), int(y), 0, 0, SWP_NOSIZE | SWP_NOACTIVATE)


def physical_size(widget) -> tuple[int, int]:
    if not WIN:
        return widget.width(), widget.height()
    import ctypes
    from ctypes import wintypes

    r = wintypes.RECT()
    _user32().GetWindowRect(hwnd_of(widget), ctypes.byref(r))
    return r.right - r.left, r.bottom - r.top


def cursor_pos() -> tuple[int, int]:
    if not WIN:
        return 0, 0
    import ctypes
    from ctypes import wintypes

    pt = wintypes.POINT()
    _user32().GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


@contextlib.contextmanager
def hidden(hwnds):
    """Hide our windows while a screenshot for the model is taken.

    Takes plain window handles (ints) collected on the GUI thread: worker threads must never
    touch Qt objects (that froze the app when a window was first created from a worker)."""
    shown = []
    if WIN:
        u = _user32()
        for h in hwnds:
            try:
                if h and h not in _excluded and u.IsWindowVisible(h):  # excluded ones are invisible to screenshots anyway
                    u.ShowWindowAsync(h, SW_HIDE)  # never waits for the GUI thread
                    shown.append(h)
            except Exception:
                pass
        if shown:
            time.sleep(0.12)  # let Windows redraw without them
    try:
        yield
    finally:
        for h in shown:
            _user32().ShowWindowAsync(h, SW_SHOWNOACTIVATE)


def window_at(x: int, y: int) -> int:
    """Top-level window under a physical screen point (0 off Windows). Safe from any thread."""
    if not WIN:
        return 0
    import ctypes
    from ctypes import wintypes

    u = _user32()
    u.WindowFromPoint.restype = ctypes.c_void_p
    u.WindowFromPoint.argtypes = [wintypes.POINT]
    u.GetAncestor.restype = ctypes.c_void_p
    u.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    h = u.WindowFromPoint(wintypes.POINT(int(x), int(y)))
    return int(u.GetAncestor(h, 2) or h or 0)  # GA_ROOT


def owned_by_us(hwnd: int) -> bool:
    if not WIN or not hwnd:
        return False
    import ctypes

    pid = ctypes.c_ulong()
    _user32().GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value == ctypes.windll.kernel32.GetCurrentProcessId()


def foreground() -> int:
    return _user32().GetForegroundWindow() if WIN else 0


def bring_to_front(widget) -> None:
    """Give a pop-up the keyboard so Enter/Esc go to it and not to the app below."""
    widget.raise_()
    widget.activateWindow()
    if not WIN:
        return
    import ctypes

    u = _user32()
    k32 = ctypes.windll.kernel32
    h = hwnd_of(widget)
    fg = u.GetForegroundWindow()
    fg_thread = u.GetWindowThreadProcessId(fg, None)
    me = k32.GetCurrentThreadId()
    if fg_thread and fg_thread != me:
        u.AttachThreadInput(fg_thread, me, True)
        u.SetForegroundWindow(h)
        u.SetFocus(h)
        u.AttachThreadInput(fg_thread, me, False)
    else:
        u.SetForegroundWindow(h)


def restore_foreground(hwnd: int) -> None:
    if WIN and hwnd:
        _user32().SetForegroundWindow(hwnd)
