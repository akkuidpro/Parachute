"""Sense check: does the spoken command make sense? Fix likely mishearings first.

"open bikeshop and search for dt swiss reels" -> "... dt swiss wheels".
Text only (the command, and the names of your apps if you allowed that), sent to the same model
as the tasks. Never audio or screenshots. If it fails or takes too long, the command stays as heard.
"""

from __future__ import annotations

import json
import logging
import re
import threading

log = logging.getLogger("parachute.voice")

INSTRUCTIONS = """You check voice commands for a computer assistant on Windows before they run.
The command comes from speech recognition, so some words may be misheard: sound-alike words
that make no sense in the sentence (for example "dt swiss reels" means "dt swiss wheels",
"sand browser" means "Zen browser", "bike shop" means "bikeshop").
Fix ONLY such clear mishearings, using common sense, brand and product names and the app names
given. Keep the language, the wording and every step exactly otherwise. Never add, remove or
reorder steps. If the command already makes sense, or you are not sure, return it unchanged.
A note in [square brackets] is a hint from the speech recogniser: use it, and leave it out of your
answer if you resolved it, otherwise keep it.
Also say what kind of command it is:
- "task": something to DO on the PC (open, click, type, search on a website, send, export, ...).
- "question": the user only wants an answer or advice and nothing done on the PC (for example
  "is 400 francs a good price for a Fox fork", "what is a NAS", "how many grams in a pound").
  If the user asks to look something up ON a website or in an app, that is a "task".
Reply with one JSON object only:
{"command": "<the command>", "changed": true or false, "kind": "task" or "question"}"""

MIN_WORDS = 3          # "open notepad" is fine as it is
TIMEOUT_S = 4.0  # longer than this: run the command as heard (once it took 9.9 s)


def needs_check(command: str) -> bool:
    return len(command.split()) >= MIN_WORDS


QUESTION_STARTS = ("what", "whats", "what's", "why", "how", "who", "when", "where", "which", "is", "are",
                   "does", "do", "should", "would", "could", "was", "wie", "was", "warum", "wer", "wann",
                   "wo", "welche", "welcher", "ist", "sind", "soll", "lohnt", "explain", "tell me", "erklär")
TASK_WORDS = ("open", "click", "type", "search", "go to", "send", "close", "export", "play", "öffne", "schreib",
              "write", "save", "delete", "add", "remove", "scroll", "show me", "find")


def looks_like_question(command: str) -> bool:
    """Used when the sense check is off or fails: a cautious guess (anything unclear is a task)."""
    t = " ".join(command.lower().replace("?", " ").split())
    if not t:
        return False
    starts = any(t == q or t.startswith(q + " ") for q in QUESTION_STARTS)
    return starts and not any(f" {w} " in f" {t} " for w in TASK_WORDS)


def kind_of(reply: str, command: str) -> str:
    m = re.search(r"\{.*\}", reply or "", re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except ValueError:
        data = {}
    kind = str(data.get("kind", "")).lower()
    if kind in {"task", "question"}:
        return kind
    return "question" if looks_like_question(command) else "task"


def parse(reply: str, original: str) -> tuple[str, bool]:
    m = re.search(r"\{.*\}", reply or "", re.S)
    if not m:
        return original, False
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return original, False
    fixed = " ".join(str(data.get("command", "")).split())
    if not fixed or len(fixed) > 2 * len(original) + 20:  # nonsense or a rewrite: keep what was heard
        return original, False
    changed = bool(data.get("changed")) and fixed.lower() != " ".join(original.split()).lower()
    return (fixed, True) if changed else (original, False)


def check(provider, command: str, apps: str = "", timeout: float = TIMEOUT_S) -> tuple[str, bool]:
    """Returns (command, changed). Never raises."""
    fixed, changed, _ = review(provider, command, apps, timeout)
    return fixed, changed


def review(provider, command: str, apps: str = "", timeout: float = TIMEOUT_S) -> tuple[str, bool, str]:
    """Returns (command, changed, kind) with kind "task" or "question". Never raises."""
    guess = "question" if looks_like_question(command) else "task"
    if provider is None or not needs_check(command):
        return command, False, guess
    text = f"Command: {command}" + (f"\nApps on this PC: {apps}" if apps else "")
    out: dict = {}

    def run() -> None:
        try:
            done = provider.complete(instructions=INSTRUCTIONS, input=[{"role": "user", "content": text}])
            out["reply"] = done.text
        except Exception as e:  # plan limit, network, ...: just skip the check
            out["error"] = e

    t = threading.Thread(target=run, name="sense-check", daemon=True)
    t.start()
    t.join(timeout)
    if "reply" not in out:
        log.info("Sense check skipped (%s)", out.get("error").__class__.__name__ if "error" in out else "too slow")
        return command, False, guess
    fixed, changed = parse(out["reply"], command)
    if changed:
        log.info("Sense check changed the command: %r -> %r", command, fixed)
    return fixed, changed, kind_of(out["reply"], fixed)
