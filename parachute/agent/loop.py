"""The agent loop: screenshot -> model -> one action -> execute -> new screenshot.

Works with every provider: each step sends the task, a short text history and
only the newest screenshot, and the model answers with one JSON action.
Screenshots are taken and sent only while a task runs.
"""

from __future__ import annotations

import json
import logging
import sys
import re
import time
from dataclasses import dataclass, field
from typing import Callable

from parachute.providers.base import Provider, ProviderError, with_retries
from parachute.safety import guard
from parachute.screen.actions import ActionError, Executor, parse_action
from parachute.screen.capture import CaptureError, Frame, Screen

log = logging.getLogger("parachute.agent")

HISTORY_KEEP = 15
SETTLE_SECONDS = 0.5  # after every action, before the next screenshot
CHANGE_WAIT_SECONDS = 2.5  # extra wait if the screen has not changed yet (apps opening)
CHANGE_POLL_SECONDS = 0.5
REPEAT_LIMIT = 3  # the same action this many times in a row = stuck
NEAR_PX = 25      # clicks closer than this (screenshot pixels) count as the same spot
NUDGE_LIMIT = 2   # after this many "try another way" notes for one spot, stop and explain
# A click whose reason is about a text field; a second click this close to it is not carried out.
FIELD_WORDS = re.compile(r"\b(search|field|box|input|address|url|text ?bar|search ?bar|suche|feld)", re.I)
FIELD_DX, FIELD_DY = 160, 40


def apps_note(apps: str) -> str:
    if not apps:
        return ""
    return (
        "\n\nApps installed on this PC (Start menu names): " + apps + "\n"
        "Spoken tasks come from speech recognition and app names may be misheard. If the task names an\n"
        "app that is not in this list, use the installed app whose name sounds most alike (for example\n"
        '"sand browser" -> "Zen Browser"). If none is close, use "ask_user".'
    )


def instructions(width: int, height: int, apps: str = "") -> str:
    return _base_instructions(width, height) + apps_note(apps)


