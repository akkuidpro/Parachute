"""Find an app that is already open and bring it to the front, so Parachute never starts a
second copy (500 browser windows) when one is running already.

Only window titles and program file names are read, on this PC. Nothing is sent anywhere
except what the model already sees on the screenshot.
"""

from __future__ import annotations

import logging
import re
import sys
from dataclasses import dataclass

log = logging.getLogger("parachute.actions")

# Spoken / Start-menu names -> program file names (without .exe).
ALIASES = {
    "edge": "msedge", "microsoft edge": "msedge", "chrome": "chrome", "google chrome": "chrome",
    "firefox": "firefox", "mozilla firefox": "firefox", "zen": "zen", "zen browser": "zen",
    "brave": "brave", "opera": "opera", "opera gx": "opera", "vivaldi": "vivaldi", "arc": "arc",
    "file explorer": "explorer", "explorer": "explorer", "files": "explorer",
    "word": "winword", "excel": "excel", "powerpoint": "powerpnt", "outlook": "outlook",
    "onenote": "onenote", "notepad": "notepad", "spotify": "spotify", "discord": "discord",
    "teams": "ms-teams", "whatsapp": "whatsapp", "settings": "systemsettings", "calculator": "calculatorapp",
}
BROWSERS = {"msedge", "chrome", "firefox", "zen", "brave", "opera", "vivaldi", "arc"}
# Windows that are never "the app" (shell parts, Parachute itself, consoles).
SKIP_EXES = {"parachute", "python", "pythonw", "windowsterminal", "conhost", "cmd", "powershell",
             "textinputhost", "shellexperiencehost", "startmenuexperiencehost", "searchhost", "lockapp"}


@dataclass
class Window:
    hwnd: int
    title: str
    exe: str  # program file name without .exe, lower case


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", s.lower()).strip()


def exe_for(name: str) -> str:
    n = _norm(name)
    return ALIASES.get(n, ALIASES.get(n.removesuffix(" browser").strip(), n.replace(" ", "")))


def is_browser(name: str) -> bool:
    return exe_for(name) in BROWSERS


def pick(windows: list[Window], name: str) -> Window | None:
    """The open window that belongs to the app called `name`, or None.
    Program file name first (exact), then the app name as a whole word in the title."""
    want = exe_for(name)
    n = _norm(name)
    candidates = [w for w in windows if w.exe not in SKIP_EXES and w.title.strip()]
    for w in candidates:
        if w.exe == want:
            if want == "explorer" and not w.title:
                continue
            return w
    if want in BROWSERS or len(n) < 3:
        return None  # a browser is found by its program, never by a page title that mentions it
    pattern = re.compile(rf"(^|[^a-z0-9]){re.escape(n)}([^a-z0-9]|$)")
    for w in candidates:
        if pattern.search(_norm(w.title)) and w.exe != "explorer":
            return w
    return None


def list_windows() -> list[Window]:
    """Visible top-level app windows, front-most first."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    out: list[Window] = []
    own = kernel32.GetCurrentProcessId()
    GW_OWNER, GWL_EXSTYLE, WS_EX_TOOLWINDOW = 4, -20, 0x80

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, GW_OWNER):
            return True
        if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == own:
            return True
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        exe = ""
        h = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if h:
            try:
                path = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(1024)
                if kernel32.QueryFullProcessImageNameW(h, 0, path, ctypes.byref(size)):
                    exe = path.value.rsplit("\\", 1)[-1].lower().removesuffix(".exe")
            finally:
                kernel32.CloseHandle(h)
        if exe == "applicationframehost":  # Store apps: the title names the app
            exe = _norm(buf.value).replace(" ", "")
        out.append(Window(int(hwnd), buf.value, exe))
        return True

    try:
        user32.EnumWindows(each, 0)
    except Exception as e:
        log.debug("Listing windows failed: %s", e)
    return out


def find(name: str) -> Window | None:
    return pick(list_windows(), name)


def bring_to_front(hwnd: int) -> bool:
    if sys.platform != "win32":
        return False
    import ctypes

    user32 = ctypes.windll.user32
    try:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        # Windows only lets the foreground app hand over the focus: join its input queue briefly.
        kernel32 = ctypes.windll.kernel32
        fg = user32.GetForegroundWindow()
        theirs = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        mine = kernel32.GetCurrentThreadId()
        joined = bool(theirs and theirs != mine and user32.AttachThreadInput(mine, theirs, True))
        try:
            ok = bool(user32.SetForegroundWindow(hwnd))
            user32.BringWindowToTop(hwnd)
        finally:
            if joined:
                user32.AttachThreadInput(mine, theirs, False)
        if not ok:  # last resort: a tap of Alt unlocks the focus change
            user32.keybd_event(0x12, 0, 0, 0)
            user32.keybd_event(0x12, 0, 2, 0)
            ok = bool(user32.SetForegroundWindow(hwnd))
        return ok
    except Exception as e:
        log.debug("Bringing a window to the front failed: %s", e)
        return False
