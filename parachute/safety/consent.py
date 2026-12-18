"""First-run notice: exactly what leaves this PC, and the user's consent."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

from parachute import config, paths

log = logging.getLogger("parachute.safety")


def notice(cfg: config.Config) -> str:
    where = (f"your local server at {cfg.provider.base_url}" if cfg.provider.kind == "local"
             else "OpenAI (through the Codex app for your ChatGPT plan, ChatGPT sign-in, or your API key)"
             + (f", or your local server at {cfg.provider.base_url}" if cfg.provider.base_url else ""))
    monitor = "all monitors" if cfg.screen.monitor == 0 else f"monitor {cfg.screen.monitor}"
    apps = ("\n  3. The NAMES of the apps in your Start menu (no paths), so misheard app names can be fixed."
            if cfg.privacy.share_app_names else "")
    search = ("\n  Web search is ON: for questions, OpenAI may look things up on the web (through OpenAI's\n"
              "  own search). Only the question text is used for that."
              if cfg.privacy.web_search else "")
    shots = ("ON: screenshots are also saved on this PC" if cfg.privacy.save_screenshots
             else "ON (debug): the last 3 screenshots of a failed task are saved on this PC"
             if cfg.debug.save_failed_task_screenshots else "never saved to disk")
    return f"""
==================================================================
 Parachute: what leaves this PC
==================================================================
Sent to {where},
ONLY while a task is running:
  1. The text of your command: what you typed, or the text transcribed from your
     voice. In wake mode, speech without "{cfg.listening.wake_phrase}" is thrown away.
  2. Screenshots of {monitor}, shrunk to at most {cfg.screen.max_width} px wide, one per step,
     plus the title of the window in front and the short list of steps done so far.{apps}
  Questions ("is 400 francs a good price for a Fox fork?") are answered WITHOUT screenshots:
  only the text of the question is sent.{search}

Never sent anywhere:
  - Audio. Speech recognition runs on this PC and audio is never saved.
  - Parachute's own voice (if you turn it on): Windows makes it on this PC.
  - Screenshots while idle or paused ({shots}).
  - Your files, passwords, card numbers or tokens (Parachute refuses to type them
    and stops on sign-in and payment screens).
  - Telemetry or update checks. Parachute only talks to OpenAI's sign-in and API,
    and to a local server if you set one. (The one-time speech model download from
    Hugging Face happens only when you run "voice download".)

Sign-in tokens are kept in Windows Credential Manager and sent only to OpenAI.
Logs are text only, with secrets removed: {paths.log_file()}

Safety while a task runs:
  - Esc twice quickly stops everything, even in the middle of an action.
  - Before anything that sends, buys, pays, deletes, moves files or submits a form,
    Parachute asks you to press Enter.
==================================================================
"""


def ensure(cfg: config.Config, path: Path | None, ask: Callable[[str], str] | None = None,
           show: Callable[[str], None] = print) -> bool:
    """True if consent was given before or now. Saved in config.toml."""
    if cfg.privacy.consent_given:
        return True
    show(notice(cfg))
    ask = ask or input
    try:
        answer = ask('Type "yes" and press Enter to agree, anything else to quit: ')
    except EOFError:
        answer = ""
    if answer.strip().lower() not in {"yes", "y", "ja", "j"}:
        show("No consent given. Nothing was sent.")
        log.info("Consent declined")
        return False
    config.set_value("privacy", "consent_given", True, path)
    cfg.privacy.consent_given = True
    log.info("Consent given")
    show("Thanks. You can read this again with: python -m parachute consent show\n")
    return True


def revoke(path: Path | None) -> None:
    config.set_value("privacy", "consent_given", False, path)
    log.info("Consent revoked")