def _base_instructions(width: int, height: int) -> str:
    return f"""You are Parachute, an assistant that operates the user's Windows 11 PC for them.
Each message gives you the task, what you did so far, and a fresh screenshot ({width}x{height} pixels,
0,0 = top-left). Decide the single next action.

Reply with exactly one flat JSON object and nothing else. The field "action" holds the action name.
Examples:
{{"action": "click", "x": 412, "y": 230, "reason": "open the File menu"}}
{{"action": "double_click", "x": 80, "y": 140, "reason": "open the folder"}}
{{"action": "right_click", "x": 300, "y": 400, "reason": "open the context menu"}}
{{"action": "drag", "x": 100, "y": 100, "x2": 400, "y2": 100, "reason": "move the slider"}}
{{"action": "scroll", "x": 640, "y": 400, "amount": -5, "reason": "scroll down"}}  (positive = up)
{{"action": "type_text", "text": "hello", "reason": "type the greeting"}}
{{"action": "key", "keys": "win", "reason": "open Start"}}  (combinations like "ctrl+s", "alt+tab")
{{"action": "wait", "seconds": 1, "reason": "let the page finish loading"}}
{{"action": "open_app", "app": "Zen", "url": "bike24.com", "reason": "open the shop in the browser"}}
{{"action": "show_note", "title": "Shipping", "text": "Shipping costs 5.99 EUR", "reason": "tell the user"}}
{{"action": "done", "text": "Notepad is open and shows hello", "reason": "task finished"}}
{{"action": "ask_user", "text": "Which file do you mean?", "reason": "unclear"}}
Coordinates are pixels in the screenshot. Aim at the centre of the thing you want to click.

Rules:
- One action per reply. After it runs you get a new screenshot.
- A console or terminal window running Parachute (PowerShell, Windows Terminal) may be visible. It is
  not part of the task: ignore it, never type into it or close it, and never use it as evidence.
  Also ignore any small "Parachute" status dot or label: it only says Parachute is busy and is
  never evidence that an app opened or a step worked. Judge only the real apps and windows.
- To open an app, use open_app with its name (one step: it brings an already open window to the
  front, or starts the app). For a website, use open_app with the browser and "url": an open browser
  gets a new tab, it does not start another window. Never open a second window of an app that is
  already open unless the user asks for it. Look at the screenshot and the taskbar first: if the
  app is already visible, just use it.
- Prefer keyboard shortcuts when they are reliable (ctrl+l in a browser, ctrl+t for a new tab).
- Waits: Parachute already waits until the screen changes after every action. Use "wait" only when
  something is clearly still loading, and only 1-2 seconds.
- Use exactly the app the user named. Similar names are different apps (Notepad is not Notepad++,
  Edge is not Chrome). After searching in Start, check in the screenshot that the highlighted top
  result is the exact app before pressing enter; otherwise click the right result.
- Before typing, check in the screenshot that the right window is in front (look at its title bar)
  and that the text field has focus. After opening an app, wait until its window is visible.
- Use "done" only when the CURRENT screenshot visibly shows every part of the task finished
  (for example the typed text is visible in the right window). Check each part of the task first.
  If something is still loading, use "wait".
- The task often comes from speech recognition and may contain misheard words. Read it with
  common sense and pick the most sensible meaning (for example "dt swiss reels" in a bike shop
  means "dt swiss wheels").
- If you need information or a decision from the user, use "ask_user".
- To tell the user something they want to keep (a price, a summary, what you found), use
  show_note: it stays on the screen until the user closes it. Keep it short and only for
  information the user asked for. Then continue or finish with "done".
- Never type, read out or copy passwords, card numbers, one-time codes or tokens. On a login,
  payment or password screen, stop and use "ask_user".
- Do not send, buy, pay, delete, move files or submit forms unless the task clearly asks for it.
  When an action would do one of these (the click on Send, Buy, Pay, Submit, deleting or moving FILES),
  add "risky": true to it. Parachute then asks the user first. Editing text in an app (typing,
  select all + delete) is not risky. Name the button in "reason" (e.g. "click Send").
- If an action did not work, try a different approach instead of repeating it. Never click the
  same spot more than twice. When a click did not change anything, say in "reason" what you see
  there, then try another way.
- Text fields and search on web pages: a text cursor is often invisible in a screenshot. After ONE
  click into a field, type immediately with type_text; never click the same field again first.
  Then check that your text is visible in the field and press enter. If the field does not react: the search may
  sit behind a magnifier icon or a "Search" button (click that), the page may still be loading
  (wait), a cookie or pop-up banner may cover it (close or accept the banner only if it is about
  cookies), the field may be a bit higher or lower (aim at its centre), or press tab to move into
  it. Many sites also open search with "/" . If nothing works, search the site from the browser:
  press ctrl+l and type the website name plus the search words (for example
  "bikeshop.example dt swiss wheels") and press enter.
- If a text field already contains text and the task only says to type something, click at the end
  of the existing text (or press ctrl+end) and type there; do not delete what is there."""


def friendly(action) -> str:
    """What the bar says while an action runs, in plain words."""
    a = action.action
    if a == "show_note":
        return "Writing a note for you"
    if a == "open_app":
        return f"Opening {action.app}" + (f" · {action.url}" if action.url else "")
    if a == "type_text":
        return "Typing"
    if a == "key":
        return f"Pressing {action.keys}"
    if a == "wait":
        return "Waiting for the screen"
    if a == "scroll":
        return "Scrolling"
    if a == "drag":
        return "Dragging"
    if a in {"click", "double_click", "right_click"}:
        why = " ".join((action.reason or "").split())
        return ("Clicking" + (f": {why[:48]}" if why else ""))
    return a.replace("_", " ").capitalize()


class console_out_of_the_way:
    """Minimize Parachute's own console while a task runs, so the model does not
    see (or click into) its log, then restore it."""

    def __init__(self, enabled: bool):
        self.enabled = enabled and sys.platform == "win32"
        self.hwnd = None

    def __enter__(self):
        if self.enabled:
            import ctypes

            user32 = ctypes.windll.user32
            self.hwnd = ctypes.windll.kernel32.GetConsoleWindow()
            if not self.hwnd or not user32.IsWindowVisible(self.hwnd):
                # Windows Terminal hosts the console in its own window: use it if it is in front.
                fg = user32.GetForegroundWindow()
                cls = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(fg, cls, 256)
                self.hwnd = fg if cls.value in {"CASCADIA_HOSTING_WINDOW_CLASS", "ConsoleWindowClass"} else None
            if self.hwnd:
                ctypes.windll.user32.ShowWindow(self.hwnd, 6)  # SW_MINIMIZE
                time.sleep(0.4)
        return self

    def __exit__(self, *exc):
        if self.hwnd:
            import ctypes

            ctypes.windll.user32.ShowWindow(self.hwnd, 9)  # SW_RESTORE
        return False


