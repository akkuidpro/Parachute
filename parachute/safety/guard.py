"""Checks before an action runs.

- risky(): does this action send, buy, pay, delete or move files, or submit a form?
  Level "big" asks only for paying/ordering, allowing access, sending emails and deleting files;
  "important" (default) asks for those plus messages, moving files and forms; "strict" asks more.
- secret_kind(): is the text to type a card number or a token?
- sensitive_window(): is the window in front a sign-in, password or payment screen?
- confirm_with_enter(): Windows dialog; Enter allows, Esc refuses.
"""

from __future__ import annotations

import logging
import re
import sys

from parachute.screen.actions import Action

log = logging.getLogger("parachute.safety")

# "important" (default): only things that matter and are hard to undo outside the app.
IMPORTANT = [
    ("sending a message or email", re.compile(
        r"\b(send|sends|sending|reply all|absenden|abschicken|senden)\b", re.I)),
    ("buying or paying", re.compile(
        r"\b(buy|buys|purchase|place (?:the )?order|order now|pay|pays|payment|checkout|check out|transfer money|"
        r"donate|subscribe|kaufen|bestellen|bezahlen|zahlen)\b", re.I)),
    ("deleting or moving files", re.compile(
        r"\b((?:delete|deletes|deleting|remove|erase|trash|move|moves|moving|rename)\b.{0,30}\b(?:files?|folders?|"
        r"documents?|photos?|pictures?|emails?|mails?|messages?|dateien|datei|ordner)|recycle bin|papierkorb|"
        r"empty (?:the )?(?:trash|bin)|uninstall|deinstallieren|löschen|verschieben)\b", re.I)),
    ("submitting a form", re.compile(r"\b(submit|submits|einreichen|post (?:the |a |my )?(?:comment|reply|review)|"
                                     r"publish|upload)\b", re.I)),
]
FILE_WINDOW = re.compile(r"(file explorer|datei-explorer|explorer|recycle bin|papierkorb)", re.I)
# "strict": the earlier, broader net.
STRICT_WORDS = re.compile(
    r"\b(send|forward|buy|purchase|order|pay|payment|checkout|transfer|donate|subscribe|delete|remove|erase|"
    r"trash|uninstall|overwrite|submit|post|publish|upload|share|move|rename|löschen|senden|kaufen|bezahlen)\b",
    re.I,
)
SEND_KEYS = {"ctrl+enter", "ctrl+shift+enter", "alt+s"}
LEVELS = ("big", "important", "strict", "off")

# "big": only the big things. Asks for paying or ordering, allowing access or installing,
# sending EMAILS and deleting files. Not for add to cart, chat messages, searches, logins,
# moving files or editing text.
CART = re.compile(r"\b(add(?:s|ing)? (?:it |this |them )?to (?:the |my )?(?:cart|basket|bag|wishlist)|"
                  r"in den (?:warenkorb|einkaufswagen)|warenkorb|merkliste)\b", re.I)
BIG_PAY = re.compile(
    r"\b(buy now|buy|purchase|place (?:the |my )?order|order now|complete (?:the )?(?:order|purchase)|"
    r"confirm (?:the )?(?:order|purchase|payment)|pay|pays|paying|payment|pay now|transfer money|send money|"
    r"donate|subscribe|jetzt kaufen|kaufen|bestellen|zahlungspflichtig|bezahlen|zahlen|überweisen)\b", re.I)
BIG_ACCESS = re.compile(
    r"\b(allow|grant|authori[sz]e|give (?:it )?access|permissions?|consent|install|installer|setup\.exe|"
    r"run as administrator|user account control|zulassen|erlauben|zugriff|berechtigung|installieren)\b", re.I)
COOKIES = re.compile(r"\b(cookies?)\b", re.I)
SEND_WORD = re.compile(r"\b(send|sends|sending|reply all|absenden|abschicken|senden)\b", re.I)
EMAIL = re.compile(r"\b(e-?mails?|mail|outlook|gmail|thunderbird|newsletter)\b", re.I)
MAIL_WINDOW = re.compile(r"(outlook|gmail|thunderbird|\bmail\b|proton ?mail|gmx|web\.de)", re.I)
BIG_DELETE = re.compile(
    r"\b((?:delete|deletes|deleting|erase|trash)\b.{0,30}\b(?:files?|folders?|documents?|photos?|pictures?|"
    r"dateien|datei|ordner)|empty (?:the )?(?:trash|recycle bin|bin)|permanently delete|uninstall|deinstallieren|"
    r"dateien löschen|ordner löschen)\b", re.I)


def _big(act: Action, title: str) -> str:
    reason = act.reason or ""
    if act.action == "key" and act.keys in {"delete", "shift+delete"}:
        return "Deleting files" if FILE_WINDOW.search(title or "") or BIG_DELETE.search(reason) else ""
    pressing = act.action in {"click", "double_click", "right_click", "drag"} or (
        act.action == "key" and act.keys in {"enter"} | SEND_KEYS)
    if not pressing:
        return ""
    if BIG_PAY.search(reason) and not CART.search(reason):
        return "Paying or placing an order"
    if BIG_ACCESS.search(reason) and not COOKIES.search(reason):
        return "Allowing access or installing something"
    if SEND_WORD.search(reason) and (EMAIL.search(reason) or MAIL_WINDOW.search(title or "")):
        return "Sending an email"
    if BIG_DELETE.search(reason) or (FILE_WINDOW.search(title or "") and re.search(r"\b(delete|löschen)\b", reason, re.I)):
        return "Deleting files"
    return ""

