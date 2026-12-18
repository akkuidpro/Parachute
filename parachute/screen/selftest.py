"""Screenshot self-test: tries every capture method and reports exactly what happened.

Nothing is saved or sent: each image is only measured and thrown away. The report is text."""

from __future__ import annotations

import logging
import platform
import sys
import threading
import time

log = logging.getLogger("parachute.screen")


def _elevated() -> str:
    if sys.platform != "win32":
        return "n/a"
    try:
        import ctypes

        return "yes" if ctypes.windll.shell32.IsUserAnAdmin() else "no"
    except Exception as e:
        return f"unknown ({e.__class__.__name__})"


def _input_desktop() -> str:
    """Whether this process can see the desktop you are looking at (not a lock/UAC screen)."""
    if sys.platform != "win32":
        return "n/a"
    try:
        import ctypes

        u = ctypes.windll.user32
        u.OpenInputDesktop.restype = ctypes.c_void_p
        u.CloseDesktop.argtypes = [ctypes.c_void_p]
        h = u.OpenInputDesktop(0, False, 0x0100)  # DESKTOP_READOBJECTS
        if not h:
            return f"no access (Windows error {ctypes.GetLastError()})"
        u.CloseDesktop(h)
        return "yes"
    except Exception as e:
        return f"unknown ({e.__class__.__name__})"


def _check(img) -> str:
    w, h = img.size
    lo, hi = img.convert("L").getextrema()
    note = "  (image is all one colour: probably black/blocked)" if lo == hi else ""
    return f"OK {w}x{h}{note}"


def _try(name: str, fn, lines: list[str]) -> bool:
    start = time.monotonic()
    try:
        img = fn()
        lines.append(f"{name}: {_check(img)} in {time.monotonic() - start:.2f}s")
        return True
    except Exception as e:
        err = ""
        if sys.platform == "win32":
            import ctypes

            err = f", Windows error {ctypes.GetLastError()}"
        lines.append(f"{name}: FAILED {e.__class__.__name__}: {e}{err}")
        log.warning("Self-test %s failed", name, exc_info=True)
        return False


def run() -> tuple[bool, str]:
    """Returns (any method worked, report text). Also writes the report to the log."""
    from parachute import __version__
    from parachute.screen import capture, dpi

    dpi.enable()
    lines = [
        f"Parachute {__version__}, {'app (exe)' if getattr(sys, 'frozen', False) else 'Python'}, "
        f"Windows {platform.version()}",
        f"Thread: {threading.current_thread().name}",
        f"DPI awareness: {dpi.current()} (set: {dpi.mode})",
        f"Running as administrator: {_elevated()}",
        f"Can see the active desktop: {_input_desktop()}",
    ]
    grabber = capture.MssGrabber()
    mon = None
    try:
        mons = grabber.monitors()
        for m in mons[1:]:
            lines.append(f"Monitor {m.index}: {m.width}x{m.height} at ({m.left},{m.top}), scale {m.scale:g}")
        mon = mons[1]
    except Exception as e:
        lines.append(f"Monitor list: FAILED {e.__class__.__name__}: {e}")
    ok = []
    if mon is not None:
        ok.append(_try("1 mss (this thread)", lambda: grabber._mss_grab(mon, fresh=True), lines))
        box = {}

        def other():
            box["ok"] = _try("2 mss (other thread)", lambda: grabber._mss_grab(mon, fresh=True), lines)

        t = threading.Thread(target=other, name="selftest-worker")
        t.start()
        t.join(15)
        ok.append(box.get("ok", False))
        ok.append(_try("3 Pillow ImageGrab", lambda: grabber._pillow_grab(mon), lines))
        ok.append(_try("4 plain GDI", lambda: capture.gdi_grab(mon), lines))
        ok.append(_try("5 normal Parachute capture", lambda: grabber.grab(mon), lines))
    grabber.close()
    worked = any(ok)
    lines.append("Result: " + ("screenshots work" if worked else "NO method could take a screenshot"))
    report = "\n".join(lines)
    log.info("Screenshot self-test:\n%s", report)
    return worked, report