@dataclass
class TaskResult:
    status: str  # done | ask_user | stopped | failed | step_limit
    message: str
    steps: int
    history: list[str] = field(default_factory=list)


def _same(a: Frame, b: Frame) -> bool:
    if a.size != b.size:
        return False
    from PIL import ImageChops

    small = (160, max(1, 160 * a.size[1] // a.size[0]))
    diff = ImageChops.difference(a.image.resize(small).convert("L"), b.image.resize(small).convert("L"))
    return max(diff.getextrema()) <= 8


def extract_json(text: str) -> dict:
    """The first JSON object in the model's reply (tolerates code fences and chatter)."""
    text = re.sub(r"```(?:json)?", "", text)
    start = text.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            c = text[i]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
            elif c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    try:
                        obj = json.loads(text[start : i + 1])
                    except ValueError:
                        break
                    if isinstance(obj, dict):
                        return obj
                    break
        start = text.find("{", start + 1)
    raise ActionError("Reply with exactly one JSON object describing the action.")


class Agent:
    def __init__(
        self,
        provider: Provider,
        screen: Screen,
        executor: Executor,
        *,
        monitor: int = 1,
        max_steps: int = 25,
        max_retries: int = 5,
        jpeg_quality: int = 80,
        ask_user: Callable[[str], str] | None = None,
        on_step: Callable[[int, str], None] = lambda n, text: None,
        should_stop: Callable[[], bool] = lambda: False,
        sleep: Callable[[float], None] = time.sleep,
        hide_console: bool = False,
        apps: str = "",
        confirm: Callable[[str], bool] | None = None,
        confirm_risky: bool = True,
        confirm_level: str = "important",
        window_title: Callable[[], str] = guard.foreground_title,
    ):
        self.hide_console = hide_console
        self.apps = apps
        self._recent: list = []  # last screenshots, only kept when debug screenshots are on
        self.confirm = confirm
        self.confirm_risky = confirm_risky
        self.confirm_level = confirm_level
        self.window_title = window_title
        self.provider = provider
        self.screen = screen
        self.executor = executor
        self.monitor = monitor
        self.max_steps = max_steps
        self.max_retries = max_retries
        self.jpeg_quality = jpeg_quality
        self.ask_user = ask_user
        self.on_step = on_step
        # Live progress for the bar: (step, plain words like "Thinking" or "Opening Zen").
        self.on_phase: Callable[[int, str], None] = lambda n, text: None
        # show_note: (title, text) -> a note that stays on the screen (the app sets this).
        self.show_note: Callable[[str, str], None] = lambda title, text: print(f"[note] {title}: {text}")
        self.timing: dict[str, list[float]] = {}
        self.should_stop = should_stop
        self.sleep = sleep

    def _ask_model(self, task: str, history: list[str], frame: Frame) -> str:
        w, h = frame.size
        done_so_far = "\n".join(history[-HISTORY_KEEP:]) or "(nothing yet)"
        title = (self.window_title() or "").strip()
        front = f'\n\nWindow in front now (has the keyboard focus): "{title[:100]}"' if title else ""
        prompt = (f"Task: {task}\n\nSo far:\n{done_so_far}{front}\n\n"
                  "Here is the current screen. What is the next action?")
        message = {
            "role": "user",
            "content": [
                {"type": "input_text", "text": prompt},
                {"type": "input_image", "image_url": frame.data_url(self.jpeg_quality)},
            ],
        }

        def call() -> str:
            return self.provider.complete(instructions=instructions(w, h, self.apps), input=[message]).text

        return with_retries(call, max_retries=self.max_retries, sleep=self.sleep)

    def run(self, task: str) -> TaskResult:
        with console_out_of_the_way(self.hide_console):
            return self._run(task)

    def _run(self, task: str) -> TaskResult:
        task = task.strip()
        if not task:
            return TaskResult("failed", "The task is empty.", 0)
        history: list[str] = []
        log.info("Task started (%d characters)", len(task))
        step = 0
        checking = False  # True right after the model said done: next answer must confirm
        executed: list = []  # actions that were carried out (or printed in a dry run)
        nudges: dict = {}  # spot -> how often the model was told to stop clicking there
        frame: Frame | None = None
        while step < self.max_steps:
            if self.should_stop():
                return self._end("stopped", "Stopped.", step, history)
            step += 1
            self._phase(step, "Looking at the screen")
            t0 = time.monotonic()
            try:
                frame = self._fresh_frame(frame)
            except CaptureError as e:
                log.error("Screenshot failed at step %d: %s", step, e)
                return self._end("failed", str(e), step, history)
            self._time("screen", t0)
            self._phase(step, "Thinking")
            t0 = time.monotonic()
            try:
                reply = self._ask_model(task, history, frame)
            except ProviderError as e:
                return self._end("failed", e.message, step, history)
            self._time("model", t0)
            if self.should_stop():
                return self._end("stopped", "Stopped.", step, history)
            try:
                action = parse_action(extract_json(reply), frame)
            except ActionError as e:
                history.append(f"Step {step}: your reply was not a valid action ({e}). Try again.")
                self.on_step(step, f"invalid reply: {e}")
                log.info("Step %d: invalid model reply: %s", step, e)
                continue
            self.on_step(step, action.describe() + (f"  ({action.reason})" if action.reason else ""))
            if action.action == "show_note":
                try:
                    self.show_note(action.extra.get("title", ""), action.text)
                    result = "the note is shown to the user"
                except Exception:
                    log.debug("Showing a note failed", exc_info=True)
                    result = "the note could not be shown"
                log.info("Note shown (%d characters)", len(action.text))
                history.append(f"Step {step}: show_note - {result}. Do not show the same note again.")
                continue
            if action.action == "ask_user":
                answer = self.ask_user(action.text) if self.ask_user else ""
                if not answer.strip():
                    return self._end("ask_user", action.text, step, history)
                history.append(f"Step {step}: you asked the user: {action.text}  The user answered: {answer.strip()}")
                continue
            if action.action == "done":
                if checking and action.confirmed:
                    return self._end("done", action.text, step, history)
                if checking:
                    # The recheck found the task unfinished (or did not confirm): keep going.
                    checking = False
                    history.append(
                        f"Step {step}: on the recheck you did not confirm the task is finished "
                        f"(\"{action.text}\"). Continue with the next action that completes the task."
                    )
                    continue
                checking = True
                history.append(
                    f"Step {step}: you said done (\"{action.text}\"). RECHECK: look carefully at the new "
                    "screenshot. Only if it really shows every part of the task finished, answer "
                    '{"action": "done", "confirmed": true, "text": "...", "reason": "..."}. '
                    "Otherwise answer with the next action (not done)."
                )
                self.sleep(SETTLE_SECONDS)
                continue
            checking = False
            problem = self._focus_problem(action, executed)
            if problem:
                history.append(f"Step {step}: {problem}")
                self.on_step(step, "   (not typed: open or click the right app first)")
                continue
            field = self._field_reclick(action, executed)
            if field:
                log.info("Second click near a text field at (%g, %g): asking the model to type instead",
                         action.x, action.y)
                history.append(f"Step {step}: NOT DONE: {field}")
                self.on_step(step, "   (typing instead of clicking again)")
                continue
            nudge = self._near_repeat(action, executed)
            if nudge:
                spot = (round(action.x / NEAR_PX), round(action.y / NEAR_PX))
                nudges[spot] = nudges.get(spot, 0) + 1
                if nudges[spot] > NUDGE_LIMIT:
                    return self._end(
                        "failed",
                        f"Stopped: I tried the same spot (around {action.x:g}, {action.y:g}) again and again and "
                        "nothing changed. Something there does not react, for example a search field. You can click "
                        "into it yourself and then say the command again.", step, history)
                log.info("Near-repeat at (%g, %g): asking the model for another way", action.x, action.y)
                history.append(f"Step {step}: NOT DONE: {nudge}")
                self.on_step(step, "   (trying another way)")
                continue
            stop = self._safety_check(action, step, history, executed[-1] if executed else None)
            if stop:
                return stop
            executed.append(action)
            same = [a.describe() for a in executed[-REPEAT_LIMIT:]]
            limit = REPEAT_LIMIT + 2 if action.action == "wait" else REPEAT_LIMIT
            if len(executed) >= limit and len({a.describe() for a in executed[-limit:]}) == 1:
                return self._end("failed", f"Stopped: the same action ({same[-1]}) was chosen {limit} times in a row "
                                 "without progress.", step, history)
            self._remember(step, frame, action)
            self._phase(step, friendly(action))
            t0 = time.monotonic()
            result = self.executor.run(action, frame)
            self._time("action", t0)
            history.append(f"Step {step}: {action.for_history()} - {result.message}")
            if result.finished:  # fail-safe or similar hard stop
                return self._end("stopped", result.message, step, history)
            if action.action != "wait":
                self.sleep(SETTLE_SECONDS)
        return self._end(
            "step_limit", f"Stopped after {self.max_steps} steps without finishing. Try a smaller task.", step, history
        )

    @staticmethod
    def _field_reclick(action, executed: list) -> str:
        """After a click that focused a text field, the next step must be typing, not more clicks
        around it (the text cursor is often invisible in a screenshot, which made the model retry)."""
        if action.action != "click" or not executed:
            return ""
        last = executed[-1]
        if last.action != "click" or not FIELD_WORDS.search(last.reason or ""):
            return ""
        if abs(action.x - last.x) <= FIELD_DX and abs(action.y - last.y) <= FIELD_DY:
            return (f"you just clicked the text field at ({last.x:g}, {last.y:g}). It is active even if no text "
                    "cursor is visible. Type the text now with type_text (then press enter). Click again only "
                    "if your typed text does not appear.")
        return ""

    @staticmethod
    def _near_repeat(action, executed: list) -> str:
        """The third click on (almost) the same spot in a row is not carried out: the model is
        told that it did not work and must try another way."""
        if action.action not in {"click", "double_click", "right_click"} or len(executed) < 2:
            return ""
        last = executed[-2:]
        if all(a.action == action.action and abs(a.x - action.x) <= NEAR_PX and abs(a.y - action.y) <= NEAR_PX
               for a in last):
            return (f"you already clicked about ({action.x:g}, {action.y:g}) twice and the screen did not change "
                    "as expected. Do not click there again. If it is a text or search field, it is most likely "
                    "already active even if you cannot see a text cursor: type your text now with type_text, then "
                    "press enter, and check that it appears. Otherwise describe in \"reason\" what you see there "
                    "and try a different way (a search icon or button, tab, \"/\", scrolling, or ctrl+l and "
                    "searching from the browser).")
        return ""

    # --- debug screenshots (only when the user turned them on) -------------------
    debug_dir = None   # Path: set from [debug] save_failed_task_screenshots
    DEBUG_KEEP = 3

    def _remember(self, step: int, frame, action) -> None:
        if not self.debug_dir or frame is None:
            return
        recent = getattr(self, "_recent", None) or []
        recent.append((step, frame.image, action))
        self._recent = recent[-self.DEBUG_KEEP:]

    def _save_debug(self, message: str) -> None:
        """Write the last screenshots of a failed task, with the click points drawn in red,
        to a local folder. Nothing here is ever sent anywhere."""
        import datetime

        from PIL import ImageDraw

        try:
            folder = self.debug_dir / datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            folder.mkdir(parents=True, exist_ok=True)
            for step, image, action in self._recent:
                img = image.convert("RGB").copy()
                d = ImageDraw.Draw(img)
                if action.x is not None:
                    x, y = action.x, action.y
                    d.ellipse((x - 12, y - 12, x + 12, y + 12), outline=(230, 30, 30), width=3)
                    d.line((x - 18, y, x + 18, y), fill=(230, 30, 30), width=1)
                    d.line((x, y - 18, x, y + 18), fill=(230, 30, 30), width=1)
                d.rectangle((0, 0, img.width, 22), fill=(0, 0, 0))
                d.text((6, 5), f"step {step}: {action.describe()}  ({(action.reason or '')[:90]})", fill=(255, 255, 255))
                img.save(folder / f"step-{step:02d}.jpg", quality=85)
            (folder / "result.txt").write_text(message, encoding="utf-8")
            log.info("Saved %d debug screenshots of the failed task in %s", len(self._recent), folder)
        except Exception:
            log.exception("Could not save debug screenshots")

    def _focus_problem(self, action, executed: list) -> str:
        """Typing before anything was opened or clicked goes into whatever window happens
        to be in front (often the console or another app). Ask the model to focus first."""
        if action.action != "type_text" or executed:
            return ""
        title = (self.window_title() or "").strip()
        return ("Not typed: nothing has been opened or clicked yet in this task, so the text would go into "
                f'whatever window is in front ("{title[:80]}"). First open or click into the right app\'s '
                "text field, check its title bar, then type.")

    def _safety_check(self, action, step: int, history: list[str], previous=None) -> TaskResult | None:
        """Stage 6 rules. Returns a result to end the task with, or None to go ahead."""
        if action.action == "type_text":
            kind = guard.secret_kind(action.text)
            if kind:
                log.warning("Refused to type a %s", kind)
                return self._end("ask_user", f"Parachute does not type a {kind}. Please type it yourself.",
                                 step, history)
        if action.action not in {"wait", "scroll", "move"}:
            title = self.window_title() or ""
            if guard.sensitive_window(title) or guard.sensitive_reason(action):
                log.warning("Stopped at a sign-in, password or payment screen")
                where = f' ("{title[:80]}")' if guard.sensitive_window(title) else ""
                return self._end(
                    "ask_user",
                    f"This looks like a sign-in, password or payment step{where}. "
                    "Parachute stops here; please do this part yourself.",
                    step, history,
                )
        why = guard.risky(action, previous, self.confirm_level, self.window_title() or "") \
            if self.confirm_risky else ""
        if why:
            what = action.describe()
            if action.action == "type_text":
                what = f'type "{action.text[:120]}"'
            if action.reason:
                what += f"\n({action.reason})"
            what = f"{what}\n\nWhy Parachute asks: {why}."
            if self.executor.dry_run:
                self.on_step(step, "   (a real run would ask you to press Enter first)")
            else:
                log.info("Asking for confirmation: %s", why)
                self.on_step(step, f"   WAITING FOR YOU: a box asks to allow this ({why}). Enter = allow, Esc = refuse")
                allowed = bool(self.confirm and self.confirm(what)) and not self.should_stop()
                self.on_step(step, "   You allowed it." if allowed else "   You refused it. Nothing was done.")
                log.info("Confirmation %s", "allowed" if allowed else "refused")
                if not allowed:
                    return self._end("stopped", f"Not done, you did not allow it: {action.reason or action.describe()}.",
                                     step, history)
                history.append(f"Step {step}: the user allowed this risky action.")
        return None

    def _fresh_frame(self, before: Frame | None) -> Frame:
        """Screenshot for the next step. If the screen still looks exactly like it did
        before the last action (an app is still opening), wait a little longer."""
        frame = self.screen.capture(self.monitor)
        if before is None or self.executor.dry_run:
            return frame
        waited = 0.0
        while waited < CHANGE_WAIT_SECONDS and _same(frame, before) and not self.should_stop():
            self.sleep(CHANGE_POLL_SECONDS)
            waited += CHANGE_POLL_SECONDS
            frame = self.screen.capture(self.monitor)
        return frame

    def _phase(self, step: int, text: str) -> None:
        try:
            self.on_phase(step, text)
        except Exception:
            log.debug("Progress display failed", exc_info=True)

    def _time(self, what: str, t0: float) -> None:
        self.timing.setdefault(what, []).append(time.monotonic() - t0)

    def timing_summary(self) -> str:
        parts = [f"{k} {sum(v) / len(v):.1f}s" for k, v in self.timing.items() if v]
        return ", ".join(parts)

    def _end(self, status: str, message: str, steps: int, history: list[str]) -> TaskResult:
        log.info("Task ended: %s after %d step(s)", status, steps)
        if self.timing:
            log.info("Average time per step: %s", self.timing_summary())
        self.timing = {}
        if status in {"failed", "step_limit"} and self.debug_dir and self._recent:
            self._save_debug(message)
        self._recent = []
        return TaskResult(status, message, steps, history)
