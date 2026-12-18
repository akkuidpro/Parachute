"""The action layer: one structured action at a time, validated, mapped, executed.

The model answers with exactly one action (see ACTION_TOOL). Coordinates are in
the pixels of the screenshot it was shown; the executor maps them to real
screen pixels with that screenshot's Frame.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from parachute.screen import dpi
from parachute.screen.capture import Frame

log = logging.getLogger("parachute.actions")

ACTIONS = (
    "click", "double_click", "right_click", "move", "drag", "scroll",
    "type_text", "key", "wait", "open_app", "show_note", "done", "ask_user",
)
POINTER_ACTIONS = {"click", "double_click", "right_click", "move", "scroll"}
MAX_TEXT = 2000
MAX_WAIT = 10.0
WAIT_CAP = 3.0  # Parachute also waits for the screen to change, so long waits only cost time
MAX_SCROLL = 30

MODIFIERS = {"ctrl", "alt", "shift", "win"}
NAMED_KEYS = {
    "enter", "tab", "esc", "escape", "backspace", "delete", "insert", "space", "up", "down", "left", "right",
    "home", "end", "pageup", "pagedown", "capslock", "printscreen", "menu",
    *(f"f{i}" for i in range(1, 13)),
}

# One function tool; the agent loop (stage 4) gives it to the model.
ACTION_TOOL: dict[str, Any] = {
    "type": "function",
    "name": "computer_action",
    "description": (
        "Do exactly one action on the user's Windows PC. Coordinates are pixels in the most recent "
        "screenshot (0,0 = top-left). Call done when the task is finished, ask_user when you need the user."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": list(ACTIONS)},
            "x": {"type": "number", "description": "x in screenshot pixels (pointer actions, drag start)"},
            "y": {"type": "number", "description": "y in screenshot pixels"},
            "x2": {"type": "number", "description": "drag end x"},
            "y2": {"type": "number", "description": "drag end y"},
            "amount": {"type": "integer", "description": "scroll steps: positive = up, negative = down"},
            "text": {"type": "string", "description": "text for type_text, summary for done, question for ask_user"},
            "keys": {"type": "string", "description": "key or combination for key, e.g. enter, ctrl+c, alt+tab"},
            "seconds": {"type": "number", "description": "wait time, at most 10"},
            "app": {"type": "string", "description": "open_app: the app name, e.g. Zen, OneNote, Notepad"},
            "url": {"type": "string", "description": "open_app: a web address to open in a new tab of that browser"},
            "title": {"type": "string", "description": "show_note: a short title for the note"},
            "confirmed": {"type": "boolean", "description": "done only: true after re-checking a fresh screenshot"},
            "risky": {"type": "boolean", "description": "true if this action sends, buys, pays, deletes, moves files or submits a form"},
            "reason": {"type": "string", "description": "one short sentence: why this action"},
        },
        "required": ["action", "reason"],
        "additionalProperties": False,
    },
}


class ActionError(ValueError):
    """The model asked for something invalid. The message is fed back to it."""


@dataclass
class Action:
    action: str
    x: float | None = None
    y: float | None = None
    x2: float | None = None
    y2: float | None = None
    amount: int = 0
    text: str = ""
    keys: str = ""
    seconds: float = 0.0
    reason: str = ""
    confirmed: bool = False  # done only: the model re-checked a fresh screenshot
    risky: bool = False  # the model says this sends, buys, pays, deletes, moves files or submits
    app: str = ""  # open_app
    url: str = ""  # open_app: web address for a new tab
    extra: dict = field(default_factory=dict)

    def for_history(self) -> str:
        """What the model is told it did (includes the typed text, which it chose itself)."""
        if self.action == "type_text":
            return f"typed {json.dumps(self.text[:200], ensure_ascii=False)}"
        return self.describe()

    def describe(self) -> str:
        a = self.action
        if a in POINTER_ACTIONS and a != "scroll":
            return f"{a} at ({self.x:g}, {self.y:g})"
        if a == "scroll":
            return f"scroll {'up' if self.amount > 0 else 'down'} {abs(self.amount)} at ({self.x:g}, {self.y:g})"
        if a == "drag":
            return f"drag ({self.x:g}, {self.y:g}) -> ({self.x2:g}, {self.y2:g})"
        if a == "type_text":
            return f"type {len(self.text)} characters"
        if a == "key":
            return f"press {self.keys}"
        if a == "wait":
            return f"wait {self.seconds:g}s"
        if a == "show_note":
            return f"show_note: {self.extra.get('title') or self.text[:40]}"
        if a == "open_app":
            return f"open_app {self.app}" + (f" with {self.url}" if self.url else "")
        return f"{a}: {self.text}"


def parse_keys(keys: str) -> list[str]:
    parts = [p.strip().lower() for p in re.split(r"\s*\+\s*", keys.strip()) if p.strip()]
    if not parts:
        raise ActionError("key needs keys, e.g. enter or ctrl+c.")
    *mods, last = parts
    for m in mods:
        if m not in MODIFIERS:
            raise ActionError(f"'{m}' is not a modifier. Use ctrl, alt, shift or win before the last key.")
    if not (last in NAMED_KEYS or last in MODIFIERS or (len(last) == 1 and last.isprintable())):
        raise ActionError(f"Unknown key '{last}'. Use a single character or one of: {', '.join(sorted(NAMED_KEYS))}.")
    if len(set(parts)) != len(parts):
        raise ActionError("A key is repeated in the combination.")
    return ["esc" if p == "escape" else p for p in parts]


def _num(d: dict, k: str) -> float | None:
    v = d.get(k)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ActionError(f"{k} must be a number.")
    return float(v)


SYNONYMS = {
    "type": "type_text", "write": "type_text", "type_text": "type_text", "typetext": "type_text", "input_text": "type_text",
    "press": "key", "keypress": "key", "key_press": "key", "hotkey": "key", "keys": "key", "key": "key",
    "left_click": "click", "leftclick": "click", "doubleclick": "double_click", "rightclick": "right_click",
    "mouse_move": "move", "move_mouse": "move", "finish": "done", "complete": "done", "ask": "ask_user",
}


def normalize(data: dict[str, Any]) -> dict[str, Any]:
    """Accept the shapes models really send:
    {"action": "key", ...}, {"type": "key", ...}, {"action": {"type": "key", ...}},
    {"action": "key", "arguments": {...}}, "coordinate": [x, y], "key": "enter"."""
    data = dict(data)
    for nest in ("action", "arguments", "parameters", "params", "args"):
        inner = data.get(nest)
        if isinstance(inner, dict):
            data.pop(nest)
            data = {**data, **inner}
    name = data.get("action")
    if not isinstance(name, str) or not name.strip():
        for k in ("type", "name", "action_type", "kind"):
            if isinstance(data.get(k), str) and data[k].strip():
                name = data[k]
                break
    if isinstance(name, str):
        n = name.strip().lower().replace("-", "_").replace(" ", "_")
        name = n if n in ACTIONS else SYNONYMS.get(n, n)
    if isinstance(name, str) and name not in ACTIONS:
        # {"action": "press_enter"}, {"action": "ctrl+l"}, {"action": "win"}: a key press
        candidate = re.sub(r"^(press|key|hotkey|keypress|tap)_", "", name).replace("_", "+")
        candidate = {"return": "enter", "control": "ctrl", "windows": "win", "escape": "esc"}.get(candidate, candidate)
        try:
            keys = parse_keys(candidate)
        except ActionError:
            keys = None
        if keys and (len(keys) > 1 or keys[0] in NAMED_KEYS or keys[0] in MODIFIERS):
            name = "key"
            data["keys"] = "+".join(keys)
    data["action"] = name
    for alias in ("coordinate", "coordinates", "position", "point"):
        v = data.get(alias)
        if isinstance(v, (list, tuple)) and len(v) == 2 and data.get("x") is None:
            data["x"], data["y"] = v
        elif isinstance(v, dict) and data.get("x") is None:
            data["x"], data["y"] = v.get("x"), v.get("y")
    if isinstance(data.get("keys"), list):
        data["keys"] = "+".join(map(str, data["keys"]))
    if name == "key" and not data.get("keys"):
        k = data.get("key") or data.get("combo") or data.get("hotkey")
        if isinstance(k, list):
            k = "+".join(map(str, k))
        if isinstance(k, str):
            data["keys"] = k
    if name in {"type_text", "done", "ask_user", "show_note"} and not data.get("text"):
        for k in ("content", "value", "message", "question", "summary", "string"):
            if isinstance(data.get(k), str):
                data["text"] = data[k]
                break
    if name == "scroll" and data.get("amount") is None:
        for k in ("clicks", "steps", "scroll_amount", "delta"):
            if isinstance(data.get(k), int):
                data["amount"] = data[k]
                break
        direction = str(data.get("direction", "")).lower()
        if isinstance(data.get("amount"), int) and direction in {"down", "up"}:
            data["amount"] = abs(data["amount"]) * (1 if direction == "up" else -1)
    return data


def parse_action(data: dict[str, Any], frame: Frame | None) -> Action:
    """Validate one action from the model. Coordinates must lie inside the frame."""
    if not isinstance(data, dict):
        raise ActionError("The action must be a JSON object.")
    data = normalize(data)
    name = data.get("action")
    if name not in ACTIONS:
        raise ActionError(
            f"Unknown action {name!r}. Put the action name in the \"action\" field, one of: {', '.join(ACTIONS)}."
        )
    act = Action(action=name, reason=str(data.get("reason", ""))[:300])
    act.x, act.y, act.x2, act.y2 = (_num(data, k) for k in ("x", "y", "x2", "y2"))

    def need_point(x, y, label="x and y"):
        if x is None or y is None:
            raise ActionError(f"{name} needs {label}.")
        if frame is None:
            raise ActionError("No screenshot to aim at yet.")
        w, h = frame.size
        if not (0 <= x < w and 0 <= y < h):
            raise ActionError(f"({x:g}, {y:g}) is outside the {w}x{h} screenshot.")

    if name in POINTER_ACTIONS:
        need_point(act.x, act.y)
    if name == "drag":
        need_point(act.x, act.y)
        need_point(act.x2, act.y2, "x2 and y2")
    if name == "scroll":
        amount = data.get("amount")
        if isinstance(amount, bool) or not isinstance(amount, int) or amount == 0:
            raise ActionError("scroll needs a whole-number amount, positive = up, negative = down.")
        if abs(amount) > MAX_SCROLL:
            raise ActionError(f"scroll amount must be at most {MAX_SCROLL}.")
        act.amount = amount
    if name == "type_text":
        text = data.get("text")
        if not isinstance(text, str) or not text:
            raise ActionError("type_text needs text.")
        if len(text) > MAX_TEXT:
            raise ActionError(f"type_text is limited to {MAX_TEXT} characters per action.")
        act.text = text
    if name == "key":
        act.keys = "+".join(parse_keys(str(data.get("keys", ""))))
    if name == "wait":
        s = _num(data, "seconds")
        if s is None or not 0 < s <= MAX_WAIT:
            raise ActionError(f"wait needs seconds between 0 and {MAX_WAIT:g}.")
        act.seconds = s
    if name == "open_app":
        app = data.get("app") or data.get("application") or data.get("program") or data.get("text")
        if not isinstance(app, str) or not app.strip():
            raise ActionError('open_app needs "app", the name of the app (for example "Zen").')
        act.app = " ".join(app.split())[:80]
        url = data.get("url") or data.get("address") or ""
        act.url = " ".join(str(url).split())[:500] if isinstance(url, str) else ""
    if name == "show_note":
        text = data.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ActionError("show_note needs text (what the note should say).")
        act.text = text.strip()[:1500]
        title = data.get("title")
        act.extra["title"] = " ".join(title.split())[:80] if isinstance(title, str) else ""
    if name in {"done", "ask_user"}:
        text = data.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ActionError(f"{name} needs text ({'a short summary' if name == 'done' else 'the question'}).")
        act.text = text.strip()[:1000]
    c = data.get("confirmed")
    act.confirmed = c is True or (isinstance(c, str) and c.strip().lower() == "true")
    r = data.get("risky")
    act.risky = r is True or (isinstance(r, str) and r.strip().lower() == "true")
    return act


# ------------------------------------------------------------------ input


class Input(Protocol):
    def move(self, x: int, y: int) -> None: ...
    def click(self, button: str, clicks: int) -> None: ...
    def mouse_down(self) -> None: ...
    def mouse_up(self) -> None: ...
    def scroll(self, steps: int) -> None: ...
    def type_text(self, text: str) -> None: ...
    def hotkey(self, keys: list[str]) -> None: ...
    def position(self) -> tuple[int, int]: ...


def _send_unicode(text: str, delay: float = 0.012) -> None:
    """Type text as Unicode characters with SendInput. Works the same on every keyboard
    layout (Swiss German included) and does not depend on Shift timing, so no letters
    or brackets get lost. Newlines are sent as Enter."""
    import ctypes
    from ctypes import wintypes

    ULONG_PTR = ctypes.c_size_t

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    INPUT_KEYBOARD, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE, VK_RETURN = 1, 0x2, 0x4, 0x0D
    send = ctypes.windll.user32.SendInput

    def press(vk: int = 0, scan: int = 0, flags: int = 0) -> None:
        down = INPUT(INPUT_KEYBOARD, _U(ki=KEYBDINPUT(vk, scan, flags, 0, 0)))
        up = INPUT(INPUT_KEYBOARD, _U(ki=KEYBDINPUT(vk, scan, flags | KEYEVENTF_KEYUP, 0, 0)))
        arr = (INPUT * 2)(down, up)
        send(2, arr, ctypes.sizeof(INPUT))

    for ch in text.replace("\r\n", "\n"):
        if ch == "\n":
            press(vk=VK_RETURN)
        else:
            data = ch.encode("utf-16-le")
            for k in range(0, len(data), 2):  # characters outside the BMP are two units
                press(scan=int.from_bytes(data[k:k + 2], "little"), flags=KEYEVENTF_UNICODE)
        time.sleep(delay)


class WindowsInput:
    """Real mouse and keyboard. Moves with SetCursorPos so negative and
    secondary-monitor coordinates work; buttons, wheel and keys via pyautogui."""

    def __init__(self):
        dpi.enable()
        import pyautogui

        pyautogui.FAILSAFE = True  # slamming the mouse into a corner aborts
        pyautogui.PAUSE = 0.05
        self.pg = pyautogui
        self._win = sys.platform == "win32"

    def move(self, x: int, y: int) -> None:
        if self._win:
            import ctypes

            ctypes.windll.user32.SetCursorPos(int(x), int(y))
        else:
            self.pg.moveTo(x, y)

    def position(self) -> tuple[int, int]:
        if self._win:
            import ctypes
            from ctypes import wintypes

            pt = wintypes.POINT()
            ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
            return pt.x, pt.y
        p = self.pg.position()
        return p.x, p.y

    def click(self, button: str, clicks: int) -> None:
        self.pg.click(button=button, clicks=clicks, interval=0.08)

    def mouse_down(self) -> None:
        self.pg.mouseDown()

    def mouse_up(self) -> None:
        self.pg.mouseUp()

    def scroll(self, steps: int) -> None:
        # pyautogui passes the raw value to Windows, where one notch is 120.
        self.pg.scroll(steps * 120 if self._win else steps)

    def type_text(self, text: str) -> None:
        if self._win:
            _send_unicode(text)
            return
        if text.isascii():
            self.pg.write(text, interval=0.01)
            return
        # Non-ASCII (umlauts, emoji): paste through the clipboard, then restore it.
        import pyperclip

        old = pyperclip.paste()
        try:
            pyperclip.copy(text)
            self.pg.hotkey("ctrl", "v")
            time.sleep(0.1)
        finally:
            pyperclip.copy(old)

    def hotkey(self, keys: list[str]) -> None:
        mapped = ["winleft" if k == "win" else k for k in keys]
        self.pg.hotkey(*mapped)


@dataclass
class Result:
    ok: bool
    message: str
    finished: bool = False  # done or ask_user


class Executor:
    def __init__(
        self,
        input_backend: Input | None = None,
        *,
        dry_run: bool = False,
        printer: Callable[[str], None] = print,
        sleep: Callable[[float], None] = time.sleep,
        should_stop: Callable[[], bool] = lambda: False,
        glide_seconds: float = 0.0,
        windows=None,
    ):
        self._input = input_backend
        if windows is None:
            from parachute.screen import windows
        self.windows = windows  # finds open apps (find / bring_to_front)
        # > 0: the real mouse pointer glides smoothly to its target so you can follow it.
        self.glide_seconds = glide_seconds
        self.dry_run = dry_run
        self.printer = printer
        self.sleep = sleep
        self.should_stop = should_stop
        # Optional hooks for the app's on-screen cursor (called before the real input happens).
        self.on_point: Callable[[str, int, int], None] | None = None
        self.on_keys: Callable[[str], None] | None = None

    @property
    def input(self) -> Input:
        if self._input is None:
            self._input = WindowsInput()
        return self._input

    def run(self, act: Action, frame: Frame | None) -> Result:
        if act.action in {"done", "ask_user"}:
            return Result(True, act.text, finished=True)
        if self.should_stop():
            return Result(False, "Stopped before the action ran.")
        pts = []
        if act.x is not None and frame is not None:
            pts.append(frame.to_screen(act.x, act.y))
        if act.x2 is not None and frame is not None:
            pts.append(frame.to_screen(act.x2, act.y2))
        where = " -> ".join(f"screen ({x}, {y})" for x, y in pts)
        label = act.describe() + (f" = {where}" if where else "")
        reason = " ".join((act.reason or "").split())[:100]
        log.info("Action: %s%s", label, f"  (reason: {reason})" if reason else "")
        if self.dry_run:
            # Only the console sees that nothing ran; the model gets the normal result
            # so a practice run behaves like a real one.
            self.printer(f"     (not executed) {label}")
            return Result(True, f"Done: {label}")
        try:
            if act.action == "open_app":
                return Result(True, self._open_app(act))
            self._execute(act, pts)
        except Exception as e:  # pyautogui.FailSafeException and OS errors
            name = e.__class__.__name__
            if name == "FailSafeException":
                return Result(False, "Stopped: the mouse was moved into a screen corner (fail-safe).", finished=True)
            log.warning("Action failed: %s", name)
            return Result(False, f"The action failed ({name}).")
        return Result(True, f"Done: {label}")

    def _type(self, text: str) -> None:
        for k in range(0, len(text), 4):
            if self.should_stop():
                return
            self.input.type_text(text[k:k + 4])

    def _open_app(self, act: Action) -> str:
        """Reuse an open window of the app (new tab for a web address); start it only if needed."""
        i = self.input
        on_keys = self.on_keys or (lambda text: None)
        win = self.windows.find(act.app)
        if win is not None:
            on_keys(f"Switching to {act.app}")
            self.windows.bring_to_front(win.hwnd)
            self.sleep(0.35)
            msg = f"Done: {act.app} was already open; brought its window to the front (no new window)"
            if act.url:
                i.hotkey(["ctrl", "t"])
                self.sleep(0.3)
                self._type(act.url)
                i.hotkey(["enter"])
                msg += f" and opened {act.url} in a new tab"
            log.info("open_app: reused the open %s window", act.app)
            return msg
        on_keys(f"Opening {act.app}")
        i.hotkey(["win"])
        self.sleep(0.7)
        self._type(act.app)
        self.sleep(0.9)  # Start search shows its best match
        i.hotkey(["enter"])
        msg = f"Done: started {act.app} from Start (check the screenshot that it is the right app)"
        if act.url:
            waited = 0.0
            while waited < 8 and self.windows.find(act.app) is None and not self.should_stop():
                self.sleep(0.25)
                waited += 0.25
            self.sleep(0.8)
            i.hotkey(["ctrl", "l"])
            self.sleep(0.2)
            self._type(act.url)
            i.hotkey(["enter"])
            msg += f" and opened {act.url}"
        log.info("open_app: started %s", act.app)
        return msg

    GLIDE_STEPS = 24

    def _glide(self, x: int, y: int) -> None:
        """Move the real pointer there with an ease-in-out curve (no jump)."""
        if self.glide_seconds <= 0:
            return
        i = self.input
        try:
            x0, y0 = i.position()
        except Exception:
            return
        dist = ((x - x0) ** 2 + (y - y0) ** 2) ** 0.5
        if dist < 4:
            return
        seconds = min(self.glide_seconds + dist / 8000, 0.5)
        for k in range(1, self.GLIDE_STEPS):
            if self.should_stop():
                return
            t = k / self.GLIDE_STEPS
            e = 4 * t ** 3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2
            i.move(int(round(x0 + (x - x0) * e)), int(round(y0 + (y - y0) * e)))
            self.sleep(seconds / self.GLIDE_STEPS)

    def _execute(self, act: Action, pts: list[tuple[int, int]]) -> None:
        i = self.input
        a = act.action
        try:
            if pts and self.on_point:
                self.on_point(a, *pts[0])
            elif a in {"type_text", "key"} and self.on_keys:
                self.on_keys("Typing" if a == "type_text" else f"Pressing {act.keys}")
        except Exception:
            log.debug("Cursor hook failed", exc_info=True)
        if a in {"click", "double_click", "right_click", "move", "scroll"}:
            self._glide(*pts[0])
            i.move(*pts[0])
            # Web pages react to the mouse arriving (hover) before a click: give them a moment.
            self.sleep(0.15 if a != "move" else 0.05)
        if a == "click":
            i.click("left", 1)
        elif a == "double_click":
            i.click("left", 2)
        elif a == "right_click":
            i.click("right", 1)
        elif a == "scroll":
            i.scroll(act.amount)
        elif a == "drag":
            self._glide(*pts[0])
            i.move(*pts[0])
            self.sleep(0.05)
            i.mouse_down()
            try:
                (x1, y1), (x2, y2) = pts
                for k in range(1, 11):  # glide so apps register the drag
                    if self.should_stop():
                        break
                    i.move(x1 + (x2 - x1) * k // 10, y1 + (y2 - y1) * k // 10)
                    self.sleep(0.02)
            finally:
                i.mouse_up()
        elif a == "type_text":
            # A few characters at a time so the kill switch can stop it mid-text.
            for k in range(0, len(act.text), 4):
                if self.should_stop():
                    break
                i.type_text(act.text[k:k + 4])
        elif a == "key":
            i.hotkey(act.keys.split("+"))
        elif a == "wait":
            end = min(act.seconds, WAIT_CAP)
            while end > 0 and not self.should_stop():
                self.sleep(min(0.1, end))
                end -= 0.1