SENSITIVE_TITLE = re.compile(
    r"(sign[ -]?in|log[ -]?in|logon|anmelden|anmeldung|password|passwort|kennwort|credential|"
    r"windows security|windows-sicherheit|2fa|two-factor|verification code|bestätigungscode|"
    r"checkout|payment|bezahlen|zahlung|kasse|paypal|klarna|stripe|card details|kreditkarte|bank)",
    re.I,
)
SENSITIVE_REASON = re.compile(
    r"\b(password|passwort|kennwort|pin|one[- ]time code|otp|2fa|cvc|cvv|card number|kartennummer|"
    r"security code|iban|api key|token|secret)\b",
    re.I,
)


def risky(act: Action, previous: Action | None = None, level: str = "important", title: str = "") -> str:
    """Why the action needs the user's Enter (shown in the box), or '' to go ahead.

    important: sending messages, buying or paying, deleting or moving files, submitting forms.
               Editing text (typing, select all + delete in Notepad), clicking around and
               opening apps never ask.
    strict:    also any delete/remove/move wording, the Delete key and select all + delete.
    off:       never asks.
    """
    if level == "off" or act.action in {"done", "ask_user", "wait", "move", "scroll", "type_text",
                                        "open_app", "show_note"}:
        return ""
    if level == "big":
        return _big(act, title)  # the model's own "risky" flag is not enough here (it flagged add to cart)
    reason = act.reason or ""
    if level == "strict":
        if previous is not None and previous.action == "key" and previous.keys == "ctrl+a" \
                and act.action == "key" and act.keys in {"backspace", "delete", "ctrl+x"}:
            return "Strict mode: deleting everything that was selected"
        if act.risky:
            return "Strict mode: the model marked this step as important"
        if act.action == "key" and act.keys in {"delete", "shift+delete"} | SEND_KEYS:
            return f"Strict mode: the key {act.keys}"
        m = STRICT_WORDS.search(reason)
        if m and (act.action != "key" or act.keys in {"enter"} | SEND_KEYS):
            return f'Strict mode: the step mentions "{m.group(0)}"'
        return ""
    # important
    if act.action == "key" and act.keys in {"delete", "shift+delete"}:
        after_select_all = previous is not None and previous.action == "key" and previous.keys == "ctrl+a"
        if FILE_WINDOW.search(title or "") or IMPORTANT[2][1].search(reason) or (act.risky and not after_select_all):
            return "Deleting files"
        return ""  # Delete key while editing text
    if act.action == "key" and act.keys in SEND_KEYS and IMPORTANT[0][1].search(reason):
        return "Sending a message or email"
    if act.action in {"click", "double_click", "right_click", "drag"} or (act.action == "key" and act.keys == "enter"):
        for label, pattern in IMPORTANT:
            if pattern.search(reason):
                return label[0].upper() + label[1:]
        if FILE_WINDOW.search(title or "") and re.search(r"\b(delete|remove|move|cut|rename|löschen)\b", reason, re.I):
            return "Deleting or moving files"
        if act.risky and act.action != "key":
            return "The model marked this step as important (send, buy, pay, delete files or submit)"
    return ""


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for d in reversed(digits):
        n = int(d)
        if alt:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
        alt = not alt
    return total % 10 == 0


TOKEN_PATTERNS = [
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|xox[abpr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,})"),
]


def secret_kind(text: str) -> str:
    """'card number', 'token' or '' for text the agent wants to type."""
    for m in re.finditer(r"(?:\d[ -]?){13,19}", text):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            return "card number"
    if any(p.search(text) for p in TOKEN_PATTERNS):
        return "token"
    for word in text.split():
        # long random-looking strings (keys, tokens, generated passwords)
        if len(word) >= 24 and re.search(r"[A-Z]", word) and re.search(r"[a-z]", word) and re.search(r"\d", word) \
                and not re.search(r"[./:]", word):
            return "token"
    return ""


def foreground_title() -> str:
    if sys.platform != "win32":
        return ""
    import ctypes

    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    pid = ctypes.c_ulong()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value == ctypes.windll.kernel32.GetCurrentProcessId():
        return ""  # one of Parachute's own windows
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def sensitive_window(title: str) -> bool:
    return bool(title and SENSITIVE_TITLE.search(title))


def sensitive_reason(act: Action) -> bool:
    return bool(SENSITIVE_REASON.search(act.reason or ""))


def confirm_with_enter(what: str) -> bool:
    """Ask on top of everything. Enter = allow, Esc = refuse. Focus goes back afterwards."""
    if sys.platform != "win32":
        try:
            return input(f"\nParachute wants to: {what}\nPress Enter to allow, type n to refuse: ").strip() == ""
        except EOFError:
            return False
    import ctypes

    user32 = ctypes.windll.user32
    before = user32.GetForegroundWindow()
    MB_OKCANCEL, MB_ICONWARNING, MB_TOPMOST, MB_SETFOREGROUND, MB_SYSTEMMODAL = 0x1, 0x30, 0x40000, 0x10000, 0x1000
    text = (f"Parachute wants to:\n\n{what}\n\n"
            "Press Enter to allow it.\nPress Esc to refuse (the task stops).")
    answer = user32.MessageBoxW(None, text, "Parachute: confirm", MB_OKCANCEL | MB_ICONWARNING | MB_TOPMOST
                                | MB_SETFOREGROUND | MB_SYSTEMMODAL)
    if before:
        user32.SetForegroundWindow(before)  # give the app the agent works in its focus back
    return answer == 1  # IDOK
