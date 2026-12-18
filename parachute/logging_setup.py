"""Text-only logging with secret redaction.

Logs hold text events only: never audio, screenshots, passwords or tokens.
Every record passes through RedactingFilter before it reaches any handler.
"""

from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

REDACTED = "[REDACTED]"

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Authorization headers
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), rf"\1 {REDACTED}"),
    # JWTs (access and ID tokens): three base64url segments starting with eyJ
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"), REDACTED),
    # OpenAI API keys
    (re.compile(r"\bsk-[A-Za-z0-9_-]{10,}"), REDACTED),
    # key=value or "key": "value" for sensitive names (query strings, form bodies, JSON)
    (
        re.compile(
            r"(?i)([\"']?\b(?:access_token|refresh_token|id_token|id_token_hint|code|code_verifier|"
            r"client_secret|api_key|password|passwd|token|authorization)\b[\"']?\s*[:=]\s*[\"']?)"
            r"([^\s\"'&,;}]+)"
        ),
        rf"\1{REDACTED}",
    ),
    # Card-number-like digit runs (13-19 digits, optional spaces or dashes)
    (re.compile(r"\b(?:\d[ -]?){12,18}\d\b"), REDACTED),
]


def redact(text: str) -> str:
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # bad format args: keep the raw template
            message = str(record.msg)
        record.msg = redact(message)
        record.args = None
        if record.exc_info:
            # Render the traceback now so it is redacted too.
            text = logging.Formatter().formatException(record.exc_info)
            record.exc_text = redact(text)
            record.exc_info = None
        return True


FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"

# Libraries that may log URLs, headers or bodies at DEBUG.
_NOISY = ("httpx", "httpcore", "urllib3", "faster_whisper", "PIL", "keyring")


def setup(level: str, log_path: Path, *, console: bool = True, console_level: str = "WARNING") -> logging.Logger:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()
    root.setLevel(level)

    redactor = RedactingFilter()
    file_handler = RotatingFileHandler(log_path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter(FORMAT))
    file_handler.addFilter(redactor)
    root.addHandler(file_handler)

    if console:
        stream = logging.StreamHandler()
        stream.setLevel(console_level)  # quiet by default; details go to the log file
        stream.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
        stream.addFilter(redactor)
        root.addHandler(stream)

    for name in _NOISY:
        logging.getLogger(name).setLevel(logging.WARNING)
    return logging.getLogger("parachute")
