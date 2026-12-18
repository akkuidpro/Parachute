"""Small always-on-top status dot with a short label (tkinter, main thread).

The window ignores the mouse (clicks go through it) and is hidden from screenshots
on Windows 10 2004+ so the agent never sees or clicks it.
"""

from __future__ import annotations

import contextlib
import logging
import queue
import sys
import time

log = logging.getLogger("parachute.ui")

COLORS = {"listening": "#22c55e", "paused": "#9ca3af", "acting": "#f97316"}
LABELS = {"listening": "Listening", "paused": "Paused", "acting": "Acting"}
KEY = "#010203"  # transparent colour key


def label_for(state: str, detail: str, *, mode: str, wake_phrase: str, hotkey: str) -> str:
    if state == "paused":
        return f"Paused (mic off). {hotkey} to listen"
    if state == "acting":
        return detail or "Acting"
    if detail:
        return detail
    if mode == "open":
        return "Listening: OPEN mode, everything you say counts"
    return f'Listening for "{wake_phrase}"'


def _make_click_through(root) -> int | None:
    if sys.platform != "win32":
        return None
    import ctypes

    user32 = ctypes.windll.user32
    hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
    GWL_EXSTYLE = -20
    WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x80000, 0x20, 0x80, 0x08000000
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
    WDA_EXCLUDEFROMCAPTURE = 0x11
    if not user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
        log.info("Indicator not excluded from capture; it is hidden during screenshots instead")
    return hwnd


class Indicator:
    """Create and run on the main thread; call set() from any thread."""

    def __init__(self, position: str = "top-right"):
        import tkinter as tk
        from tkinter import font as tkfont

        self.position = position
        self.updates: queue.Queue[tuple[str, str]] = queue.Queue()
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        if sys.platform == "win32":
            self.root.attributes("-transparentcolor", KEY)
        self.root.configure(bg=KEY)
        f = tkfont.nametofont("TkDefaultFont").copy()
        f.configure(size=10, weight="bold")
        size = max(14, f.metrics("linespace"))
        self.canvas = tk.Canvas(self.root, width=size, height=size, bg=KEY, highlightthickness=0)
        self.dot = self.canvas.create_oval(1, 1, size - 1, size - 1, fill=COLORS["paused"], outline="#1f2937")
        self.label = tk.Label(self.root, text="", font=f, fg="white", bg="#1f2937", padx=6, pady=1)
        left = position.endswith("left")
        self.canvas.pack(side="left" if left else "right", padx=2)
        self.label.pack(side="left" if left else "right")
        self._on_tick = None
        self.root.update_idletasks()
        self.root.deiconify()
        self.hwnd = _make_click_through(self.root)
        self._place()
        self.root.after(100, self._poll)

    def _place(self) -> None:
        self.root.update_idletasks()
        w, h = self.root.winfo_reqwidth(), self.root.winfo_reqheight()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        margin = 8
        x = margin if self.position.endswith("left") else sw - w - margin
        y = margin if self.position.startswith("top") else sh - h - 48  # above the taskbar
        self.root.geometry(f"+{x}+{y}")

    @contextlib.contextmanager
    def hidden(self):
        """Hide the dot while a screenshot for the model is taken (any thread)."""
        if not self.hwnd:
            yield
            return
        import ctypes

        user32 = ctypes.windll.user32
        SW_HIDE, SW_SHOWNOACTIVATE = 0, 4
        user32.ShowWindow(self.hwnd, SW_HIDE)
        time.sleep(0.08)  # let Windows redraw the screen without it
        try:
            yield
        finally:
            user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)

    def set(self, state: str, text: str) -> None:
        self.updates.put((state, text))

    def every_tick(self, fn) -> None:
        """fn() runs on the UI thread about 10 times a second (used for Ctrl+C / quit)."""
        self._on_tick = fn

    def _poll(self) -> None:
        latest = None
        while True:
            try:
                latest = self.updates.get_nowait()
            except queue.Empty:
                break
        if latest:
            state, text = latest
            self.canvas.itemconfigure(self.dot, fill=COLORS.get(state, COLORS["paused"]))
            self.label.configure(text=text[:90] + ("..." if len(text) > 90 else ""))
            self._place()
            self.root.lift()
        if self._on_tick:
            self._on_tick()
        self.root.after(100, self._poll)

    def run(self) -> None:
        self.root.mainloop()

    def close(self) -> None:
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass
