"""Screenshots in memory, shrunk for the model, with a pixel mapping back to the screen.

Coordinates:
  * "screen" coordinates are real physical pixels on the Windows virtual desktop
    (the primary monitor's top-left is 0,0; monitors to the left/up are negative).
  * "image" coordinates are pixels in the (possibly shrunk) screenshot the model sees.
A Frame converts image -> screen for exactly the monitor it was taken from.
"""

from __future__ import annotations

import base64
import io
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from PIL import Image

from parachute.screen import dpi

log = logging.getLogger("parachute.screen")


@dataclass(frozen=True)
class Monitor:
    index: int  # 0 = all monitors, 1.. = single monitors (mss numbering)
    left: int
    top: int
    width: int
    height: int
    scale: float = 1.0  # Windows display scaling, informational

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x < self.left + self.width and self.top <= y < self.top + self.height


@dataclass
class Frame:
    """One screenshot as the model sees it."""

    monitor: Monitor
    image: Image.Image  # shrunk image, RGB
    taken_at: float

    @property
    def size(self) -> tuple[int, int]:
        return self.image.size

    def to_screen(self, x: float, y: float) -> tuple[int, int]:
        """Image pixel -> real screen pixel. Raises ValueError outside the image."""
        w, h = self.image.size
        if not (0 <= x < w and 0 <= y < h):
            raise ValueError(f"Point ({x:g}, {y:g}) is outside the {w}x{h} screenshot.")
        sx = self.monitor.left + (x + 0.5) * self.monitor.width / w
        sy = self.monitor.top + (y + 0.5) * self.monitor.height / h
        rx = min(int(sx), self.monitor.left + self.monitor.width - 1)
        ry = min(int(sy), self.monitor.top + self.monitor.height - 1)
        return rx, ry

    def to_image(self, sx: int, sy: int) -> tuple[int, int]:
        w, h = self.image.size
        return (
            int((sx - self.monitor.left) * w / self.monitor.width),
            int((sy - self.monitor.top) * h / self.monitor.height),
        )

    def jpeg(self, quality: int = 80) -> bytes:
        buf = io.BytesIO()
        self.image.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue()

    def data_url(self, quality: int = 80) -> str:
        return "data:image/jpeg;base64," + base64.b64encode(self.jpeg(quality)).decode("ascii")


class Grabber(Protocol):
    def monitors(self) -> list[Monitor]: ...
    def grab(self, monitor: Monitor) -> Image.Image: ...


class CaptureError(RuntimeError):
    """A screenshot could not be taken. The message is meant for the user."""


def gdi_grab(monitor: Monitor) -> Image.Image:
    """Plain Windows GDI copy of the screen, without CAPTUREBLT (which can fail with some
    layered windows). Everything is made and freed on the calling thread."""
    import ctypes
    from ctypes import wintypes

    u, g = ctypes.windll.user32, ctypes.windll.gdi32
    for f in (u.GetDC, g.CreateCompatibleDC, g.CreateCompatibleBitmap, g.SelectObject):
        f.restype = ctypes.c_void_p
    u.GetDC.argtypes = [ctypes.c_void_p]
    u.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    g.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
    g.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    g.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    g.BitBlt.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                         ctypes.c_void_p, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    g.GetDIBits.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                            ctypes.c_void_p, wintypes.UINT]
    g.DeleteObject.argtypes = [ctypes.c_void_p]
    g.DeleteDC.argtypes = [ctypes.c_void_p]
    w, h = monitor.width, monitor.height
    screen = u.GetDC(None)
    if not screen:
        raise OSError(f"GetDC failed (Windows error {ctypes.GetLastError()})")
    mem = g.CreateCompatibleDC(screen)
    bmp = g.CreateCompatibleBitmap(screen, w, h)
    try:
        old = g.SelectObject(mem, bmp)
        if not g.BitBlt(mem, 0, 0, w, h, screen, monitor.left, monitor.top, 0x00CC0020):  # SRCCOPY only
            raise OSError(f"BitBlt (plain) failed (Windows error {ctypes.GetLastError()})")
        g.SelectObject(mem, old)

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                        ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                        ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
                        ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]

        info = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(w * h * 4)
        if g.GetDIBits(mem, bmp, 0, h, buf, ctypes.byref(info), 0) != h:
            raise OSError(f"GetDIBits failed (Windows error {ctypes.GetLastError()})")
        return Image.frombuffer("RGB", (w, h), buf, "raw", "BGRX", 0, 1).copy()
    finally:
        g.DeleteObject(bmp)
        g.DeleteDC(mem)
        u.ReleaseDC(None, screen)


