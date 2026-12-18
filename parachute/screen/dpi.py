"""Make Parachute DPI-aware on Windows so screenshot pixels equal mouse pixels.

Must run before mss or pyautogui are imported: pyautogui calls the old
SetProcessDPIAware() on import, which is only system-DPI aware and gets
coordinates wrong on a second monitor with different scaling.
"""

from __future__ import annotations

import ctypes
import logging
import sys

log = logging.getLogger("parachute.screen")

_done = False
mode = "not windows"


def enable() -> str:
    global _done, mode
    if _done or sys.platform != "win32":
        return mode
    _done = True
    user32 = ctypes.windll.user32
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4 (Windows 10 1703+)
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            mode = "per-monitor v2"
            return mode
    except AttributeError:
        pass
    try:
        if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:  # PROCESS_PER_MONITOR_DPI_AWARE
            mode = "per-monitor"
            return mode
    except (AttributeError, OSError):
        pass
    # Already set (e.g. by an earlier import) or very old Windows.
    mode = "already set by Windows or another library"
    log.info("DPI awareness: %s", mode)
    return mode


def monitor_scale(left: int, top: int) -> float:
    """Windows display scaling (1.0, 1.25, 1.5, ...) of the monitor at a point."""
    if sys.platform != "win32":
        return 1.0
    try:
        from ctypes import wintypes

        pt = wintypes.POINT(left + 1, top + 1)
        hmon = ctypes.windll.user32.MonitorFromPoint(pt, 2)
        dx, dy = ctypes.c_uint(), ctypes.c_uint()
        ctypes.windll.shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy))
        return dx.value / 96.0
    except Exception:
        return 1.0


def current() -> str:
    """The DPI awareness this thread really has (for the screenshot self-test)."""
    if sys.platform != "win32":
        return "not windows"
    try:
        u = ctypes.windll.user32
        u.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        u.GetAwarenessFromDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        ctx = u.GetThreadDpiAwarenessContext()
        value = u.GetAwarenessFromDpiAwarenessContext(ctx)
        names = {0: "unaware", 1: "system", 2: "per-monitor"}
        v2 = ""
        try:
            u.AreDpiAwarenessContextsEqual.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            if u.AreDpiAwarenessContextsEqual(ctx, ctypes.c_void_p(-4)):
                v2 = " v2"
        except AttributeError:
            pass
        return names.get(value, f"unknown ({value})") + v2
    except Exception as e:
        return f"unknown ({e.__class__.__name__})"