class MssGrabber:
    """Real screen capture with mss (Windows GDI). Nothing is written to disk.

    Windows ties mss's screen handles to the thread that made them: using them from another
    thread fails with "BitBlt ... failed" (that is what broke tasks in the desktop app, where
    start-up and the agent run on different threads). So every thread gets its own mss object.
    If a capture still fails, it waits briefly and tries again, then falls back to Pillow."""

    RETRY_WAIT = 0.25

    def __init__(self, sleep: Callable[[float], None] = time.sleep):
        import threading

        dpi.enable()
        self._local = threading.local()
        self._all: list = []
        self._lock = threading.Lock()
        self._sleep = sleep
        self._preferred = "mss"

    def _shooter(self, fresh: bool = False):
        import mss

        if fresh:
            self._drop()
        sct = getattr(self._local, "sct", None)
        if sct is None:
            sct = mss.mss()
            self._local.sct = sct
            with self._lock:
                self._all.append(sct)
        return sct

    def _drop(self) -> None:
        sct = getattr(self._local, "sct", None)
        if sct is not None:
            self._local.sct = None
            with self._lock:
                if sct in self._all:
                    self._all.remove(sct)
            try:
                sct.close()
            except Exception:
                pass

    def monitors(self) -> list[Monitor]:
        out = []
        for i, m in enumerate(self._shooter().monitors):
            out.append(Monitor(i, m["left"], m["top"], m["width"], m["height"], dpi.monitor_scale(m["left"], m["top"])))
        return out

    def _mss_grab(self, monitor: Monitor, fresh: bool) -> Image.Image:
        box = {"left": monitor.left, "top": monitor.top, "width": monitor.width, "height": monitor.height}
        shot = self._shooter(fresh).grab(box)
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    @staticmethod
    def _pillow_grab(monitor: Monitor) -> Image.Image:
        from PIL import ImageGrab

        box = (monitor.left, monitor.top, monitor.left + monitor.width, monitor.top + monitor.height)
        return ImageGrab.grab(bbox=box, all_screens=True).convert("RGB")

    @staticmethod
    def _gdi_grab(monitor: Monitor) -> Image.Image:
        return gdi_grab(monitor)

    # Order of methods; the one that last worked is tried first next time.
    METHODS = ("mss", "pillow", "gdi")

    def grab(self, monitor: Monitor) -> Image.Image:
        errors = []
        if getattr(self, "_preferred", "mss") != "mss":
            try:
                return self._by_name(self._preferred, monitor)
            except Exception as e:
                log.warning("Screenshot with %s failed (%s: %s)", self._preferred, e.__class__.__name__, e)
                self._preferred = "mss"
        for attempt, fresh in enumerate((False, True)):
            try:
                return self._mss_grab(monitor, fresh)
            except Exception as e:
                errors.append(e)
                log.warning("Screenshot attempt %d failed (%s: %s)", attempt + 1, e.__class__.__name__, e,
                            exc_info=True)
                self._sleep(self.RETRY_WAIT)
        for name in ("gdi", "pillow"):
            try:
                img = self._by_name(name, monitor)
                log.info("Screenshot taken with the backup method (%s); using it from now on", name)
                self._preferred = name
                return img
            except Exception as e:
                errors.append(e)
                log.error("Backup screenshot (%s) failed too (%s: %s)", name, e.__class__.__name__, e, exc_info=True)
        raise CaptureError(
            "Parachute could not take a screenshot of your screen, so it stopped. "
            "Try again; if it keeps happening, send the log (tray icon > Open log folder)."
        ) from errors[-1]

    def _by_name(self, name: str, monitor: Monitor) -> Image.Image:
        if name == "mss":
            return self._mss_grab(monitor, fresh=False)
        if name == "pillow":
            return self._pillow_grab(monitor)
        return self._gdi_grab(monitor)

    def close(self) -> None:
        with self._lock:
            items, self._all = self._all, []
        for sct in items:
            try:
                sct.close()
            except Exception:
                pass


class Screen:
    def __init__(
        self,
        grabber: Grabber | None = None,
        *,
        max_width: int = 1280,
        save_dir: Path | None = None,
        clock: Callable[[], float] = time.time,
    ):
        self.grabber = grabber or MssGrabber()
        self.max_width = max_width
        self.save_dir = save_dir  # only set when the user turned on [privacy] save_screenshots
        self.clock = clock

    def monitors(self) -> list[Monitor]:
        return self.grabber.monitors()

    def monitor(self, index: int) -> Monitor:
        mons = self.monitors()
        if not 0 <= index < len(mons):
            raise ValueError(f"Monitor {index} does not exist. This PC has monitors 1 to {len(mons) - 1} (0 = all).")
        return mons[index]

    def capture(self, index: int = 1) -> Frame:
        mon = self.monitor(index)
        img = self.grabber.grab(mon)
        if img.width > self.max_width:
            h = round(img.height * self.max_width / img.width)
            img = img.resize((self.max_width, h), Image.LANCZOS)
        frame = Frame(mon, img, self.clock())
        if self.save_dir:
            self.save_dir.mkdir(parents=True, exist_ok=True)
            path = self.save_dir / f"shot-{int(frame.taken_at * 1000)}.jpg"
            path.write_bytes(frame.jpeg())
            log.info("Saved screenshot %s (save_screenshots is on)", path.name)
        return frame
